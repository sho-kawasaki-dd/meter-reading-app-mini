from __future__ import annotations

import calendar
import re
import uuid
from dataclasses import dataclass, replace
from datetime import date, timedelta

from building_manager_mini.core.timeutil import utc_now
from shift_mini.core.calendar_contracts import CalendarDay, CalendarMonthValue
from shift_mini.core.common_settings import CommonSettingsReader, CommonStaff
from shift_mini.core.constraint_contracts import ConstraintRule
from shift_mini.core.master_contracts import (
    MonthlyConditions,
    ShiftMasterRepository,
    ShiftTarget,
    ShiftType,
    TargetMonthlyConditionOverrides,
    is_shift_type_configured,
)
from shift_mini.core.month_contracts import (
    MonthRepository,
    ShiftAssignment,
    ShiftMonth,
    ShiftMonthTarget,
    ShiftRequest,
)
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
_TIME = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]\Z")
_REQUEST_TYPES = frozenset(
    {
        "fixed_leave",
        "unavailable",
        "part_available",
        "day_off",
        "shift_type_want",
        "shift_type_avoid",
    }
)
_REQUEST_PRIORITIES = frozenset({"high", "medium", "low"})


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


def _request_time_minutes(value: str, label: str) -> int:
    if _TIME.fullmatch(value) is None:
        raise ValueError(f"{label}は HH:MM 形式で指定してください。")
    hour, minute = (int(part) for part in value.split(":"))
    return hour * 60 + minute


def _request_interval(
    request_date: str,
    start_minute: int | None,
    end_minute: int | None,
    ends_next_day: bool,
    target_month: str,
) -> tuple[int, int]:
    first, _last = _month_bounds(target_month)
    day_offset = (date.fromisoformat(request_date) - first).days
    if start_minute is None or end_minute is None:
        return day_offset * 1440, (day_offset + 1) * 1440
    return (
        day_offset * 1440 + start_minute,
        day_offset * 1440 + end_minute + (1440 if ends_next_day else 0),
    )


