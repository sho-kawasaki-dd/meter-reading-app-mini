from __future__ import annotations

from datetime import date
from pathlib import Path
from uuid import uuid4

import pytest
from PySide6.QtGui import QStandardItemModel
from PySide6.QtWidgets import QApplication, QTableWidget, QTableWidgetItem

from shift_mini.core.calendar_contracts import (
    CalendarMonthValue,
    CalendarWeekdayRule,
    StaffingAttributeRequirement,
    StaffingRequirement,
)
from shift_mini.core.common_settings import CommonStaff
from shift_mini.core.holiday_source import has_unannounced_equinox, holidays_between
from shift_mini.core.service import ShiftService
from shift_mini.db.integrity import validate_database
from shift_mini.db.migrations import open_database
from shift_mini.db.repositories import SQLiteShiftMasterRepository
from shift_mini.ui.calendar_pages import ShiftCalendarPage, StaffingRequirementsPage
from shift_mini.ui.main_window import ShiftMainWindow


def _item(table: QTableWidget, row: int, column: int) -> QTableWidgetItem:
    item = table.item(row, column)
    assert item is not None
    return item


class _CommonSettings:
    def list_staff(self, *, include_inactive: bool = False) -> tuple[CommonStaff, ...]:
        return ()

    def get_timezone(self) -> str:
        return "Asia/Tokyo"


@pytest.fixture
def calendar_database(tmp_path: Path):
    connection = open_database(tmp_path / "shift.db")
    service = ShiftService(_CommonSettings(), SQLiteShiftMasterRepository(connection))
    try:
        yield connection, service
    finally:
        connection.close()


def _full_general_requirements(
    *, first_minimum: int = 0, first_maximum: int | None = None
) -> tuple[StaffingRequirement, ...]:
    return tuple(
        StaffingRequirement(
            index, first_minimum if index == 0 else 0, first_maximum if index == 0 else None
        )
        for index in range(48)
    )


def _full_attribute_requirements(
    attribute_id: str, *, first_minimum: int = 0
) -> tuple[StaffingAttributeRequirement, ...]:
    return tuple(
        StaffingAttributeRequirement(attribute_id, index, first_minimum if index == 0 else 0)
        for index in range(48)
    )


def test_holiday_source_returns_local_dates_and_marks_future_equinoxes() -> None:
    holidays = holidays_between(date(2027, 5, 1), date(2027, 5, 10))
    assert date(2027, 5, 3) in holidays
    assert has_unannounced_equinox(date(2027, 4, 1), date(2028, 3, 31), as_of=date(2026, 12, 12))
    assert not has_unannounced_equinox(date(2026, 4, 1), date(2027, 3, 31), as_of=date(2027, 1, 1))


