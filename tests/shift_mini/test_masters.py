from __future__ import annotations

import uuid
from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
)

from shift_mini.core.common_settings import CommonStaff
from shift_mini.core.errors import ShiftConflictError
from shift_mini.core.master_contracts import (
    MonthlyConditions,
    ShiftType,
    ShiftTypeBreak,
    TargetAvailability,
    TargetMonthlyConditionOverrides,
    TargetShiftTypePreference,
)
from shift_mini.core.service import (
    ShiftService,
    _validate_target_availability,
    _validate_target_monthly_overrides,
)
from shift_mini.db import integrity as integrity_module
from shift_mini.db.integrity import validate_database
from shift_mini.db.migrations import open_database
from shift_mini.db.repositories import SQLiteShiftMasterRepository
from shift_mini.ui.generation_dialogs import GenerationHistoryDialog
from shift_mini.ui.main_window import ShiftMainWindow
from shift_mini.ui.master_pages import (
    EmploymentAndAttributesPage,
    ShiftSettingsPage,
    ShiftTypesPage,
    _ShiftTypeBreakDialog,
    _ShiftTypeDialog,
)
from shift_mini.ui.target_page import ShiftTargetsPage, _ShiftTargetDialog


class _CommonSettings:
    def __init__(self, staff: tuple[CommonStaff, ...] = ()) -> None:
        self.staff = staff

    def list_staff(self, *, include_inactive: bool = False) -> tuple[CommonStaff, ...]:
        return (
            self.staff if include_inactive else tuple(item for item in self.staff if item.is_active)
        )

    def get_timezone(self) -> str:
        return "Asia/Tokyo"


def _table_item(table: QTableWidget, row: int, column: int) -> QTableWidgetItem:
    item = table.item(row, column)
    assert item is not None
    return item


@pytest.fixture
def master_database(tmp_path: Path):
    connection = open_database(tmp_path / "shift.db")
    service = ShiftService(_CommonSettings(), SQLiteShiftMasterRepository(connection))
    try:
        yield connection, service
    finally:
        connection.close()


def test_small_shift_windows_scroll_to_bottom(qtbot, master_database) -> None:
    _connection, service = master_database
    window = ShiftMainWindow(
        service, open_common_settings=lambda: None, open_backup_restore=lambda: None
    )
    qtbot.addWidget(window)
    window.resize(800, 400)
    window.show()
    window.tabs.setCurrentIndex(window.tabs.count() - 1)
    qtbot.waitUntil(lambda: window.isVisible())
    assert window.height() <= 400
    area = window.tab_pages["設定"].findChild(QScrollArea)
    assert area is not None
    qtbot.waitUntil(lambda: area.verticalScrollBar().maximum() > 0)
    area.verticalScrollBar().setValue(area.verticalScrollBar().maximum())
    button = next(
        button
        for button in window.tab_pages["設定"].findChildren(QPushButton)
        if button.text() == "共通設定を開く"
    )
    assert area.viewport().rect().contains(button.mapTo(area.viewport(), button.rect().center()))

    shift_type = service.list_shift_types()[0]
    dialog = _ShiftTypeDialog(service, shift_type, is_new=False, parent=window)
    qtbot.addWidget(dialog)
    dialog.resize(700, 400)
    dialog.show()
    qtbot.waitUntil(lambda: dialog.isVisible())
    assert dialog.height() <= 400
    dialog_area = dialog.findChild(QScrollArea)
    assert dialog_area is not None
    qtbot.waitUntil(lambda: dialog_area.verticalScrollBar().maximum() > 0)
    dialog_area.verticalScrollBar().setValue(dialog_area.verticalScrollBar().maximum())
    save = next(button for button in dialog.findChildren(QPushButton) if button.text() == "保存")
    assert (
        dialog_area.viewport()
        .rect()
        .contains(save.mapTo(dialog_area.viewport(), save.rect().center()))
    )

    target_dialog = _ShiftTargetDialog(service, None, (), window)
    qtbot.addWidget(target_dialog)
    target_dialog.resize(700, 400)
    target_dialog.show()
    target_dialog.tabs.setCurrentIndex(3)
    qtbot.waitUntil(lambda: target_dialog.isVisible())
    assert target_dialog.height() <= 400
    target_area = target_dialog.findChild(QScrollArea)
    assert target_area is not None
    qtbot.waitUntil(lambda: target_area.verticalScrollBar().maximum() > 0)
    target_area.verticalScrollBar().setValue(target_area.verticalScrollBar().maximum())
    save = next(
        button for button in target_dialog.findChildren(QPushButton) if button.text() == "保存"
    )
    assert (
        target_area.viewport()
        .rect()
        .contains(save.mapTo(target_area.viewport(), save.rect().center()))
    )
    value = target_dialog.monthly_inputs["monthly_public_work_limit"]
    value.setText("4")
    target_area.ensureWidgetVisible(value)
    assert (
        target_area.viewport()
        .rect()
        .contains(value.mapTo(target_area.viewport(), value.rect().center()))
    )
    target_dialog.tabs.setCurrentIndex(0)
    target_dialog.tabs.setCurrentIndex(3)
    assert value.text() == "4"


def test_shift_dialog_initial_size_fits_available_screen(qtbot) -> None:
    dialog = GenerationHistoryDialog(())
    qtbot.addWidget(dialog)
    screen = dialog.screen()
    assert screen is not None
    available = screen.availableGeometry()
    dialog.resize(available.width() + 300, available.height() + 300)
    dialog.show()
    qtbot.waitUntil(lambda: dialog.isVisible())
    assert available.contains(dialog.frameGeometry())


def test_settings_validation_and_dependency_guards(master_database) -> None:
    connection, service = master_database
    settings = service.get_settings()
    service.save_settings(replace(settings, fiscal_year_start_month=1, week_start_day=0))
    assert service.get_settings().fiscal_year_start_month == 1
    assert service.get_settings().week_start_day == 0

    with pytest.raises(ValueError, match="年度開始月"):
        service.save_settings(replace(service.get_settings(), fiscal_year_start_month=13))
    assert service.get_settings().fiscal_year_start_month == 1

    connection.execute(
        "INSERT INTO fiscal_years VALUES (?, 2027, '2027-01-01', '2027-12-31', "
        "'2026-12-12T00:00:00Z')",
        (str(uuid.uuid4()),),
    )
    with pytest.raises(ValueError, match="年度カレンダー"):
        service.save_settings(replace(service.get_settings(), fiscal_year_start_month=2))

    service.save_settings(replace(service.get_settings(), accounting_method="split"))
    month_id = str(uuid.uuid4())
    connection.execute(
        "INSERT INTO shift_months VALUES (?, '2027-01', 'preparing', '{}', 1, ?, "
        "'時刻', '時刻', '時刻', NULL, NULL)",
        (month_id, "a" * 64),
    )
    with pytest.raises(ValueError, match="対象月がある場合"):
        service.save_settings(replace(service.get_settings(), accounting_method="start_day"))
    assert service.get_settings().accounting_method == "split"
    connection.execute("DELETE FROM shift_months WHERE shift_month_id = ?", (month_id,))
    service.save_settings(replace(service.get_settings(), accounting_method="start_day"))
    assert service.get_settings().accounting_method == "start_day"

    connection.execute("UPDATE shift_types SET conversion_value = '0.5' WHERE name = '日勤'")
    with pytest.raises(ValueError, match="最小単位"):
        service.save_settings(replace(service.get_settings(), conversion_unit="1"))

    with pytest.raises(ValueError, match="起算日"):
        service.save_settings(
            replace(
                service.get_settings(),
                legal_holiday_mode="four_in_four_weeks",
                four_week_start_date="2027-02-30",
            )
        )


