"""ソルバーから独立したシフト問題の不変データ契約。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Literal

AccountingMode = Literal["start_day", "calendar_split"]


def decimal_to_units(
    value: Decimal | str,
    unit: Decimal | str,
    *,
    label: str,
) -> int:
    """Decimal 値を指定した最小単位の整数へ厳密に変換する。"""
    try:
        decimal_value = Decimal(value)
        decimal_unit = Decimal(unit)
    except InvalidOperation as exc:
        raise ValueError(f"{label} は Decimal として解釈できません") from exc
    if not decimal_value.is_finite() or not decimal_unit.is_finite():
        raise ValueError(f"{label} は有限値でなければなりません")
    if decimal_unit <= 0:
        raise ValueError(f"{label} の最小単位は正数でなければなりません")
    quotient, remainder = divmod(decimal_value, decimal_unit)
    if remainder != 0:
        raise ValueError(f"{label} は最小単位 {decimal_unit} で割り切れません")
    return int(quotient)


def decimal_hours_to_minutes(
    hours: Decimal | str,
    minimum_unit_minutes: Decimal | str,
    *,
    label: str,
) -> int:
    """Decimal の時間を分数の整数へ厳密に変換する。"""
    try:
        minutes = Decimal(hours) * Decimal(60)
    except InvalidOperation as exc:
        raise ValueError(f"{label} は Decimal として解釈できません") from exc
    decimal_to_units(minutes, minimum_unit_minutes, label=label)
    return int(minutes)


@dataclass(frozen=True, slots=True)
class ShiftKind:
    id: str
    name: str
    abbreviation: str
    start_minutes: int
    end_minutes: int
    working_minutes: int
    working_minutes_next_day: int = 0
    counts_as_work: bool = True
    counts_as_workday: bool = True
    counts_as_holiday: bool = False
    counts_as_public_work: bool = False
    required_qualification: str | None = None

    @property
    def is_overnight(self) -> bool:
        return self.end_minutes > 24 * 60

    @property
    def total_working_minutes(self) -> int:
        return self.working_minutes + self.working_minutes_next_day

    def covers_slot(self, start_date: date, target_date: date, slot: int) -> bool:
        if self.start_minutes == self.end_minutes or not self.counts_as_work:
            return False
        day_offset = (target_date - start_date).days
        target_start = day_offset * 24 * 60 + slot * 30
        return self.start_minutes < target_start + 30 and target_start < self.end_minutes


@dataclass(frozen=True, slots=True)
class StaffMember:
    id: str
    name: str
    employment_kind: str
    available_from: date
    available_until: date
    qualifications: tuple[str, ...] = ()
    labels: tuple[str, ...] = ()
    allowed_shift_ids: tuple[str, ...] = ()
    monthly_target_minutes: int | None = None
    monthly_condition: str = "target_minutes"
    monthly_minimum_minutes: int | None = None
    monthly_maximum_minutes: int | None = None
    monthly_minimum_workdays: int | None = None
    monthly_maximum_workdays: int | None = None
    required_holiday_count: int | None = None
    weekly_maximum_minutes: int | None = None
    part_schedule_mode: str | None = None
    regular_weekdays: tuple[int, ...] = ()
    regular_start_minutes: int | None = None
    regular_end_minutes: int | None = None
    preferred_shift_ids: tuple[str, ...] = ()

    def is_active_on(self, target_date: date) -> bool:
        return self.available_from <= target_date <= self.available_until


@dataclass(frozen=True, slots=True)
class StaffingRequirement:
    target_date: date
    slot: int
    minimum: int
    qualification: str | None = None
    maximum: int | None = None

    def __post_init__(self) -> None:
        if not 0 <= self.slot < 48:
            raise ValueError("区間番号は 0 以上 48 未満でなければなりません")
        if self.minimum < 0:
            raise ValueError("必要人数は 0 以上でなければなりません")
        if self.maximum is not None and self.maximum < self.minimum:
            raise ValueError("上限人数は最低人数以上でなければなりません")


@dataclass(frozen=True, slots=True)
class FixedAssignment:
    staff_id: str
    target_date: date
    shift_id: str


@dataclass(frozen=True, slots=True)
class ShiftRequest:
    staff_id: str
    target_date: date
    kind: str
    shift_id: str | None = None
    start_slot: int = 0
    end_slot: int = 48
    priority: int = 2

    def __post_init__(self) -> None:
        if self.kind not in {
            "required_shift",
            "unavailable",
            "rest",
            "desired_shift",
            "avoid_shift",
        }:
            raise ValueError(f"未知の希望種別: {self.kind}")
        if (
            self.kind in {"required_shift", "desired_shift", "avoid_shift"}
            and self.shift_id is None
        ):
            raise ValueError(f"{self.kind} には勤務種類が必要です")
        if not 0 <= self.start_slot < self.end_slot <= 48:
            raise ValueError("希望の区間は 0 以上 48 以下の半開区間でなければなりません")
        if self.priority not in {1, 2, 3}:
            raise ValueError("希望の優先度は 1・2・3 のいずれかでなければなりません")


@dataclass(frozen=True, slots=True)
class IncomingSupport:
    id: str
    target_date: date
    start_slot: int
    end_slot: int
    count: int
    source_name: str
    qualification: str | None = None
    status: str = "confirmed"

    def __post_init__(self) -> None:
        if not 0 <= self.start_slot < self.end_slot <= 48:
            raise ValueError("受入応援の区間は 0 以上 48 以下の半開区間でなければなりません")
        if self.count <= 0:
            raise ValueError("受入応援人数は正数でなければなりません")
        if self.status not in {"confirmed", "tentative"}:
            raise ValueError("受入応援の状態は confirmed・tentative のいずれかです")

    def covers(self, target_date: date, slot: int) -> bool:
        return self.target_date == target_date and self.start_slot <= slot < self.end_slot


@dataclass(frozen=True, slots=True)
class ObjectiveWeights:
    shortfall: int = 10_000_000
    qualification_shortfall: int = 12_000_000
    public_work: int = 1_000_000
    monthly_deviation: int = 100_000
    rest_high: int = 10_000
    work_ratio_range: int = 5_000
    hope_ratio_range: int = 5_000
    rest_medium: int = 1_000
    rest_low: int = 500
    shift_wish: int = 200
    preference: int = 100
    overage: int = 1

    def weighted_total(self, components: ScoreBreakdown) -> int:
        return (
            components.shortfall_total * self.shortfall
            + components.qualification_shortfall * self.qualification_shortfall
            + components.public_work_assignments * self.public_work
            + components.monthly_deviation_minutes * self.monthly_deviation
            + components.rest_high_misses * self.rest_high
            + components.work_ratio_range * self.work_ratio_range
            + components.hope_ratio_range * self.hope_ratio_range
            + components.rest_medium_misses * self.rest_medium
            + components.rest_low_misses * self.rest_low
            + components.shift_wish_misses * self.shift_wish
            + components.preference_misses * self.preference
            + components.overage_total * self.overage
        )


@dataclass(frozen=True, slots=True)
class ScoreBreakdown:
    shortfall_total: int = 0
    qualification_shortfall: int = 0
    public_work_assignments: int = 0
    monthly_deviation_minutes: int = 0
    rest_high_misses: int = 0
    work_ratio_range: int = 0
    hope_ratio_range: int = 0
    rest_medium_misses: int = 0
    rest_low_misses: int = 0
    shift_wish_misses: int = 0
    preference_misses: int = 0
    overage_total: int = 0

    def as_dict(self) -> dict[str, int]:
        return {
            "shortfall_total": self.shortfall_total,
            "qualification_shortfall": self.qualification_shortfall,
            "public_work_assignments": self.public_work_assignments,
            "monthly_deviation_minutes": self.monthly_deviation_minutes,
            "rest_high_misses": self.rest_high_misses,
            "work_ratio_range": self.work_ratio_range,
            "hope_ratio_range": self.hope_ratio_range,
            "rest_medium_misses": self.rest_medium_misses,
            "rest_low_misses": self.rest_low_misses,
            "shift_wish_misses": self.shift_wish_misses,
            "preference_misses": self.preference_misses,
            "overage_total": self.overage_total,
        }


@dataclass(frozen=True, slots=True)
class ShiftProblem:
    month: str
    staff: tuple[StaffMember, ...]
    shift_kinds: tuple[ShiftKind, ...]
    business_dates: tuple[date, ...]
    requirements: tuple[StaffingRequirement, ...]
    previous_assignments: tuple[FixedAssignment, ...] = ()
    fixed_assignments: tuple[FixedAssignment, ...] = ()
    requests: tuple[ShiftRequest, ...] = ()
    incoming_support: tuple[IncomingSupport, ...] = ()
    accounting_mode: AccountingMode = "start_day"
    max_consecutive_workdays: int = 5
    max_same_shift_days: int = 3
    objective_weights: ObjectiveWeights = ObjectiveWeights()
    seed: int = 0
    minimum_unit_minutes: int = 30

    def __post_init__(self) -> None:
        if self.minimum_unit_minutes <= 0 or 24 * 60 % self.minimum_unit_minutes:
            raise ValueError("最小時間単位は 1 日を割り切る正数でなければなりません")
        if not self.staff or not self.shift_kinds or not self.business_dates:
            raise ValueError("担当者・勤務種類・対象日は 1 件以上必要です")
        if len(set(self.business_dates)) != len(self.business_dates):
            raise ValueError("対象日に重複があります")
        if len({staff.id for staff in self.staff}) != len(self.staff):
            raise ValueError("担当者 ID に重複があります")
        if len({shift.id for shift in self.shift_kinds}) != len(self.shift_kinds):
            raise ValueError("勤務種類 ID に重複があります")
        if self.max_consecutive_workdays <= 0 or self.max_same_shift_days <= 0:
            raise ValueError("連続日数の上限は正数でなければなりません")


@dataclass(frozen=True, slots=True)
class Assignment:
    staff_id: str
    target_date: date
    shift_id: str


@dataclass(frozen=True, slots=True)
class SolveSummary:
    status: str
    assignments: tuple[Assignment, ...]
    objective_value: int | None
    objective_bound: float | None
    elapsed_seconds: float
    model_build_seconds: float
    wall_seconds: float
    first_solution_seconds: float | None
    variable_count: int
    constraint_count: int
    conflicts: int
    branches: int
    score_breakdown: ScoreBreakdown | None = None
