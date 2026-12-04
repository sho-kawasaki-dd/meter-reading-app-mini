from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from PySide6.QtCore import QDate, QItemSelectionModel, Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QLineEdit,
    QMessageBox,
    QScrollArea,
    QTableWidget,
    QWidget,
)
from pytestqt.qtbot import QtBot

from meter_reading_mini.app_context import AppContext, create_app_context
from meter_reading_mini.core.aggregation_contracts import (
    AggregationBaselineSource,
    AggregationCode,
    AggregationCycleGroup,
    AggregationFormulaCreateInput,
    AggregationFormulaTerm,
    AggregationFormulaVersionInput,
)
from meter_reading_mini.core.contract_models import (
    CalculationMethod,
    Category,
    Purpose,
    ReadingCycle,
    ReadingSession,
    ResultStatus,
    ValueSchema,
)
from meter_reading_mini.core.meter_reading_sync_repositories import (
    DailySchedule,
    ManualReadingInput,
    MeasurementDefinitionCreateRequest,
    MeasurementDefinitionRecord,
    MeterMasterCreateInput,
    MeterMasterRecord,
    ScheduleItem,
    StaffRecord,
)
from meter_reading_mini.db.connection import transaction
from meter_reading_mini.db.repositories import SQLiteRepository
from meter_reading_mini.ui.dialogs.master_dialog import MasterDialog
from meter_reading_mini.ui.dialogs.settings_dialog import SettingsDialog
from meter_reading_mini.ui.display_settings import DisplaySettings, apply_display_settings
from meter_reading_mini.ui.main_window import MainWindow
from meter_reading_mini.ui.staff_selection_memory import StaffSelectionMemory
from meter_reading_mini.ui.widgets.aggregation_formula_page import AggregationFormulaPage
from meter_reading_mini.ui.widgets.monthly_reading_date_page import MonthlyReadingDateDialog

from .conftest import TEST_STAFF_ID, TestStaffRepository, build_test_staff_repository
from .reading_service_helpers import (
    DEFINITION_ID,
    LOCATION_ID,
    METER_ID,
    STAFF_ID,
    build_services,
    create_plan,
)
from .test_assignment_calculation_settings import _setup_replacement
from .test_monthly_reading_dates import _create_monthly_definition


@dataclass
class MasterData:
    connection: sqlite3.Connection
    repository: SQLiteRepository
    staff_repository: TestStaffRepository
    services: AppContext
    dialog: MasterDialog
    messages: list[str]


