from __future__ import annotations

import re
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from shift_mini.core.calendar_contracts import StaffingAttributeRequirement
from shift_mini.core.constraint_contracts import ConstraintRule
from shift_mini.core.master_contracts import ShiftType
from shift_mini.core.month_contracts import (
    ShiftAssignment,
    ShiftMonth,
    ShiftMonthTarget,
    ShiftRequest,
)
from shift_mini.core.month_snapshot import (
    SnapshotDay,
    SnapshotTarget,
    parse_month_snapshot,
    snapshot_sha256,
)
from shift_mini.core.staffing import shift_type_staffing_intervals
from shift_mini.core.support_contracts import SupportSlot

_PLAIN_DECIMAL = re.compile(r"(?:0|[1-9][0-9]*)(?:\.[0-9]+)?\Z")
_CLOCK = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]\Z")
_MONTH = re.compile(r"[0-9]{4}-(?:0[1-9]|1[0-2])\Z")


@dataclass(frozen=True, slots=True)
class ProblemBreak:
    start_minute: int
    end_minute: int
    counts_for_staffing: bool


@dataclass(frozen=True, slots=True)
class ProblemShiftType:
    shift_type_id: str
    name: str
    has_working_hours: bool
    start_minute: int | None
    end_minute: int | None
    credited_start_minutes: int
    credited_next_day_minutes: int
    conversion_units: int
    counts_consecutive_days: bool
    counts_as_legal_holiday: bool
    counts_as_day_off: bool
    counts_as_public_work: bool
    fixed_preference: bool
    counts_for_staffing: bool
    staffing_intervals: tuple[tuple[bool, ...], tuple[bool, ...]]
    breaks: tuple[ProblemBreak, ...]
    is_default_holiday: bool = False
    auto_assignable: bool = True
    paid_leave_half_units: int = 0


@dataclass(frozen=True, slots=True)
class ProblemAvailability:
    weekday: int
    start_minute: int
    end_minute: int


@dataclass(frozen=True, slots=True)
class ProblemMonthlyConditions:
    condition_type: str
    condition_strength: str
    regular_hours_range_enabled: bool
    regular_hours_min_minutes: int | None
    regular_hours_max_minutes: int | None
    regular_hours_target_enabled: bool
    regular_hours_target_minutes: int | None
    regular_hours_tolerance_minutes: int | None
    regular_days_range_enabled: bool
    regular_days_min: int | None
    regular_days_max: int | None
    fixed_days_off_enabled: bool
    fixed_days_off: int | None
    prescribed_days_off: int | None
    prescribed_work_minutes: int | None
    monthly_public_work_limit: int | None
    part_method: str | None
    part_monthly_hours_limit_minutes: int | None
    part_weekly_hours_limit_minutes: int | None


@dataclass(frozen=True, slots=True)
class ProblemTarget:
    shift_target_id: str
    shift_month_target_id: str
    staff_id: str
    staff_name: str
    employment_category_id: str
    employment_start_date: str | None
    employment_end_date: str | None
    attribute_ids: frozenset[str]
    shift_type_preferences: tuple[tuple[str, str], ...]
    availability: tuple[ProblemAvailability, ...]
    monthly_conditions: ProblemMonthlyConditions
    staff_is_active: bool | None
    public_work_auto_assignment: bool = False


@dataclass(frozen=True, slots=True)
class ProblemDay:
    calendar_date: str
    day_type_id: str
    is_holiday: bool
    holiday_name: str | None
    minimum_staff: tuple[int, ...]
    maximum_staff: tuple[int | None, ...]
    attribute_requirements: tuple[StaffingAttributeRequirement, ...]


@dataclass(frozen=True, slots=True)
class ProblemWarningRule:
    rule_type: str
    is_active: bool
    threshold_minutes: int | None


@dataclass(frozen=True, slots=True)
class ProblemAssignment:
    shift_target_id: str
    assignment_date: str
    shift_type_id: str
    is_fixed: bool = False
    is_boundary: bool = False
    boundary_shift_type: ProblemShiftType | None = None


@dataclass(frozen=True, slots=True)
class ProblemRequest:
    shift_target_id: str
    request_id: str
    request_date: str
    request_type: str
    shift_type_id: str | None
    start_minute: int | None
    end_minute: int | None
    priority: str | None


@dataclass(frozen=True, slots=True)
class ProblemSupportSlot:
    support_slot_id: str
    slot_date: str
    start_minute: int
    end_minute: int
    staff_count: int
    status: str
    attribute_ids: frozenset[str]


