from __future__ import annotations

import uuid
from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QCheckBox, QDialog, QLineEdit, QPushButton

from shift_mini.core.common_settings import CommonStaff
from shift_mini.core.errors import ShiftConflictError
from shift_mini.core.master_contracts import MonthlyConditions
from shift_mini.core.service import ShiftService
from shift_mini.db import integrity as integrity_module
from shift_mini.db.integrity import validate_database
from shift_mini.db.migrations import open_database
from shift_mini.db.repositories import SQLiteShiftMasterRepository
from shift_mini.ui.master_pages import EmploymentAndAttributesPage, ShiftSettingsPage


class _CommonSettings:
    def list_staff(self, *, include_inactive: bool = False) -> tuple[CommonStaff, ...]:
        del include_inactive
        return ()

    def get_timezone(self) -> str:
        return "Asia/Tokyo"


@pytest.fixture
def master_database(tmp_path: Path):
    connection = open_database(tmp_path / "shift.db")
    service = ShiftService(_CommonSettings(), SQLiteShiftMasterRepository(connection))
    try:
        yield connection, service
    finally:
        connection.close()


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


def test_master_pages_edit_settings_and_add_category(qtbot, master_database) -> None:
    _connection, service = master_database
    settings_page = ShiftSettingsPage(service)
    qtbot.addWidget(settings_page)
    settings_page.week_start_day.setCurrentIndex(0)
    assert settings_page.has_unsaved_changes()
    settings_page.save_button.click()
    assert not settings_page.has_unsaved_changes()
    assert service.get_settings().week_start_day == 0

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