@pytest.fixture
def master_data(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    fixed_clock: datetime,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[MasterData]:
    connection, repository = file_database_repository
    staff_repository = build_test_staff_repository()
    build_services(connection, repository, staff_repository=staff_repository)
    services = create_app_context(
        connection, clock=lambda: fixed_clock, staff_repository=staff_repository
    )
    messages: list[str] = []
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(QMessageBox, "warning", lambda parent, title, text: messages.append(text))
    monkeypatch.setattr(QMessageBox, "critical", lambda parent, title, text: messages.append(text))
    dialog = MasterDialog(services, StaffSelectionMemory())
    qtbot.addWidget(dialog)
    dialog.show()
    yield MasterData(connection, repository, staff_repository, services, dialog, messages)
    monkeypatch.setattr(QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Yes)
    dialog.close()


def _select_row(table: QTableWidget, key: str) -> None:
    for row in range(table.rowCount()):
        item = table.item(row, 0)
        if item is not None and item.data(Qt.ItemDataRole.UserRole) == key:
            table.selectRow(row)
            return
    pytest.fail(f"一覧に {key} がありません")


def _meter(data: MasterData, meter_id: str) -> MeterMasterRecord:
    record = data.services.meter_master.get_meter(meter_id)
    assert record is not None
    return record


def _staff(data: MasterData, staff_id: str) -> StaffRecord:
    record = data.services.staff.get_staff(staff_id)
    assert record is not None
    return record


def _definition(data: MasterData, definition_id: str) -> MeasurementDefinitionRecord:
    record = data.services.measurement_definitions.get_measurement_definition(definition_id)
    assert record is not None
    return record


def test_meter_creation_location_rename_and_active_states(master_data: MasterData) -> None:
    page = master_data.dialog.meter_page
    page.name_edit.setText("新規メーター A")
    page.new_location_edit.setText("新しい場所")
    page.save_button.click()
    first = next(
        meter
        for meter in master_data.services.meter_master.list_meters()
        if meter.meter_name == "新規メーター A"
    )
    assert not page.location_combo.isEnabled()
    assert not page.new_location_edit.isEnabled()

    page.new_button.click()
    page.location_combo.setCurrentIndex(page.location_combo.findData(first.location_id))
    page.name_edit.setText("新規メーター B")
    page.save_button.click()
    second = next(
        meter
        for meter in master_data.services.meter_master.list_meters()
        if meter.meter_name == "新規メーター B"
    )
    page.active_button.click()
    assert not _meter(master_data, second.meter_id).is_active

    page.rename_location_combo.setCurrentIndex(
        page.rename_location_combo.findData(first.location_id)
    )
    page.rename_name_combo.setEditText("統一した場所")
    page.rename_button.click()
    assert _meter(master_data, first.meter_id).location_name == "統一した場所"
    assert _meter(master_data, second.meter_id).location_name == "統一した場所"

    page.show_inactive.setChecked(True)
    _select_row(page.table, second.meter_id)
    page.active_button.click()
    assert _meter(master_data, second.meter_id).is_active
    _select_row(page.table, METER_ID)
    page.active_button.click()
    assert "使用中" in master_data.messages[-1]
    assert _meter(master_data, METER_ID).is_active


def test_conflicting_location_candidates_must_be_unified(master_data: MasterData) -> None:
    page = master_data.dialog.meter_page
    page.location_combo.setCurrentIndex(page.location_combo.findData(LOCATION_ID))
    page.name_edit.setText("同じ場所の別メーター")
    page.save_button.click()
    other = next(
        meter
        for meter in master_data.services.meter_master.list_meters()
        if meter.meter_name == "同じ場所の別メーター"
    )
    master_data.connection.execute(
        "UPDATE physical_meters SET location_name = '旧名称' WHERE meter_id = ?",
        (other.meter_id,),
    )
    page.reload()
    page.new_button.click()
    page.location_combo.setCurrentIndex(page.location_combo.findData(LOCATION_ID))
    assert "旧名称" in page.location_help.text()
    assert "試験場所" in page.location_help.text()
    page.name_edit.setText("拒否される登録")
    page.save_button.click()
    assert "場所名が不一致" in master_data.messages[-1]
    assert all(
        meter.meter_name != "拒否される登録"
        for meter in master_data.services.meter_master.list_meters()
    )

    page.rename_location_combo.setCurrentIndex(page.rename_location_combo.findData(LOCATION_ID))
    candidates = [page.rename_name_combo.itemText(i) for i in range(page.rename_name_combo.count())]
    assert set(candidates) == {"旧名称", "試験場所"}
    page.rename_name_combo.setEditText("統一名称")
    page.rename_button.click()
    assert _meter(master_data, other.meter_id).location_name == "統一名称"
    assert _meter(master_data, METER_ID).location_name == "統一名称"


def test_staff_page_only_reads_common_staff(master_data: MasterData) -> None:
    page = master_data.dialog.staff_page
    assert page.table.rowCount() == 1
    name = page.table.item(0, 0)
    staff_id = page.table.item(0, 2)
    assert name is not None and name.text() == "試験担当"
    assert staff_id is not None and staff_id.text() == TEST_STAFF_ID
    assert not hasattr(page, "save_button")
    assert master_data.dialog.correction_page.staff_combo.findData(TEST_STAFF_ID) >= 0


def test_monthly_reading_date_tab_register_preview_and_history(
    master_data: MasterData, qtbot: QtBot
) -> None:
    with transaction(master_data.connection):
        master_data.repository.create_measurement_definition(
            MeasurementDefinitionCreateRequest(
                measurement_definition_id="monthly-ui-definition",
                location_id=LOCATION_ID,
                display_name="月別UI測定",
                category=Category.WATER,
                unit="m3",
                value_schema=ValueSchema.DECIMAL_STRING,
                multiplier=Decimal("1"),
                decimal_places=2,
                warning_threshold=None,
                rollover_value=None,
                calculation_method=CalculationMethod.DELTA,
                reading_cycle=ReadingCycle.MONTHLY,
                purpose=Purpose.OPERATIONAL,
                generation_start_date=date(2026, 2, 1),
                initial_schedule_json=(
                    '{"selector_type":"day_of_month","day_of_month":10,'
                    '"reading_session":"08:00","day_offset":0}'
                ),
                initial_meter_id=METER_ID,
            )
        )

    page = master_data.dialog.monthly_reading_date_page
    page.month_edit.setDate(QDate(2026, 3, 1))
    page.reload()
    _select_row(page.table, "monthly-ui-definition")

    assert page.register_button.isEnabled()
    assert page.cancel_button.isEnabled()

    dialog = MonthlyReadingDateDialog(
        master_data.services,
        master_data.dialog._staff_memory,
        "2026-03",
        ("monthly-ui-definition",),
        parent=page,
    )
    qtbot.addWidget(dialog)
    dialog.staff_combo.setCurrentIndex(dialog.staff_combo.findData(TEST_STAFF_ID))
    dialog.reading_date_edit.setDate(QDate(2026, 3, 18))
    dialog._preview_request()
    assert dialog.preview_text.toPlainText()
    assert dialog.apply_button.isEnabled()
    dialog._apply()

    history = master_data.services.monthly_reading_dates.list_history(
        "monthly-ui-definition", "2026-03"
    )
    assert len(history) == 1
    assert history[0].reading_date == date(2026, 3, 18)


def test_monthly_page_month_selection_inactive_and_history(
    master_data: MasterData, qtbot: QtBot
) -> None:
    for definition_id in ("b", "a"):
        _create_monthly_definition(
            master_data.connection, master_data.repository, definition_id=definition_id
        )
    _create_monthly_definition(
        master_data.connection,
        master_data.repository,
        definition_id="odd",
        cycle=ReadingCycle.EVERY_TWO_MONTHS,
        schedule_json=(
            '{"selector_type":"day_of_month","month_parity":"odd","day_of_month":10,'
            '"reading_session":"08:00","day_offset":0}'
        ),
    )
    page = master_data.dialog.monthly_reading_date_page
    assert master_data.dialog.tabs.tabText(2) == "月別検針日"
    assert page.target_month() == "2026-03"
    page.reload()
    keys = []
    for row in range(page.table.rowCount()):
        item = page.table.item(row, 0)
        assert item is not None
        keys.append(item.data(Qt.ItemDataRole.UserRole))
    assert keys == ["a", "b", "odd"]
    page.month_edit.setDate(QDate(2026, 4, 1))
    _select_row(page.table, "odd")
    item = page.table.item(2, 8)
    assert item is not None and item.text() == "対象外"

    page.month_edit.setDate(QDate(2035, 3, 1))
    _select_row(page.table, "a")
    assert page.register_button.isEnabled()
    assert page.history_text.toPlainText() == "履歴はありません。"
    page.table.selectionModel().select(
        page.table.model().index(1, 0),
        QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows,
    )
    assert page.history_text.toPlainText() == "1 件選択すると履歴を表示します"
    page.month_edit.setDate(QDate(9999, 12, 1))
    assert page.target_month() == "9999-12"
    assert not master_data.messages
    page.month_edit.setDate(QDate(2026, 1, 1))
    _select_row(page.table, "a")
    assert not page.register_button.isEnabled()
    assert not page.cancel_button.isEnabled()
    page.month_edit.setDate(QDate(2026, 2, 1))
    _select_row(page.table, "a")
    assert page.register_button.isEnabled()

    registration = MonthlyReadingDateDialog(
        master_data.services, master_data.dialog._staff_memory, "2026-03", ("a",)
    )
    qtbot.addWidget(registration)
    registration.staff_combo.setCurrentIndex(registration.staff_combo.findData(TEST_STAFF_ID))
    registration.reading_date_edit.setDate(QDate(2026, 3, 18))
    registration._preview_request()
    registration._apply()
    master_data.connection.execute(
        "UPDATE measurement_definitions SET is_active = 0 WHERE measurement_definition_id = ?",
        ("a",),
    )
    page.reload()
    assert page.table.rowCount() == 2
    page.include_inactive.setChecked(True)
    page.month_edit.setDate(QDate(2026, 3, 1))
    _select_row(page.table, "a")
    assert not page.register_button.isEnabled()
    assert page.cancel_button.isEnabled()
    cancellation = MonthlyReadingDateDialog(
        master_data.services,
        master_data.dialog._staff_memory,
        "2026-03",
        ("a",),
        cancel=True,
    )
    qtbot.addWidget(cancellation)
    cancellation._preview_request()
    assert cancellation.apply_button.isEnabled()
    cancellation._apply()
    history = master_data.services.monthly_reading_dates.list_history("a", "2026-03")
    assert history[-1].reading_date is None


def test_monthly_dialog_batch_preview_noop_rejection_and_memory(
    master_data: MasterData, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    for definition_id in ("a", "b"):
        _create_monthly_definition(
            master_data.connection, master_data.repository, definition_id=definition_id
        )
    memory = master_data.dialog._staff_memory
    service = master_data.services.monthly_reading_dates

    def make_dialog(ids: tuple[str, ...], *, cancel: bool = False) -> MonthlyReadingDateDialog:
        dialog = MonthlyReadingDateDialog(
            master_data.services, memory, "2026-03", ids, cancel=cancel
        )
        qtbot.addWidget(dialog)
        return dialog

    first = make_dialog(("a",))
    first.staff_combo.setCurrentIndex(first.staff_combo.findData(TEST_STAFF_ID))
    first.reading_date_edit.setDate(QDate(2026, 3, 18))
    first._preview_request()
    first._apply()
    page = master_data.dialog.monthly_reading_date_page
    page.month_edit.setDate(QDate(2026, 3, 1))
    page.reload()
    _select_row(page.table, "a")
    page.table.selectionModel().select(
        page.table.model().index(1, 0),
        QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows,
    )

    def execute_batch(batch: MonthlyReadingDateDialog) -> int:
        assert batch.staff_combo.currentData() == TEST_STAFF_ID
        batch.reading_date_edit.setDate(QDate(2026, 3, 18))
        batch._preview_request()
        assert "変更なし" in batch.preview_text.toPlainText()
        assert "変更あり" in batch.preview_text.toPlainText()
        assert batch.apply_button.isEnabled()
        batch.reason_edit.setText("変更")
        assert not batch.apply_button.isEnabled()
        assert not batch.preview_text.toPlainText()
        batch._preview_request()
        batch._apply()
        return int(batch.result())

    monkeypatch.setattr(MonthlyReadingDateDialog, "exec", execute_batch)
    page.register_button.click()
    assert len(service.list_history("a", "2026-03")) == 1
    assert len(service.list_history("b", "2026-03")) == 1

    cancel_one = make_dialog(("a",), cancel=True)
    cancel_one._preview_request()
    cancel_one._apply()
    page.reload()
    _select_row(page.table, "a")
    page.table.selectionModel().select(
        page.table.model().index(1, 0),
        QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows,
    )

    def execute_cancel(batch: MonthlyReadingDateDialog) -> int:
        batch._preview_request()
        assert "変更なし" in batch.preview_text.toPlainText()
        assert batch.apply_button.isEnabled()
        batch._apply()
        return int(batch.result())

    monkeypatch.setattr(MonthlyReadingDateDialog, "exec", execute_cancel)
    page.cancel_button.click()
    empty_cancel = make_dialog(("a", "b"), cancel=True)
    empty_cancel._preview_request()
    assert not empty_cancel.apply_button.isEnabled()

    rejected = make_dialog(("a", "missing"))
    rejected.reason_edit.setText("   ")
    rejected._preview_request()
    assert "拒否" in rejected.preview_text.toPlainText()
    assert "空白" in rejected.preview_text.toPlainText()
    assert not rejected.apply_button.isEnabled()
    assert len(service.list_history("a", "2026-03")) == 2


def test_monthly_page_reload_and_errors(
    master_data: MasterData, monkeypatch: pytest.MonkeyPatch, qtbot: QtBot, tmp_path: Path
) -> None:
    _create_monthly_definition(master_data.connection, master_data.repository, definition_id="a")
    page = master_data.dialog.monthly_reading_date_page
    page.reload()
    calls: list[str] = []
    original = page.reload

    def reload_page() -> None:
        calls.append("reload")
        original()

    monkeypatch.setattr(page, "reload", reload_page)
    master_data.dialog.meter_page.saved.emit()
    master_data.dialog.definition_page.saved.emit()
    master_data.dialog.staff_page.saved.emit()
    master_data.dialog.tabs.setCurrentWidget(master_data.dialog.monthly_reading_date_tab)
    assert len(calls) == 4
    window = MainWindow(master_data.services, display_settings_path=tmp_path / "settings.json")
    qtbot.addWidget(window)
    master_data.dialog.setParent(window)
    window.reload_common_settings()
    assert len(calls) == 5

    def fail_history(*_args: object) -> None:
        raise RuntimeError("test")

    monkeypatch.setattr(master_data.services.monthly_reading_dates, "list_history", fail_history)
    _select_row(page.table, "a")
    assert "予期しないエラー" in master_data.messages[-1]


def test_monthly_page_saved_updates_main_planned_readings(
    master_data: MasterData, monkeypatch: pytest.MonkeyPatch, qtbot: QtBot, tmp_path: Path
) -> None:
    _create_monthly_definition(master_data.connection, master_data.repository, definition_id="a")
    page = master_data.dialog.monthly_reading_date_page
    page.month_edit.setDate(QDate(2026, 2, 1))
    _select_row(page.table, "a")
    window = MainWindow(master_data.services, display_settings_path=tmp_path / "settings.json")
    qtbot.addWidget(window)
    master_data.dialog.saved.connect(window.notify_dialog_saved)

    def execute(dialog: MonthlyReadingDateDialog) -> int:
        dialog.staff_combo.setCurrentIndex(dialog.staff_combo.findData(TEST_STAFF_ID))
        dialog.reading_date_edit.setDate(QDate(2026, 2, 4))
        dialog._preview_request()
        assert dialog.apply_button.isEnabled()
        dialog._apply()
        return int(dialog.result())

    monkeypatch.setattr(MonthlyReadingDateDialog, "exec", execute)
    page.register_button.click()
    assert master_data.connection.execute(
        "SELECT business_date, task_state FROM planned_readings "
        "WHERE measurement_definition_id = ?",
        ("a",),
    ).fetchall() == [("2026-02-04", "open")]
    assert any(reading.measurement_definition_id == "a" for reading in window._all_readings)
    _select_row(page.table, "a")
    assert "2026-02-04" in page.history_text.toPlainText()


def test_formula_reference_blocks_definition_change_with_visible_error(
    master_data: MasterData,
) -> None:
    master_data.services.aggregation_formulas.create_formula(
        AggregationFormulaCreateInput(
            display_name="集計式",
            unit="m3",
            category=Category.WATER,
            cycle_group=AggregationCycleGroup.DAILY,
            purpose=Purpose.OPERATIONAL,
            decimal_places=2,
            initial_version=AggregationFormulaVersionInput(
                effective_from_date=date(2026, 2, 1),
                is_active=True,
                terms=(AggregationFormulaTerm(DEFINITION_ID, Decimal("1"), 0),),
            ),
        )
    )
    page = master_data.dialog.definition_page
    _select_row(page.table, DEFINITION_ID)
    page.unit_edit.setText("L")
    page.save_button.click()
    assert "集計式の履歴に参照" in master_data.messages[-1]
    assert "新しい測定定義" in master_data.messages[-1]
    assert _definition(master_data, DEFINITION_ID).unit == "m3"
    assert page.unit_edit.text() == "L"


def test_definition_create_backfill_edit_precision_and_reactivation(
    master_data: MasterData, qtbot: QtBot, tmp_path: Path
) -> None:
    window = MainWindow(master_data.services, display_settings_path=tmp_path / "ui_settings.json")
    qtbot.addWidget(window)
    master_data.dialog.saved.connect(window.notify_dialog_saved)
    page = master_data.dialog.definition_page
    assert page.start_date_edit.date() == QDate(2026, 2, 4)
    page.location_combo.setCurrentIndex(page.location_combo.findData(LOCATION_ID))
    page.meter_combo.setCurrentIndex(page.meter_combo.findData(METER_ID))
    page.name_edit.setText("過去からの測定")
    page.unit_edit.setText("m3")
    page.multiplier_edit.setText("1.25")
    page.rollover_edit.setText("1000.25")
    page.warning_edit.setText("0.50")
    page.places_combo.setCurrentIndex(page.places_combo.findData("2"))
    page.start_date_edit.setDate(QDate(2026, 2, 2))
    page.save_button.click()

    definition = next(
        item
        for item in master_data.services.measurement_definitions.list_measurement_definitions()
        if item.display_name == "過去からの測定"
    )
    assert definition.multiplier == Decimal("1.25")
    assert definition.rollover_value == Decimal("1000.25")
    assert definition.warning_threshold == Decimal("0.50")
    assignments = master_data.services.assignment_calculation_settings.list_assignments(
        definition.measurement_definition_id
    )
    assert len(assignments) == 1
    assert assignments[0].meter_id == METER_ID
    assert assignments[0].multiplier == Decimal("1.25")
    assert assignments[0].rollover_value == Decimal("1000.25")
    assert master_data.connection.execute(
        "SELECT business_date, task_state FROM planned_readings "
        "WHERE measurement_definition_id = ? ORDER BY business_date",
        (definition.measurement_definition_id,),
    ).fetchall() == [
        ("2026-02-02", "auto_closed"),
        ("2026-02-03", "auto_closed"),
        ("2026-02-04", "open"),
    ]
    assert not page.location_combo.isEnabled()
    assert not page.meter_combo.isEnabled()
    assert not page.cycle_combo.isEnabled()
    assert not page.value_combo.isEnabled()
    assert not page.method_combo.isEnabled()
    assert page.multiplier_edit.isReadOnly()
    assert page.rollover_edit.isReadOnly()
    assert "過去の読値・使用量は変更されず" in page.precision_notice.text()

    page.places_combo.setCurrentIndex(page.places_combo.findData("1"))
    page.save_button.click()
    assert "ロールオーバー値を表せない" in master_data.messages[-1]
    assert _definition(master_data, definition.measurement_definition_id).decimal_places == 2
    page.places_combo.setCurrentIndex(page.places_combo.findData("3"))
    page.warning_edit.setText("0.75")
    page.save_button.click()
    assert _definition(
        master_data, definition.measurement_definition_id
    ).warning_threshold == Decimal("0.75")

    page.active_button.click()
    assert not _definition(master_data, definition.measurement_definition_id).is_active
    page.show_inactive.setChecked(True)
    _select_row(page.table, definition.measurement_definition_id)
    page.active_button.click()
    assert _definition(master_data, definition.measurement_definition_id).is_active


def test_definition_activation_confirms_effects_and_respects_cancellation(
    master_data: MasterData, monkeypatch: pytest.MonkeyPatch
) -> None:
    page = master_data.dialog.definition_page
    _select_row(page.table, DEFINITION_ID)
    prompts: list[str] = []

    def decline(
        parent: QWidget, title: str, message: str, *args: object
    ) -> QMessageBox.StandardButton:
        prompts.append(message)
        return QMessageBox.StandardButton.No

    monkeypatch.setattr(QMessageBox, "question", decline)
    page.active_button.click()
    assert "今日以降の未消化枠" in prompts[-1]
    assert _definition(master_data, DEFINITION_ID).is_active

    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)
    page.active_button.click()
    assert not _definition(master_data, DEFINITION_ID).is_active
    page.show_inactive.setChecked(True)
    _select_row(page.table, DEFINITION_ID)
    monkeypatch.setattr(QMessageBox, "question", decline)
    page.active_button.click()
    assert "無効期間の枠は補完しません" in prompts[-1]
    assert not _definition(master_data, DEFINITION_ID).is_active


def test_definition_schedule_edit_and_reset_to_cycle_default(master_data: MasterData) -> None:
    panel = master_data.dialog.definition_page.schedule_panel
    panel.select_subject(DEFINITION_ID)
    editor = panel.editor
    editor.effective_date_edit.setDate(QDate(2026, 2, 6))
    editor.daily_table.cellWidget(0, 1).setProperty("text", "-1")
    panel.save_button.click()
    saved = master_data.services.measurement_schedules.get_schedule(
        DEFINITION_ID, ReadingCycle.DAILY_1X, date(2026, 2, 6)
    )
    assert isinstance(saved, DailySchedule)
    assert saved.reading_items[0].day_offset == -1
    assert "2026-02-06" in editor.history_text.toPlainText()
    panel.reset_button.click()
    history = master_data.services.measurement_schedules.list_schedule_history(DEFINITION_ID)
    assert any(
        item.effective_from_date == date(2026, 2, 6) and item.schedule_json is None
        for item in history
    )
    assert "周期既定" in editor.history_text.toPlainText()


def test_creation_schedule_and_initial_reading_are_saved_and_backfilled(
    master_data: MasterData,
) -> None:
    page = master_data.dialog.definition_page
    page.location_combo.setCurrentIndex(page.location_combo.findData(LOCATION_ID))
    page.meter_combo.setCurrentIndex(page.meter_combo.findData(METER_ID))
    page.name_edit.setText("時刻指定")
    page.unit_edit.setText("m3")
    page.start_date_edit.setDate(QDate(2026, 2, 2))
    page.initial_reading_edit.setText("12.50")
    page.creation_schedule_mode.setCurrentIndex(1)
    editor = page.creation_schedule_editor
    session = editor.daily_table.cellWidget(0, 0)
    assert isinstance(session, QComboBox)
    session.setCurrentIndex(session.findData("14:00"))
    editor.daily_table.cellWidget(0, 1).setProperty("text", "-1")
    page.save_button.click()

    definition = next(
        item
        for item in master_data.services.measurement_definitions.list_measurement_definitions()
        if item.display_name == "時刻指定"
    )
    definition_id = definition.measurement_definition_id
    expected = DailySchedule((ScheduleItem(ReadingSession.SESSION_1400, -1),))
    assert (
        master_data.services.measurement_schedules.get_schedule(
            definition_id, ReadingCycle.DAILY_1X, date(2026, 2, 2)
        )
        == expected
    )
    assert page.initial_reading_edit.text() == "12.50"
    assert master_data.repository.list_meter_assignments(definition_id)[
        0
    ].effective_from == datetime(2026, 1, 31, 15, tzinfo=UTC)
    assert page.schedule_panel.editor.schedule() == expected
    master_data.services.planned_reading_maintenance.refresh()
    assert master_data.connection.execute(
        "SELECT business_date, reading_session, task_state FROM planned_readings "
        "WHERE measurement_definition_id = ? ORDER BY business_date",
        (definition_id,),
    ).fetchall() == [
        ("2026-02-02", "14:00", "auto_closed"),
        ("2026-02-03", "14:00", "auto_closed"),
        ("2026-02-04", "14:00", "open"),
    ]
    first_id = master_data.connection.execute(
        "SELECT planned_reading_id FROM planned_readings "
        "WHERE measurement_definition_id = ? AND business_date = '2026-02-02'",
        (definition_id,),
    ).fetchone()[0]
    master_data.services.reading_writer.save_manual_reading(
        ManualReadingInput(
            first_id,
            ResultStatus.MEASURED,
            datetime(2026, 2, 1, 5, tzinfo=UTC),
            Decimal("15"),
            None,
        ),
        staff_id=STAFF_ID,
    )
    report = master_data.services.aggregation_reports.get_report(date(2026, 2, 2), date(2026, 2, 3))
    result = next(item for item in report.periods[0].results if item.target_id == definition_id)
    assert result.value == Decimal("2.50")
    assert AggregationCode.MISSING_NO_BASELINE not in result.missing_codes
    baseline = result.details[0].baseline
    assert baseline is not None
    assert baseline.source is AggregationBaselineSource.DEFINITION_INITIAL
    assert baseline.business_date == date(2026, 2, 1)


def test_creation_schedule_context_uses_default_history_and_confirms_discard(
    master_data: MasterData, monkeypatch: pytest.MonkeyPatch
) -> None:
    defaults = master_data.services.schedule_defaults
    later = DailySchedule((ScheduleItem(ReadingSession.SESSION_2200, 0),))
    defaults.save_schedule(ReadingCycle.DAILY_1X, later, effective_from_date=date(2026, 2, 6))
    page = master_data.dialog.definition_page
    page.start_date_edit.setDate(QDate(2026, 2, 7))
    assert page.creation_schedule_editor.schedule() == later
    page.creation_schedule_mode.setCurrentIndex(1)
    editor = page.creation_schedule_editor
    editor.daily_table.cellWidget(0, 1).setProperty("text", "2")
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.No)
    page.start_date_edit.setDate(QDate(2026, 2, 4))
    assert page.start_date_edit.date() == QDate(2026, 2, 7)
    page.cycle_combo.setCurrentIndex(page.cycle_combo.findData(ReadingCycle.WEEKLY.value))
    assert page.cycle_combo.currentData() == ReadingCycle.DAILY_1X.value
    assert editor.schedule() == DailySchedule((ScheduleItem(ReadingSession.SESSION_2200, 2),))
    page.creation_schedule_mode.setCurrentIndex(0)
    assert page.creation_schedule_mode.currentData() == "custom"
    assert editor.schedule() == DailySchedule((ScheduleItem(ReadingSession.SESSION_2200, 2),))
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)
    page.start_date_edit.setDate(QDate(2026, 2, 4))
    assert editor.schedule() == defaults.get_schedule(ReadingCycle.DAILY_1X, date(2026, 2, 4))
    page.cycle_combo.setCurrentIndex(page.cycle_combo.findData(ReadingCycle.WEEKLY.value))
    assert editor.schedule() == defaults.get_schedule(ReadingCycle.WEEKLY, date(2026, 2, 4))