@dataclass(frozen=True, slots=True)
class ShiftProblem:
    target_month: str
    timezone_name: str
    accounting_method: str
    conversion_unit: int
    preference_weights: tuple[tuple[str, int], ...]
    week_start_day: int
    legal_holiday_mode: str
    four_week_start_date: str | None
    days: tuple[ProblemDay, ...]
    shift_types: tuple[ProblemShiftType, ...]
    targets: tuple[ProblemTarget, ...]
    constraint_rules: tuple[ConstraintRule, ...]
    labor_law_warning_rules: tuple[ProblemWarningRule, ...]
    assignments: tuple[ProblemAssignment, ...]
    requests: tuple[ProblemRequest, ...]
    support_slots: tuple[ProblemSupportSlot, ...]
    previous_month_confirmed: bool
    next_month_confirmed: bool


def build_problem(
    month: ShiftMonth,
    month_targets: tuple[ShiftMonthTarget, ...],
    requests: tuple[ShiftRequest, ...],
    assignments: tuple[ShiftAssignment, ...],
    support_slots: tuple[SupportSlot, ...] = (),
    previous_assignments: tuple[ProblemAssignment, ...] = (),
    next_assignments: tuple[ProblemAssignment, ...] = (),
    *,
    timezone_name: str = "Asia/Tokyo",
    inactive_staff_ids: frozenset[str] = frozenset(),
    previous_month_confirmed: bool = False,
    next_month_confirmed: bool = False,
    boundary_shift_types: tuple[ProblemShiftType, ...] = (),
) -> ShiftProblem:
    """DB の月・対象者・希望・割当と写しから、整数単位の不変問題を組み立てる。"""
    if _MONTH.fullmatch(month.target_month) is None:
        raise ValueError("対象月は YYYY-MM 形式で指定してください。")
    if month.status not in {"preparing", "drafting", "confirmed", "revising"}:
        raise ValueError("月の状態が不正です。")
    if month.snapshot_format_version not in {1, 2, 3}:
        raise ValueError("月の写しの形式版が不正です。")
    if snapshot_sha256(month.snapshot_json) != month.snapshot_sha256:
        raise ValueError("月の写しの SHA-256 が一致しません。")
    snapshot = parse_month_snapshot(month.snapshot_json)
    if snapshot.target_month != month.target_month:
        raise ValueError("月と写しの対象月が一致しません。")
    try:
        ZoneInfo(timezone_name)
    except (ValueError, ZoneInfoNotFoundError) as error:
        raise ValueError("業務タイムゾーンが不正です。") from error

    snapshot_targets = {item.shift_target_id: item for item in snapshot.targets}
    target_rows = {item.shift_month_target_id: item for item in month_targets}
    if len(target_rows) != len(month_targets):
        raise ValueError("月の対象者 ID が重複しています。")
    by_shift_target: dict[str, ShiftMonthTarget] = {}
    for row in month_targets:
        if row.shift_month_id != month.shift_month_id:
            raise ValueError("月の対象者が別の月を参照しています。")
        if row.shift_target_id not in snapshot_targets or row.shift_target_id in by_shift_target:
            raise ValueError("月の対象者と写しの参照が一致しません。")
        if snapshot_targets[row.shift_target_id].staff_id != row.staff_id:
            raise ValueError("月の対象者と写しの担当者が一致しません。")
        by_shift_target[row.shift_target_id] = row
    if set(by_shift_target) != set(snapshot_targets):
        raise ValueError("月の対象者と写しの対象者が一致しません。")

    conversion_unit = _conversion_unit(snapshot.settings.conversion_unit)
    shifts_by_id = {
        item.shift_type_id: problem_shift_type(item, conversion_unit)
        for item in snapshot.shift_types
    }
    shifts = list(shifts_by_id.values())
    boundary_types = {item.shift_type_id: item for item in boundary_shift_types}
    targets = tuple(
        _problem_target(
            item,
            by_shift_target[item.shift_target_id],
            inactive_staff_ids,
        )
        for item in snapshot.targets
    )
    days = tuple(_problem_day(item) for item in snapshot.calendar_days)
    shift_ids = {item.shift_type_id for item in shifts}
    target_ids = set(snapshot_targets)

    def boundary_assignment(item: ProblemAssignment) -> ProblemAssignment:
        definition = (
            item.boundary_shift_type
            or boundary_types.get(item.shift_type_id)
            or shifts_by_id.get(item.shift_type_id)
        )
        if definition is None or definition.shift_type_id != item.shift_type_id:
            raise ValueError("境界割当の勤務種類定義が見つかりません。")
        return replace(item, is_boundary=True, boundary_shift_type=definition)

    problem_assignments = [boundary_assignment(item) for item in previous_assignments]
    problem_assignments.extend(_problem_assignment(item, target_rows) for item in assignments)
    problem_assignments.extend(boundary_assignment(item) for item in next_assignments)
    for item in problem_assignments:
        if item.shift_target_id not in target_ids:
            raise ValueError("割当が写しにない対象者を参照しています。")
        _validate_iso_date(item.assignment_date, "割当日")
        if item.boundary_shift_type is None and item.shift_type_id not in shift_ids:
            raise ValueError("割当が写しにない勤務種類を参照しています。")

    problem_requests = tuple(
        _problem_request(item, target_rows, month.target_month) for item in requests
    )
    if any(item.shift_target_id not in target_ids for item in problem_requests):
        raise ValueError("希望が写しにない対象者を参照しています。")
    support = tuple(_problem_support(item) for item in support_slots)
    if len({item.request_id for item in problem_requests}) != len(problem_requests):
        raise ValueError("希望 ID が重複しています。")

    return ShiftProblem(
        month.target_month,
        timezone_name,
        snapshot.settings.accounting_method or "",
        conversion_unit,
        (
            ("high", snapshot.settings.preference_weight_high),
            ("medium", snapshot.settings.preference_weight_medium),
            ("low", snapshot.settings.preference_weight_low),
        ),
        snapshot.settings.week_start_day,
        snapshot.settings.legal_holiday_mode,
        snapshot.settings.four_week_start_date,
        days,
        tuple(shifts),
        targets,
        snapshot.constraint_rules,
        tuple(
            ProblemWarningRule(
                item.rule_type,
                item.is_active,
                None
                if item.threshold_decimal is None
                else _decimal_integer(item.threshold_decimal, 60, "警告の基準値"),
            )
            for item in snapshot.labor_law_warning_rules
        ),
        tuple(problem_assignments),
        problem_requests,
        support,
        previous_month_confirmed,
        next_month_confirmed,
    )