def test_calendar_create_rules_holidays_and_overrides(calendar_database) -> None:
    connection, service = calendar_database
    year = service.calendar.create_fiscal_year(2027)
    assert (year.start_date, year.end_date) == ("2027-04-01", "2028-03-31")
    assert year.has_unannounced_equinox_warning
    days = service.calendar.list_calendar_days(year.fiscal_year_id)
    assert len(days) == 366
    assert next(item for item in days if item.calendar_date == "2027-05-03").holiday_name
    validate_database(Path(connection.execute("PRAGMA database_list").fetchone()[2]))

    with pytest.raises(ValueError, match="重複"):
        service.calendar.create_fiscal_year(2027)
    added_type = service.calendar.save_day_type(
        day_type_id=None, name="特別日", display_order=2, is_active=True
    )
    first = days[0]
    service.calendar.set_calendar_day_type(first.calendar_day_id, added_type)
    service.calendar.save_calendar_rules(
        year.fiscal_year_id,
        tuple(CalendarWeekdayRule("weekday", weekday, added_type) for weekday in range(7))
        + (CalendarWeekdayRule("holiday", -1, added_type),),
    )
    updated = service.calendar.list_calendar_days(year.fiscal_year_id)
    updated_first = next(item for item in updated if item.calendar_day_id == first.calendar_day_id)
    assert updated_first.day_type_id == added_type
    assert next(item for item in updated if item.calendar_date == "2027-04-02").day_type_id == (
        added_type
    )
    service.calendar.set_calendar_day_type(first.calendar_day_id, None)
    assert not next(
        item
        for item in service.calendar.list_calendar_days(year.fiscal_year_id)
        if item.calendar_day_id == first.calendar_day_id
    ).is_day_type_overridden

    ordinary_day = next(item for item in updated if item.calendar_date == "2027-04-01")
    service.calendar.set_calendar_holiday(ordinary_day.calendar_day_id, "創立記念日")
    holiday = next(
        item
        for item in service.calendar.list_calendar_days(year.fiscal_year_id)
        if item.calendar_day_id == ordinary_day.calendar_day_id
    )
    assert holiday.is_holiday and holiday.holiday_name == "創立記念日"
    service.calendar.set_calendar_holiday(ordinary_day.calendar_day_id, None)
    holiday = next(
        item
        for item in service.calendar.list_calendar_days(year.fiscal_year_id)
        if item.calendar_day_id == ordinary_day.calendar_day_id
    )
    assert not holiday.is_holiday and holiday.holiday_name is None

    day_types = service.calendar.list_day_types()
    chosen = next(item for item in day_types if item.day_type_id == added_type)
    service.calendar.save_day_type(
        day_type_id=added_type,
        name="特別日・休日",
        display_order=chosen.display_order,
        is_active=False,
    )
    with pytest.raises(ValueError, match="有効な日区分"):
        service.calendar.set_calendar_day_type(ordinary_day.calendar_day_id, added_type)
    service.calendar.save_day_type(
        day_type_id=added_type,
        name="特別日・休日",
        display_order=chosen.display_order,
        is_active=True,
    )
    validate_database(Path(connection.execute("PRAGMA database_list").fetchone()[2]))


def test_calendar_rules_preserve_manual_days_and_reject_incomplete_rules(calendar_database) -> None:
    _connection, service = calendar_database
    year = service.calendar.create_fiscal_year(2027)
    days = service.calendar.list_calendar_days(year.fiscal_year_id)
    manual = days[0]
    with pytest.raises(ValueError, match="曜日 7 件"):
        service.calendar.save_calendar_rules(year.fiscal_year_id, ())
    with pytest.raises(ValueError, match="祝日名"):
        service.calendar.set_calendar_holiday(manual.calendar_day_id, " ")

    day_type = next(item for item in service.calendar.list_day_types() if item.name == "平日")
    service.calendar.set_calendar_day_type(manual.calendar_day_id, day_type.day_type_id)
    holiday_type = next(item for item in service.calendar.list_day_types() if item.name == "休日")
    rules = tuple(
        CalendarWeekdayRule("weekday", weekday, holiday_type.day_type_id) for weekday in range(7)
    ) + (CalendarWeekdayRule("holiday", -1, holiday_type.day_type_id),)
    service.calendar.save_calendar_rules(year.fiscal_year_id, rules)
    updated = next(
        item
        for item in service.calendar.list_calendar_days(year.fiscal_year_id)
        if item.calendar_day_id == manual.calendar_day_id
    )
    assert updated.day_type_id == day_type.day_type_id and updated.is_day_type_overridden


def test_day_types_cannot_leave_too_few_choices_before_calendar_creation(
    calendar_database,
) -> None:
    _connection, service = calendar_database
    weekday = next(item for item in service.calendar.list_day_types() if item.name == "平日")
    with pytest.raises(ValueError, match="2 種類以上"):
        service.calendar.save_day_type(
            day_type_id=weekday.day_type_id,
            name=weekday.name,
            display_order=weekday.display_order,
            is_active=False,
        )