def test_creation_offset_validation_uses_past_generation_date(master_data: MasterData) -> None:
    page = master_data.dialog.definition_page
    page.location_combo.setCurrentIndex(page.location_combo.findData(LOCATION_ID))
    page.meter_combo.setCurrentIndex(page.meter_combo.findData(METER_ID))
    page.name_edit.setText("日付範囲外")
    page.unit_edit.setText("m3")
    page.start_date_edit.setDate(QDate(1752, 9, 14))
    page.creation_schedule_mode.setCurrentIndex(1)
    page.creation_schedule_editor.daily_table.cellWidget(0, 1).setProperty("text", "-639797")
    page.save_button.click()
    assert "日付" in master_data.messages[-1] and "対応範囲外" in master_data.messages[-1]
    assert all(
        item.display_name != "日付範囲外"
        for item in master_data.services.measurement_definitions.list_measurement_definitions()
    )


def test_default_schedule_creation_tracks_later_default_changes(master_data: MasterData) -> None:
    page = master_data.dialog.definition_page
    page.location_combo.setCurrentIndex(page.location_combo.findData(LOCATION_ID))
    page.meter_combo.setCurrentIndex(page.meter_combo.findData(METER_ID))
    page.name_edit.setText("周期既定")
    page.unit_edit.setText("m3")
    page.save_button.click()
    definition = next(
        item
        for item in master_data.services.measurement_definitions.list_measurement_definitions()
        if item.display_name == "周期既定"
    )
    history = master_data.services.measurement_schedules.list_schedule_history(
        definition.measurement_definition_id
    )
    assert history[0].schedule_json is None
    changed = DailySchedule((ScheduleItem(ReadingSession.SESSION_2200),))
    master_data.services.schedule_defaults.save_schedule(
        ReadingCycle.DAILY_1X, changed, effective_from_date=date(2026, 2, 5)
    )
    assert (
        master_data.services.measurement_schedules.get_schedule(
            definition.measurement_definition_id, ReadingCycle.DAILY_1X, date(2026, 2, 5)
        )
        == changed
    )