def problem_shift_type(shift: ShiftType, conversion_unit: int) -> ProblemShiftType:
    start = None if shift.start_time is None else _clock_minutes(shift.start_time)
    end = (
        None
        if shift.end_time is None
        else _clock_minutes(shift.end_time) + (1440 if shift.ends_next_day else 0)
    )
    breaks = tuple(
        ProblemBreak(
            _clock_minutes(item.start_time) + (1440 if item.start_next_day else 0),
            _clock_minutes(item.end_time) + (1440 if item.end_next_day else 0),
            item.counts_for_staffing,
        )
        for item in shift.breaks
    )
    scale = Decimal(conversion_unit) / Decimal(2)
    conversion = Decimal(shift.conversion_value)
    units = conversion / scale
    if units != units.to_integral_value():
        raise ValueError("勤務日数換算値が整数単位へ変換できません。")
    return ProblemShiftType(
        shift.shift_type_id,
        shift.name,
        shift.has_working_hours,
        start,
        end,
        _decimal_integer(shift.credited_hours_start or "0", 60, "計上時間"),
        _decimal_integer(shift.credited_hours_next_day, 60, "翌日分の計上時間"),
        int(units),
        shift.counts_consecutive_days,
        shift.counts_as_legal_holiday,
        shift.counts_as_day_off,
        shift.counts_as_public_work,
        shift.fixed_preference,
        shift.counts_for_staffing,
        shift_type_staffing_intervals(shift),
        breaks,
        shift.is_default_holiday,
        shift.auto_assignable,
        shift.paid_leave_half_units,
    )


def _problem_target(
    target: SnapshotTarget,
    row: ShiftMonthTarget | None,
    inactive_staff_ids: frozenset[str],
) -> ProblemTarget:
    conditions = target.monthly_conditions
    values = conditions.conditions
    month_conditions = ProblemMonthlyConditions(
        values.condition_type,
        values.condition_strength,
        bool(values.regular_hours_range_enabled),
        _optional_minutes(values.regular_hours_min),
        _optional_minutes(values.regular_hours_max),
        bool(values.regular_hours_target_enabled),
        _optional_minutes(conditions.effective_work_hours),
        _optional_minutes(values.regular_hours_tolerance),
        bool(values.regular_days_range_enabled),
        values.regular_days_min,
        values.regular_days_max,
        bool(values.fixed_days_off_enabled),
        conditions.effective_days_off,
        conditions.prescribed_days_off,
        _optional_minutes(conditions.prescribed_work_hours),
        values.monthly_public_work_limit,
        values.part_method,
        _optional_minutes(values.part_monthly_hours_limit),
        _optional_minutes(values.part_weekly_hours_limit),
    )
    return ProblemTarget(
        target.shift_target_id,
        "" if row is None else row.shift_month_target_id,
        target.staff_id,
        target.staff_name_snapshot,
        target.employment_category_id,
        target.employment_start_date,
        target.employment_end_date,
        frozenset(target.attribute_ids),
        tuple((item.shift_type_id, item.preference) for item in target.shift_type_preferences),
        tuple(
            ProblemAvailability(
                item.weekday,
                _clock_minutes(item.start_time),
                _clock_minutes(item.end_time) + (1440 if item.ends_next_day else 0),
            )
            for item in target.availability
        ),
        month_conditions,
        None if row is None else row.staff_id not in inactive_staff_ids,
        bool(values.public_work_auto_assignment),
    )