def test_employment_categories_and_monthly_conditions(master_database) -> None:
    _connection, service = master_database
    category_id = service.save_employment_category(
        category_id=None,
        name="契約社員",
        condition_type="regular",
        display_order=2,
        is_active=True,
    )
    defaults = service.get_monthly_conditions(category_id)
    assert defaults.condition_type == "regular"
    service.save_monthly_conditions(
        category_id,
        MonthlyConditions(
            condition_type="regular",
            regular_hours_range_enabled=True,
            regular_hours_min="120",
            regular_hours_max="180",
            regular_hours_target_enabled=True,
            regular_hours_target="160",
            regular_hours_tolerance="5",
            regular_days_range_enabled=True,
            regular_days_min=15,
            regular_days_max=22,
            fixed_days_off_enabled=True,
            fixed_days_off=8,
            days_off_source="fixed",
            hours_target_source="fixed",
            condition_strength="required",
            public_work_auto_assignment=True,
            monthly_public_work_limit=2,
        ),
    )
    persisted = service.get_monthly_conditions(category_id)
    assert persisted.regular_hours_min == "120"
    assert persisted.regular_days_min == 15
    assert persisted.fixed_days_off == 8
    assert persisted.monthly_public_work_limit == 2
    validate_database(Path(_connection.execute("PRAGMA database_list").fetchone()[2]))
    with pytest.raises(ValueError, match="下限"):
        service.save_monthly_conditions(
            category_id,
            replace(persisted, regular_hours_min="181"),
        )

    part_id = service.save_employment_category(
        category_id=None,
        name="短時間パート",
        condition_type="part",
        display_order=3,
        is_active=True,
    )
    service.save_monthly_conditions(
        part_id,
        MonthlyConditions(
            condition_type="part",
            public_work_auto_assignment=False,
            part_method="requested_days_only",
            part_monthly_hours_limit="120",
            part_weekly_hours_limit="30",
        ),
    )
    assert service.get_monthly_conditions(part_id).part_method == "requested_days_only"
    with pytest.raises(ValueError, match="分単位"):
        service.save_monthly_conditions(
            part_id,
            MonthlyConditions(
                condition_type="part",
                public_work_auto_assignment=False,
                part_method="regular",
                part_monthly_hours_limit="1.001",
            ),
        )
    service.save_employment_category(
        category_id=part_id,
        name="短時間パート",
        condition_type="part",
        display_order=3,
        is_active=False,
    )
    assert not next(
        item
        for item in service.list_employment_categories()
        if item.employment_category_id == part_id
    ).is_active


def test_category_type_cannot_change_when_inactive_target_references_it(master_database) -> None:
    connection, service = master_database
    category = service.list_employment_categories()[0]
    connection.execute(
        """
        INSERT INTO shift_targets (
            shift_target_id, staff_id, staff_name_snapshot, employment_category_id,
            employment_start_date, employment_end_date, display_order, is_active
        ) VALUES (?, ?, '退職者', ?, NULL, NULL, 0, 0)
        """,
        (str(uuid.uuid4()), str(uuid.uuid4()), category.employment_category_id),
    )
    assert service.employment_category_type_in_use(category.employment_category_id)
    with pytest.raises(ValueError, match="型は変更できません"):
        service.save_employment_category(
            category_id=category.employment_category_id,
            name=category.name,
            condition_type="part",
            display_order=category.display_order,
            is_active=category.is_active,
        )


def test_target_save_updates_staff_snapshot_and_persists_assignments(master_database) -> None:
    connection, _ = master_database
    staff_id = str(uuid.uuid4())
    common = _CommonSettings((CommonStaff(staff_id, "登録時氏名", True),))
    service = ShiftService(common, SQLiteShiftMasterRepository(connection))
    category = next(
        item for item in service.list_employment_categories() if item.condition_type == "regular"
    )
    position_id = service.save_attribute(
        attribute_id=None,
        attribute_type="position",
        name="対象主任",
        display_order=0,
        is_active=True,
    )
    qualification_id = service.save_attribute(
        attribute_id=None,
        attribute_type="qualification",
        name="対象資格",
        display_order=0,
        is_active=True,
    )
    shift_type = next(item for item in service.list_shift_types() if item.is_active)
    target_id = service.save_shift_target(
        target_id=None,
        staff_id=staff_id,
        employment_category_id=category.employment_category_id,
        employment_start_date="2027-01-01",
        employment_end_date=None,
        display_order=0,
        is_active=True,
        attribute_ids=(position_id, qualification_id),
        shift_type_preferences=(TargetShiftTypePreference(shift_type.shift_type_id, "preferred"),),
        monthly_overrides=TargetMonthlyConditionOverrides(
            condition_type="regular",
            regular_hours_range_enabled=True,
            regular_hours_min="100",
            regular_hours_max="160",
            public_work_auto_assignment=False,
            monthly_public_work_limit_mode="unlimited",
        ),
        availability=(),
    )
    assert connection.execute(
        "SELECT staff_name_snapshot FROM shift_targets WHERE shift_target_id = ?",
        (target_id,),
    ).fetchone() == ("登録時氏名",)
    assert set(service.get_target_attributes(target_id)) == {position_id, qualification_id}
    assert service.get_target_shift_type_preferences(target_id) == (
        TargetShiftTypePreference(shift_type.shift_type_id, "preferred"),
    )
    assert service.get_target_monthly_overrides(target_id).regular_hours_min == "100"
    assert (
        service.get_target_monthly_overrides(target_id).monthly_public_work_limit_mode
        == "unlimited"
    )
    with pytest.raises(ValueError, match="月間公出上限"):
        service.save_shift_target(
            target_id=target_id,
            staff_id=staff_id,
            employment_category_id=category.employment_category_id,
            employment_start_date="2027-01-01",
            employment_end_date=None,
            display_order=0,
            is_active=True,
            attribute_ids=(position_id, qualification_id),
            shift_type_preferences=(
                TargetShiftTypePreference(shift_type.shift_type_id, "preferred"),
            ),
            monthly_overrides=TargetMonthlyConditionOverrides(
                condition_type="regular",
                monthly_public_work_limit_mode="fixed",
            ),
            availability=(),
        )
    service.save_shift_target(
        target_id=target_id,
        staff_id=staff_id,
        employment_category_id=category.employment_category_id,
        employment_start_date="2027-01-01",
        employment_end_date=None,
        display_order=0,
        is_active=True,
        attribute_ids=(position_id, qualification_id),
        shift_type_preferences=(TargetShiftTypePreference(shift_type.shift_type_id, "preferred"),),
        monthly_overrides=TargetMonthlyConditionOverrides(
            condition_type="regular",
            monthly_public_work_limit_mode="fixed",
            monthly_public_work_limit=2,
        ),
        availability=(),
    )
    assert service.get_target_monthly_overrides(target_id).monthly_public_work_limit == 2
    validate_database(Path(connection.execute("PRAGMA database_list").fetchone()[2]))

    common.staff = (CommonStaff(staff_id, "現在の氏名", False),)
    displayed = service.list_shift_targets()[0]
    assert displayed.current_staff_name == "現在の氏名"
    assert displayed.staff_is_active is False
    assert displayed.staff_name_snapshot == "登録時氏名"
    service.save_shift_target(
        target_id=target_id,
        staff_id=staff_id,
        employment_category_id=category.employment_category_id,
        employment_start_date="2027-01-01",
        employment_end_date=None,
        display_order=0,
        is_active=True,
        attribute_ids=(position_id, qualification_id),
        shift_type_preferences=(TargetShiftTypePreference(shift_type.shift_type_id, "preferred"),),
        monthly_overrides=TargetMonthlyConditionOverrides(
            condition_type="regular",
            regular_hours_range_enabled=True,
            regular_hours_min="100",
            regular_hours_max="160",
            public_work_auto_assignment=False,
        ),
        availability=(),
    )
    assert connection.execute(
        "SELECT staff_name_snapshot FROM shift_targets WHERE shift_target_id = ?",
        (target_id,),
    ).fetchone() == ("現在の氏名",)
    validate_database(Path(connection.execute("PRAGMA database_list").fetchone()[2]))