def test_initial_reading_controls_and_independent_save(master_data: MasterData) -> None:
    page = master_data.dialog.definition_page
    page.initial_reading_edit.setText("17")
    page.method_combo.setCurrentIndex(page.method_combo.findData("raw_only"))
    assert not page.initial_reading_edit.isEnabled()
    page.method_combo.setCurrentIndex(page.method_combo.findData("delta"))
    page.value_combo.setCurrentIndex(page.value_combo.findData("power_factor_percent_phase"))
    assert not page.initial_reading_edit.isEnabled()
    page.value_combo.setCurrentIndex(page.value_combo.findData("decimal_string"))
    assert page.initial_reading_edit.isEnabled()
    assert page.initial_reading_edit.text() == "17"

    _select_row(page.table, DEFINITION_ID)
    assert page.initial_reading_edit.isEnabled()
    page.name_edit.setText("未保存の属性")
    page.initial_reading_edit.setText("12.34")
    page.save_button.click()
    assert "先に" in master_data.messages[-1]
    assert _definition(master_data, DEFINITION_ID).display_name != "未保存の属性"
    page.initial_reading_save_button.click()
    assert page.name_edit.text() == "未保存の属性"
    assignment = master_data.repository.list_meter_assignments(DEFINITION_ID)[0]
    assert assignment.initial_reading == Decimal("12.34")
    page.initial_reading_edit.setText("")
    page.initial_reading_save_button.click()
    assert master_data.repository.list_meter_assignments(DEFINITION_ID)[0].initial_reading is None

    page.initial_reading_edit.setText("1.234")
    page.initial_reading_save_button.click()
    assert master_data.messages[-1]
    assert page.initial_reading_edit.text() == "1.234"
    assert master_data.repository.list_meter_assignments(DEFINITION_ID)[0].initial_reading is None


