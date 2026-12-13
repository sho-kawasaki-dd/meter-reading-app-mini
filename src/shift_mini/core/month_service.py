from __future__ import annotations

import calendar
import re
import uuid
from dataclasses import dataclass, replace
from datetime import date, timedelta

from building_manager_mini.core.timeutil import utc_now
from shift_mini.core.calendar_contracts import CalendarDay
from shift_mini.core.common_settings import CommonSettingsReader, CommonStaff
from shift_mini.core.constraint_contracts import ConstraintRule
from shift_mini.core.master_contracts import (
    ShiftMasterRepository,
    ShiftTarget,
    ShiftType,
    is_shift_type_configured,
)
from shift_mini.core.month_contracts import MonthRepository, ShiftMonth, ShiftMonthTarget
from shift_mini.core.month_snapshot import (
    MissingMonthValueError,
    MonthSnapshot,
    ResolvedMonthlyConditions,
    SnapshotBuildResult,
    SnapshotTarget,
    build_month_snapshot,
    build_snapshot_target,
    parse_month_snapshot,
    resolve_monthly_conditions,
    snapshot_json,
    snapshot_sha256,
)

_TARGET_MONTH = re.compile(r"[0-9]{4}-(?:0[1-9]|1[0-2])\Z")


def _timestamp() -> str:
    return utc_now().isoformat(timespec="seconds").replace("+00:00", "Z")


def eligible_month_targets(
    target_month: str,
    targets: tuple[ShiftTarget, ...],
    staff: tuple[CommonStaff, ...],
) -> tuple[ShiftTarget, ...]:
    first, last = _month_bounds(target_month)
    active_staff = {item.staff_id for item in staff if item.is_active}
    return tuple(
        target
        for target in targets
        if target.is_active
        and target.staff_id in active_staff
        and (
            target.employment_start_date is None or target.employment_start_date <= last.isoformat()
        )
        and (target.employment_end_date is None or target.employment_end_date >= first.isoformat())
    )


def _month_bounds(target_month: str) -> tuple[date, date]:
    if _TARGET_MONTH.fullmatch(target_month) is None:
        raise ValueError("対象月は YYYY-MM 形式で指定してください。")
    year, month = (int(value) for value in target_month.split("-"))
    try:
        first = date(year, month, 1)
        last = date(year, month, calendar.monthrange(year, month)[1])
    except ValueError as error:
        raise ValueError("対象月は実在する年月を指定してください。") from error
    return first, last


def _date_in_employment(target_date: str, target: SnapshotTarget) -> bool:
    value = date.fromisoformat(target_date)
    start_text = target.employment_start_date
    end_text = target.employment_end_date
    return (start_text is None or value >= date.fromisoformat(start_text)) and (
        end_text is None or value <= date.fromisoformat(end_text)
    )


def _changed_snapshot_sections(current: MonthSnapshot, proposed: MonthSnapshot) -> tuple[str, ...]:
    sections = (
        ("settings", "アプリ設定"),
        ("shift_types", "勤務種類"),
        ("employment_categories", "雇用区分"),
        ("attributes", "属性"),
        ("day_types", "日区分"),
        ("targets", "対象者"),
        ("calendar_days", "カレンダー・必要人員"),
        ("monthly_values", "月別値"),
        ("constraint_rules", "制約ルール"),
        ("labor_law_warning_rules", "労働基準法の警告ルール"),
    )
    return tuple(
        label for field, label in sections if getattr(current, field) != getattr(proposed, field)
    )


class MonthPreparationError(ValueError):
    def __init__(self, tab: str, message: str) -> None:
        super().__init__(message)
        self.tab = tab


@dataclass(frozen=True, slots=True)
class PreparedMonthTarget:
    target: ShiftTarget
    conditions: ResolvedMonthlyConditions


@dataclass(frozen=True, slots=True)
class MonthPreparation:
    target_month: str
    days: tuple[CalendarDay, ...]
    shift_types: tuple[ShiftType, ...]
    unconfigured_shift_types: tuple[ShiftType, ...]
    targets: tuple[PreparedMonthTarget, ...]