def test_target_availability_rejects_weekly_overlap_and_accepts_touching_ranges(
    master_database,
) -> None:
    connection, _ = master_database
    staff_id = str(uuid.uuid4())
    common = _CommonSettings((CommonStaff(staff_id, "パート担当者", True),))
    service = ShiftService(common, SQLiteShiftMasterRepository(connection))
    category = next(
        item for item in service.list_employment_categories() if item.condition_type == "part"
    )
    first = TargetAvailability(str(uuid.uuid4()), 0, "22:00", "02:00", True, 0)
    overlapping = TargetAvailability(str(uuid.uuid4()), 1, "01:00", "03:00", False, 1)

    def save_target(availability: tuple[TargetAvailability, ...]) -> str:
        return service.save_shift_target(
            target_id=None,
            staff_id=staff_id,
            employment_category_id=category.employment_category_id,
            employment_start_date=None,
            employment_end_date=None,
            display_order=0,
            is_active=True,
            attribute_ids=(),
            shift_type_preferences=(),
            monthly_overrides=TargetMonthlyConditionOverrides(condition_type="part"),
            availability=availability,
        )

    with pytest.raises(ValueError, match="重複"):
        save_target((first, overlapping))

    touching = replace(overlapping, start_time="02:00")
    target_id = save_target((first, touching))
    assert len(service.get_target_availability(target_id)) == 2
    validate_database(Path(connection.execute("PRAGMA database_list").fetchone()[2]))
    connection.execute(
        "UPDATE shift_target_availability SET start_time = '09:00', end_time = '17:00', "
        "ends_next_day = 1 WHERE availability_id = ?",
        (first.availability_id,),
    )
    with pytest.raises(ValueError, match="1 分以上 24 時間以下"):
        validate_database(Path(connection.execute("PRAGMA database_list").fetchone()[2]))


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"regular_hours_range_enabled": 1}, "上書き設定が不正"),
        ({"part_method": "regular"}, "パート型"),
        ({"regular_hours_min": "1"}, "使用設定と一緒"),
        ({"regular_hours_range_enabled": False, "regular_hours_min": "1"}, "無効な"),
        (
            {
                "regular_hours_range_enabled": True,
                "regular_hours_min": "2",
                "regular_hours_max": "1",
            },
            "下限を上限以下",
        ),
        (
            {
                "regular_hours_range_enabled": True,
                "regular_hours_min": "bad",
                "regular_hours_max": "2",
            },
            "下限",
        ),
        (
            {"regular_days_range_enabled": True, "regular_days_min": -1, "regular_days_max": 2},
            "0 以上の整数",
        ),
        (
            {"regular_hours_target": "8"},
            "使用設定と一緒",
        ),
        (
            {"regular_hours_target_enabled": True},
            "就業時間の目標",
        ),
        (
            {
                "regular_hours_target_enabled": False,
                "regular_hours_target": "8",
                "regular_hours_tolerance": "1",
            },
            "無効な",
        ),
        ({"fixed_days_off_enabled": True}, "固定公休数"),
        (
            {"fixed_days_off_enabled": True, "fixed_days_off": -1},
            "0 以上の整数",
        ),
        (
            {"fixed_days_off_enabled": False, "fixed_days_off": 1},
            "無効な",
        ),
        ({"days_off_source": "bad"}, "参照方法"),
        (
            {"fixed_days_off_enabled": False, "days_off_source": "fixed"},
            "参照する場合",
        ),
        ({"hours_target_source": "bad"}, "参照方法"),
        (
            {"regular_hours_target_enabled": False, "hours_target_source": "fixed"},
            "就業時間目標方式",
        ),
        ({"condition_strength": "bad"}, "強制力"),
        ({"public_work_auto_assignment": 1}, "自動割当"),
        ({"monthly_public_work_limit_mode": "bad"}, "上限の上書き方法"),
        ({"monthly_public_work_limit_mode": "fixed"}, "0 以上の整数"),
        (
            {"monthly_public_work_limit_mode": "unlimited", "monthly_public_work_limit": 1},
            "数値",
        ),
    ],
)
def test_target_regular_monthly_override_validation(
    changes: dict[str, object], message: str
) -> None:
    values = replace(TargetMonthlyConditionOverrides(condition_type="regular"), **changes)
    with pytest.raises(ValueError, match=message):
        _validate_target_monthly_overrides(values)


@pytest.mark.parametrize(
    ("values", "message"),
    [
        (
            TargetMonthlyConditionOverrides(condition_type="part", regular_days_min=1),
            "正社員型",
        ),
        (
            TargetMonthlyConditionOverrides(condition_type="part", part_method="bad"),
            "勤務方式",
        ),
        (
            TargetMonthlyConditionOverrides(condition_type="part", part_monthly_hours_limit="-1"),
            "0 以上",
        ),
        (
            TargetMonthlyConditionOverrides(condition_type="other"),
            "型が不正",
        ),
    ],
)
def test_target_part_monthly_override_validation(
    values: TargetMonthlyConditionOverrides, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        _validate_target_monthly_overrides(values)


def test_target_save_rejects_invalid_staff_dates_and_order(master_database) -> None:
    connection, _ = master_database
    staff_id = str(uuid.uuid4())
    common = _CommonSettings((CommonStaff(staff_id, "対象者", True),))
    service = ShiftService(common, SQLiteShiftMasterRepository(connection))
    category = next(
        item for item in service.list_employment_categories() if item.condition_type == "regular"
    )

    def save(
        *,
        staff: str = staff_id,
        target: str | None = None,
        start: str | None = None,
        end: str | None = None,
        order: int = 0,
        category_id: str = category.employment_category_id,
        attributes: tuple[str, ...] = (),
        preferences: tuple[TargetShiftTypePreference, ...] = (),
        availability: tuple[TargetAvailability, ...] = (),
    ) -> str:
        return service.save_shift_target(
            target_id=target,
            staff_id=staff,
            employment_category_id=category_id,
            employment_start_date=start,
            employment_end_date=end,
            display_order=order,
            is_active=True,
            attribute_ids=attributes,
            shift_type_preferences=preferences,
            monthly_overrides=TargetMonthlyConditionOverrides(condition_type="regular"),
            availability=availability,
        )

    with pytest.raises(ValueError, match="UUID"):
        save(target="not-a-uuid")
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        save(start="2027-02-30")
    with pytest.raises(ValueError, match="開始日は在籍終了日以前"):
        save(start="2027-02-02", end="2027-02-01")
    with pytest.raises(ValueError, match="表示順"):
        save(order=-1)
    with pytest.raises(ValueError, match="表示順"):
        save(order=True)
    with pytest.raises(ValueError, match="共通設定に担当者"):
        save(staff=str(uuid.uuid4()))
    with pytest.raises(ValueError, match="雇用区分が見つかりません"):
        save(category_id=str(uuid.uuid4()))
    with pytest.raises(ValueError, match="対象者が見つかりません"):
        save(target=str(uuid.uuid4()))

    attribute_id = service.save_attribute(
        attribute_id=None,
        attribute_type="qualification",
        name="対象資格",
        display_order=0,
        is_active=True,
    )
    with pytest.raises(ValueError, match="重複して指定"):
        save(attributes=(attribute_id, attribute_id))
    with pytest.raises(ValueError, match="UUID"):
        save(attributes=("not-a-uuid",))
    shift_type = next(item for item in service.list_shift_types() if item.is_active)
    preference = TargetShiftTypePreference(shift_type.shift_type_id, "normal")
    with pytest.raises(ValueError, match="重複して指定"):
        save(preferences=(preference, preference))
    with pytest.raises(ValueError, match="選好が不正"):
        save(preferences=(replace(preference, preference="bad"),))  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="パート型"):
        save(availability=(TargetAvailability(str(uuid.uuid4()), 0, "09:00", "10:00", False, 0),))
    common.staff = (CommonStaff(staff_id, "無効担当者", False),)
    with pytest.raises(ValueError, match="無効化された担当者"):
        save()