def test_initial_reading_is_read_only_after_measured_result(master_data: MasterData) -> None:
    service = master_data.services.measurement_definitions
    service.set_initial_reading(DEFINITION_ID, Decimal("12"))
    at = datetime(2026, 2, 4, 3, 0, tzinfo=UTC)
    create_plan(master_data.repository, "initial-ui-slot", at)
    master_data.services.reading_writer.save_manual_reading(
        ManualReadingInput("initial-ui-slot", ResultStatus.MEASURED, at, Decimal("13"), None),
        staff_id=STAFF_ID,
    )
    page = master_data.dialog.definition_page
    _select_row(page.table, DEFINITION_ID)
    assert page.initial_reading_edit.text() == "12"
    assert not page.initial_reading_edit.isEnabled()
    assert not page.initial_reading_save_button.isEnabled()
    assert "実測後" in page.initial_reading_notice.text()


def test_initial_reading_save_rechecks_state_and_keeps_unsaved_value(
    master_data: MasterData,
) -> None:
    page = master_data.dialog.definition_page
    _select_row(page.table, DEFINITION_ID)
    page.initial_reading_edit.setText("12")
    master_data.connection.execute(
        "INSERT INTO assignment_review_flags "
        "SELECT measurement_definition_id, meter_id, effective_from, '確認', "
        "'2026-02-01 00:00:00' FROM meter_assignments WHERE measurement_definition_id = ?",
        (DEFINITION_ID,),
    )
    page.initial_reading_save_button.click()
    assert "確認待ち" in master_data.messages[-1]
    assert page.initial_reading_edit.text() == "12"
    assert master_data.repository.list_meter_assignments(DEFINITION_ID)[0].initial_reading is None
    page._load_selected()
    assert not page.initial_reading_edit.isEnabled()
    assert "確認待ち" in page.initial_reading_notice.text()


def test_unsaved_initial_reading_is_not_discarded_on_selection_or_close(
    master_data: MasterData, monkeypatch: pytest.MonkeyPatch
) -> None:
    page = master_data.dialog.definition_page
    _select_row(page.table, DEFINITION_ID)
    page.initial_reading_edit.setText("12")
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.No)
    page.new_button.click()
    assert page.initial_reading_edit.text() == "12"
    assert page.id_label.text() == DEFINITION_ID
    master_data.dialog.reject()
    assert master_data.dialog.isVisible()
    assert page.initial_reading_edit.text() == "12"