def test_monthly_values_require_regular_categories_and_decimal_hours(calendar_database) -> None:
    connection, service = calendar_database
    year = service.calendar.create_fiscal_year(2027)
    regular, part = service.list_employment_categories()
    service.calendar.save_calendar_month_value(
        year.fiscal_year_id, 4, regular.employment_category_id, 8, "160.5"
    )
    month_value = service.calendar.list_calendar_month_values(year.fiscal_year_id)[0]
    assert month_value.prescribed_work_hours == "160.5"
    with pytest.raises(ValueError, match="正社員型"):
        service.calendar.replace_calendar_month_values(
            year.fiscal_year_id,
            (
                month_value,
                CalendarMonthValue(5, part.employment_category_id, 8, "160"),
            ),
        )
    assert service.calendar.list_calendar_month_values(year.fiscal_year_id) == (month_value,)
    service.calendar.replace_calendar_month_values(
        year.fiscal_year_id,
        (CalendarMonthValue(4, regular.employment_category_id, 8, "160.50"),),
    )
    month_value = service.calendar.list_calendar_month_values(year.fiscal_year_id)[0]
    assert month_value.prescribed_work_hours == "160.50"
    with pytest.raises(ValueError, match="正社員型"):
        service.calendar.save_calendar_month_value(
            year.fiscal_year_id, 4, part.employment_category_id, 8, "160"
        )
    with pytest.raises(ValueError, match="月別値の月"):
        service.calendar.save_calendar_month_value(
            year.fiscal_year_id, 13, regular.employment_category_id, 8, "160"
        )
    with pytest.raises(ValueError, match="分単位"):
        service.calendar.save_calendar_month_value(
            year.fiscal_year_id, 4, regular.employment_category_id, 8, "160.001"
        )
    validate_database(Path(connection.execute("PRAGMA database_list").fetchone()[2]))


def test_staffing_requirements_and_date_overrides_are_validated_and_persisted(
    calendar_database,
) -> None:
    connection, service = calendar_database
    year = service.calendar.create_fiscal_year(2027)
    day_type = next(item for item in service.calendar.list_day_types() if item.name == "平日")
    assert service.calendar.list_staffing_requirements(day_type.day_type_id) == (
        tuple(StaffingRequirement(index, 0, None) for index in range(48))
    )
    with pytest.raises(ValueError, match="48 区間"):
        service.calendar.save_staffing_requirements(day_type.day_type_id, ())
    with pytest.raises(ValueError, match="上限人数"):
        service.calendar.save_staffing_requirements(
            day_type.day_type_id, _full_general_requirements(first_minimum=2, first_maximum=1)
        )
    service.calendar.save_staffing_requirements(
        day_type.day_type_id, _full_general_requirements(first_minimum=2, first_maximum=4)
    )

    attribute_id = service.save_attribute(
        attribute_id=None,
        attribute_type="qualification",
        name="看護資格",
        display_order=0,
        is_active=True,
    )
    service.calendar.save_staffing_attribute_requirements(
        day_type.day_type_id,
        attribute_id,
        _full_attribute_requirements(attribute_id, first_minimum=1),
    )
    first_day = service.calendar.list_calendar_days(year.fiscal_year_id)[0]
    service.calendar.save_staffing_date_override(
        first_day.calendar_day_id,
        _full_general_requirements(first_minimum=3, first_maximum=5),
        _full_attribute_requirements(attribute_id, first_minimum=2),
    )
    override = service.calendar.list_staffing_date_overrides(year.fiscal_year_id)[0]
    assert override.calendar_day_id == first_day.calendar_day_id
    assert override.requirements[0] == StaffingRequirement(0, 3, 5)
    assert override.attribute_requirements[0] == StaffingAttributeRequirement(attribute_id, 0, 2)
    validate_database(Path(connection.execute("PRAGMA database_list").fetchone()[2]))

    service.calendar.delete_staffing_date_override(first_day.calendar_day_id)
    assert service.calendar.list_staffing_date_overrides(year.fiscal_year_id) == ()


def test_candidate_integrity_rejects_incomplete_annual_calendar(calendar_database) -> None:
    connection, service = calendar_database
    year = service.calendar.create_fiscal_year(2027)
    connection.execute(
        "DELETE FROM calendar_days WHERE fiscal_year_id = ? AND calendar_date = ?",
        (year.fiscal_year_id, "2027-04-01"),
    )
    path = Path(connection.execute("PRAGMA database_list").fetchone()[2])
    with pytest.raises(ValueError, match="全日を網羅"):
        validate_database(path)


