"""ソルバーから独立したシフト問題の不変データ契約。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation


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
    required_qualification: str | None = None

    @property
    def is_overnight(self) -> bool:
        return self.end_minutes > 24 * 60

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
    allowed_shift_ids: tuple[str, ...] = ()
    monthly_target_minutes: int | None = None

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
class ShiftProblem:
    month: str
    staff: tuple[StaffMember, ...]
    shift_kinds: tuple[ShiftKind, ...]
    business_dates: tuple[date, ...]
    requirements: tuple[StaffingRequirement, ...]
    previous_assignments: tuple[FixedAssignment, ...] = ()
    fixed_assignments: tuple[FixedAssignment, ...] = ()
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