def test_initial_meter_is_required_and_only_active_meters_at_selected_location_are_offered(
    master_data: MasterData,
) -> None:
    other = master_data.services.meter_master.create_meter(
        MeterMasterCreateInput("別の場所のメーター", Category.WATER, new_location_name="別の場所")
    )
    inactive = master_data.services.meter_master.create_meter(
        MeterMasterCreateInput("無効メーター", Category.WATER, location_id=LOCATION_ID)
    )
    master_data.services.meter_master.deactivate_meter(inactive.meter_id)
    page = master_data.dialog.definition_page
    page.refresh_references()
    page.location_combo.setCurrentIndex(page.location_combo.findData(LOCATION_ID))
    assert page.meter_combo.findData(METER_ID) >= 0
    assert page.meter_combo.findData(other.meter_id) < 0
    assert page.meter_combo.findData(inactive.meter_id) < 0
    page.name_edit.setText("メーター未指定")
    page.unit_edit.setText("m3")
    page.save_button.click()
    assert "初期メーター" in master_data.messages[-1]
    definitions = master_data.services.measurement_definitions.list_measurement_definitions()
    assert all(definition.display_name != "メーター未指定" for definition in definitions)


def test_out_of_range_legacy_start_date_is_reported_without_changing_it(
    master_data: MasterData,
) -> None:
    master_data.connection.execute(
        "UPDATE measurement_definitions SET generation_start_date = '1700-01-01' "
        "WHERE measurement_definition_id = ?",
        (DEFINITION_ID,),
    )
    page = master_data.dialog.definition_page
    page.reload()
    _select_row(page.table, DEFINITION_ID)
    assert "表示できる範囲外" in master_data.messages[-1]
    assert _definition(master_data, DEFINITION_ID).generation_start_date == date(1700, 1, 1)


def test_last_staff_selection_is_shared_only_in_memory(
    master_data: MasterData, qtbot: QtBot
) -> None:
    memory = StaffSelectionMemory()
    first = MasterDialog(master_data.services, memory)
    qtbot.addWidget(first)
    first.correction_page.staff_combo.setCurrentIndex(
        first.correction_page.staff_combo.findData(STAFF_ID)
    )
    assert memory.staff_id == STAFF_ID
    second = MasterDialog(master_data.services, memory)
    qtbot.addWidget(second)
    assert second.correction_page.staff_combo.currentData() == STAFF_ID