@pytest.mark.parametrize(
    ("availability", "message"),
    [
        (
            (
                TargetAvailability("bad", 0, "09:00", "10:00", False, 0),
                TargetAvailability("bad", 1, "11:00", "12:00", False, 0),
            ),
            "識別子が重複",
        ),
        ((TargetAvailability("bad", 0, "09:00", "10:00", False, 0),), "UUID"),
        (
            (TargetAvailability(str(uuid.uuid4()), 0, "09:00", "10:00", 1, 0),),  # type: ignore[arg-type]
            "日付またぎ",
        ),
        (
            (TargetAvailability(str(uuid.uuid4()), 7, "09:00", "10:00", False, 0),),
            "曜日",
        ),
        (
            (TargetAvailability(str(uuid.uuid4()), 0, "09:00", "10:00", False, -1),),
            "表示順",
        ),
        (
            (TargetAvailability(str(uuid.uuid4()), 0, "9:00", "10:00", False, 0),),
            "HH:MM",
        ),
        (
            (TargetAvailability(str(uuid.uuid4()), 0, "10:00", "10:00", False, 0),),
            "1 分以上",
        ),
    ],
)
def test_target_availability_validation_rejects_invalid_rows(
    availability: tuple[TargetAvailability, ...], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        _validate_target_availability(availability)


def test_attribute_uniqueness_is_scoped_by_type_and_logical_delete(master_database) -> None:
    _connection, service = master_database
    position_id = service.save_attribute(
        attribute_id=None,
        attribute_type="position",
        name="主任",
        display_order=0,
        is_active=True,
    )
    qualification_id = service.save_attribute(
        attribute_id=None,
        attribute_type="qualification",
        name="主任",
        display_order=0,
        is_active=True,
    )
    assert len(service.list_attributes("position")) == 1
    assert len(service.list_attributes("qualification")) == 1
    with pytest.raises(ShiftConflictError, match="重複"):
        service.save_attribute(
            attribute_id=None,
            attribute_type="position",
            name="主任",
            display_order=1,
            is_active=True,
        )
    service.save_attribute(
        attribute_id=position_id,
        attribute_type="position",
        name="主任",
        display_order=1,
        is_active=False,
    )
    assert not service.list_attributes("position")[0].is_active
    service.save_attribute(
        attribute_id=position_id,
        attribute_type="position",
        name="主任",
        display_order=0,
        is_active=True,
    )
    assert service.list_attributes("position")[0].attribute_id == position_id
    assert service.list_attributes("qualification")[0].attribute_id == qualification_id


def test_integrity_validates_supported_master_rows_and_conditional_values(master_database) -> None:
    connection, service = master_database
    service.save_employment_category(
        category_id=None,
        name="契約社員",
        condition_type="regular",
        display_order=2,
        is_active=False,
    )
    service.save_attribute(
        attribute_id=None,
        attribute_type="label",
        name="新人",
        display_order=0,
        is_active=False,
    )
    validate_database(Path(connection.execute("PRAGMA database_list").fetchone()[2]))

    connection.execute("PRAGMA ignore_check_constraints = ON")
    connection.execute(
        """
        UPDATE monthly_conditions SET regular_hours_target = '1.001',
            regular_hours_target_enabled = 1
        WHERE employment_category_id = (
            SELECT employment_category_id FROM employment_categories
            WHERE condition_type = 'regular' ORDER BY display_order LIMIT 1
        )
        """
    )
    with pytest.raises(ValueError, match="分単位"):
        validate_database(Path(connection.execute("PRAGMA database_list").fetchone()[2]))


def _night_shift_type(
    *,
    shift_type_id: str | None = None,
    abbreviation: str = "深",
    breaks: tuple[ShiftTypeBreak, ...] = (),
    paid_leave_half_units: int = 0,
) -> ShiftType:
    return ShiftType(
        shift_type_id=shift_type_id or str(uuid.uuid4()),
        name="深夜勤務",
        abbreviation=abbreviation,
        category="work",
        has_working_hours=True,
        start_time="21:00",
        end_time="03:00",
        ends_next_day=True,
        credited_hours_start="4",
        credited_hours_next_day="2",
        conversion_value="0.5",
        counts_consecutive_days=True,
        counts_as_legal_holiday=False,
        counts_as_day_off=False,
        counts_as_public_work=False,
        is_default_holiday=False,
        fixed_preference=True,
        counts_for_staffing=True,
        show_in_daily_report=True,
        display_color="#AABBCC",
        display_order=20,
        is_active=True,
        breaks=breaks,
        paid_leave_half_units=paid_leave_half_units,
    )


def test_initial_shift_types_match_the_phase_plan(master_database) -> None:
    _connection, service = master_database
    expected = {
        "日勤": (
            "日",
            "work",
            True,
            None,
            "1",
            True,
            False,
            False,
            False,
            False,
            False,
            True,
            True,
        ),
        "宿直": (
            "宿",
            "work",
            True,
            None,
            "1",
            True,
            False,
            False,
            False,
            False,
            False,
            True,
            True,
        ),
        "明休": (
            "明",
            "after_night",
            False,
            "0",
            "1",
            False,
            False,
            False,
            False,
            False,
            False,
            False,
            True,
        ),
        "明残": (
            "残",
            "after_night",
            True,
            None,
            "1",
            True,
            False,
            False,
            False,
            False,
            False,
            True,
            True,
        ),
        "夜勤": (
            "夜",
            "work",
            True,
            None,
            "1",
            True,
            False,
            False,
            False,
            False,
            False,
            True,
            True,
        ),
        "公休": (
            "休",
            "day_off",
            False,
            "0",
            "0",
            False,
            True,
            True,
            False,
            True,
            False,
            False,
            False,
        ),
        "公出": ("出", "work", True, None, "1", True, False, True, True, False, False, True, True),
        "有休": (
            "有",
            "leave",
            False,
            None,
            "1",
            False,
            True,
            False,
            False,
            False,
            True,
            False,
            False,
        ),
        "半休・午前": (
            "前",
            "leave",
            True,
            None,
            "1",
            True,
            False,
            False,
            False,
            False,
            True,
            True,
            False,
        ),
        "半休・午後": (
            "後",
            "leave",
            True,
            None,
            "1",
            True,
            False,
            False,
            False,
            False,
            True,
            True,
            False,
        ),
        "特休": (
            "特",
            "leave",
            False,
            None,
            "1",
            False,
            True,
            False,
            False,
            False,
            True,
            False,
            False,
        ),
        "研修": (
            "研",
            "work",
            True,
            None,
            "1",
            True,
            False,
            False,
            False,
            False,
            False,
            False,
            True,
        ),
        "派遣応援": (
            "派",
            "work",
            True,
            None,
            "1",
            True,
            False,
            False,
            False,
            False,
            False,
            False,
            True,
        ),
    }
    shift_types = service.list_shift_types()
    assert tuple(item.name for item in shift_types) == tuple(expected)
    for item in shift_types:
        (
            abbreviation,
            category,
            has_working_hours,
            credited_hours_start,
            conversion_value,
            counts_consecutive_days,
            counts_as_legal_holiday,
            counts_as_day_off,
            counts_as_public_work,
            is_default_holiday,
            fixed_preference,
            counts_for_staffing,
            show_in_daily_report,
        ) = expected[item.name]
        assert (
            item.abbreviation,
            item.category,
            item.has_working_hours,
            item.credited_hours_start,
            item.conversion_value,
            item.counts_consecutive_days,
            item.counts_as_legal_holiday,
            item.counts_as_day_off,
            item.counts_as_public_work,
            item.is_default_holiday,
            item.fixed_preference,
            item.counts_for_staffing,
            item.show_in_daily_report,
        ) == (
            abbreviation,
            category,
            has_working_hours,
            credited_hours_start,
            conversion_value,
            counts_consecutive_days,
            counts_as_legal_holiday,
            counts_as_day_off,
            counts_as_public_work,
            is_default_holiday,
            fixed_preference,
            counts_for_staffing,
            show_in_daily_report,
        )
        assert item.is_active
        assert item.breaks == ()
    assert {
        item.name: item.paid_leave_half_units
        for item in shift_types
        if item.name in {"有休", "半休・午前", "半休・午後", "特休"}
    } == {"有休": 2, "半休・午前": 1, "半休・午後": 1, "特休": 0}
    assert service.is_shift_type_configured(
        next(item for item in shift_types if item.name == "明休")
    )
    assert not service.is_shift_type_configured(
        next(item for item in shift_types if item.name == "有休")
    )


def test_shift_types_create_edit_default_switch_and_interval_calculation(master_database) -> None:
    connection, service = master_database
    break_item = ShiftTypeBreak(
        shift_type_break_id=None,
        break_type="break",
        start_time="22:15",
        start_next_day=False,
        end_time="22:45",
        end_next_day=False,
        counts_for_staffing=False,
        display_order=0,
    )
    counted_nap = ShiftTypeBreak(
        shift_type_break_id=None,
        break_type="nap",
        start_time="00:15",
        start_next_day=True,
        end_time="00:45",
        end_next_day=True,
        counts_for_staffing=True,
        display_order=1,
    )
    shift_type = _night_shift_type(breaks=(break_item, counted_nap), paid_leave_half_units=1)
    service.save_shift_type(shift_type, is_new=True)

    persisted = next(
        item
        for item in service.list_shift_types()
        if item.shift_type_id == shift_type.shift_type_id
    )
    assert replace(persisted, breaks=shift_type.breaks) == shift_type
    assert all(item.shift_type_break_id is not None for item in persisted.breaks)
    assert service.is_shift_type_configured(persisted)
    start_day, next_day = service.shift_type_staffing_intervals(persisted)
    assert start_day[42] and start_day[43]
    assert not start_day[44] and not start_day[45]
    assert start_day[46] and start_day[47]
    assert next_day[0] and next_day[1] and next_day[5]
    assert not next_day[6]

    default_holiday = next(item for item in service.list_shift_types() if item.is_default_holiday)
    service.save_shift_type(replace(persisted, is_default_holiday=True))
    changed = {item.name: item for item in service.list_shift_types()}
    assert changed["深夜勤務"].is_default_holiday
    assert not changed[default_holiday.name].is_default_holiday
    with pytest.raises(ValueError, match="既定の休日種別"):
        service.save_shift_type(replace(changed["深夜勤務"], is_active=False))
    overnight = next(item for item in service.list_shift_types() if item.name == "宿直")
    service.save_shift_type(replace(overnight, name="宿直勤務"))
    validate_database(Path(connection.execute("PRAGMA database_list").fetchone()[2]))


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"abbreviation": "深夜勤"}, "略号"),
        ({"end_time": "22:00", "ends_next_day": True}, "拘束時間"),
        ({"credited_hours_next_day": "21"}, "合計"),
        (
            {
                "start_time": "08:00",
                "end_time": "17:00",
                "ends_next_day": False,
                "credited_hours_next_day": "0.5",
            },
            "翌日分",
        ),
        ({"conversion_value": "0.25"}, "最小単位"),
        ({"paid_leave_half_units": 3}, "有休取得日数"),
        ({"paid_leave_half_units": True}, "有休取得日数"),
    ],
)
def test_shift_type_rejects_invalid_time_and_decimal_values(
    master_database, changes: dict[str, object], message: str
) -> None:
    _connection, service = master_database
    shift_type = replace(_night_shift_type(), **changes)
    with pytest.raises(ValueError, match=message):
        service.save_shift_type(shift_type, is_new=True)
    assert all(item.name != shift_type.name for item in service.list_shift_types())


