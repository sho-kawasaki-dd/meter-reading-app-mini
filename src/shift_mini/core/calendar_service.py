from __future__ import annotations

import re
import uuid
from collections.abc import Callable
from dataclasses import replace
from datetime import date
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from building_manager_mini.core.timeutil import utc_now
from shift_mini.core.calendar_contracts import (
    CalendarDay,
    CalendarMonthValue,
    CalendarWeekdayRule,
    DayType,
    FiscalYear,
    StaffingAttributeRequirement,
    StaffingDateOverride,
    StaffingRequirement,
)
from shift_mini.core.holiday_source import has_unannounced_equinox, holidays_between
from shift_mini.core.master_contracts import (
    Attribute,
    EmploymentCategory,
    ShiftMasterRepository,
    ShiftSettings,
)

_REQUIRED_INTERVALS = set(range(48))
_PLAIN_DECIMAL = re.compile(r"(?:0|[1-9][0-9]*)(?:\.[0-9]+)?\Z")


class ShiftCalendarService:
    def __init__(
        self,
        repository: ShiftMasterRepository,
        *,
        get_settings: Callable[[], ShiftSettings],
        list_employment_categories: Callable[[], tuple[EmploymentCategory, ...]],
        list_attributes: Callable[[str], tuple[Attribute, ...]],
        timezone: Callable[[], str],
        today: Callable[[str], date] | None = None,
    ) -> None:
        self._repository = repository
        self._get_settings = get_settings
        self._list_employment_categories = list_employment_categories
        self._list_attributes = list_attributes
        self._timezone = timezone
        self._today = today or _today_in_timezone

    def list_day_types(self) -> tuple[DayType, ...]:
        return self._repository.list_day_types()

    def save_day_type(
        self,
        *,
        day_type_id: str | None,
        name: str,
        display_order: int,
        is_active: bool,
    ) -> str:
        _validate_name(name)
        if type(display_order) is not int or display_order < 0:
            raise ValueError("表示順は 0 以上の整数にしてください。")
        if type(is_active) is not bool:
            raise ValueError("日区分の状態が不正です。")
        identifier = str(uuid.uuid4()) if day_type_id is None else day_type_id
        _validate_uuid(identifier)
        with self._repository.transaction():
            day_types = self._repository.list_day_types()
            existing = {item.day_type_id for item in day_types}
            if day_type_id is None and identifier in existing:
                raise ValueError("日区分の識別子が既に使われています。")
            if day_type_id is not None and identifier not in existing:
                raise ValueError("日区分が見つかりません。")
            current = next(
                (item for item in day_types if item.day_type_id == identifier),
                None,
            )
            if (
                current is not None
                and current.is_active
                and not is_active
                and not self._repository.list_fiscal_years()
                and sum(item.is_active for item in day_types) <= 2
            ):
                raise ValueError(
                    "年度カレンダーがない場合、有効な日区分を 2 種類以上残してください。"
                )
            self._repository.save_day_type(
                DayType(identifier, name, display_order, is_active),
                is_new=day_type_id is None,
            )
        return identifier

    def list_fiscal_years(self) -> tuple[FiscalYear, ...]:
        as_of = self._today(self._timezone())
        return tuple(
            FiscalYear(
                item.fiscal_year_id,
                item.identification_year,
                item.start_date,
                item.end_date,
                item.created_at,
                has_unannounced_equinox(
                    date.fromisoformat(item.start_date),
                    date.fromisoformat(item.end_date),
                    as_of=as_of,
                ),
            )
            for item in self._repository.list_fiscal_years()
        )

    def get_fiscal_year(self, fiscal_year_id: str) -> FiscalYear | None:
        _validate_uuid(fiscal_year_id)
        return self._repository.get_fiscal_year(fiscal_year_id)

    def create_fiscal_year(self, identification_year: int) -> FiscalYear:
        if type(identification_year) is not int or not 1 <= identification_year <= 9998:
            raise ValueError("年度は 1〜9998 年にしてください。")
        settings = self._get_settings()
        start_month = settings.fiscal_year_start_month
        start = date(identification_year, start_month, 1)
        next_start = date(identification_year + 1, start_month, 1)
        end = date.fromordinal(next_start.toordinal() - 1)
        if any(
            date.fromisoformat(item.start_date) <= end
            and start <= date.fromisoformat(item.end_date)
            for item in self._repository.list_fiscal_years()
        ):
            raise ValueError("作成する年度の期間が既存の年度と重複しています。")

        day_types = tuple(item for item in self.list_day_types() if item.is_active)
        weekdays_type = next((item for item in day_types if item.name == "平日"), None)
        holidays_type = next((item for item in day_types if item.name == "休日"), None)
        if weekdays_type is None or holidays_type is None:
            ordered_types = tuple(
                sorted(day_types, key=lambda item: (item.display_order, item.name))
            )
            if len(ordered_types) < 2:
                raise ValueError("年度作成には有効な日区分が 2 種類以上必要です。")
            weekdays_type, holidays_type = ordered_types[:2]

        rules = tuple(
            CalendarWeekdayRule(
                "weekday",
                weekday,
                holidays_type.day_type_id if weekday in {5, 6} else weekdays_type.day_type_id,
            )
            for weekday in range(7)
        ) + (CalendarWeekdayRule("holiday", -1, holidays_type.day_type_id),)
        holidays = holidays_between(start, end)
        identifier = str(uuid.uuid4())
        fiscal_year = FiscalYear(
            identifier,
            identification_year,
            start.isoformat(),
            end.isoformat(),
            _utc_timestamp(),
            has_unannounced_equinox(start, end, as_of=self._today(self._timezone())),
        )
        days = tuple(
            CalendarDay(
                str(uuid.uuid4()),
                identifier,
                (current := date.fromordinal(start.toordinal() + offset)).isoformat(),
                holidays_type.day_type_id
                if current in holidays or current.weekday() in {5, 6}
                else weekdays_type.day_type_id,
                current in holidays,
                holidays.get(current),
                False,
            )
            for offset in range((end - start).days + 1)
        )
        with self._repository.transaction():
            self._repository.create_fiscal_year(fiscal_year, rules, days)
        return fiscal_year

    def list_calendar_rules(self, fiscal_year_id: str) -> tuple[CalendarWeekdayRule, ...]:
        _validate_uuid(fiscal_year_id)
        self._require_fiscal_year(fiscal_year_id)
        return self._repository.list_calendar_rules(fiscal_year_id)

    def save_calendar_rules(
        self, fiscal_year_id: str, rules: tuple[CalendarWeekdayRule, ...]
    ) -> None:
        _validate_uuid(fiscal_year_id)
        self._require_fiscal_year(fiscal_year_id)
        _validate_rules(rules)
        active_ids = {item.day_type_id for item in self.list_day_types() if item.is_active}
        if any(item.day_type_id not in active_ids for item in rules):
            raise ValueError("新しい曜日規則には有効な日区分を指定してください。")
        rule_map = {(item.rule_type, item.weekday): item.day_type_id for item in rules}
        with self._repository.transaction():
            self._repository.save_calendar_rules(fiscal_year_id, rules)
            for day in self._repository.list_calendar_days(fiscal_year_id):
                if day.is_day_type_overridden:
                    continue
                current_date = date.fromisoformat(day.calendar_date)
                key = ("holiday", -1) if day.is_holiday else ("weekday", current_date.weekday())
                self._repository.save_calendar_day(replace(day, day_type_id=rule_map[key]))

    def list_calendar_days(self, fiscal_year_id: str) -> tuple[CalendarDay, ...]:
        _validate_uuid(fiscal_year_id)
        self._require_fiscal_year(fiscal_year_id)
        return self._repository.list_calendar_days(fiscal_year_id)

    def set_calendar_day_type(self, calendar_day_id: str, day_type_id: str | None) -> None:
        _validate_uuid(calendar_day_id)
        if day_type_id is not None:
            _validate_uuid(day_type_id)
        day = self._find_calendar_day(calendar_day_id)
        if day_type_id is not None and day_type_id not in {
            item.day_type_id for item in self.list_day_types() if item.is_active
        }:
            raise ValueError("日付の上書きには有効な日区分を指定してください。")
        rule_map = self._rule_map(day.fiscal_year_id)
        resolved_type = (
            day_type_id
            if day_type_id is not None
            else rule_map[
                ("holiday", -1)
                if day.is_holiday
                else ("weekday", date.fromisoformat(day.calendar_date).weekday())
            ]
        )
        with self._repository.transaction():
            self._repository.save_calendar_day(
                replace(
                    day,
                    day_type_id=resolved_type,
                    is_day_type_overridden=day_type_id is not None,
                )
            )

    def set_calendar_holiday(self, calendar_day_id: str, name: str | None) -> None:
        _validate_uuid(calendar_day_id)
        if name is not None:
            _validate_name(name, label="祝日名")
        day = self._find_calendar_day(calendar_day_id)
        rule_map = self._rule_map(day.fiscal_year_id)
        is_holiday = name is not None
        resolved_type = day.day_type_id
        if not day.is_day_type_overridden:
            current_date = date.fromisoformat(day.calendar_date)
            key = ("holiday", -1) if is_holiday else ("weekday", current_date.weekday())
            resolved_type = rule_map[key]
        with self._repository.transaction():
            self._repository.save_calendar_day(
                replace(
                    day,
                    day_type_id=resolved_type,
                    is_holiday=is_holiday,
                    holiday_name=name,
                )
            )

    def list_calendar_month_values(self, fiscal_year_id: str) -> tuple[CalendarMonthValue, ...]:
        _validate_uuid(fiscal_year_id)
        self._require_fiscal_year(fiscal_year_id)
        return self._repository.list_calendar_month_values(fiscal_year_id)

    def save_calendar_month_value(
        self,
        fiscal_year_id: str,
        month: int,
        employment_category_id: str,
        prescribed_days_off: int | None,
        prescribed_work_hours: str | None,
    ) -> None:
        _validate_uuid(fiscal_year_id)
        _validate_uuid(employment_category_id)
        fiscal_year = self._require_fiscal_year(fiscal_year_id)
        if type(month) is not int or month not in _months_in_period(fiscal_year):
            raise ValueError("月別値の月が年度の期間に含まれていません。")
        category = next(
            (
                item
                for item in self._list_employment_categories()
                if item.employment_category_id == employment_category_id
            ),
            None,
        )
        if category is None or category.condition_type != "regular":
            raise ValueError("月別値は正社員型の雇用区分だけに設定できます。")
        if prescribed_days_off is None and prescribed_work_hours is None:
            value = None
        else:
            if type(prescribed_days_off) is not int or prescribed_days_off < 0:
                raise ValueError("所定公休数は 0 以上の整数にしてください。")
            hours = _validate_hours(prescribed_work_hours, "所定労働時間")
            value = CalendarMonthValue(
                month,
                employment_category_id,
                prescribed_days_off,
                _plain_decimal(hours),
            )
        with self._repository.transaction():
            self._repository.save_calendar_month_value(
                fiscal_year_id,
                value,
                month=month,
                employment_category_id=employment_category_id,
            )

    def replace_calendar_month_values(
        self, fiscal_year_id: str, values: tuple[CalendarMonthValue, ...]
    ) -> None:
        _validate_uuid(fiscal_year_id)
        fiscal_year = self._require_fiscal_year(fiscal_year_id)
        categories = {
            item.employment_category_id: item
            for item in self._list_employment_categories()
            if item.condition_type == "regular"
        }
        months = set(_months_in_period(fiscal_year))
        keys: set[tuple[int, str]] = set()
        normalized_values: list[CalendarMonthValue] = []
        for value in values:
            _validate_uuid(value.employment_category_id)
            key = (value.month, value.employment_category_id)
            if type(value.month) is not int or value.month not in months:
                raise ValueError("月別値の月が年度の期間に含まれていません。")
            if value.employment_category_id not in categories:
                raise ValueError("月別値は正社員型の雇用区分だけに設定できます。")
            if key in keys:
                raise ValueError("月別値に同じ月・雇用区分の重複があります。")
            keys.add(key)
            if type(value.prescribed_days_off) is not int or value.prescribed_days_off < 0:
                raise ValueError("所定公休数は 0 以上の整数にしてください。")
            hours = _validate_hours(value.prescribed_work_hours, "所定労働時間")
            normalized_values.append(
                CalendarMonthValue(
                    value.month,
                    value.employment_category_id,
                    value.prescribed_days_off,
                    _plain_decimal(hours),
                )
            )
        with self._repository.transaction():
            self._repository.replace_calendar_month_values(fiscal_year_id, tuple(normalized_values))

    def list_staffing_requirements(self, day_type_id: str) -> tuple[StaffingRequirement, ...]:
        self._require_day_type(day_type_id, active_only=False)
        rows = {
            item.interval_index: item
            for item in self._repository.list_staffing_requirements(day_type_id)
        }
        return tuple(rows.get(index, StaffingRequirement(index, 0, None)) for index in range(48))

    def save_staffing_requirements(
        self, day_type_id: str, requirements: tuple[StaffingRequirement, ...]
    ) -> None:
        self._require_day_type(day_type_id)
        _validate_staffing_requirements(requirements)
        with self._repository.transaction():
            self._repository.save_staffing_requirements(day_type_id, requirements)

    def list_staffing_attribute_requirements(
        self, day_type_id: str, attribute_id: str
    ) -> tuple[StaffingAttributeRequirement, ...]:
        self._require_day_type(day_type_id, active_only=False)
        _validate_uuid(attribute_id)
        if not self._attribute_exists(attribute_id):
            raise ValueError("属性が見つかりません。")
        rows = {
            item.interval_index: item
            for item in self._repository.list_staffing_attribute_requirements(
                day_type_id, attribute_id
            )
        }
        return tuple(
            rows.get(index, StaffingAttributeRequirement(attribute_id, index, 0))
            for index in range(48)
        )

    def save_staffing_attribute_requirements(
        self,
        day_type_id: str,
        attribute_id: str,
        requirements: tuple[StaffingAttributeRequirement, ...],
    ) -> None:
        self._require_day_type(day_type_id)
        _validate_uuid(attribute_id)
        attribute = self._find_attribute(attribute_id)
        if attribute is None:
            raise ValueError("属性が見つかりません。")
        if not attribute.is_active and not self._repository.list_staffing_attribute_requirements(
            day_type_id, attribute_id
        ):
            raise ValueError("無効な属性は新しい必要人員に指定できません。")
        if any(item.attribute_id != attribute_id for item in requirements):
            raise ValueError("属性別必要人数の属性が一致しません。")
        _validate_attribute_requirements(requirements)
        with self._repository.transaction():
            self._repository.save_staffing_attribute_requirements(
                day_type_id, attribute_id, requirements
            )

    def list_staffing_date_overrides(self, fiscal_year_id: str) -> tuple[StaffingDateOverride, ...]:
        _validate_uuid(fiscal_year_id)
        self._require_fiscal_year(fiscal_year_id)
        return self._repository.list_staffing_date_overrides(fiscal_year_id)

    def save_staffing_date_override(
        self,
        calendar_day_id: str,
        requirements: tuple[StaffingRequirement, ...],
        attribute_requirements: tuple[StaffingAttributeRequirement, ...],
    ) -> None:
        _validate_uuid(calendar_day_id)
        day = self._find_calendar_day(calendar_day_id)
        _validate_staffing_requirements(requirements)
        _validate_date_attribute_requirements(attribute_requirements)
        existing = next(
            (
                item
                for item in self._repository.list_staffing_date_overrides(day.fiscal_year_id)
                if item.calendar_day_id == calendar_day_id
            ),
            None,
        )
        prior_attributes: set[str] = set()
        if existing is not None:
            prior_attributes = {item.attribute_id for item in existing.attribute_requirements}
        for item in attribute_requirements:
            attribute = self._find_attribute(item.attribute_id)
            if attribute is None:
                raise ValueError("日付上書きに存在しない属性が指定されています。")
            if not attribute.is_active and item.attribute_id not in prior_attributes:
                raise ValueError("無効な属性は新しい日付上書きに指定できません。")
        with self._repository.transaction():
            self._repository.save_staffing_date_override(
                calendar_day_id, requirements, attribute_requirements
            )

    def delete_staffing_date_override(self, calendar_day_id: str) -> None:
        _validate_uuid(calendar_day_id)
        self._find_calendar_day(calendar_day_id)
        with self._repository.transaction():
            self._repository.delete_staffing_date_override(calendar_day_id)

    def _require_fiscal_year(self, fiscal_year_id: str) -> FiscalYear:
        item = self._repository.get_fiscal_year(fiscal_year_id)
        if item is None:
            raise ValueError("年度カレンダーが見つかりません。")
        return item

    def _find_calendar_day(self, calendar_day_id: str) -> CalendarDay:
        for year in self._repository.list_fiscal_years():
            for day in self._repository.list_calendar_days(year.fiscal_year_id):
                if day.calendar_day_id == calendar_day_id:
                    return day
        raise ValueError("カレンダーの日付が見つかりません。")

    def _rule_map(self, fiscal_year_id: str) -> dict[tuple[str, int], str]:
        return {
            (item.rule_type, item.weekday): item.day_type_id
            for item in self._repository.list_calendar_rules(fiscal_year_id)
        }

    def _require_day_type(self, day_type_id: str, *, active_only: bool = True) -> DayType:
        _validate_uuid(day_type_id)
        item = next(
            (value for value in self.list_day_types() if value.day_type_id == day_type_id),
            None,
        )
        if item is None or (active_only and not item.is_active):
            raise ValueError("有効な日区分を選択してください。")
        return item

    def _attribute_exists(self, attribute_id: str) -> bool:
        return self._find_attribute(attribute_id) is not None

    def _find_attribute(self, attribute_id: str) -> Attribute | None:
        return next(
            (
                item
                for attribute_type in ("position", "qualification", "label")
                for item in self._list_attributes(attribute_type)
                if item.attribute_id == attribute_id
            ),
            None,
        )