def _correction_dialog(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    fixed_clock: datetime,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[sqlite3.Connection, AppContext, MasterDialog, str, list[str]]:
    connection, repository = file_database_repository
    _, _, successor = _setup_replacement(connection, repository)
    services = create_app_context(
        connection,
        clock=lambda: fixed_clock,
        staff_repository=build_test_staff_repository(),
    )
    messages: list[str] = []
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(QMessageBox, "warning", lambda parent, title, text: messages.append(text))
    monkeypatch.setattr(QMessageBox, "critical", lambda parent, title, text: messages.append(text))
    dialog = MasterDialog(services, StaffSelectionMemory())
    qtbot.addWidget(dialog)
    assignment = next(
        item
        for item in services.assignment_calculation_settings.list_assignments(DEFINITION_ID)
        if item.meter_id == METER_ID
    )
    page = dialog.correction_page
    page.select_assignment(DEFINITION_ID, METER_ID, assignment.effective_from)
    page.staff_combo.setCurrentIndex(page.staff_combo.findData(STAFF_ID))
    page.reason_edit.setText("倍率設定の訂正")
    return connection, services, dialog, successor, messages


def test_ui_correction_previews_and_preserves_other_period_and_audit(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    fixed_clock: datetime,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection, services, dialog, successor, _ = _correction_dialog(
        file_database_repository, fixed_clock, qtbot, monkeypatch
    )
    page = dialog.correction_page
    audit_before = connection.execute(
        "SELECT raw_reading, recorded_at, updated_by, signature, device_id, note "
        "FROM reading_transactions ORDER BY planned_reading_id"
    ).fetchall()
    page.multiplier_edit.setText("12")
    before_changes = connection.total_changes
    page.preview_button.click()
    assert connection.total_changes == before_changes
    assert page.apply_button.isEnabled()
    assert "200 → 240" in page.preview_text.toPlainText()

    page.rollover_edit.setText("50")
    assert not page.apply_button.isEnabled()
    assert not page.preview_text.toPlainText()
    page.preview_button.click()
    assert "検証エラー" in page.preview_text.toPlainText()
    assert not page.apply_button.isEnabled()
    assert connection.total_changes == before_changes

    page.rollover_edit.setText("1000")
    page.preview_button.click()
    page.apply_button.click()
    assignments = services.assignment_calculation_settings.list_assignments(DEFINITION_ID)
    assert {item.meter_id: item.multiplier for item in assignments} == {
        METER_ID: Decimal("12"),
        "new-meter": Decimal("20"),
    }
    assert connection.execute(
        "SELECT old_meter_usage_delta FROM replacement_boundaries "
        "WHERE replacement_event_id = 'replace-1'"
    ).fetchone() == ("240",)
    assert connection.execute(
        "SELECT usage_delta FROM reading_transactions WHERE planned_reading_id = ?", (successor,)
    ).fetchone() == ("60",)
    assert (
        connection.execute(
            "SELECT raw_reading, recorded_at, updated_by, signature, device_id, note "
            "FROM reading_transactions ORDER BY planned_reading_id"
        ).fetchall()
        == audit_before
    )
    assert "倍率設定の訂正" in page.history_text.toPlainText()


def test_correction_rejects_stale_preview_inside_transaction(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    fixed_clock: datetime,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection, _, dialog, _, messages = _correction_dialog(
        file_database_repository, fixed_clock, qtbot, monkeypatch
    )
    page = dialog.correction_page
    page.multiplier_edit.setText("12")
    page.preview_button.click()
    assert page.apply_button.isEnabled()
    connection.execute(
        "UPDATE meter_assignments SET multiplier = '11' WHERE meter_id = ?", (METER_ID,)
    )
    page.apply_button.click()
    assert "再度プレビュー" in messages[-1]
    assert not page.apply_button.isEnabled()
    assert connection.execute(
        "SELECT COUNT(*) FROM assignment_calculation_corrections"
    ).fetchone() == (0,)
    assert connection.execute(
        "SELECT multiplier FROM meter_assignments WHERE meter_id = ?", (METER_ID,)
    ).fetchone() == ("11",)


def test_correction_input_errors_discard_preview_and_do_not_save(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    fixed_clock: datetime,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection, _, dialog, _, messages = _correction_dialog(
        file_database_repository, fixed_clock, qtbot, monkeypatch
    )
    page = dialog.correction_page
    page.multiplier_edit.setText("12")
    page.preview_button.click()
    assert page.apply_button.isEnabled()
    page.reason_edit.clear()
    assert not page.apply_button.isEnabled()
    page.preview_button.click()
    assert "訂正理由" in messages[-1]
    assert not page.preview_text.toPlainText()
    page.reason_edit.setText("設定誤り")
    page.multiplier_edit.setText("1e2")
    page.preview_button.click()
    assert "10進数文字列" in messages[-1]
    assert not page.apply_button.isEnabled()
    assert connection.execute(
        "SELECT COUNT(*) FROM assignment_calculation_corrections"
    ).fetchone() == (0,)


def _assert_reachable(area: QScrollArea, target: QWidget, dialog: QWidget) -> None:
    QApplication.processEvents()
    area.ensureWidgetVisible(target, 0, 0)
    QApplication.processEvents()
    center = target.mapToGlobal(target.rect().center())
    assert area.viewport().rect().contains(area.viewport().mapFromGlobal(center))
    assert dialog.rect().contains(dialog.mapFromGlobal(center))


def _set_formula_term(page: AggregationFormulaPage, coefficient: str = "-1.5") -> None:
    page.add_term_button.click()
    combo = page.terms_table.cellWidget(0, 0)
    edit = page.terms_table.cellWidget(0, 1)
    assert isinstance(combo, QComboBox)
    assert isinstance(edit, QLineEdit)
    combo.setCurrentIndex(combo.findData(DEFINITION_ID))
    edit.setText(coefficient)


def _prepare_formula(page: AggregationFormulaPage) -> None:
    page.name_edit.setText("後付け式")
    page.unit_edit.setText("m3")
    page.category_combo.setCurrentIndex(page.category_combo.findData(Category.WATER.value))
    page.effective_date.setDate(QDate(2026, 2, 1))
    _set_formula_term(page)


def test_formula_editor_retroactive_versions_and_inactive_period(
    master_data: MasterData, monkeypatch: pytest.MonkeyPatch
) -> None:
    confirmations: list[str] = []
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda _parent, _title, text, *_args: (
            confirmations.append(text) or QMessageBox.StandardButton.Yes
        ),
    )
    page = master_data.dialog.formula_page
    _prepare_formula(page)
    page.save_formula_button.click()
    formulas = master_data.services.aggregation_formulas.list_formulas()
    assert len(formulas) == 1
    formula = formulas[0]
    versions = master_data.services.aggregation_formulas.list_versions(formula.formula_id)
    assert versions[0].is_retroactive
    assert versions[0].terms[0].coefficient == Decimal("-1.5")
    assert "現在業務日: 2026-02-04" in confirmations[0]
    assert "当時その式が存在した証明ではありません" in confirmations[0]
    assert not page.unit_edit.isEnabled()

    page.new_version_button.click()
    page.effective_date.setDate(QDate(2026, 2, 10))
    edit = page.terms_table.cellWidget(0, 1)
    assert isinstance(edit, QLineEdit)
    edit.setText("0.25")
    page.save_version_button.click()
    assert len(master_data.services.aggregation_formulas.list_versions(formula.formula_id)) == 2
    assert "2026-02-01" in confirmations[-1]
    assert "将来版は削除・変更しません" in confirmations[-1]

    page.new_version_button.click()
    page.effective_date.setDate(QDate(2026, 2, 6))
    page.active_check.setChecked(False)
    page.save_version_button.click()
    versions = master_data.services.aggregation_formulas.list_versions(formula.formula_id)
    assert [version.effective_from_date for version in versions] == [
        date(2026, 2, 1),
        date(2026, 2, 6),
        date(2026, 2, 10),
    ]
    assert not versions[1].is_active and not versions[1].terms
    assert versions[2].terms[0].coefficient == Decimal("0.25")
    assert page.effective_date.date() == QDate(2026, 2, 6)
    _select_row(page.history_table, "2026-02-01")
    assert not page.save_version_button.isEnabled()
    assert "2 版以上の初版は変更できません" in page.version_notice.text()


def test_formula_editor_resaves_only_initial_version_and_cancel_preserves_input(
    master_data: MasterData, monkeypatch: pytest.MonkeyPatch
) -> None:
    page = master_data.dialog.formula_page
    _prepare_formula(page)
    monkeypatch.setattr(QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.No)
    page.save_formula_button.click()
    assert master_data.services.aggregation_formulas.list_formulas() == []
    assert page.name_edit.text() == "後付け式"

    monkeypatch.setattr(QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Yes)
    page.save_formula_button.click()
    formula = master_data.services.aggregation_formulas.list_formulas()[0]
    page.effective_date.setDate(QDate(2026, 1, 25))
    coefficient = page.terms_table.cellWidget(0, 1)
    assert isinstance(coefficient, QLineEdit)
    coefficient.setText("2.50")
    page.save_version_button.click()
    versions = master_data.services.aggregation_formulas.list_versions(formula.formula_id)
    assert len(versions) == 1
    assert versions[0].effective_from_date == date(2026, 1, 25)
    assert versions[0].terms[0].coefficient == Decimal("2.50")


def test_formula_editor_preserves_early_initial_effective_date(master_data: MasterData) -> None:
    formula = master_data.services.aggregation_formulas.create_formula(
        AggregationFormulaCreateInput(
            display_name="古い集計式",
            unit="m3",
            category=Category.WATER,
            cycle_group=AggregationCycleGroup.DAILY,
            purpose=Purpose.OPERATIONAL,
            decimal_places=None,
            initial_version=AggregationFormulaVersionInput(
                date.min,
                True,
                (AggregationFormulaTerm(DEFINITION_ID, Decimal("1"), 0),),
            ),
        )
    )
    page = master_data.dialog.formula_page
    page.reload()
    _select_row(page.table, formula.formula_id)
    assert page.effective_date.date() == QDate(1, 1, 1)
    coefficient = page.terms_table.cellWidget(0, 1)
    assert isinstance(coefficient, QLineEdit)
    coefficient.setText("2")

    page.save_version_button.click()

    version = master_data.services.aggregation_formulas.list_versions(formula.formula_id)[0]
    assert version.effective_from_date == date.min
    assert version.terms[0].coefficient == Decimal("2")


def test_formula_editor_preserves_but_cannot_reuse_inactive_definition(
    master_data: MasterData,
) -> None:
    page = master_data.dialog.formula_page
    _prepare_formula(page)
    page.save_formula_button.click()
    formula = master_data.services.aggregation_formulas.list_formulas()[0]
    master_data.services.measurement_definitions.deactivate_measurement_definition(DEFINITION_ID)
    page.refresh_definitions()
    page.reload()
    _select_row(page.table, formula.formula_id)
    combo = page.terms_table.cellWidget(0, 0)
    assert isinstance(combo, QComboBox)
    assert combo.currentData() == DEFINITION_ID
    assert "現在無効" in combo.currentText()
    page.new_version_button.click()
    page.effective_date.setDate(QDate(2026, 2, 5))
    page.save_version_button.click()
    assert "無効な測定定義を新たに使用できません" in master_data.messages[-1]
    assert len(master_data.services.aggregation_formulas.list_versions(formula.formula_id)) == 1


def test_formula_editor_does_not_discard_unsaved_metadata_or_version(
    master_data: MasterData,
) -> None:
    page = master_data.dialog.formula_page
    _prepare_formula(page)
    page.save_formula_button.click()
    formula = master_data.services.aggregation_formulas.list_formulas()[0]
    page.name_edit.setText("変更した名前")
    page.effective_date.setDate(QDate(2026, 1, 25))
    coefficient = page.terms_table.cellWidget(0, 1)
    assert isinstance(coefficient, QLineEdit)
    coefficient.setText("2.50")
    page.save_version_button.click()
    assert "名称・表示桁数の変更を先に保存" in master_data.messages[-1]
    assert page.name_edit.text() == "変更した名前"
    assert coefficient.text() == "2.50"
    page.save_formula_button.click()
    assert page.effective_date.date() == QDate(2026, 1, 25)
    assert coefficient.text() == "2.50"
    page.save_version_button.click()
    updated = master_data.services.aggregation_formulas.get_formula(formula.formula_id)
    assert updated is not None
    assert updated.display_name == "変更した名前"
    versions = master_data.services.aggregation_formulas.list_versions(formula.formula_id)
    assert versions[0].effective_from_date == date(2026, 1, 25)
    assert versions[0].terms[0].coefficient == Decimal("2.50")


def test_unsaved_formula_is_preserved_when_switching_or_starting_new(
    master_data: MasterData, monkeypatch: pytest.MonkeyPatch
) -> None:
    page = master_data.dialog.formula_page
    formula = master_data.services.aggregation_formulas.create_formula(
        AggregationFormulaCreateInput(
            display_name="別の式",
            unit="m3",
            category=Category.WATER,
            cycle_group=AggregationCycleGroup.DAILY,
            purpose=Purpose.OPERATIONAL,
            decimal_places=None,
            initial_version=AggregationFormulaVersionInput(
                date(2026, 2, 1),
                True,
                (AggregationFormulaTerm(DEFINITION_ID, Decimal("1"), 0),),
            ),
        )
    )
    page.reload()
    _prepare_formula(page)
    coefficient = page.terms_table.cellWidget(0, 1)
    assert isinstance(coefficient, QLineEdit)
    coefficient.setText("未完成")
    prompts: list[str] = []
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda _parent, _title, text, *_args: prompts.append(text) or QMessageBox.StandardButton.No,
    )

    page.new_button.click()
    _select_row(page.table, formula.formula_id)
    assert len(prompts) == 2
    assert page.table.currentRow() == -1
    assert page.name_edit.text() == "後付け式"
    assert coefficient.text() == "未完成"

    monkeypatch.setattr(QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Yes)
    _select_row(page.table, formula.formula_id)
    assert page.name_edit.text() == "別の式"
    assert page._editing_id == formula.formula_id


def test_unsaved_version_is_preserved_when_switching_history_or_adding_version(
    master_data: MasterData, monkeypatch: pytest.MonkeyPatch
) -> None:
    page = master_data.dialog.formula_page
    _prepare_formula(page)
    page.save_formula_button.click()
    page.new_version_button.click()
    page.effective_date.setDate(QDate(2026, 2, 10))
    page.save_version_button.click()
    coefficient = page.terms_table.cellWidget(0, 1)
    assert isinstance(coefficient, QLineEdit)
    coefficient.setText("-")
    page.name_edit.setText("未保存の名称")
    prompts: list[str] = []
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda _parent, _title, text, *_args: prompts.append(text) or QMessageBox.StandardButton.No,
    )

    _select_row(page.history_table, "2026-02-01")
    assert page.effective_date.date() == QDate(2026, 2, 10)
    assert page.history_table.currentRow() == 1
    assert coefficient.text() == "-"
    page.new_version_button.click()
    assert page.effective_date.date() == QDate(2026, 2, 10)
    assert coefficient.text() == "-"
    assert len(prompts) == 2

    monkeypatch.setattr(QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Yes)
    page.new_version_button.click()
    assert page.effective_date.date() == QDate(2026, 2, 4)
    assert coefficient.text() == "-"
    assert page._version_changed()
    _select_row(page.history_table, "2026-02-01")
    assert page.name_edit.text() == "未保存の名称"
    assert page.effective_date.date() == QDate(2026, 2, 1)


def test_master_dialog_confirms_before_discarding_formula_draft(
    master_data: MasterData, monkeypatch: pytest.MonkeyPatch
) -> None:
    dialog = master_data.dialog
    page = dialog.formula_page
    page.name_edit.setText("入力途中")
    prompts: list[str] = []
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda _parent, _title, text, *_args: prompts.append(text) or QMessageBox.StandardButton.No,
    )

    dialog.accept()
    dialog.reject()
    assert not dialog.close()
    assert dialog.isVisible()
    assert page.name_edit.text() == "入力途中"
    assert len(prompts) == 3

    monkeypatch.setattr(QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Yes)
    assert dialog.close()
    assert not dialog.isVisible()