def test_shift_type_rejects_overlapping_or_out_of_range_breaks(master_database) -> None:
    _connection, service = master_database
    first = ShiftTypeBreak(None, "break", "22:00", False, "23:00", False, False, 0)
    overlap = ShiftTypeBreak(None, "nap", "22:30", False, "23:30", False, True, 1)
    with pytest.raises(ValueError, match="重複"):
        service.save_shift_type(_night_shift_type(breaks=(first, overlap)), is_new=True)

    outside = ShiftTypeBreak(None, "break", "20:00", False, "20:30", False, False, 0)
    with pytest.raises(ValueError, match="勤務時間内"):
        service.save_shift_type(_night_shift_type(breaks=(outside,)), is_new=True)


def test_integrity_rejects_break_outside_shift_hours(master_database) -> None:
    connection, service = master_database
    break_item = ShiftTypeBreak(None, "break", "22:00", False, "23:00", False, False, 0)
    shift_type = _night_shift_type(breaks=(break_item,))
    service.save_shift_type(shift_type, is_new=True)
    connection.execute(
        "UPDATE shift_type_breaks SET start_time = '20:00', end_time = '20:30' "
        "WHERE shift_type_id = ?",
        (shift_type.shift_type_id,),
    )
    path = Path(connection.execute("PRAGMA database_list").fetchone()[2])
    with pytest.raises(ValueError, match="勤務時間内"):
        validate_database(path)


@pytest.mark.parametrize(
    ("statement", "message"),
    [
        ("UPDATE shift_types SET display_color = 'red' WHERE name = '日勤'", "表示色"),
        ("UPDATE shift_types SET display_order = -1 WHERE name = '日勤'", "表示順"),
        ("UPDATE shift_types SET abbreviation = ' ' WHERE name = '日勤'", "略号"),
    ],
)
def test_integrity_rejects_invalid_shift_type_display_values(
    master_database, statement: str, message: str
) -> None:
    connection, _service = master_database
    connection.execute(statement)
    path = Path(connection.execute("PRAGMA database_list").fetchone()[2])
    with pytest.raises(ValueError, match=message):
        validate_database(path)


def test_shift_types_page_shows_setup_status_and_staffing_intervals(
    master_database, qapp: QApplication
) -> None:
    _connection, service = master_database
    page = ShiftTypesPage(service)
    assert page.table.rowCount() == 13
    day_shift = next(item for item in service.list_shift_types() if item.name == "日勤")
    row = next(
        index
        for index in range(page.table.rowCount())
        if _table_item(page.table, index, 0).data(Qt.ItemDataRole.UserRole)
        == day_shift.shift_type_id
    )
    assert "要設定" in _table_item(page.table, row, 0).text()
    page.table.selectRow(row)
    qapp.processEvents()
    assert page.edit_button.isEnabled()
    assert all(
        _table_item(page.intervals, day, interval).text() == "—"
        for day in range(2)
        for interval in range(48)
    )


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"week_start_day": 7}, "起算曜日"),
        ({"accounting_method": "invalid"}, "計上方式"),
        ({"legal_holiday_mode": "invalid"}, "判定方式"),
        ({"legal_holiday_mode": "four_in_four_weeks", "four_week_start_date": None}, "起算日"),
        ({"conversion_unit": "0.25"}, "最小単位"),
        ({"solver_time_limit_seconds": 0}, "生成時間上限"),
        ({"solver_worker_limit": 0}, "ワーカー数上限"),
        ({"preference_weight_high": 0}, "希望の重み"),
        ({"preference_weight_medium": 0}, "希望の重み"),
        ({"preference_weight_low": 0}, "希望の重み"),
        ({"four_week_start_date": ""}, "起算日"),
    ],
)
def test_settings_reject_invalid_values(master_database, changes, message) -> None:
    _connection, service = master_database
    with pytest.raises(ValueError, match=message):
        service.save_settings(replace(service.get_settings(), **changes))