def _problem_day(day: SnapshotDay) -> ProblemDay:
    minimum = [0] * 48
    maximum: list[int | None] = [None] * 48
    for requirement in day.requirements:
        minimum[requirement.interval_index] = requirement.minimum_staff
        maximum[requirement.interval_index] = requirement.maximum_staff
    return ProblemDay(
        day.calendar_date,
        day.day_type_id,
        day.is_holiday,
        day.holiday_name,
        tuple(minimum),
        tuple(maximum),
        day.attribute_requirements,
    )


def _problem_assignment(
    assignment: ShiftAssignment,
    targets: dict[str, ShiftMonthTarget],
) -> ProblemAssignment:
    target = targets.get(assignment.shift_month_target_id)
    if target is None:
        raise ValueError("割当が存在しない月の対象者を参照しています。")
    return ProblemAssignment(
        target.shift_target_id,
        assignment.assignment_date,
        assignment.shift_type_id,
        assignment.is_fixed,
    )


def _problem_request(
    request: ShiftRequest,
    targets: dict[str, ShiftMonthTarget],
    target_month: str,
) -> ProblemRequest:
    target = targets.get(request.shift_month_target_id)
    if target is None:
        raise ValueError("希望が存在しない月の対象者を参照しています。")
    request_date = _validate_iso_date(request.request_date, "希望日")
    year, month = (int(value) for value in target_month.split("-"))
    day_offset = (request_date - date(year, month, 1)).days
    if day_offset < 0 or request_date.month != month or request_date.year != year:
        raise ValueError("希望日が対象月外です。")
    if request.request_type == "unavailable" and request.start_time is None:
        start, end = day_offset * 1440, (day_offset + 1) * 1440
    elif request.start_time is None or request.end_time is None:
        start = end = None
    else:
        start = day_offset * 1440 + _clock_minutes(request.start_time)
        end = day_offset * 1440 + _clock_minutes(request.end_time)
        if request.ends_next_day:
            end += 1440
    return ProblemRequest(
        target.shift_target_id,
        request.shift_request_id,
        request.request_date,
        request.request_type,
        request.shift_type_id,
        start,
        end,
        request.priority,
    )


def _problem_support(slot: SupportSlot) -> ProblemSupportSlot:
    if slot.status not in {"confirmed", "unconfirmed", "cancelled"}:
        raise ValueError("受入応援枠の状態が不正です。")
    return ProblemSupportSlot(
        slot.support_slot_id,
        slot.slot_date,
        _clock_minutes(slot.start_time),
        _support_end_minutes(slot.end_time),
        slot.staff_count,
        slot.status,
        frozenset(slot.attribute_ids),
    )


def _conversion_unit(value: str) -> int:
    unit = Decimal(value)
    if unit not in {Decimal("0.5"), Decimal("1")}:
        raise ValueError("換算値の最小単位が不正です。")
    return int(unit * 2)


def _optional_minutes(value: str | None) -> int | None:
    return None if value is None else _decimal_integer(value, 60, "時間")


def _decimal_integer(value: str, multiplier: int, label: str) -> int:
    if _PLAIN_DECIMAL.fullmatch(value) is None:
        raise ValueError(f"{label}は通常の十進数表記にしてください。")
    try:
        decimal_value = Decimal(value)
        scaled = decimal_value * multiplier
    except InvalidOperation as error:
        raise ValueError(f"{label}を整数単位へ変換できません。") from error
    if not decimal_value.is_finite() or decimal_value < 0 or scaled != scaled.to_integral_value():
        raise ValueError(f"{label}を整数単位へ変換できません。")
    return int(scaled)


def _clock_minutes(value: str) -> int:
    if _CLOCK.fullmatch(value) is None:
        raise ValueError("時刻が不正です。")
    hour, minute = value.split(":")
    return int(hour) * 60 + int(minute)


def _support_end_minutes(value: str) -> int:
    if value == "24:00":
        return 1440
    return _clock_minutes(value)


def _validate_iso_date(value: str, label: str) -> date:
    try:
        result = date.fromisoformat(value)
        if result.isoformat() != value:
            raise ValueError
        return result
    except (TypeError, ValueError) as error:
        raise ValueError(f"{label}が不正です。") from error