def prepare_month(
    masters: ShiftMasterRepository,
    common: CommonSettingsReader,
    target_month: str,
    target_ids: tuple[str, ...],
) -> MonthPreparation:
    first, last = _month_bounds(target_month)
    if masters.get_settings().accounting_method is None:
        raise MonthPreparationError("設定", "日付またぎ勤務の計上方式を設定してください。")

    years = tuple(
        year
        for year in masters.list_fiscal_years()
        if year.start_date <= last.isoformat() and year.end_date >= first.isoformat()
    )
    days = tuple(
        day
        for year in years
        for day in masters.list_calendar_days(year.fiscal_year_id)
        if first.isoformat() <= day.calendar_date <= last.isoformat()
    )
    expected_dates = {
        (first + timedelta(days=index)).isoformat() for index in range((last - first).days + 1)
    }
    if (
        len(days) != len(expected_dates)
        or {day.calendar_date for day in days} != expected_dates
        or len({day.fiscal_year_id for day in days}) != 1
    ):
        raise MonthPreparationError(
            "カレンダー", "対象月の全日を年度カレンダーに設定してください。"
        )
    days = tuple(sorted(days, key=lambda day: day.calendar_date))

    all_types = tuple(item for item in masters.list_shift_types() if item.is_active)
    configured = tuple(item for item in all_types if is_shift_type_configured(item))
    if not any(item.is_default_holiday for item in configured):
        raise MonthPreparationError("勤務種類", "設定完了の既定の休日種別が必要です。")

    if not target_ids or len(set(target_ids)) != len(target_ids):
        raise MonthPreparationError("対象者", "対象者を重複なく 1 人以上選択してください。")
    candidates = {
        target.shift_target_id: target
        for target in eligible_month_targets(
            target_month, masters.list_shift_targets(), common.list_staff(include_inactive=True)
        )
    }
    if not set(target_ids) <= candidates.keys():
        raise MonthPreparationError("対象者", "無効または在籍期間外の対象者は選択できません。")
    month_values = {
        value.employment_category_id: value
        for value in masters.list_calendar_month_values(days[0].fiscal_year_id)
        if value.month == first.month
    }
    prepared: list[PreparedMonthTarget] = []
    for identifier in target_ids:
        target = candidates[identifier]
        try:
            conditions = resolve_monthly_conditions(
                masters.get_monthly_conditions(target.employment_category_id),
                masters.get_target_monthly_overrides(identifier),
                month_values.get(target.employment_category_id),
            )
        except MissingMonthValueError as error:
            raise MonthPreparationError("カレンダー", str(error)) from error
        except ValueError as error:
            raise MonthPreparationError("対象者", str(error)) from error
        prepared.append(PreparedMonthTarget(target, conditions))
    return MonthPreparation(
        target_month,
        days,
        configured,
        tuple(item for item in all_types if not is_shift_type_configured(item)),
        tuple(prepared),
    )


@dataclass(frozen=True, slots=True)
class MonthDeletionPreview:
    month: ShiftMonth
    target_count: int
    request_count: int
    assignment_count: int


@dataclass(frozen=True, slots=True)
class MonthCreationPreview:
    preparation: MonthPreparation
    result: SnapshotBuildResult


@dataclass(frozen=True, slots=True)
class TargetRemovalPreview:
    target: ShiftMonthTarget
    request_count: int
    assignment_count: int


@dataclass(frozen=True, slots=True)
class MonthRefreshCell:
    target_id: str
    date: str
    request_ids: tuple[str, ...]
    has_assignment: bool
    reasons: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class MonthRefreshPreview:
    shift_month_id: str
    current_snapshot: MonthSnapshot
    proposed_snapshot: MonthSnapshot
    changed_sections: tuple[str, ...]
    excluded_rules: tuple[ConstraintRule, ...]
    affected_cells: tuple[MonthRefreshCell, ...]