@pytest.mark.parametrize(
    ("values", "message"),
    [
        (MonthlyConditions("invalid"), "型が不正"),
        (MonthlyConditions("regular", part_method="regular"), "パート型"),
        (
            MonthlyConditions(
                "regular",
                regular_hours_range_enabled=True,
                regular_hours_min="10",
                regular_hours_max="9",
            ),
            "下限を上限以下",
        ),
        (
            MonthlyConditions("regular", regular_hours_min="10"),
            "無効な就業時間",
        ),
        (
            MonthlyConditions("regular", regular_hours_target_enabled=True),
            "目標を入力",
        ),
        (
            MonthlyConditions("regular", regular_hours_target="10"),
            "無効な就業時間目標",
        ),
        (
            MonthlyConditions(
                "regular",
                regular_days_range_enabled=True,
                regular_days_min=20,
                regular_days_max=10,
            ),
            "下限を上限以下",
        ),
        (
            MonthlyConditions("regular", fixed_days_off_enabled=True),
            "固定公休数",
        ),
        (
            MonthlyConditions("regular", fixed_days_off=2),
            "無効な固定公休数",
        ),
        (MonthlyConditions("regular", days_off_source="bad"), "参照方法"),
        (MonthlyConditions("regular", days_off_source="fixed"), "公休数固定方式"),
        (MonthlyConditions("regular", hours_target_source="bad"), "参照方法"),
        (MonthlyConditions("regular", hours_target_source="fixed"), "就業時間目標方式"),
        (MonthlyConditions("regular", condition_strength="bad"), "強制力"),
        (MonthlyConditions("regular", public_work_auto_assignment=None), "自動割当"),
        (
            MonthlyConditions(
                "regular",
                monthly_public_work_limit=-1,
                public_work_auto_assignment=False,
            ),
            "公出上限",
        ),
        (
            MonthlyConditions("part", regular_days_min=1, public_work_auto_assignment=False),
            "正社員型",
        ),
        (
            MonthlyConditions("part", part_method="bad", public_work_auto_assignment=False),
            "勤務方式",
        ),
        (
            MonthlyConditions(
                "part",
                part_method="regular",
                public_work_auto_assignment=False,
                part_monthly_hours_limit="-1",
            ),
            "0 以上",
        ),
        (
            MonthlyConditions(
                "part",
                part_method="regular",
                public_work_auto_assignment=False,
                part_weekly_hours_limit="1.001",
            ),
            "分単位",
        ),
        (
            MonthlyConditions(
                "part",
                part_method="regular",
                public_work_auto_assignment=False,
                part_weekly_hours_limit="1e2",
            ),
            "十進数表記",
        ),
    ],
)
def test_monthly_conditions_reject_invalid_values(master_database, values, message) -> None:
    _connection, service = master_database
    regular_category = next(
        item for item in service.list_employment_categories() if item.condition_type == "regular"
    )
    with pytest.raises(ValueError, match=message):
        service.save_monthly_conditions(regular_category.employment_category_id, values)


def test_monthly_conditions_reject_missing_or_wrong_type_category(master_database) -> None:
    _connection, service = master_database
    with pytest.raises(ValueError, match="雇用区分が見つかりません"):
        service.save_monthly_conditions(
            str(uuid.uuid4()),
            MonthlyConditions("regular", public_work_auto_assignment=False),
        )
    part_category = next(
        item for item in service.list_employment_categories() if item.condition_type == "part"
    )
    with pytest.raises(ValueError, match="条件の型と"):
        service.save_monthly_conditions(
            part_category.employment_category_id,
            MonthlyConditions("regular", public_work_auto_assignment=False),
        )


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"name": "  "}, "名称を入力"),
        ({"condition_type": "bad"}, "条件の型"),
        ({"display_order": -1}, "表示順"),
        ({"category_id": "bad"}, "UUID"),
        ({"category_id": str(uuid.uuid4())}, "雇用区分が見つかりません"),
    ],
)
def test_employment_category_rejects_invalid_values(master_database, kwargs, message) -> None:
    _connection, service = master_database
    values = {
        "category_id": None,
        "name": "追加区分",
        "condition_type": "regular",
        "display_order": 2,
        "is_active": True,
    }
    values.update(kwargs)
    with pytest.raises(ValueError, match=message):
        service.save_employment_category(**values)


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"attribute_type": "bad"}, "属性の種別"),
        ({"name": ""}, "名称を入力"),
        ({"display_order": -1}, "表示順"),
        ({"attribute_id": "bad"}, "UUID"),
        ({"attribute_id": str(uuid.uuid4())}, "属性が見つかりません"),
    ],
)
def test_attribute_rejects_invalid_values(master_database, kwargs, message) -> None:
    _connection, service = master_database
    values = {
        "attribute_id": None,
        "attribute_type": "label",
        "name": "ラベル",
        "display_order": 0,
        "is_active": True,
    }
    values.update(kwargs)
    with pytest.raises(ValueError, match=message):
        service.save_attribute(**values)


def test_monthly_condition_decimal_values_are_saved_as_plain_strings(master_database) -> None:
    connection, service = master_database
    category = next(
        item for item in service.list_employment_categories() if item.condition_type == "regular"
    )
    service.save_monthly_conditions(
        category.employment_category_id,
        MonthlyConditions(
            "regular",
            regular_hours_range_enabled=True,
            regular_hours_min="1.50",
            regular_hours_max="2.00",
            public_work_auto_assignment=False,
        ),
    )
    assert connection.execute(
        "SELECT regular_hours_min, regular_hours_max FROM monthly_conditions "
        "WHERE employment_category_id = ?",
        (category.employment_category_id,),
    ).fetchone() == ("1.5", "2")