def _today_in_timezone(timezone_name: str) -> date:
    return utc_now().astimezone(ZoneInfo(timezone_name)).date()


def _utc_timestamp() -> str:
    return utc_now().isoformat(timespec="seconds").replace("+00:00", "Z")


def _validate_uuid(value: str) -> None:
    try:
        if str(uuid.UUID(value)) != value:
            raise ValueError
    except (ValueError, AttributeError) as error:
        raise ValueError("識別子が UUID 形式ではありません。") from error


def _validate_name(value: str, *, label: str = "名称") -> None:
    if not value.strip() or value != value.strip():
        raise ValueError(f"{label}を入力してください。")


def _validate_rules(rules: tuple[CalendarWeekdayRule, ...]) -> None:
    if len(rules) != 8 or len({(item.rule_type, item.weekday) for item in rules}) != 8:
        raise ValueError("曜日規則は曜日 7 件と祝日 1 件を指定してください。")
    if {(item.rule_type, item.weekday) for item in rules} != {
        *(("weekday", weekday) for weekday in range(7)),
        ("holiday", -1),
    }:
        raise ValueError("曜日規則の曜日または種別が不正です。")
    for item in rules:
        _validate_uuid(item.day_type_id)


def _validate_staffing_requirements(
    requirements: tuple[StaffingRequirement, ...],
) -> None:
    if {item.interval_index for item in requirements} != _REQUIRED_INTERVALS or len(
        requirements
    ) != 48:
        raise ValueError("必要人員は 48 区間すべて指定してください。")
    for item in requirements:
        if type(item.minimum_staff) is not int or not 0 <= item.minimum_staff <= 99:
            raise ValueError("最低人数は 0〜99 人にしてください。")
        if item.maximum_staff is not None and (
            type(item.maximum_staff) is not int
            or not item.minimum_staff <= item.maximum_staff <= 99
        ):
            raise ValueError("上限人数は最低人数以上、99 人以下にしてください。")