def test_calendar_services_reject_invalid_identifiers_and_day_types(calendar_database) -> None:
    _connection, service = calendar_database
    with pytest.raises(ValueError, match="名称"):
        service.calendar.save_day_type(day_type_id=None, name=" ", display_order=0, is_active=True)
    with pytest.raises(ValueError, match="表示順"):
        service.calendar.save_day_type(
            day_type_id=None, name="追加", display_order=-1, is_active=True
        )
    with pytest.raises(ValueError, match="状態"):
        service.calendar.save_day_type(day_type_id=None, name="追加", display_order=2, is_active=1)
    with pytest.raises(ValueError, match="UUID"):
        service.calendar.save_day_type(
            day_type_id="invalid", name="追加", display_order=2, is_active=True
        )
    with pytest.raises(ValueError, match="見つかりません"):
        service.calendar.save_day_type(
            day_type_id=str(uuid4()), name="追加", display_order=2, is_active=True
        )

    with pytest.raises(ValueError, match="年度"):
        service.calendar.create_fiscal_year(True)
    with pytest.raises(ValueError, match="UUID"):
        service.calendar.get_fiscal_year("invalid")
    assert service.calendar.get_fiscal_year(str(uuid4())) is None


def test_calendar_rules_fallback_and_reject_inactive_types(calendar_database) -> None:
    _connection, service = calendar_database
    weekday, holiday = service.calendar.list_day_types()
    service.calendar.save_day_type(
        day_type_id=weekday.day_type_id,
        name="通常日",
        display_order=weekday.display_order,
        is_active=True,
    )
    service.calendar.save_day_type(
        day_type_id=holiday.day_type_id,
        name="週末日",
        display_order=holiday.display_order,
        is_active=True,
    )
    year = service.calendar.create_fiscal_year(2027)
    first_day = service.calendar.list_calendar_days(year.fiscal_year_id)[0]
    rules = service.calendar.list_calendar_rules(year.fiscal_year_id)
    with pytest.raises(ValueError, match="曜日規則"):
        service.calendar.save_calendar_rules(year.fiscal_year_id, rules[:-1])

    extra_type_id = service.calendar.save_day_type(
        day_type_id=None, name="臨時日", display_order=2, is_active=True
    )
    extra = next(
        item for item in service.calendar.list_day_types() if item.day_type_id == extra_type_id
    )
    service.calendar.save_day_type(
        day_type_id=extra.day_type_id,
        name=extra.name,
        display_order=extra.display_order,
        is_active=False,
    )
    with pytest.raises(ValueError, match="有効な日区分"):
        service.calendar.set_calendar_day_type(first_day.calendar_day_id, extra_type_id)


def test_staffing_validation_boundaries_and_inactive_attribute_updates(calendar_database) -> None:
    _connection, service = calendar_database
    year = service.calendar.create_fiscal_year(2027)
    day_type = next(item for item in service.calendar.list_day_types() if item.name == "平日")
    with pytest.raises(ValueError, match="UUID"):
        service.calendar.list_staffing_requirements("invalid")
    with pytest.raises(ValueError, match="最低人数"):
        service.calendar.save_staffing_requirements(
            day_type.day_type_id, _full_general_requirements(first_minimum=100)
        )
    with pytest.raises(ValueError, match="上限人数"):
        service.calendar.save_staffing_requirements(
            day_type.day_type_id, _full_general_requirements(first_maximum=100)
        )

    attribute_id = service.save_attribute(
        attribute_id=None,
        attribute_type="qualification",
        name="夜勤資格",
        display_order=0,
        is_active=True,
    )
    with pytest.raises(ValueError, match="48 区間"):
        service.calendar.save_staffing_attribute_requirements(
            day_type.day_type_id, attribute_id, ()
        )
    attribute_values = _full_attribute_requirements(attribute_id, first_minimum=1)
    service.calendar.save_staffing_attribute_requirements(
        day_type.day_type_id, attribute_id, attribute_values
    )
    service.save_attribute(
        attribute_id=attribute_id,
        attribute_type="qualification",
        name="夜勤資格",
        display_order=0,
        is_active=False,
    )
    service.calendar.save_staffing_attribute_requirements(
        day_type.day_type_id, attribute_id, attribute_values
    )
    assert (
        service.calendar.list_staffing_attribute_requirements(day_type.day_type_id, attribute_id)[
            0
        ].minimum_staff
        == 1
    )
    assert service.calendar.list_calendar_days(year.fiscal_year_id)