@pytest.mark.parametrize(
    ("statement", "message"),
    [
        (
            "UPDATE shift_settings SET legal_holiday_mode = 'four_in_four_weeks', "
            "four_week_start_date = '2027-02-30'",
            "正しい YYYY-MM-DD",
        ),
        (
            "UPDATE monthly_conditions SET regular_hours_range_enabled = 1, "
            "regular_hours_max = '10' WHERE employment_category_id = (SELECT "
            "employment_category_id FROM employment_categories WHERE condition_type = 'regular' "
            "ORDER BY display_order LIMIT 1)",
            "就業時間の下限がありません",
        ),
        (
            "UPDATE monthly_conditions SET regular_hours_target_enabled = 1, "
            "regular_hours_target = '10', regular_hours_tolerance = NULL "
            "WHERE employment_category_id = (SELECT employment_category_id FROM "
            "employment_categories WHERE condition_type = 'regular' "
            "ORDER BY display_order LIMIT 1)",
            "就業時間の許容幅がありません",
        ),
        (
            "UPDATE monthly_conditions SET regular_hours_range_enabled = 1, "
            "regular_hours_min = '10', regular_hours_max = '9' "
            "WHERE employment_category_id = (SELECT employment_category_id FROM "
            "employment_categories WHERE condition_type = 'regular' "
            "ORDER BY display_order LIMIT 1)",
            "下限が上限を超えています",
        ),
        (
            "UPDATE monthly_conditions SET regular_hours_target = '10' "
            "WHERE employment_category_id = (SELECT employment_category_id FROM "
            "employment_categories WHERE condition_type = 'regular' "
            "ORDER BY display_order LIMIT 1)",
            "無効な就業時間目標",
        ),
        (
            "UPDATE monthly_conditions SET fixed_days_off = 2 "
            "WHERE employment_category_id = (SELECT employment_category_id FROM "
            "employment_categories WHERE condition_type = 'regular' "
            "ORDER BY display_order LIMIT 1)",
            "無効な固定公休数",
        ),
        (
            "UPDATE monthly_conditions SET hours_target_source = 'fixed' "
            "WHERE employment_category_id = (SELECT employment_category_id FROM "
            "employment_categories WHERE condition_type = 'regular' "
            "ORDER BY display_order LIMIT 1)",
            "就業時間目標の参照設定が矛盾",
        ),
        (
            "UPDATE monthly_conditions SET part_method = 'regular' "
            "WHERE employment_category_id = (SELECT employment_category_id FROM "
            "employment_categories WHERE condition_type = 'regular' "
            "ORDER BY display_order LIMIT 1)",
            "正社員型の月間条件にパート型",
        ),
        (
            "UPDATE monthly_conditions SET regular_days_range_enabled = 1, "
            "regular_days_min = -1, regular_days_max = 10 WHERE employment_category_id = "
            "(SELECT employment_category_id FROM employment_categories WHERE condition_type = "
            "'regular' ORDER BY display_order LIMIT 1)",
            "0 以上の整数",
        ),
        (
            "UPDATE monthly_conditions SET fixed_days_off_enabled = 1, fixed_days_off = NULL "
            "WHERE employment_category_id = (SELECT employment_category_id FROM "
            "employment_categories WHERE condition_type = 'regular' "
            "ORDER BY display_order LIMIT 1)",
            "固定公休数は 0 以上",
        ),
        (
            "UPDATE monthly_conditions SET days_off_source = 'invalid' "
            "WHERE employment_category_id = (SELECT employment_category_id FROM "
            "employment_categories WHERE condition_type = 'regular' "
            "ORDER BY display_order LIMIT 1)",
            "月別値参照方法が不正",
        ),
        (
            "UPDATE monthly_conditions SET days_off_source = 'fixed' "
            "WHERE employment_category_id = (SELECT employment_category_id FROM "
            "employment_categories WHERE condition_type = 'regular' "
            "ORDER BY display_order LIMIT 1)",
            "固定公休数の参照設定が矛盾",
        ),
        (
            "UPDATE monthly_conditions SET condition_strength = 'invalid' "
            "WHERE employment_category_id = (SELECT employment_category_id FROM "
            "employment_categories WHERE condition_type = 'regular' "
            "ORDER BY display_order LIMIT 1)",
            "正社員型の月間条件設定が不正",
        ),
        (
            "UPDATE monthly_conditions SET monthly_public_work_limit = -1 "
            "WHERE employment_category_id = (SELECT employment_category_id FROM "
            "employment_categories WHERE condition_type = 'regular' "
            "ORDER BY display_order LIMIT 1)",
            "月間公出上限",
        ),
        (
            "UPDATE monthly_conditions SET part_monthly_hours_limit = '1e2' "
            "WHERE employment_category_id = (SELECT employment_category_id FROM "
            "employment_categories WHERE condition_type = 'part' ORDER BY display_order LIMIT 1)",
            "通常の十進数表記",
        ),
        (
            "UPDATE monthly_conditions SET regular_hours_min = '1' "
            "WHERE employment_category_id = (SELECT employment_category_id FROM "
            "employment_categories WHERE condition_type = 'part' ORDER BY display_order LIMIT 1)",
            "正社員型の項目",
        ),
        (
            "UPDATE monthly_conditions SET part_method = 'invalid' "
            "WHERE employment_category_id = (SELECT employment_category_id FROM "
            "employment_categories WHERE condition_type = 'part' ORDER BY display_order LIMIT 1)",
            "パートの勤務方式",
        ),
        (
            "UPDATE monthly_conditions SET part_weekly_hours_limit = '-1' "
            "WHERE employment_category_id = (SELECT employment_category_id FROM "
            "employment_categories WHERE condition_type = 'part' ORDER BY display_order LIMIT 1)",
            "週間上限時間は 0 以上",
        ),
    ],
)
def test_candidate_integrity_rejects_invalid_monthly_values(
    master_database, statement: str, message: str
) -> None:
    connection, _service = master_database
    connection.execute("PRAGMA ignore_check_constraints = ON")
    connection.execute(statement)
    with pytest.raises(ValueError, match=message):
        integrity_module._validate_master_values(connection)


def test_candidate_integrity_rejects_missing_settings_categories_and_bad_ids(
    master_database,
) -> None:
    connection, _service = master_database
    connection.execute("DELETE FROM shift_settings")
    with pytest.raises(ValueError, match="シフト設定がありません"):
        integrity_module._validate_master_values(connection)

    connection.execute(
        "INSERT INTO shift_settings VALUES "
        "(1, 4, 6, NULL, 'weekly_one', NULL, '0.5', 10, 4, 3, 2, 1)"
    )
    part_category_id = connection.execute(
        "SELECT employment_category_id FROM employment_categories WHERE condition_type = 'part'"
    ).fetchone()[0]
    connection.execute(
        "DELETE FROM monthly_conditions WHERE employment_category_id = ?",
        (part_category_id,),
    )
    with pytest.raises(ValueError, match="月間条件が不正"):
        integrity_module._validate_seeded_data(connection)
    connection.execute(
        """
        INSERT INTO monthly_conditions (
            monthly_condition_id, employment_category_id, shift_target_id,
            days_off_source, hours_target_source, condition_strength,
            public_work_auto_assignment, part_method
        ) VALUES (?, ?, NULL, 'calendar', 'calendar', 'preferred', 0, 'regular')
        """,
        (str(uuid.uuid4()), part_category_id),
    )
    connection.execute(
        "DELETE FROM monthly_conditions WHERE employment_category_id = ?",
        (part_category_id,),
    )
    connection.execute(
        "DELETE FROM employment_categories WHERE employment_category_id = ?",
        (part_category_id,),
    )
    with pytest.raises(ValueError, match="雇用区分が不足"):
        integrity_module._validate_seeded_data(connection)


def test_candidate_integrity_checks_attribute_identifiers(master_database) -> None:
    connection, _service = master_database
    connection.execute(
        "INSERT INTO attributes VALUES (?, 'label', '試験', 0, 1)",
        (str(uuid.uuid4()),),
    )
    connection.execute("UPDATE attributes SET attribute_id = 'invalid'")
    with pytest.raises(ValueError, match="UUID"):
        integrity_module._validate_seeded_data(connection)


def test_candidate_integrity_accepts_valid_monthly_ranges(master_database) -> None:
    connection, _service = master_database
    connection.execute(
        """
        UPDATE monthly_conditions SET
            regular_hours_range_enabled = 1, regular_hours_min = '100',
            regular_hours_max = '180', regular_days_range_enabled = 1,
            regular_days_min = 10, regular_days_max = 20
        WHERE employment_category_id = (
            SELECT employment_category_id FROM employment_categories
            WHERE condition_type = 'regular' ORDER BY display_order LIMIT 1
        )
        """
    )
    connection.execute(
        """
        UPDATE monthly_conditions SET
            part_method = 'regular', public_work_auto_assignment = 0,
            part_monthly_hours_limit = '120',
            part_weekly_hours_limit = '30'
        WHERE employment_category_id = (
            SELECT employment_category_id FROM employment_categories
            WHERE condition_type = 'part' ORDER BY display_order LIMIT 1
        )
        """
    )
    integrity_module._validate_master_values(connection)


@pytest.mark.parametrize(
    ("value", "message"),
    [(None, "ありません"), ("2027-1-01", "正しい YYYY-MM-DD")],
)
def test_candidate_integrity_validates_iso_date_values(value, message) -> None:
    with pytest.raises(ValueError, match=message):
        integrity_module._validate_iso_date(value, "試験日")


def test_candidate_integrity_rejects_monthly_condition_without_category(master_database) -> None:
    connection, _service = master_database
    connection.execute("PRAGMA foreign_keys = OFF")
    connection.execute(
        "UPDATE monthly_conditions SET employment_category_id = ? "
        "WHERE employment_category_id = (SELECT employment_category_id FROM "
        "employment_categories WHERE condition_type = 'regular' ORDER BY display_order LIMIT 1)",
        (str(uuid.uuid4()),),
    )
    with pytest.raises(ValueError, match="存在しない雇用区分"):
        integrity_module._validate_master_values(connection)


