from __future__ import annotations

from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True, slots=True)
class ShiftSettings:
    fiscal_year_start_month: int
    week_start_day: int
    accounting_method: str | None
    legal_holiday_mode: str
    four_week_start_date: str | None
    conversion_unit: str
    solver_time_limit_seconds: int
    solver_worker_limit: int
    preference_weight_high: int
    preference_weight_medium: int
    preference_weight_low: int


@dataclass(frozen=True, slots=True)
class EmploymentCategory:
    employment_category_id: str
    name: str
    condition_type: str
    display_order: int
    is_active: bool


@dataclass(frozen=True, slots=True)
class Attribute:
    attribute_id: str
    attribute_type: str
    name: str
    display_order: int
    is_active: bool


@dataclass(frozen=True, slots=True)
class ShiftTypeBreak:
    shift_type_break_id: str | None
    break_type: str
    start_time: str
    start_next_day: bool
    end_time: str
    end_next_day: bool
    counts_for_staffing: bool
    display_order: int


@dataclass(frozen=True, slots=True)
class ShiftType:
    shift_type_id: str
    name: str
    abbreviation: str
    category: str
    has_working_hours: bool
    start_time: str | None
    end_time: str | None
    ends_next_day: bool
    credited_hours_start: str | None
    credited_hours_next_day: str
    conversion_value: str
    counts_consecutive_days: bool
    counts_as_legal_holiday: bool
    counts_as_day_off: bool
    counts_as_public_work: bool
    is_default_holiday: bool
    fixed_preference: bool
    counts_for_staffing: bool
    show_in_daily_report: bool
    display_color: str
    display_order: int
    is_active: bool
    breaks: tuple[ShiftTypeBreak, ...] = ()


@dataclass(frozen=True, slots=True)
class MonthlyConditions:
    condition_type: str
    regular_hours_range_enabled: bool | None = None
    regular_hours_min: str | None = None
    regular_hours_max: str | None = None
    regular_hours_target_enabled: bool | None = None
    regular_hours_target: str | None = None
    regular_hours_tolerance: str | None = None
    regular_days_range_enabled: bool | None = None
    regular_days_min: int | None = None
    regular_days_max: int | None = None
    fixed_days_off_enabled: bool | None = None
    fixed_days_off: int | None = None
    days_off_source: str = "calendar"
    hours_target_source: str = "calendar"
    condition_strength: str = "preferred"
    public_work_auto_assignment: bool | None = None
    monthly_public_work_limit: int | None = None
    part_method: str | None = None
    part_monthly_hours_limit: str | None = None
    part_weekly_hours_limit: str | None = None


@dataclass(frozen=True, slots=True)
class ShiftTarget:
    shift_target_id: str
    staff_id: str
    staff_name_snapshot: str
    employment_category_id: str
    employment_start_date: str | None
    employment_end_date: str | None
    display_order: int
    is_active: bool
    current_staff_name: str | None = None
    staff_is_active: bool | None = None


@dataclass(frozen=True, slots=True)
class TargetMonthlyConditionOverrides:
    condition_type: str
    regular_hours_range_enabled: bool | None = None
    regular_hours_min: str | None = None
    regular_hours_max: str | None = None
    regular_hours_target_enabled: bool | None = None
    regular_hours_target: str | None = None
    regular_hours_tolerance: str | None = None
    regular_days_range_enabled: bool | None = None
    regular_days_min: int | None = None
    regular_days_max: int | None = None
    fixed_days_off_enabled: bool | None = None
    fixed_days_off: int | None = None
    days_off_source: str | None = None
    hours_target_source: str | None = None
    condition_strength: str | None = None
    public_work_auto_assignment: bool | None = None
    monthly_public_work_limit: int | None = None
    monthly_public_work_limit_mode: str | None = None
    part_method: str | None = None
    part_monthly_hours_limit: str | None = None
    part_weekly_hours_limit: str | None = None


@dataclass(frozen=True, slots=True)
class TargetShiftTypePreference:
    shift_type_id: str
    preference: str


@dataclass(frozen=True, slots=True)
class TargetAvailability:
    availability_id: str
    weekday: int
    start_time: str
    end_time: str
    ends_next_day: bool
    display_order: int


class ShiftMasterRepository(Protocol):
    def transaction(self) -> AbstractContextManager[None]: ...

    def get_settings(self) -> ShiftSettings: ...

    def save_settings(self, settings: ShiftSettings) -> None: ...

    def has_fiscal_years(self) -> bool: ...

    def shift_conversion_values(self) -> tuple[str, ...]: ...

    def list_employment_categories(self) -> tuple[EmploymentCategory, ...]: ...

    def employment_category_type_in_use(self, category_id: str) -> bool: ...

    def save_employment_category(self, category: EmploymentCategory) -> None: ...

    def create_employment_category(self, category: EmploymentCategory) -> None: ...

    def get_monthly_conditions(self, category_id: str) -> MonthlyConditions: ...

    def save_monthly_conditions(self, category_id: str, values: MonthlyConditions) -> None: ...

    def list_attributes(self, attribute_type: str) -> tuple[Attribute, ...]: ...

    def save_attribute(self, attribute: Attribute) -> None: ...

    def create_attribute(self, attribute: Attribute) -> None: ...

    def list_shift_types(self) -> tuple[ShiftType, ...]: ...

    def save_shift_type(self, shift_type: ShiftType) -> None: ...

    def create_shift_type(self, shift_type: ShiftType) -> None: ...

    def clear_other_default_holiday_shift_types(self, shift_type_id: str) -> None: ...

    def list_shift_targets(self) -> tuple[ShiftTarget, ...]: ...

    def save_shift_target(self, target: ShiftTarget, *, is_new: bool) -> None: ...

    def set_shift_target_active(
        self, target_id: str, is_active: bool, staff_name_snapshot: str
    ) -> None: ...

    def list_target_attributes(self, target_id: str) -> tuple[str, ...]: ...

    def save_target_attributes(self, target_id: str, attribute_ids: tuple[str, ...]) -> None: ...

    def list_target_shift_types(self, target_id: str) -> tuple[TargetShiftTypePreference, ...]: ...

    def save_target_shift_types(
        self,
        target_id: str,
        preferences: tuple[TargetShiftTypePreference, ...],
    ) -> None: ...

    def list_target_availability(self, target_id: str) -> tuple[TargetAvailability, ...]: ...

    def save_target_availability(
        self, target_id: str, availability: tuple[TargetAvailability, ...]
    ) -> None: ...

    def get_target_monthly_overrides(self, target_id: str) -> TargetMonthlyConditionOverrides: ...

    def save_target_monthly_overrides(
        self, target_id: str, values: TargetMonthlyConditionOverrides
    ) -> None: ...
