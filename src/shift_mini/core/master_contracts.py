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