def test_shift_type_dialog_creates_edits_and_logically_deactivates(qtbot, master_database) -> None:
    _connection, service = master_database
    page = ShiftTypesPage(service)
    qtbot.addWidget(page)
    default_holiday = next(item for item in service.list_shift_types() if item.is_default_holiday)
    with pytest.raises(ValueError, match="自動生成の割当対象から外せません"):
        service.save_shift_type(replace(default_holiday, auto_assignable=False))

    def complete_break_dialog() -> None:
        dialog = QApplication.activeModalWidget()
        assert isinstance(dialog, _ShiftTypeBreakDialog)
        dialog.start_time.setText("22:15")
        dialog.end_time.setText("22:45")
        next(
            button for button in dialog.findChildren(QPushButton) if button.text() == "保存"
        ).click()

    def complete_shift_type_dialog() -> None:
        dialog = QApplication.activeModalWidget()
        assert isinstance(dialog, _ShiftTypeDialog)
        dialog.name.setText("UI 深夜勤務")
        dialog.abbreviation.setText("深")
        dialog.start_time.setText("21:00")
        dialog.end_time.setText("03:00")
        dialog.ends_next_day.setChecked(True)
        dialog.credited_start.setText("4")
        dialog.credited_next_day.setText("2")
        dialog.counts_for_staffing.setChecked(True)
        dialog.auto_assignable.setChecked(False)
        dialog.paid_leave_half_units.setCurrentIndex(dialog.paid_leave_half_units.findData(1))
        QTimer.singleShot(0, complete_break_dialog)
        dialog.add_break_button.click()
        next(
            button for button in dialog.findChildren(QPushButton) if button.text() == "保存"
        ).click()

    QTimer.singleShot(0, complete_shift_type_dialog)
    page.add_button.click()
    created = next(item for item in service.list_shift_types() if item.name == "UI 深夜勤務")
    assert len(created.breaks) == 1
    assert created.breaks[0].start_time == "22:15"
    assert not created.auto_assignable
    assert created.paid_leave_half_units == 1

    row = next(
        index
        for index in range(page.table.rowCount())
        if _table_item(page.table, index, 0).data(Qt.ItemDataRole.UserRole) == created.shift_type_id
    )
    page.table.selectRow(row)

    def complete_edit_dialog() -> None:
        dialog = QApplication.activeModalWidget()
        assert isinstance(dialog, _ShiftTypeDialog)
        dialog.name.setText("UI 深夜勤務・更新")
        dialog.auto_assignable.setChecked(True)
        dialog.paid_leave_half_units.setCurrentIndex(dialog.paid_leave_half_units.findData(2))
        next(
            button for button in dialog.findChildren(QPushButton) if button.text() == "保存"
        ).click()

    QTimer.singleShot(0, complete_edit_dialog)
    page.edit_button.click()
    updated = next(item for item in service.list_shift_types() if item.name == "UI 深夜勤務・更新")
    assert updated.auto_assignable
    assert updated.paid_leave_half_units == 2
    page.toggle_button.click()
    updated = next(item for item in service.list_shift_types() if item.name == "UI 深夜勤務・更新")
    assert not updated.is_active
    page.toggle_button.click()
    assert next(
        item for item in service.list_shift_types() if item.name == "UI 深夜勤務・更新"
    ).is_active


def test_master_pages_edit_settings_and_add_category(qtbot, master_database) -> None:
    connection, service = master_database
    settings_page = ShiftSettingsPage(service)
    qtbot.addWidget(settings_page)
    assert settings_page.accounting_method.isEnabled()
    settings_page.week_start_day.setCurrentIndex(0)
    assert settings_page.has_unsaved_changes()
    settings_page.save_button.click()
    assert not settings_page.has_unsaved_changes()
    assert service.get_settings().week_start_day == 0
    month_id = str(uuid.uuid4())
    connection.execute(
        "INSERT INTO shift_months VALUES (?, '2027-01', 'preparing', '{}', 1, ?, "
        "'時刻', '時刻', '時刻', NULL, NULL)",
        (month_id, "a" * 64),
    )
    settings_page.reload()
    assert not settings_page.accounting_method.isEnabled()
    assert "対象月があるため" in settings_page.accounting_method_notice.text()
    connection.execute("DELETE FROM shift_months WHERE shift_month_id = ?", (month_id,))
    settings_page.reload()
    assert settings_page.accounting_method.isEnabled()

    page = EmploymentAndAttributesPage(service)
    qtbot.addWidget(page)
    assert page.category_table.rowCount() == 2

    def complete_category_dialog() -> None:
        dialog = QApplication.activeModalWidget()
        assert isinstance(dialog, QDialog)
        line_edits = dialog.findChildren(QLineEdit)
        assert line_edits
        line_edits[0].setText("UI 追加区分")
        next(
            button for button in dialog.findChildren(QPushButton) if button.text() == "保存"
        ).click()

    QTimer.singleShot(0, complete_category_dialog)
    page.add_category_button.click()
    assert page.category_table.rowCount() == 3
    assert any(item.name == "UI 追加区分" for item in service.list_employment_categories())

    category_row = None
    for row in range(page.category_table.rowCount()):
        item = page.category_table.item(row, 0)
        if item is not None and item.text() == "UI 追加区分":
            category_row = row
            break
    assert category_row is not None
    page.category_table.selectRow(category_row)

    def complete_conditions_dialog() -> None:
        dialog = QApplication.activeModalWidget()
        assert isinstance(dialog, QDialog)
        checkboxes = dialog.findChildren(QCheckBox)
        line_edits = dialog.findChildren(QLineEdit)
        assert checkboxes and len(line_edits) >= 2
        checkboxes[0].setChecked(True)
        line_edits[0].setText("120")
        line_edits[1].setText("180")
        next(
            button for button in dialog.findChildren(QPushButton) if button.text() == "保存"
        ).click()

    QTimer.singleShot(0, complete_conditions_dialog)
    page.edit_conditions_button.click()
    category = next(
        item for item in service.list_employment_categories() if item.name == "UI 追加区分"
    )
    values = service.get_monthly_conditions(category.employment_category_id)
    assert values.regular_hours_min == "120"
    assert values.regular_hours_max == "180"


def test_target_page_refresh_preserves_open_dialog_input(qtbot, master_database) -> None:
    connection, _ = master_database
    staff_id = str(uuid.uuid4())
    common = _CommonSettings((CommonStaff(staff_id, "担当者・初期", True),))
    service = ShiftService(common, SQLiteShiftMasterRepository(connection))
    page = ShiftTargetsPage(service)
    qtbot.addWidget(page)

    def complete_target_dialog() -> None:
        dialog = QApplication.activeModalWidget()
        assert isinstance(dialog, _ShiftTargetDialog)
        dialog.start_date.setText("2027-04-01")
        dialog.monthly_choices["monthly_public_work_limit_mode"].setCurrentIndex(
            dialog.monthly_choices["monthly_public_work_limit_mode"].findData("unlimited")
        )
        common.staff = (CommonStaff(staff_id, "担当者・更新", True),)
        page.reload()
        assert dialog.start_date.text() == "2027-04-01"
        assert "担当者・更新" in dialog.staff_status.text()
        next(
            button for button in dialog.findChildren(QPushButton) if button.text() == "保存"
        ).click()

    QTimer.singleShot(0, complete_target_dialog)
    page.add_button.click()
    targets = service.list_shift_targets()
    assert len(targets) == 1
    assert targets[0].staff_name_snapshot == "担当者・更新"
    assert targets[0].current_staff_name == "担当者・更新"
    assert targets[0].employment_start_date == "2027-04-01"
    assert (
        service.get_target_monthly_overrides(
            targets[0].shift_target_id
        ).monthly_public_work_limit_mode
        == "unlimited"
    )

    common.staff = (CommonStaff(staff_id, "担当者・更新", False),)
    page.reload()
    assert _table_item(page.table, 0, 4).text() == "担当者が無効"
    page.table.selectRow(0)
    page.toggle_button.click()
    assert not service.list_shift_targets()[0].is_active
    page.toggle_button.click()
    assert service.list_shift_targets()[0].is_active