def _validate_attribute_requirements(
    requirements: tuple[StaffingAttributeRequirement, ...],
) -> None:
    if {item.interval_index for item in requirements} != _REQUIRED_INTERVALS or len(
        requirements
    ) != 48:
        raise ValueError("属性別必要人員は 48 区間すべて指定してください。")
    for item in requirements:
        _validate_uuid(item.attribute_id)
        if type(item.minimum_staff) is not int or not 0 <= item.minimum_staff <= 99:
            raise ValueError("属性別最低人数は 0〜99 人にしてください。")


def _validate_date_attribute_requirements(
    requirements: tuple[StaffingAttributeRequirement, ...],
) -> None:
    grouped: dict[str, list[StaffingAttributeRequirement]] = {}
    for item in requirements:
        grouped.setdefault(item.attribute_id, []).append(item)
    if any(
        len(rows) != 48 or {row.interval_index for row in rows} != _REQUIRED_INTERVALS
        for rows in grouped.values()
    ):
        raise ValueError("日付上書きの属性別必要人員は属性ごとに 48 区間を指定してください。")
    for rows in grouped.values():
        _validate_attribute_requirements(tuple(rows))


def _validate_hours(value: str | None, label: str) -> Decimal:
    if value is None:
        raise ValueError(f"{label}を入力してください。")
    if _PLAIN_DECIMAL.fullmatch(value) is None:
        raise ValueError(f"{label}は 0 以上で分単位に割り切れる数値にしてください。")
    try:
        number = Decimal(value)
    except InvalidOperation as error:
        raise ValueError(f"{label}は 0 以上で分単位に割り切れる数値にしてください。") from error
    if not number.is_finite() or number * 60 != (number * 60).to_integral_value():
        raise ValueError(f"{label}は 0 以上で分単位に割り切れる数値にしてください。")
    return number


def _plain_decimal(value: Decimal) -> str:
    return format(value, "f")


def _months_in_period(fiscal_year: FiscalYear) -> frozenset[int]:
    current = date.fromisoformat(fiscal_year.start_date)
    end = date.fromisoformat(fiscal_year.end_date)
    months: set[int] = set()
    while current <= end:
        months.add(current.month)
        current = date(current.year + (current.month == 12), current.month % 12 + 1, 1)
    return frozenset(months)