def _validate_request_combinations(
    request_date: str,
    request_type: str,
    shift_type_id: str | None,
    start_minute: int | None,
    end_minute: int | None,
    ends_next_day: bool,
    existing: tuple[ShiftRequest, ...],
    target_month: str,
) -> None:
    proposed_interval = (
        None
        if request_type not in {"unavailable", "part_available"}
        else _request_interval(request_date, start_minute, end_minute, ends_next_day, target_month)
    )
    proposed_full_day = request_type == "unavailable" and start_minute is None
    proposed_day_off = request_type == "day_off"
    proposed_want = request_type == "shift_type_want"

    for item in existing:
        same_day = item.request_date == request_date
        if same_day and (request_type == "fixed_leave" or item.request_type == "fixed_leave"):
            raise ValueError("固定希望は他の希望と同じ日に併存できません。")
        if same_day and proposed_day_off and item.request_type == "day_off":
            raise ValueError("休み希望は同じ日に 1 件までです。")
        if same_day and (
            (proposed_day_off and item.request_type == "shift_type_want")
            or (proposed_want and item.request_type == "day_off")
        ):
            raise ValueError("休み希望と勤務種類の希望は同じ日に併存できません。")
        if (
            same_day
            and request_type in {"shift_type_want", "shift_type_avoid"}
            and item.request_type in {"shift_type_want", "shift_type_avoid"}
            and item.shift_type_id == shift_type_id
        ):
            raise ValueError("同じ勤務種類を希望と回避の両方には指定できません。")
        if (
            same_day
            and (
                proposed_full_day
                or (item.request_type == "unavailable" and item.start_time is None)
            )
            and item.request_type in {"unavailable", "part_available"}
        ):
            raise ValueError("終日の勤務不可は時間帯の希望と併存できません。")

        same_time_type = request_type == item.request_type and request_type in {
            "unavailable",
            "part_available",
        }
        if not same_time_type or proposed_interval is None:
            continue
        existing_start = (
            None
            if item.start_time is None
            else _request_time_minutes(item.start_time, "保存済み希望の開始時刻")
        )
        existing_end = (
            None
            if item.end_time is None
            else _request_time_minutes(item.end_time, "保存済み希望の終了時刻")
        )
        existing_interval = _request_interval(
            item.request_date,
            existing_start,
            existing_end,
            item.ends_next_day,
            target_month,
        )
        if max(proposed_interval[0], existing_interval[0]) < min(
            proposed_interval[1], existing_interval[1]
        ):
            raise ValueError("同じ種類の希望時間帯は重複できません。")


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
    changed = [
        label for field, label in sections if getattr(current, field) != getattr(proposed, field)
    ]
    current_auto_assignable = {
        item.shift_type_id: item.auto_assignable for item in current.shift_types
    }
    proposed_auto_assignable = {
        item.shift_type_id: item.auto_assignable for item in proposed.shift_types
    }
    if any(
        current_auto_assignable[shift_type_id] != proposed_auto_assignable[shift_type_id]
        for shift_type_id in current_auto_assignable.keys() & proposed_auto_assignable.keys()
    ):
        changed.append("自動生成で割り当てる設定")
    current_targets = {item.shift_target_id: item for item in current.targets}
    proposed_targets = {item.shift_target_id: item for item in proposed.targets}
    if any(
        current_targets[target_id].monthly_conditions
        != proposed_targets[target_id].monthly_conditions
        for target_id in current_targets.keys() & proposed_targets.keys()
    ):
        changed.append("対象者の月間条件")
    if current.format_version != proposed.format_version:
        changed.append(f"写しの形式版 {current.format_version} → {proposed.format_version}")
    return tuple(changed)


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

    def get_snapshot(self, shift_month_id: str) -> MonthSnapshot:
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
        return self._read_snapshot(month)

    def list_requests(self, shift_month_target_id: str) -> tuple[ShiftRequest, ...]:
        return self._repository.list_requests(shift_month_target_id)

    def list_assignments(self, shift_month_target_id: str) -> tuple[ShiftAssignment, ...]:
        return self._repository.list_assignments(shift_month_target_id)

    def start_drafting(self, shift_month_id: str) -> None:
        with self._repository.transaction():
            month = self._require_editable_month(shift_month_id)
            if month.status != "preparing":
                raise ValueError("準備中の対象月だけ作成中にできます。")
            if any(
                self._repository.list_assignments(target.shift_month_target_id)
                for target in self._repository.list_targets(shift_month_id)
            ):
                raise ValueError("準備中の対象月に割当があるため、作成を開始できません。")
            now = _timestamp()
            self._repository.save_month(
                replace(
                    month,
                    status="drafting",
                    drafting_started_at=now,
                    updated_at=now,
                )
            )

    def save_assignments(
        self,
        shift_month_id: str,
        cells: tuple[tuple[str, str], ...],
        shift_type_id: str | None,
        *,
        is_fixed: bool | None = None,
        skip_outside_employment: bool = False,
    ) -> int:
        if not cells:
            raise ValueError("割当を編集するセルを選択してください。")
        if len(set(cells)) != len(cells):
            raise ValueError("割当セルが重複しています。")
        if is_fixed is not None and type(is_fixed) is not bool:
            raise ValueError("固定状態が不正です。")
        if type(skip_outside_employment) is not bool:
            raise ValueError("在籍期間外の日付の扱いが不正です。")

        with self._repository.transaction():
            month = self._require_assignable_month(shift_month_id)
            snapshot = self._read_snapshot(month)
            shift_types = {item.shift_type_id for item in snapshot.shift_types}
            if shift_type_id is not None and shift_type_id not in shift_types:
                raise ValueError("写しに含まれる勤務種類を選択してください。")

            target_rows = {
                item.shift_month_target_id: item
                for item in self._repository.list_targets(shift_month_id)
            }
            snapshot_targets = {item.shift_target_id: item for item in snapshot.targets}
            assignments_by_target = {
                target_id: {
                    item.assignment_date: item
                    for item in self._repository.list_assignments(target_id)
                }
                for target_id in target_rows
            }
            now = _timestamp()
            changed = 0
            first, last = _month_bounds(month.target_month)
            for target_row_id, assignment_date in cells:
                target_row = target_rows.get(target_row_id)
                if target_row is None:
                    raise ValueError("月の対象者が見つかりません。")
                target = snapshot_targets.get(target_row.shift_target_id)
                if target is None:
                    raise ValueError("月の対象者と写しが一致しません。")
                try:
                    day = date.fromisoformat(assignment_date)
                except ValueError as error:
                    raise ValueError("割当日は YYYY-MM-DD 形式で指定してください。") from error
                if day.isoformat() != assignment_date or not first <= day <= last:
                    raise ValueError("割当日は対象月内の日付を指定してください。")
                if not _date_in_employment(assignment_date, target):
                    if skip_outside_employment:
                        continue
                    raise ValueError("割当日は対象者の在籍期間内の日付を指定してください。")

                existing = assignments_by_target[target_row_id].get(assignment_date)
                if is_fixed is not None:
                    if existing is None:
                        raise ValueError("割当のないセルは固定できません。")
                    self._repository.save_assignment(
                        replace(existing, is_fixed=is_fixed, updated_at=now)
                    )
                elif shift_type_id is None:
                    self._repository.delete_assignment(target_row_id, assignment_date)
                else:
                    self._repository.save_assignment(
                        ShiftAssignment(
                            target_row_id,
                            assignment_date,
                            shift_type_id,
                            existing.is_fixed if existing is not None else False,
                            now,
                        )
                    )
                changed += 1
        return changed

    def fill_default_holiday(self, shift_month_id: str) -> int:
        with self._repository.transaction():
            month = self._require_assignable_month(shift_month_id)
            snapshot = self._read_snapshot(month)
            holiday_types = [item for item in snapshot.shift_types if item.is_default_holiday]
            if len(holiday_types) != 1:
                raise ValueError("写しに既定の休日が 1 種類ありません。")
            holiday_type_id = holiday_types[0].shift_type_id
            snapshot_targets = {item.shift_target_id: item for item in snapshot.targets}
            calendar_dates = tuple(item.calendar_date for item in snapshot.calendar_days)
            targets = self._repository.list_targets(shift_month_id)
            now = _timestamp()
            count = 0
            for target_row in targets:
                target = snapshot_targets.get(target_row.shift_target_id)
                if target is None:
                    raise ValueError("月の対象者と写しが一致しません。")
                existing_dates = {
                    item.assignment_date
                    for item in self._repository.list_assignments(target_row.shift_month_target_id)
                }
                for assignment_date in calendar_dates:
                    if assignment_date in existing_dates or not _date_in_employment(
                        assignment_date, target
                    ):
                        continue
                    self._repository.save_assignment(
                        ShiftAssignment(
                            target_row.shift_month_target_id,
                            assignment_date,
                            holiday_type_id,
                            False,
                            now,
                        )
                    )
                    count += 1
        return count

    def save_target_notes(
        self, shift_month_id: str, shift_month_target_id: str, notes: str
    ) -> None:
        with self._repository.transaction():
            self._require_assignable_month(shift_month_id)
            target = self._require_month_target(shift_month_id, shift_month_target_id)
            self._repository.save_target(replace(target, notes=notes))

    def save_target_monthly_conditions(
        self,
        shift_month_id: str,
        shift_month_target_id: str,
        values: MonthlyConditions,
    ) -> None:
        with self._repository.transaction():
            month = self._require_editable_month(shift_month_id)
            target_row = self._require_month_target(shift_month_id, shift_month_target_id)
            snapshot = self._read_snapshot(month)
            targets = tuple(
                replace(
                    item,
                    monthly_conditions=self._resolve_target_monthly_conditions(
                        item,
                        values,
                        snapshot.monthly_values,
                    ),
                )
                if item.shift_target_id == target_row.shift_target_id
                else item
                for item in snapshot.targets
            )
            if all(item.shift_target_id != target_row.shift_target_id for item in snapshot.targets):
                raise ValueError("月の対象者と写しが一致しません。")
            validated = parse_month_snapshot(snapshot_json(replace(snapshot, targets=targets)))
            self._save_snapshot(month, validated, _timestamp())

    @staticmethod
    def _resolve_target_monthly_conditions(
        target: SnapshotTarget,
        values: MonthlyConditions,
        monthly_values: tuple[CalendarMonthValue, ...],
    ) -> ResolvedMonthlyConditions:
        current = target.monthly_conditions
        if values.condition_type != current.conditions.condition_type:
            raise ValueError("月間条件の型は変更できません。")
        month_value = next(
            (
                item
                for item in monthly_values
                if item.employment_category_id == target.employment_category_id
            ),
            None,
        )
        return resolve_monthly_conditions(
            current.conditions,
            TargetMonthlyConditionOverrides(
                condition_type=values.condition_type,
                regular_hours_range_enabled=values.regular_hours_range_enabled,
                regular_hours_min=values.regular_hours_min,
                regular_hours_max=values.regular_hours_max,
                regular_hours_target_enabled=values.regular_hours_target_enabled,
                regular_hours_target=values.regular_hours_target,
                regular_hours_tolerance=values.regular_hours_tolerance,
                regular_days_range_enabled=values.regular_days_range_enabled,
                regular_days_min=values.regular_days_min,
                regular_days_max=values.regular_days_max,
                fixed_days_off_enabled=values.fixed_days_off_enabled,
                fixed_days_off=values.fixed_days_off,
                days_off_source=values.days_off_source,
                hours_target_source=values.hours_target_source,
                condition_strength=values.condition_strength,
                public_work_auto_assignment=values.public_work_auto_assignment,
                monthly_public_work_limit=values.monthly_public_work_limit,
                monthly_public_work_limit_mode=(
                    "unlimited" if values.monthly_public_work_limit is None else "fixed"
                ),
                part_method=values.part_method,
                part_monthly_hours_limit=values.part_monthly_hours_limit,
                part_weekly_hours_limit=values.part_weekly_hours_limit,
            ),
            month_value,
        )

    def save_request(
        self,
        shift_month_id: str,
        shift_month_target_id: str,
        *,
        request_date: str,
        request_type: str,
        shift_type_id: str | None,
        start_time: str | None,
        end_time: str | None,
        ends_next_day: bool,
        priority: str | None,
        entered_by_staff_id: str,
        request_id: str | None = None,
    ) -> str:
        with self._repository.transaction():
            month = self._require_assignable_month(shift_month_id)
            target_row = self._require_month_target(shift_month_id, shift_month_target_id)
            snapshot = self._read_snapshot(month)
            target = next(
                (
                    item
                    for item in snapshot.targets
                    if item.shift_target_id == target_row.shift_target_id
                ),
                None,
            )
            if target is None:
                raise ValueError("月の対象者と写しが一致しません。")
            try:
                request_day = date.fromisoformat(request_date)
            except ValueError as error:
                raise ValueError("希望日は YYYY-MM-DD 形式で指定してください。") from error
            if request_day.isoformat() != request_date:
                raise ValueError("希望日は YYYY-MM-DD 形式で指定してください。")
            first, last = _month_bounds(month.target_month)
            if not first <= request_day <= last:
                raise ValueError("希望日は対象月内の日付を指定してください。")
            if not _date_in_employment(request_date, target):
                raise ValueError("希望日は対象者の在籍期間内の日付を指定してください。")

            if request_type not in _REQUEST_TYPES:
                raise ValueError("希望の種類が不正です。")
            if type(ends_next_day) is not bool:
                raise ValueError("希望時間帯の終了日が不正です。")
            shift_types = {item.shift_type_id: item for item in snapshot.shift_types}
            shift_type = None if shift_type_id is None else shift_types.get(shift_type_id)
            if request_type in {"fixed_leave", "shift_type_want", "shift_type_avoid"}:
                if shift_type is None:
                    raise ValueError("写しに含まれる勤務種類を選択してください。")
            elif shift_type_id is not None:
                raise ValueError("この希望の種類に勤務種類は指定できません。")
            if request_type == "fixed_leave" and (
                shift_type is None or not shift_type.fixed_preference
            ):
                raise ValueError("固定希望に指定できる勤務種類ではありません。")
            if (
                request_type == "part_available"
                and target.monthly_conditions.conditions.part_method != "requested_days_only"
            ):
                raise ValueError("勤務可能時間帯は「希望日のみ」方式のパートだけに入力できます。")

            preference_type = request_type in {
                "day_off",
                "shift_type_want",
                "shift_type_avoid",
            }
            if preference_type:
                if priority not in _REQUEST_PRIORITIES:
                    raise ValueError("努力目標の優先度を選択してください。")
            elif priority is not None:
                raise ValueError("必須希望には優先度を指定できません。")

            timed_type = request_type in {"unavailable", "part_available"}
            if timed_type:
                if request_type == "unavailable" and start_time is None and end_time is None:
                    if ends_next_day:
                        raise ValueError("終日の勤務不可に終了翌日は指定できません。")
                    start_minute = end_minute = None
                else:
                    if start_time is None or end_time is None:
                        raise ValueError("希望時間帯の開始・終了時刻を入力してください。")
                    start_minute = _request_time_minutes(start_time, "開始時刻")
                    end_minute = _request_time_minutes(end_time, "終了時刻")
                    duration = end_minute + (1440 if ends_next_day else 0) - start_minute
                    if not 1 <= duration <= 1440:
                        raise ValueError("希望時間帯は 1 分以上 24 時間以下にしてください。")
            else:
                if start_time is not None or end_time is not None or ends_next_day:
                    raise ValueError("この希望の種類に時間帯は指定できません。")
                start_minute = end_minute = None

            common = self._common
            if common is None:
                raise RuntimeError("希望の入力者を確認する共通設定がありません。")
            staff = next(
                (
                    item
                    for item in common.list_staff(include_inactive=True)
                    if item.staff_id == entered_by_staff_id and item.is_active
                ),
                None,
            )
            if staff is None:
                raise ValueError("希望の入力者には有効な担当者を選択してください。")
            try:
                if str(uuid.UUID(entered_by_staff_id)) != entered_by_staff_id:
                    raise ValueError
                if request_id is not None and str(uuid.UUID(request_id)) != request_id:
                    raise ValueError
            except ValueError as error:
                raise ValueError(
                    "希望または入力者の識別子が正しい UUID ではありません。"
                ) from error

            identifier = str(uuid.uuid4()) if request_id is None else request_id
            existing = self._repository.list_requests(shift_month_target_id)
            if request_id is not None and not any(
                item.shift_request_id == request_id for item in existing
            ):
                raise ValueError("編集する希望が見つかりません。")
            candidate = ShiftRequest(
                identifier,
                shift_month_target_id,
                request_date,
                request_type,
                shift_type_id,
                start_time,
                end_time,
                ends_next_day,
                priority,
                entered_by_staff_id,
                staff.display_name,
                _timestamp(),
            )
            _validate_request_combinations(
                request_date,
                request_type,
                shift_type_id,
                start_minute,
                end_minute,
                ends_next_day,
                tuple(item for item in existing if item.shift_request_id != identifier),
                month.target_month,
            )
            self._repository.save_request(candidate)
        return identifier

    def delete_request(
        self, shift_month_id: str, shift_month_target_id: str, request_id: str
    ) -> None:
        with self._repository.transaction():
            self._require_assignable_month(shift_month_id)
            self._require_month_target(shift_month_id, shift_month_target_id)
            if not any(
                item.shift_request_id == request_id
                for item in self._repository.list_requests(shift_month_target_id)
            ):
                raise ValueError("削除する希望が見つかりません。")
            self._repository.delete_request(request_id)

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
                snapshot_format_version=snapshot.format_version,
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
        if not any(
            item.shift_month_id == shift_month_id for item in self._repository.list_months()
        ):
            raise ValueError("対象月が見つかりません。")
        staff_by_id = {item.staff_id: item for item in staff}
        targets = self._repository.list_targets(shift_month_id)
        if any(target.staff_id not in staff_by_id for target in targets):
            raise ValueError("月の対象者に対応する共通担当者が見つかりません。")
        return tuple(target for target in targets if not staff_by_id[target.staff_id].is_active)

    def delete_month(self, shift_month_id: str) -> None:
        with self._repository.transaction():
            self._require_drafting_month(shift_month_id)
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

    def _require_drafting_month(self, shift_month_id: str) -> ShiftMonth:
        month = self._require_editable_month(shift_month_id)
        if month.status != "drafting":
            raise ValueError("割当は作成中の対象月だけ編集できます。")
        return month

    def _require_assignable_month(self, shift_month_id: str) -> ShiftMonth:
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
        if month.status not in {"drafting", "revising"}:
            raise ValueError("割当・希望・備考を編集できるのは作成中または変更編集中の月だけです。")
        return month