def test_definition_attribute_change_warns_and_can_be_cancelled(
    master_data: MasterData, monkeypatch: pytest.MonkeyPatch
) -> None:
    confirmations: list[str] = []
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda _parent, _title, text, *_args: (
            confirmations.append(text) or QMessageBox.StandardButton.No
        ),
    )
    page = master_data.dialog.definition_page
    _select_row(page.table, DEFINITION_ID)
    original = _definition(master_data, DEFINITION_ID)
    page.purpose_combo.setCurrentIndex(page.purpose_combo.findData(Purpose.BILLING.value))
    page.save_button.click()
    assert _definition(master_data, DEFINITION_ID).purpose == original.purpose
    assert "過去の直接集計" in confirmations[-1]
    assert "運用 → 請求" in confirmations[-1]


def test_dialog_controls_fit_and_are_reachable_at_150_percent(
    master_data: MasterData,
    tmp_path: Path,
    qtbot: QtBot,
    restore_app_font: QFont,
) -> None:
    apply_display_settings(DisplaySettings(None, 150))
    master = master_data.dialog
    master.resize(1280, 680)
    QApplication.processEvents()
    assert master.width() <= 1280 and master.height() <= 680
    for index, target in (
        (0, master.meter_page.rename_button),
        (2, master.monthly_reading_date_page.register_button),
        (3, master.formula_page.save_version_button),
        (4, master.correction_page.apply_button),
    ):
        master.tabs.setCurrentIndex(index)
        area = master.tabs.widget(index)
        assert isinstance(area, QScrollArea)
        _assert_reachable(area, target, master)
    master.tabs.setCurrentIndex(1)
    definition = master.definition_page
    definition.detail_tabs.setCurrentIndex(0)
    form_area = definition.detail_tabs.widget(0)
    assert isinstance(form_area, QScrollArea)
    _assert_reachable(form_area, definition.initial_reading_edit, master)
    _assert_reachable(form_area, definition.creation_schedule_mode, master)
    definition.creation_schedule_mode.setCurrentIndex(1)
    _assert_reachable(form_area, definition.creation_schedule_editor.add_item_button, master)
    _assert_reachable(form_area, definition.save_button, master)
    _select_row(definition.table, DEFINITION_ID)
    _assert_reachable(form_area, definition.initial_reading_save_button, master)
    definition.detail_tabs.setCurrentIndex(1)
    schedule_area = definition.detail_tabs.widget(1)
    assert isinstance(schedule_area, QScrollArea)
    _assert_reachable(schedule_area, definition.schedule_panel.save_button, master)

    settings = SettingsDialog(master_data.services, tmp_path / "ui_settings.json")
    qtbot.addWidget(settings)
    settings.resize(1280, 680)
    settings.show()
    QApplication.processEvents()
    assert settings.width() <= 1280 and settings.height() <= 680
    for index, target in (
        (0, settings.cutoff_save_button),
        (1, settings.schedule_panel.save_button),
        (2, settings.offset_save_button),
        (3, settings.display_save_button),
    ):
        settings.tabs.setCurrentIndex(index)
        area = settings.tabs.widget(index)
        assert isinstance(area, QScrollArea)
        _assert_reachable(area, target, settings)