class ShiftMonthService:
    def __init__(
        self,
        repository: MonthRepository,
        masters: ShiftMasterRepository | None = None,
        common: CommonSettingsReader | None = None,
    ) -> None:
        self._repository = repository
        self._masters = masters
        self._common = common

    def list_months(self) -> tuple[ShiftMonth, ...]:
        return self._repository.list_months()

    def list_targets(self, shift_month_id: str) -> tuple[ShiftMonthTarget, ...]:
        return self._repository.list_targets(shift_month_id)

    def eligible_targets(self, target_month: str) -> tuple[ShiftTarget, ...]:
        masters, common = self._sources()
        staff = common.list_staff(include_inactive=True)
        staff_by_id = {item.staff_id: item for item in staff}
        eligible = eligible_month_targets(
            target_month,
            masters.list_shift_targets(),
            staff,
        )
        return tuple(
            replace(
                target,
                current_staff_name=staff_by_id[target.staff_id].display_name,
                staff_is_active=staff_by_id[target.staff_id].is_active,
            )
            for target in eligible
        )

    def preview_creation(
        self, target_month: str, target_ids: tuple[str, ...]
    ) -> MonthCreationPreview:
        masters, common = self._sources()
        preparation = prepare_month(masters, common, target_month, target_ids)
        return MonthCreationPreview(
            preparation,
            self._build_snapshot(preparation, masters, common),
        )

    @staticmethod
    def _build_snapshot(
        preparation: MonthPreparation,
        masters: ShiftMasterRepository,
        common: CommonSettingsReader,
    ) -> SnapshotBuildResult:
        staff = {item.staff_id: item for item in common.list_staff(include_inactive=True)}
        if any(
            item.target.staff_id not in staff or not staff[item.target.staff_id].is_active
            for item in preparation.targets
        ):
            raise ValueError("対象者の担当者が無効または存在しません。")
        targets = tuple(
            (item.target, item.conditions, staff[item.target.staff_id].display_name)
            for item in preparation.targets
        )
        return build_month_snapshot(
            masters,
            preparation.target_month,
            preparation.days,
            preparation.shift_types,
            targets,
        )

    def create_month(self, target_month: str, target_ids: tuple[str, ...]) -> str:
        with self._repository.transaction():
            if any(item.target_month == target_month for item in self._repository.list_months()):
                raise ValueError("対象月は既に作成されています。")
            preview = self.preview_creation(target_month, target_ids)
            snapshot = preview.result.snapshot
            payload = snapshot_json(snapshot)
            timestamp = _timestamp()
            month_id = str(uuid.uuid4())
            self._repository.save_month(
                ShiftMonth(
                    month_id,
                    target_month,
                    "preparing",
                    payload,
                    snapshot.format_version,
                    snapshot_sha256(payload),
                    timestamp,
                    timestamp,
                    timestamp,
                    None,
                )
            )
            for target in snapshot.targets:
                self._repository.save_target(
                    ShiftMonthTarget(
                        str(uuid.uuid4()),
                        month_id,
                        target.shift_target_id,
                        target.staff_id,
                        target.staff_name_snapshot,
                        target.display_order,
                        "",
                        timestamp,
                    )
                )
        return month_id

    def preview_refresh(self, shift_month_id: str) -> MonthRefreshPreview:
        month = self._require_editable_month(shift_month_id)
        current_snapshot = self._read_snapshot(month)
        masters, common = self._sources()
        staff_by_id = {item.staff_id: item for item in common.list_staff(include_inactive=True)}
        eligible = {
            item.shift_target_id: item
            for item in eligible_month_targets(
                month.target_month,
                masters.list_shift_targets(),
                tuple(staff_by_id.values()),
            )
        }
        retained_ids = tuple(
            item.shift_target_id
            for item in current_snapshot.targets
            if item.shift_target_id in eligible
            and eligible[item.shift_target_id].staff_id in staff_by_id
            and staff_by_id[eligible[item.shift_target_id].staff_id].is_active
        )
        if not retained_ids:
            raise MonthPreparationError("対象者", "取り直し後も対象者を 1 人以上残してください。")
        preparation = prepare_month(masters, common, month.target_month, retained_ids)
        result = self._build_snapshot(preparation, masters, common)
        changed_sections = _changed_snapshot_sections(current_snapshot, result.snapshot)
        affected_cells = self._refresh_affected_cells(
            month.shift_month_id,
            current_snapshot,
            result.snapshot,
            masters,
            staff_by_id,
        )
        return MonthRefreshPreview(
            shift_month_id,
            current_snapshot,
            result.snapshot,
            changed_sections,
            result.excluded_rules,
            affected_cells,
        )

    def refresh_month(self, preview: MonthRefreshPreview, *, clear_affected: bool = False) -> None:
        with self._repository.transaction():
            current = self.preview_refresh(preview.shift_month_id)
            if current != preview:
                raise ValueError(
                    "マスタまたは月が変更されたため、取り直し内容を再確認してください。"
                )
            if preview.affected_cells and not clear_affected:
                raise ValueError("影響セルを確認し、「該当セルを解除して続行」を選択してください。")
            month = next(
                item
                for item in self._repository.list_months()
                if item.shift_month_id == preview.shift_month_id
            )
            target_rows = {
                item.shift_target_id: item
                for item in self._repository.list_targets(preview.shift_month_id)
            }
            for cell in preview.affected_cells:
                for request_id in cell.request_ids:
                    self._repository.delete_request(request_id)
                if cell.has_assignment:
                    target = target_rows[cell.target_id]
                    self._repository.delete_assignment(target.shift_month_target_id, cell.date)
            retained_ids = {item.shift_target_id for item in preview.proposed_snapshot.targets}
            for target_id, row in target_rows.items():
                if target_id not in retained_ids:
                    self._repository.delete_target(row.shift_month_target_id)
                    continue
                proposed = next(
                    item
                    for item in preview.proposed_snapshot.targets
                    if item.shift_target_id == target_id
                )
                self._repository.save_target(
                    replace(
                        row,
                        staff_id=proposed.staff_id,
                        staff_name_snapshot=proposed.staff_name_snapshot,
                        display_order=proposed.display_order,
                    )
                )
            self._save_snapshot(month, preview.proposed_snapshot, _timestamp())

    def _refresh_affected_cells(
        self,
        shift_month_id: str,
        current: MonthSnapshot,
        proposed: MonthSnapshot,
        masters: ShiftMasterRepository,
        staff_by_id: dict[str, CommonStaff],
    ) -> tuple[MonthRefreshCell, ...]:
        existing_targets = {
            item.shift_target_id: item for item in self._repository.list_targets(shift_month_id)
        }
        current_targets = {item.shift_target_id: item for item in current.targets}
        proposed_targets = {item.shift_target_id: item for item in proposed.targets}
        master_targets = {item.shift_target_id: item for item in masters.list_shift_targets()}
        proposed_shift_types = {item.shift_type_id: item for item in proposed.shift_types}
        reasons: dict[tuple[str, str], set[str]] = {}
        request_ids: dict[tuple[str, str], list[str]] = {}
        assignments: set[tuple[str, str]] = set()

        def mark(target_id: str, target_date: str, reason: str) -> None:
            reasons.setdefault((target_id, target_date), set()).add(reason)

        first, last = _month_bounds(current.target_month)
        month_dates = tuple(
            (first + timedelta(days=index)).isoformat() for index in range((last - first).days + 1)
        )
        for target_id in current_targets.keys() - proposed_targets.keys():
            target = master_targets.get(target_id)
            if target is None:
                reason = "対象者がマスタから削除されています。"
            elif not target.is_active:
                reason = "対象者が無効になっています。"
            elif target.staff_id not in staff_by_id or not staff_by_id[target.staff_id].is_active:
                reason = "担当者が無効または存在しません。"
            else:
                reason = "在籍期間が対象月と重ならなくなっています。"
            for target_date in month_dates:
                mark(target_id, target_date, reason)

        for target_id in current_targets.keys() & proposed_targets.keys():
            old_target = current_targets[target_id]
            new_target = proposed_targets[target_id]
            for target_date in month_dates:
                if _date_in_employment(target_date, old_target) and not _date_in_employment(
                    target_date, new_target
                ):
                    mark(target_id, target_date, "在籍期間外になっています。")
            old_part_method = old_target.monthly_conditions.conditions.part_method
            new_part_method = new_target.monthly_conditions.conditions.part_method
            if (
                old_part_method == "requested_days_only"
                and new_part_method != "requested_days_only"
            ):
                for request in self._repository.list_requests(
                    existing_targets[target_id].shift_month_target_id
                ):
                    if request.request_type == "part_available":
                        mark(
                            target_id,
                            request.request_date,
                            "パート方式が希望日のみではなくなりました。",
                        )
                        request_ids.setdefault((target_id, request.request_date), []).append(
                            request.shift_request_id
                        )

        old_fixed_types = {
            item.shift_type_id for item in current.shift_types if item.fixed_preference
        }
        new_fixed_types = {
            item.shift_type_id for item in proposed.shift_types if item.fixed_preference
        }
        for target_id, row in existing_targets.items():
            new_target = proposed_targets.get(target_id)
            for request in self._repository.list_requests(row.shift_month_target_id):
                reasons_for_request: set[str] = set()
                if new_target is None:
                    reasons_for_request.update(reasons.get((target_id, request.request_date), ()))
                elif request.shift_type_id is not None:
                    if request.shift_type_id not in proposed_shift_types:
                        reasons_for_request.add("勤務種類が写しから除外されます。")
                    if (
                        request.request_type == "fixed_leave"
                        and request.shift_type_id in old_fixed_types
                        and request.shift_type_id not in new_fixed_types
                    ):
                        reasons_for_request.add("勤務種類の固定希望フラグが無効になりました。")
                if reasons_for_request:
                    for reason in reasons_for_request:
                        mark(target_id, request.request_date, reason)
                    request_ids.setdefault((target_id, request.request_date), []).append(
                        request.shift_request_id
                    )
            for assignment in self._repository.list_assignments(row.shift_month_target_id):
                assignment_reasons = set(reasons.get((target_id, assignment.assignment_date), ()))
                if new_target is not None and assignment.shift_type_id not in proposed_shift_types:
                    assignment_reasons.add("勤務種類が写しから除外されます。")
                if assignment_reasons:
                    for reason in assignment_reasons:
                        mark(target_id, assignment.assignment_date, reason)
                    assignments.add((target_id, assignment.assignment_date))

        return tuple(
            MonthRefreshCell(
                target_id,
                target_date,
                tuple(sorted(set(request_ids.get((target_id, target_date), ())))),
                (target_id, target_date) in assignments,
                tuple(sorted(cell_reasons)),
            )
            for (target_id, target_date), cell_reasons in sorted(
                reasons.items(),
                key=lambda item: (
                    existing_targets[item[0][0]].display_order,
                    item[0][1],
                    item[0][0],
                ),
            )
        )

    def add_target(self, shift_month_id: str, shift_target_id: str) -> None:
        masters, common = self._sources()
        with self._repository.transaction():
            month = self._require_editable_month(shift_month_id)
            snapshot = self._read_snapshot(month)
            if any(item.shift_target_id == shift_target_id for item in snapshot.targets):
                raise ValueError("対象者は既に月に追加されています。")
            staff_by_id = {item.staff_id: item for item in common.list_staff(include_inactive=True)}
            candidates = {
                item.shift_target_id: item
                for item in eligible_month_targets(
                    month.target_month,
                    masters.list_shift_targets(),
                    tuple(staff_by_id.values()),
                )
            }
            target = candidates.get(shift_target_id)
            if target is None:
                raise ValueError("無効または在籍期間外の対象者は追加できません。")
            first, last = _month_bounds(month.target_month)
            years = tuple(
                year
                for year in masters.list_fiscal_years()
                if year.start_date <= first.isoformat() and year.end_date >= last.isoformat()
            )
            if len(years) > 1:
                raise ValueError("対象月に重複する年度があります。")
            month_values = (
                ()
                if not years
                else tuple(
                    item
                    for item in masters.list_calendar_month_values(years[0].fiscal_year_id)
                    if item.month == first.month
                    and item.employment_category_id == target.employment_category_id
                )
            )
            conditions = resolve_monthly_conditions(
                masters.get_monthly_conditions(target.employment_category_id),
                masters.get_target_monthly_overrides(target.shift_target_id),
                month_values[0] if month_values else None,
            )
            category = next(
                (
                    item
                    for item in masters.list_employment_categories()
                    if item.employment_category_id == target.employment_category_id
                ),
                None,
            )
            if category is None:
                raise ValueError("対象者の雇用区分が見つかりません。")
            categories = list(snapshot.employment_categories)
            prior_category = next(
                (
                    item
                    for item in categories
                    if item.employment_category_id == category.employment_category_id
                ),
                None,
            )
            if prior_category is None:
                categories.append(category)
            elif prior_category.condition_type != category.condition_type:
                raise ValueError("写しと現在の雇用区分の条件の型が異なります。")
            attributes = list(snapshot.attributes)
            attribute_ids = masters.list_target_attributes(shift_target_id)
            known_ids = {item.attribute_id for item in attributes}
            new_ids = set(attribute_ids) - known_ids
            all_attributes = tuple(
                item
                for kind in ("position", "qualification", "label")
                for item in masters.list_attributes(kind)
            )
            added_attributes = tuple(
                item for item in all_attributes if item.attribute_id in new_ids
            )
            if {item.attribute_id for item in added_attributes} != new_ids:
                raise ValueError("対象者の属性が見つかりません。")
            attributes.extend(added_attributes)
            shift_ids = {item.shift_type_id for item in snapshot.shift_types}
            staff = staff_by_id[target.staff_id]
            snapshot_target = build_snapshot_target(
                masters, target, conditions, staff.display_name, shift_ids
            )
            saved_values = list(snapshot.monthly_values)
            if month_values and not any(
                item.employment_category_id == target.employment_category_id
                for item in saved_values
            ):
                saved_values.append(month_values[0])
            updated = replace(
                snapshot,
                targets=tuple(
                    sorted(
                        (*snapshot.targets, snapshot_target),
                        key=lambda item: (item.display_order, item.shift_target_id),
                    )
                ),
                attributes=tuple(
                    sorted(
                        attributes,
                        key=lambda item: (
                            item.attribute_type,
                            item.display_order,
                            item.attribute_id,
                        ),
                    )
                ),
                employment_categories=tuple(
                    sorted(
                        categories,
                        key=lambda item: (item.display_order, item.employment_category_id),
                    )
                ),
                monthly_values=tuple(
                    sorted(saved_values, key=lambda item: item.employment_category_id)
                ),
            )
            timestamp = _timestamp()
            self._save_snapshot(month, updated, timestamp)
            self._repository.save_target(
                ShiftMonthTarget(
                    str(uuid.uuid4()),
                    month.shift_month_id,
                    target.shift_target_id,
                    target.staff_id,
                    staff.display_name,
                    target.display_order,
                    "",
                    timestamp,
                )
            )

    def removal_preview(
        self, shift_month_id: str, shift_month_target_id: str
    ) -> TargetRemovalPreview:
        self._require_editable_month(shift_month_id)
        target = self._require_month_target(shift_month_id, shift_month_target_id)
        return TargetRemovalPreview(
            target,
            len(self._repository.list_requests(shift_month_target_id)),
            len(self._repository.list_assignments(shift_month_target_id)),
        )

    def remove_target(self, shift_month_id: str, shift_month_target_id: str) -> None:
        with self._repository.transaction():
            month = self._require_editable_month(shift_month_id)
            target = self._require_month_target(shift_month_id, shift_month_target_id)
            snapshot = self._read_snapshot(month)
            if not any(item.shift_target_id == target.shift_target_id for item in snapshot.targets):
                raise ValueError("月の対象者と写しが一致しません。")
            updated = replace(
                snapshot,
                targets=tuple(
                    item
                    for item in snapshot.targets
                    if item.shift_target_id != target.shift_target_id
                ),
                constraint_rules=tuple(
                    item
                    for item in snapshot.constraint_rules
                    if not (
                        item.target_scope == "individual"
                        and item.target_id == target.shift_target_id
                    )
                ),
            )
            self._save_snapshot(month, updated, _timestamp())
            self._repository.delete_target(shift_month_target_id)

    def _sources(self) -> tuple[ShiftMasterRepository, CommonSettingsReader]:
        if self._masters is None or self._common is None:
            raise RuntimeError("月の作成にはマスタと共通設定が必要です。")
        return self._masters, self._common

    def _read_snapshot(self, month: ShiftMonth) -> MonthSnapshot:
        if snapshot_sha256(month.snapshot_json) != month.snapshot_sha256:
            raise ValueError("月の写しのハッシュが一致しません。")
        snapshot = parse_month_snapshot(month.snapshot_json)
        if snapshot_json(snapshot) != month.snapshot_json:
            raise ValueError("月の写しの JSON が正規化されていません。")
        if (
            snapshot.format_version != month.snapshot_format_version
            or snapshot.target_month != month.target_month
        ):
            raise ValueError("対象月と写しが一致しません。")
        month_targets = self._repository.list_targets(month.shift_month_id)
        if {
            (item.shift_target_id, item.staff_id, item.staff_name_snapshot, item.display_order)
            for item in month_targets
        } != {
            (item.shift_target_id, item.staff_id, item.staff_name_snapshot, item.display_order)
            for item in snapshot.targets
        }:
            raise ValueError("月の対象者と写しが一致しません。")
        return snapshot

    def _save_snapshot(self, month: ShiftMonth, snapshot: MonthSnapshot, timestamp: str) -> None:
        payload = snapshot_json(snapshot)
        self._repository.save_month(
            replace(
                month,
                snapshot_json=payload,
                snapshot_sha256=snapshot_sha256(payload),
                snapshot_at=timestamp,
                updated_at=timestamp,
            )
        )

    def _require_month_target(self, month_id: str, target_id: str) -> ShiftMonthTarget:
        target = next(
            (
                item
                for item in self._repository.list_targets(month_id)
                if item.shift_month_target_id == target_id
            ),
            None,
        )
        if target is None:
            raise ValueError("月の対象者が見つかりません。")
        return target

    def deletion_preview(self, shift_month_id: str) -> MonthDeletionPreview:
        month = self._require_editable_month(shift_month_id)
        targets = self._repository.list_targets(shift_month_id)
        return MonthDeletionPreview(
            month=month,
            target_count=len(targets),
            request_count=sum(
                len(self._repository.list_requests(target.shift_month_target_id))
                for target in targets
            ),
            assignment_count=sum(
                len(self._repository.list_assignments(target.shift_month_target_id))
                for target in targets
            ),
        )

    def inactive_staff_targets(
        self, shift_month_id: str, staff: tuple[CommonStaff, ...]
    ) -> tuple[ShiftMonthTarget, ...]:
        self._require_editable_month(shift_month_id)
        staff_by_id = {item.staff_id: item for item in staff}
        targets = self._repository.list_targets(shift_month_id)
        if any(target.staff_id not in staff_by_id for target in targets):
            raise ValueError("月の対象者に対応する共通担当者が見つかりません。")
        return tuple(target for target in targets if not staff_by_id[target.staff_id].is_active)

    def delete_month(self, shift_month_id: str) -> None:
        with self._repository.transaction():
            self._require_editable_month(shift_month_id)
            self._repository.delete_month(shift_month_id)

    def _require_editable_month(self, shift_month_id: str) -> ShiftMonth:
        month = next(
            (
                item
                for item in self._repository.list_months()
                if item.shift_month_id == shift_month_id
            ),
            None,
        )
        if month is None:
            raise ValueError("対象月が見つかりません。")
        if month.status not in {"preparing", "drafting"}:
            raise ValueError("準備中・作成中の対象月だけを変更できます。")
        return month