def test_staffing_date_override_rejects_inactive_new_attributes(calendar_database) -> None:
    _connection, service = calendar_database
    year = service.calendar.create_fiscal_year(2027)
    day = service.calendar.list_calendar_days(year.fiscal_year_id)[0]
    attribute_id = service.save_attribute(
        attribute_id=None,
        attribute_type="qualification",
        name="有効資格",
        display_order=0,
        is_active=True,
    )
    attribute_values = _full_attribute_requirements(attribute_id)
    service.save_attribute(
        attribute_id=attribute_id,
        attribute_type="qualification",
        name="有効資格",
        display_order=0,
        is_active=False,
    )
    with pytest.raises(ValueError, match="無効な属性"):
        service.calendar.save_staffing_date_override(
            day.calendar_day_id,
            _full_general_requirements(),
            attribute_values,
        )


def test_shift_window_exposes_calendar_and_staffing_pages(calendar_database, qapp: QApplication):
    _connection, service = calendar_database
    window = ShiftMainWindow(
        service,
        open_common_settings=lambda: None,
        open_backup_restore=lambda: None,
    )
    assert isinstance(window.tab_pages["カレンダー"], ShiftCalendarPage)
    assert isinstance(window.tab_pages["必要人員"], StaffingRequirementsPage)
    page = window.staffing_page
    page.requirements_table.selectColumn(0)
    page.bulk_minimum.setValue(2)
    page.bulk_maximum.setValue(4)
    page._apply_bulk_values()
    assert _item(page.requirements_table, 0, 0).text() == "2"
    assert _item(page.requirements_table, 1, 0).text() == "4"
    assert window.has_unsaved_changes()
    window.close()


def test_inactive_day_type_remains_visible_without_becoming_a_new_selection(
    calendar_database, qapp: QApplication
) -> None:
    _connection, service = calendar_database
    service.calendar.create_fiscal_year(2027)
    weekday = next(item for item in service.calendar.list_day_types() if item.name == "平日")
    service.calendar.save_staffing_requirements(
        weekday.day_type_id, _full_general_requirements(first_minimum=1)
    )
    service.calendar.save_day_type(
        day_type_id=weekday.day_type_id,
        name=weekday.name,
        display_order=weekday.display_order,
        is_active=False,
    )

    window = ShiftMainWindow(
        service,
        open_common_settings=lambda: None,
        open_backup_restore=lambda: None,
    )
    calendar_page = window.calendar_page
    weekday_cell = next(
        row
        for row in range(calendar_page.days_table.rowCount())
        if _item(calendar_page.days_table, row, 0).text() == "2027-04-02"
    )
    assert _item(calendar_page.days_table, weekday_cell, 1).text() == "平日 (無効)"
    assert calendar_page.rule_combos[("weekday", 4)].currentData() == weekday.day_type_id

    staffing_page = window.staffing_page
    option_index = staffing_page.day_type_combo.findData(weekday.day_type_id)
    assert option_index >= 0
    assert staffing_page.day_type_combo.itemText(option_index) == "平日 (無効)"
    model = staffing_page.day_type_combo.model()
    assert isinstance(model, QStandardItemModel)
    model_item = model.item(option_index)
    assert model_item is not None and not model_item.isEnabled()
    assert service.calendar.list_staffing_requirements(weekday.day_type_id)[0].minimum_staff == 1
    window.close()
