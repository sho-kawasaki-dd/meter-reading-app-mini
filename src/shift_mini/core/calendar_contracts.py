from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class DayType:
    day_type_id: str
    name: str
    display_order: int
    is_active: bool


@dataclass(frozen=True, slots=True)
class FiscalYear:
    fiscal_year_id: str
    identification_year: int
    start_date: str
    end_date: str
    created_at: str
    has_unannounced_equinox_warning: bool = False


@dataclass(frozen=True, slots=True)
class CalendarWeekdayRule:
    rule_type: str
    weekday: int
    day_type_id: str


@dataclass(frozen=True, slots=True)
class CalendarDay:
    calendar_day_id: str
    fiscal_year_id: str
    calendar_date: str
    day_type_id: str
    is_holiday: bool
    holiday_name: str | None
    is_day_type_overridden: bool


@dataclass(frozen=True, slots=True)
class CalendarMonthValue:
    month: int
    employment_category_id: str
    prescribed_days_off: int
    prescribed_work_hours: str


@dataclass(frozen=True, slots=True)
class StaffingRequirement:
    interval_index: int
    minimum_staff: int
    maximum_staff: int | None = None


@dataclass(frozen=True, slots=True)
class StaffingAttributeRequirement:
    attribute_id: str
    interval_index: int
    minimum_staff: int


@dataclass(frozen=True, slots=True)
class StaffingDateOverride:
    calendar_day_id: str
    requirements: tuple[StaffingRequirement, ...]
    attribute_requirements: tuple[StaffingAttributeRequirement, ...]
