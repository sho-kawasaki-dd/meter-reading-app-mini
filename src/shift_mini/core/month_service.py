from __future__ import annotations

import calendar
import re
import uuid
from dataclasses import dataclass, replace
from datetime import date, timedelta

from building_manager_mini.core.timeutil import utc_now
from shift_mini.core.calendar_contracts import CalendarDay
from shift_mini.core.common_settings import CommonSettingsReader, CommonStaff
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

    def preview_creation(
        self, target_month: str, target_ids: tuple[str, ...]
    ) -> MonthCreationPreview:
        masters, common = self._sources()
        preparation = prepare_month(masters, common, target_month, target_ids)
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
        return MonthCreationPreview(
            preparation,
            build_month_snapshot(
                masters, target_month, preparation.days, preparation.shift_types, targets
            ),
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
            raise ValueError("準備中・作成中の対象月だけを削除できます。")
        return month
