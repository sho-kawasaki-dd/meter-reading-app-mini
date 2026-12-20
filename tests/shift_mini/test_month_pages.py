from __future__ import annotations

from dataclasses import replace
from datetime import date
from pathlib import Path
from uuid import uuid4

import pytest
from PySide6.QtCore import QDate, QEvent, Qt, QTime
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QLineEdit,
    QMessageBox,
    QTableWidgetSelectionRange,
    QWidget,
)

from shift_mini.core.calendar_contracts import StaffingRequirement
from shift_mini.core.common_settings import CommonStaff
from shift_mini.core.confirmation_contracts import BoundaryImpact, VersionReference
from shift_mini.core.constraint_contracts import ConstraintRule
from shift_mini.core.evaluator import EvaluationIssue
from shift_mini.core.generation_contracts import InfeasibilityCandidate, InfeasibilityScope
from shift_mini.core.master_contracts import MonthlyConditions, TargetMonthlyConditionOverrides
from shift_mini.core.month_contracts import ShiftMonthTarget, ShiftRequest
from shift_mini.core.month_snapshot import SnapshotDay
from shift_mini.core.service import ShiftService
from shift_mini.db.boundary_repositories import SQLiteConfirmedAssignmentsReader
from shift_mini.db.confirmation_repositories import SQLiteConfirmationRepository
from shift_mini.db.migrations import open_database
from shift_mini.db.month_repositories import SQLiteMonthRepository
from shift_mini.db.repositories import SQLiteShiftMasterRepository
from shift_mini.ui.assignment_dialogs import ShiftAssignmentDialog
from shift_mini.ui.confirmation_dialogs import ConfirmationDialog, VersionHistoryDialog
from shift_mini.ui.generation_dialogs import GenerationOptionsDialog
from shift_mini.ui.main_window import ShiftMainWindow
from shift_mini.ui.month_conditions_dialog import MonthConditionsDialog
from shift_mini.ui.month_grid import MonthPersonDayGrid
from shift_mini.ui.month_pages import (
    ShiftMonthsPage,
    _MonthCreationDialog,
    _MonthTargetDialog,
)
from shift_mini.ui.request_dialogs import (
    MonthTargetNotesDialog,
    RequestDraft,
    RequestsForDayDialog,
    ShiftRequestDialog,
)


class _CommonSettings:
    def __init__(self, staff: tuple[CommonStaff, ...]) -> None:
        self.staff = staff

    def list_staff(self, *, include_inactive: bool = False) -> tuple[CommonStaff, ...]:
        return tuple(item for item in self.staff if include_inactive or item.is_active)

    def get_timezone(self) -> str:
        return "Asia/Tokyo"


@pytest.fixture
def month_ui_database(tmp_path: Path):
    connection = open_database(tmp_path / "shift.db")
    staff = (
        CommonStaff(str(uuid4()), "対象者甲", True),
        CommonStaff(str(uuid4()), "対象者乙", True),
    )
    common = _CommonSettings(staff)
    masters = SQLiteShiftMasterRepository(connection)
    service = ShiftService(common, masters, SQLiteMonthRepository(connection))
    service.save_settings(replace(service.get_settings(), accounting_method="split"))
    service.calendar.create_fiscal_year(2027)
    category = next(
        item for item in service.list_employment_categories() if item.condition_type == "regular"
    )
    target_ids = tuple(
        service.save_shift_target(
            target_id=None,
            staff_id=item.staff_id,
            employment_category_id=category.employment_category_id,
            employment_start_date=None,
            employment_end_date=None,
            display_order=index,
            is_active=True,
            attribute_ids=(),
            shift_type_preferences=(),
            monthly_overrides=TargetMonthlyConditionOverrides("regular"),
            availability=(),
        )
        for index, item in enumerate(staff)
    )
    try:
        yield connection, service, common, staff, target_ids
    finally:
        connection.close()


@pytest.fixture
def confirmation_ui_database(month_ui_database):
    connection, _base_service, common, staff, target_ids = month_ui_database
    service = ShiftService(
        common,
        SQLiteShiftMasterRepository(connection),
        SQLiteMonthRepository(connection),
        boundary_reader=SQLiteConfirmedAssignmentsReader(connection),
        confirmation_repository=SQLiteConfirmationRepository(connection),
    )
    return connection, service, common, staff, target_ids


def test_month_page_create_manage_and_refresh_controls(
    month_ui_database, qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    connection, service, common, staff, target_ids = month_ui_database
    window = ShiftMainWindow(
        service,
        open_common_settings=lambda: None,
        open_backup_restore=lambda: None,
    )
    page = window.months_page
    month_service = service.months
    assert month_service is not None
    assert QApplication.instance() is qapp
    assert isinstance(page, ShiftMonthsPage)
    assert window.tabs.tabText(0) == "月間シフト"
    assert page.tabs.tabText(1) == "希望"
    assert page.request_grid.columnCount() == 1

    def accept_creation(dialog: _MonthCreationDialog) -> QDialog.DialogCode:
        dialog.month_edit.setDate(QDate(2027, 4, 1))
        assert dialog.target_table.rowCount() == 2
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(_MonthCreationDialog, "exec", accept_creation)

    def confirm_question(*args: object) -> QMessageBox.StandardButton:
        assert args[0] is page
        assert isinstance(args[1], str) and args[1]
        assert isinstance(args[2], str) and args[2]
        assert args[3] == QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        assert args[4] == QMessageBox.StandardButton.No
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "question", confirm_question)
    page._create_month()
    assert len(month_service.list_months()) == 1
    assert connection.execute("SELECT COUNT(*) FROM shift_months").fetchone() == (1,)
    month = month_service.list_months()[0]
    assert page.status_label.text() == "準備中"
    assert page.targets_table.rowCount() == 2
    page.request_staff_combo.setCurrentIndex(0)
    assert service.get_last_request_staff_id() == staff[0].staff_id
    month_targets = month_service.list_targets(month.shift_month_id)
    warnings: list[tuple[object, ...]] = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args))
    page._delete_month()
    assert len(month_service.list_months()) == 1
    assert len(warnings) == 1
    assert "作成中" in str(warnings[0][2])

    page._start_drafting()
    month_service.save_request(
        month.shift_month_id,
        month_targets[0].shift_month_target_id,
        request_date="2027-04-01",
        request_type="day_off",
        shift_type_id=None,
        start_time=None,
        end_time=None,
        ends_next_day=False,
        priority="high",
        entered_by_staff_id=staff[0].staff_id,
    )
    page.reload()
    assert page.request_grid.date_at(1) == "2027-04-01"
    request_item = page.request_grid.item(0, 1)
    assert request_item is not None and "休み" in request_item.text()

    def accept_notes(dialog: MonthTargetNotesDialog) -> QDialog.DialogCode:
        dialog.notes.setPlainText("希望確認済み")
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(MonthTargetNotesDialog, "exec", accept_notes)
    page.targets_table.selectRow(0)
    page._edit_notes()
    assert month_service.list_targets(month.shift_month_id)[0].notes == "希望確認済み"

    page.targets_table.selectRow(0)
    page._remove_target()
    assert len(month_service.list_targets(month.shift_month_id)) == 1

    def accept_target(dialog: _MonthTargetDialog) -> QDialog.DialogCode:
        assert dialog.target_combo.count() == 1
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(_MonthTargetDialog, "exec", accept_target)
    page._add_target()
    assert len(month_service.list_targets(month.shift_month_id)) == 2
    page._refresh_month()
    assert page.targets_table.rowCount() == 2

    common.staff = (replace(staff[0], is_active=False), replace(staff[1], display_name="更新後乙"))
    window.reload()
    assert "無効化された担当者" in page.warning_label.text()
    creation_dialog = _MonthCreationDialog(service, page)
    creation_dialog.month_edit.setDate(QDate(2027, 5, 1))
    assert creation_dialog.target_table.rowCount() == 1
    candidate = creation_dialog.target_table.item(0, 0)
    assert candidate is not None
    assert candidate.text() == "更新後乙"
    assert candidate.data(Qt.ItemDataRole.UserRole) == target_ids[1]

    window.close()


def test_month_creation_precondition_opens_the_required_master_tab(
    month_ui_database, qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    connection, service, _, _, _ = month_ui_database
    assert QApplication.instance() is qapp
    service.save_settings(replace(service.get_settings(), accounting_method=None))
    window = ShiftMainWindow(
        service,
        open_common_settings=lambda: None,
        open_backup_restore=lambda: None,
    )
    page = window.months_page

    def accept_creation(dialog: _MonthCreationDialog) -> QDialog.DialogCode:
        dialog.month_edit.setDate(QDate(2027, 4, 1))
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(_MonthCreationDialog, "exec", accept_creation)

    def ignore_warning(parent: QWidget, title: str, text: str) -> None:
        assert parent is page
        assert title
        assert text

    monkeypatch.setattr(QMessageBox, "warning", ignore_warning)
    page._create_month()

    assert window.tabs.currentWidget() is window.tab_pages["設定"]
    assert window.months_page.month_combo.count() == 0
    assert connection.execute("SELECT COUNT(*) FROM shift_months").fetchone() == (0,)
    window.close()


def test_preference_weights_apply_to_new_snapshot_only(
    month_ui_database, qapp: QApplication
) -> None:
    _, service, _, _, target_ids = month_ui_database
    assert QApplication.instance() is qapp
    window = ShiftMainWindow(
        service,
        open_common_settings=lambda: None,
        open_backup_restore=lambda: None,
    )
    month_service = service.months
    assert month_service is not None
    april_id = month_service.create_month("2027-04", target_ids)
    original_snapshot = month_service.get_snapshot(april_id)
    window.settings_page.preference_weight_high.setValue(7)
    window.settings_page._save()
    assert service.get_settings().preference_weight_high == 7
    assert month_service.get_snapshot(april_id) == original_snapshot

    may_id = month_service.create_month("2027-05", target_ids)
    assert month_service.get_snapshot(may_id).settings.preference_weight_high == 7
    window.close()


def test_month_target_conditions_edit_the_month_snapshot_only(
    month_ui_database, qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, service, _, _, target_ids = month_ui_database
    assert QApplication.instance() is qapp
    month_service = service.months
    assert month_service is not None
    before_overrides = service.get_target_monthly_overrides(target_ids[0])
    month_id = month_service.create_month("2027-04", target_ids)
    original_hash = month_service.list_months()[0].snapshot_sha256
    window = ShiftMainWindow(
        service,
        open_common_settings=lambda: None,
        open_backup_restore=lambda: None,
    )
    page = window.months_page
    page.reload()
    page.targets_table.selectRow(0)
    assert page.edit_monthly_conditions_button.isEnabled()

    def edit_conditions(dialog: MonthConditionsDialog) -> QDialog.DialogCode:
        for key in (
            "regular_hours_range_enabled",
            "regular_hours_target_enabled",
            "regular_days_range_enabled",
            "fixed_days_off_enabled",
            "public_work_auto_assignment",
        ):
            control = dialog.controls[key]
            assert isinstance(control, QCheckBox)
            control.setChecked(True)
        for key, value in (
            ("regular_hours_min", "120"),
            ("regular_hours_max", "180"),
            ("regular_hours_target", "160"),
            ("regular_hours_tolerance", "8"),
            ("regular_days_min", "20"),
            ("regular_days_max", "20"),
            ("fixed_days_off", "9"),
            ("monthly_public_work_limit", "2"),
        ):
            control = dialog.controls[key]
            assert isinstance(control, QLineEdit)
            control.setText(value)
        for key, value in (
            ("hours_target_source", "fixed"),
            ("days_off_source", "fixed"),
            ("condition_strength", "required"),
        ):
            control = dialog.controls[key]
            assert isinstance(control, QComboBox)
            control.setCurrentIndex(control.findData(value))
        dialog._save()
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(MonthConditionsDialog, "exec", edit_conditions)
    page._edit_monthly_conditions()

    month = month_service.list_months()[0]
    target_snapshot = month_service.get_snapshot(month_id).targets[0]
    conditions = target_snapshot.monthly_conditions
    assert conditions.conditions.regular_days_min == 20
    assert conditions.conditions.regular_days_max == 20
    assert conditions.effective_days_off == 9
    assert conditions.effective_work_hours == "160"
    assert conditions.conditions.monthly_public_work_limit == 2
    assert "月間就業日数が下限を下回っています。" in {
        item.message for item in service.evaluate_month(month_id).issues
    }
    assert service.get_target_monthly_overrides(target_ids[0]) == before_overrides
    assert month.snapshot_sha256 != original_hash
    assert "対象者の月間条件" in month_service.preview_refresh(month_id).changed_sections

    with pytest.raises(ValueError, match="不正"):
        month_service.save_target_monthly_conditions(
            month_id,
            month_service.list_targets(month_id)[0].shift_month_target_id,
            replace(
                conditions.conditions,
                regular_days_min=21,
                regular_days_max=19,
            ),
        )
    assert month_service.get_snapshot(month_id).targets[0].monthly_conditions == conditions

    next_month_id = month_service.create_month("2027-05", target_ids)
    assert (
        month_service.get_snapshot(next_month_id)
        .targets[0]
        .monthly_conditions.conditions.regular_days_range_enabled
        is not True
    )
    category_id = service.list_shift_targets()[0].employment_category_id
    defaults = service.get_monthly_conditions(category_id)
    service.save_monthly_conditions(
        category_id,
        replace(
            defaults,
            regular_days_range_enabled=True,
            regular_days_min=18,
            regular_days_max=22,
        ),
    )
    assert month_service.get_snapshot(month_id).targets[0].monthly_conditions.conditions == (
        target_snapshot.monthly_conditions.conditions
    )
    assert (
        month_service.get_snapshot(next_month_id)
        .targets[0]
        .monthly_conditions.conditions.regular_days_range_enabled
        is not True
    )
    assert "対象者の月間条件" in month_service.preview_refresh(month_id).changed_sections
    window.close()


def test_month_conditions_dialog_reads_part_hour_limits(qapp: QApplication) -> None:
    assert QApplication.instance() is qapp
    values = MonthlyConditions(
        condition_type="part",
        days_off_source="calendar",
        hours_target_source="calendar",
        condition_strength="preferred",
        public_work_auto_assignment=False,
        part_method="requested_days_only",
        part_monthly_hours_limit="120",
        part_weekly_hours_limit="36",
    )
    parent = QWidget()
    dialog = MonthConditionsDialog("パート対象者", values, lambda _values: None, parent)
    assert dialog._read_values() == values


def test_part_month_conditions_save_to_month_snapshot(month_ui_database) -> None:
    _, service, _, staff, target_ids = month_ui_database
    part_category = next(
        item for item in service.list_employment_categories() if item.condition_type == "part"
    )
    service.save_shift_target(
        target_id=target_ids[0],
        staff_id=staff[0].staff_id,
        employment_category_id=part_category.employment_category_id,
        employment_start_date=None,
        employment_end_date=None,
        display_order=0,
        is_active=True,
        attribute_ids=(),
        shift_type_preferences=(),
        monthly_overrides=TargetMonthlyConditionOverrides(
            "part",
            part_method="requested_days_only",
        ),
        availability=(),
    )
    month_service = service.months
    assert month_service is not None
    month_id = month_service.create_month("2027-04", (target_ids[0],))
    month_target = month_service.list_targets(month_id)[0]
    original = month_service.get_snapshot(month_id).targets[0].monthly_conditions.conditions
    updated = replace(
        original,
        part_monthly_hours_limit="120",
        part_weekly_hours_limit="36",
    )

    month_service.save_target_monthly_conditions(
        month_id,
        month_target.shift_month_target_id,
        updated,
    )

    saved = month_service.get_snapshot(month_id).targets[0].monthly_conditions.conditions
    assert saved.part_monthly_hours_limit == "120"
    assert saved.part_weekly_hours_limit == "36"


def test_request_grid_marks_dates_outside_employment_as_not_editable(
    qapp: QApplication,
) -> None:
    assert QApplication.instance() is qapp
    target = ShiftMonthTarget(
        str(uuid4()),
        str(uuid4()),
        str(uuid4()),
        str(uuid4()),
        "対象者",
        0,
        "",
        "2027-01-01",
    )
    grid = MonthPersonDayGrid()
    days = (
        SnapshotDay("2027-04-01", str(uuid4()), False, None, (), ()),
        SnapshotDay("2027-04-02", str(uuid4()), False, None, (), ()),
    )
    grid.set_month(
        (target,),
        days,
        {},
        {target.shift_month_target_id: target.staff_name_snapshot},
        {target.shift_month_target_id: ("2027-04-02", None)},
        {},
    )
    outside = grid.item(0, 1)
    inside = grid.item(0, 2)
    assert outside is not None and outside.text() == "対象外"
    assert outside.flags() & Qt.ItemFlag.ItemIsEnabled == Qt.ItemFlag(0)
    assert inside is not None and inside.flags() & Qt.ItemFlag.ItemIsEnabled


def test_manual_shift_grid_start_edit_evaluate_and_navigate(
    month_ui_database,
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection, service, _, staff, target_ids = month_ui_database
    assert QApplication.instance() is qapp
    window = ShiftMainWindow(
        service,
        open_common_settings=lambda: None,
        open_backup_restore=lambda: None,
    )
    page = window.months_page
    month_service = service.months
    assert month_service is not None
    day_shift = next(item for item in service.list_shift_types() if item.name == "日勤")
    service.save_shift_type(
        replace(
            day_shift,
            abbreviation="日勤",
            start_time="09:00",
            end_time="17:00",
            credited_hours_start="8.5",
            credited_hours_next_day="0",
        )
    )
    month_id = month_service.create_month("2027-04", target_ids)
    page.reload()
    assert page.status_label.text() == "準備中"
    assert page.start_drafting_button.isEnabled()
    assert not page.assign_button.isEnabled()
    target = month_service.list_targets(month_id)[0]
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *_args: QMessageBox.StandardButton.Yes,
    )
    page._start_drafting()
    month_service.save_request(
        month_id,
        target.shift_month_target_id,
        request_date="2027-04-01",
        request_type="day_off",
        shift_type_id=None,
        start_time=None,
        end_time=None,
        ends_next_day=False,
        priority="high",
        entered_by_staff_id=staff[0].staff_id,
    )
    page.reload()
    assert page.status_label.text() == "作成中"
    assert page.assignment_grid.isEnabled()
    assert page.assignment_grid.date_at(1) == "2027-04-01"

    snapshot = month_service.get_snapshot(month_id)
    selected_shift = next(item for item in snapshot.shift_types if item.abbreviation == "日勤")
    page.assignment_grid.setRangeSelected(QTableWidgetSelectionRange(0, 1, 0, 2), True)
    page.assignment_shift_type_combo.setCurrentIndex(
        page.assignment_shift_type_combo.findData(selected_shift.shift_type_id)
    )
    page._assign_selected_cells()
    page.assignment_grid.setCurrentCell(0, 1)
    page.assignment_grid.setRangeSelected(QTableWidgetSelectionRange(0, 1, 0, 1), True)
    page._fix_selected_assignments()
    first_cell = page.assignment_grid.item(0, 1)
    assert first_cell is not None
    assert "日勤" in first_cell.text() and "◆" in first_cell.text() and "希" in first_cell.text()
    assert "固定" in first_cell.toolTip() and "希望あり" in first_cell.toolTip()
    assert first_cell.background().color().name() == selected_shift.display_color.lower()

    page.assignment_grid.setCurrentCell(0, 3)
    for character in selected_shift.abbreviation:
        key_event = QKeyEvent(
            QEvent.Type.KeyPress,
            Qt.Key.Key_unknown,
            Qt.KeyboardModifier.NoModifier,
            character,
        )
        QApplication.sendEvent(page.assignment_grid, key_event)
    assert any(
        item.assignment_date == "2027-04-03"
        for item in month_service.list_assignments(target.shift_month_target_id)
    )

    evaluation = page._evaluation
    assert evaluation is not None
    assert page.issue_table.rowCount() > 0
    issue_index, issue = next(
        (index, item)
        for index, item in enumerate(evaluation.issues)
        if item.target_id is not None and item.date is not None
    )
    page.issue_category_filter.setCurrentIndex(page.issue_category_filter.findData(issue.category))
    issue_row = next(
        row
        for row in range(page.issue_table.rowCount())
        if (
            (item := page.issue_table.item(row, 0)) is not None
            and item.data(Qt.ItemDataRole.UserRole) == issue_index
        )
    )
    page.issue_table.cellClicked.emit(issue_row, 0)
    assert page.tabs.currentIndex() == 2
    assert page.assignment_grid.date_at(page.assignment_grid.currentColumn()) == issue.date
    assert "法的な適合を保証しません" in page.labor_law_note.text()

    connection.execute(
        "UPDATE shift_types SET is_active = 0 WHERE shift_type_id = ?",
        (selected_shift.shift_type_id,),
    )
    page._refresh_month()
    assert not month_service.list_assignments(target.shift_month_target_id)
    refreshed_cell = page.assignment_grid.item(0, 3)
    assert refreshed_cell is not None and selected_shift.abbreviation not in refreshed_cell.text()
    assert page._evaluation is not None
    assert not any(
        item.target_id == target.shift_target_id
        and item.date == "2027-04-03"
        and item.category == "required"
        for item in page._evaluation.issues
    )

    removed_target_id = target.shift_month_target_id
    page.targets_table.selectRow(0)
    page._remove_target()
    assert len(month_service.list_targets(month_id)) == 1
    assert page.assignment_grid.rowCount() == 1
    assert all(
        item.target_id != target.shift_target_id
        for item in (page._evaluation.issues if page._evaluation is not None else ())
    )
    assert removed_target_id not in {
        row[0]
        for row in connection.execute(
            "SELECT shift_month_target_id FROM shift_assignments"
        ).fetchall()
    }
    window.close()


def test_month_page_displays_multiple_paid_leave_assignments(
    month_ui_database,
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, service, _, _, target_ids = month_ui_database
    assert QApplication.instance() is qapp
    full_paid_leave = next(
        item for item in service.list_shift_types() if item.paid_leave_half_units == 2
    )
    half_paid_leave = next(
        item for item in service.list_shift_types() if item.paid_leave_half_units == 1
    )
    service.save_shift_type(replace(full_paid_leave, credited_hours_start="0"))
    service.save_shift_type(
        replace(
            half_paid_leave,
            start_time="09:00",
            end_time="13:00",
            credited_hours_start="4",
        )
    )
    months = service.months
    assert months is not None
    month_id = months.create_month("2027-04", target_ids)
    months.start_drafting(month_id)
    target = months.list_targets(month_id)[0]
    months.save_assignments(
        month_id,
        ((target.shift_month_target_id, "2027-04-01"),),
        full_paid_leave.shift_type_id,
    )
    months.save_assignments(
        month_id,
        ((target.shift_month_target_id, "2027-04-02"),),
        half_paid_leave.shift_type_id,
    )
    errors: list[tuple[object, ...]] = []
    monkeypatch.setattr(QMessageBox, "critical", lambda *args: errors.append(args))

    window = ShiftMainWindow(
        service,
        open_common_settings=lambda: None,
        open_backup_restore=lambda: None,
    )
    page = window.months_page
    page.reload()

    assert errors == []
    assert page.status_label.text() == "作成中"
    paid_leave = page.individual_summary_table.item(0, 5)
    assert paid_leave is not None
    assert paid_leave.text() == "1.5"

    months.save_assignments(
        month_id,
        ((target.shift_month_target_id, "2027-04-02"),),
        full_paid_leave.shift_type_id,
    )
    page.reload()
    paid_leave = page.individual_summary_table.item(0, 5)
    assert errors == []
    assert paid_leave is not None
    assert paid_leave.text() == "2"
    window.close()


def test_assignment_tooltip_shows_repeated_staffing_shortage_once(
    month_ui_database,
    qapp: QApplication,
) -> None:
    _, service, _, staff, target_ids = month_ui_database
    assert QApplication.instance() is qapp
    day_shift = next(item for item in service.list_shift_types() if item.name == "日勤")
    service.save_shift_type(
        replace(day_shift, start_time="09:00", end_time="17:00", credited_hours_start="8")
    )
    calendar_day = next(
        item
        for year in service.calendar.list_fiscal_years()
        for item in service.calendar.list_calendar_days(year.fiscal_year_id)
        if item.calendar_date == "2027-04-02"
    )
    service.calendar.save_staffing_requirements(
        calendar_day.day_type_id,
        tuple(StaffingRequirement(index, 2 if index in {18, 19, 20} else 0) for index in range(48)),
    )
    months = service.months
    assert months is not None
    month_id = months.create_month("2027-04", target_ids)
    months.start_drafting(month_id)
    target = months.list_targets(month_id)[0]
    months.save_request(
        month_id,
        target.shift_month_target_id,
        request_date="2027-04-02",
        request_type="day_off",
        shift_type_id=None,
        start_time=None,
        end_time=None,
        ends_next_day=False,
        priority="high",
        entered_by_staff_id=staff[0].staff_id,
    )
    cell = ((target.shift_month_target_id, "2027-04-02"),)
    months.save_assignments(month_id, cell, day_shift.shift_type_id)
    months.save_assignments(month_id, cell, None, is_fixed=True)

    window = ShiftMainWindow(
        service,
        open_common_settings=lambda: None,
        open_backup_restore=lambda: None,
    )
    page = window.months_page
    page.reload()
    evaluation = page._evaluation
    assert evaluation is not None
    shortages = [
        issue
        for issue in evaluation.issues
        if issue.date == "2027-04-02" and issue.message == "必要人員が不足しています。"
    ]
    assert len(shortages) == 3
    assert {issue.interval_start for issue in shortages} == {540, 570, 600}
    assert (
        sum(
            1
            for row in range(page.issue_table.rowCount())
            if (date_item := page.issue_table.item(row, 3)) is not None
            and date_item.text() == "2027-04-02"
            and (message_item := page.issue_table.item(row, 4)) is not None
            and message_item.text() == "必要人員が不足しています。"
        )
        == 3
    )
    page.staffing_date_edit.setDate(QDate(2027, 4, 2))
    for row in (18, 19, 20):
        shortage = page.staffing_table.item(row, 8)
        assert shortage is not None and shortage.text() == "1"
    assigned = page.assignment_grid.item(0, 2)
    other_target = page.assignment_grid.item(1, 2)
    assert assigned is not None and other_target is not None
    assert assigned.toolTip().count("必要人員が不足しています。") == 1
    assert other_target.toolTip().count("必要人員が不足しています。") == 1
    assert "日勤・固定・希望あり" in assigned.toolTip()
    assert "努力目標の希望が充足していません。" in assigned.toolTip()
    assert "努力目標の希望が充足していません。" not in other_target.toolTip()
    page.reload()
    refreshed = page.assignment_grid.item(0, 2)
    assert refreshed is not None
    assert refreshed.toolTip().count("必要人員が不足しています。") == 1
    window.close()


def test_assignment_cell_double_click_edits_and_clears_one_cell(
    month_ui_database,
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, service, _, _, target_ids = month_ui_database
    assert QApplication.instance() is qapp
    day_shift = next(item for item in service.list_shift_types() if item.name == "日勤")
    service.save_shift_type(
        replace(day_shift, start_time="09:00", end_time="17:00", credited_hours_start="8")
    )
    months = service.months
    assert months is not None
    month_id = months.create_month("2027-04", target_ids)
    target = months.list_targets(month_id)[0]
    months.start_drafting(month_id)
    window = ShiftMainWindow(
        service,
        open_common_settings=lambda: None,
        open_backup_restore=lambda: None,
    )
    page = window.months_page

    def select_day_shift(dialog: ShiftAssignmentDialog) -> QDialog.DialogCode:
        assert dialog.windowTitle() == "勤務種類の編集"
        assert dialog.shift_type_combo.count() > 0
        dialog.shift_type_combo.setCurrentIndex(
            dialog.shift_type_combo.findData(day_shift.shift_type_id)
        )
        assert "必須条件違反" in dialog.warning_label.text()
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(ShiftAssignmentDialog, "exec", select_day_shift)
    page.assignment_grid.cellDoubleClicked.emit(0, 1)
    saved = next(iter(months.list_assignments(target.shift_month_target_id)))
    assert saved.assignment_date == "2027-04-01"
    assert saved.shift_type_id == day_shift.shift_type_id
    assert not saved.is_fixed

    months.save_assignments(
        month_id,
        ((target.shift_month_target_id, "2027-04-01"),),
        None,
        is_fixed=True,
    )
    page.reload()
    holiday_shift = next(
        item for item in months.get_snapshot(month_id).shift_types if item.is_default_holiday
    )

    def select_holiday(dialog: ShiftAssignmentDialog) -> QDialog.DialogCode:
        assert dialog.windowTitle() == "勤務種類の編集"
        assert dialog.fixed_label.text() == "固定中"
        dialog.shift_type_combo.setCurrentIndex(
            dialog.shift_type_combo.findData(holiday_shift.shift_type_id)
        )
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(ShiftAssignmentDialog, "exec", select_holiday)
    page.assignment_grid.cellDoubleClicked.emit(0, 1)
    changed = next(iter(months.list_assignments(target.shift_month_target_id)))
    assert changed.shift_type_id == holiday_shift.shift_type_id
    assert changed.is_fixed

    def clear_assignment(dialog: ShiftAssignmentDialog) -> QDialog.DialogCode:
        dialog._clear_assignment()  # noqa: SLF001
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(ShiftAssignmentDialog, "exec", clear_assignment)
    page.assignment_grid.cellDoubleClicked.emit(0, 1)
    assert months.list_assignments(target.shift_month_target_id) == ()
    window.close()


def test_generation_controls_follow_month_state_and_runtime_lock(
    month_ui_database, qapp: QApplication
) -> None:
    _connection, service, _common, _staff, target_ids = month_ui_database
    months = service.months
    assert months is not None
    month_id = months.create_month("2027-04", target_ids)
    months.start_drafting(month_id)
    window = ShiftMainWindow(
        service,
        open_common_settings=lambda: None,
        open_backup_restore=lambda: None,
    )
    page = window.months_page
    assert page.generate_button.isEnabled()
    assert page.generation_history_button.isEnabled()
    month_controls = (
        page.assign_button,
        page.clear_assignment_button,
        page.fix_assignment_button,
        page.unfix_assignment_button,
        page.fill_holiday_button,
        page.staffing_date_edit,
        page.open_support_button,
    )
    assert all(control.isEnabled() for control in month_controls)

    window.set_generation_active(True)
    assert not page.generate_button.isEnabled()
    assert not page.generation_history_button.isEnabled()
    assert not page.month_combo.isEnabled()
    assert all(not control.isEnabled() for control in month_controls)

    window.set_generation_active(False)
    assert page.generate_button.isEnabled()
    assert page.month_combo.isEnabled()
    assert all(control.isEnabled() for control in month_controls)
    window.close()


def test_confirmation_revision_and_version_history_ui(
    confirmation_ui_database,
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _connection, service, _common, staff, target_ids = confirmation_ui_database
    assert QApplication.instance() is qapp
    months = service.months
    confirmations = service.confirmations
    assert months is not None and confirmations is not None
    month_id = months.create_month("2027-04", target_ids)
    months.start_drafting(month_id)
    months.fill_default_holiday(month_id)
    service.support_slots.save(
        support_slot_id=None,
        slot_date="2027-04-15",
        start_time="09:00",
        end_time="10:00",
        staff_count=1,
        source_name="確定応援元",
        staff_name=None,
        notes="",
        status="unconfirmed",
        attribute_ids=(),
    )
    window = ShiftMainWindow(
        service,
        open_common_settings=lambda: None,
        open_backup_restore=lambda: None,
    )
    page = window.months_page
    page.targets_table.selectRow(0)
    assert page.status_label.text() == "作成中"
    assert page.confirm_button.isEnabled()
    assert not page.start_revision_button.isEnabled()

    def accept_confirmation(dialog: ConfirmationDialog) -> QDialog.DialogCode:
        dialog.staff_combo.setCurrentIndex(dialog.staff_combo.findData(staff[0].staff_id))
        dialog.change_reason.setPlainText("交代に伴う変更")
        dialog.required_reason.setPlainText("業務上の理由")
        dialog.unconfirmed_reason.setPlainText("未確定応援を含める理由")
        if hasattr(dialog, "unconfirmed_table"):
            assert dialog.unconfirmed_table.rowCount() == 1
            affected_intervals = dialog.unconfirmed_table.item(0, 2)
            assert affected_intervals is not None
            assert "09:00〜09:30" in affected_intervals.text()
            assert "09:30〜10:00" in affected_intervals.text()
            assert "10:00〜10:30" not in affected_intervals.text()
        dialog._update_validation()  # noqa: SLF001
        assert dialog.confirm_button.isEnabled()
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(ConfirmationDialog, "exec", accept_confirmation)
    monkeypatch.setattr(QMessageBox, "information", lambda *_args: None)
    page._confirm_month()
    assert months.list_months()[0].status == "confirmed"
    assert page.status_label.text() == "確定 (版 1)"
    assert "(確定 (版 1))" in page.month_combo.currentText()
    assert page.assignment_grid.isEnabled()
    assert page.assignment_grid.is_read_only
    confirmed_cell = page.assignment_grid.item(0, 1)
    assert confirmed_cell is not None
    assert confirmed_cell.flags() & Qt.ItemFlag.ItemIsEnabled
    assert confirmed_cell.flags() & Qt.ItemFlag.ItemIsSelectable
    assert not confirmed_cell.flags() & Qt.ItemFlag.ItemIsEditable
    assert page._evaluation is not None
    assert page.individual_summary_table.rowCount() == 2
    assert page.individual_summary_table.columnCount() == 7
    assert not page.request_grid.isEnabled()
    assert not page.edit_notes_button.isEnabled()
    assert page.start_revision_button.isEnabled()
    page.set_generation_active(True)
    assert not page.start_revision_button.isEnabled()
    assert not page.version_history_button.isEnabled()
    page.set_generation_active(False)

    confirmed_month = months.list_months()[0]
    with monkeypatch.context() as context:
        context.setattr(
            service,
            "boundary_impacts",
            lambda _month_id: (
                BoundaryImpact(
                    "previous",
                    None,
                    VersionReference(str(uuid4()), 1),
                    (),
                    (),
                ),
            ),
        )
        page.reload()
        assert "前月 (未確定 → 版 1)" in page.warning_label.text()
        assert "月境界への影響はありません" in page.warning_label.text()
        assert any(
            (item := page.issue_table.item(row, 0)) is not None and item.text() == "隣接月の影響"
            for row in range(page.issue_table.rowCount())
        )
    with monkeypatch.context() as context:
        prior_month = replace(
            confirmed_month,
            shift_month_id=str(uuid4()),
            target_month="2027-03",
            status="revising",
        )
        context.setattr(months, "list_months", lambda: (confirmed_month, prior_month))
        context.setattr(service, "boundary_impacts", lambda _month_id: ())
        page._show_warnings(confirmed_month)
        assert "前月の確定版がありません。" not in page.warning_label.text()

    observed_info: list[str] = []
    monkeypatch.setattr(
        QMessageBox,
        "information",
        lambda _parent, _title, text: observed_info.append(str(text)),
    )
    target_id = months.list_targets(month_id)[0].shift_month_target_id
    assignment_before = months.list_assignments(target_id)
    page.assignment_grid.cellDoubleClicked.emit(0, 1)
    assert months.list_assignments(target_id) == assignment_before
    assert any("変更編集を開始" in message for message in observed_info)

    window.support_page.month_edit.setDate(QDate(2027, 4, 1))
    window.support_page.reload()
    assert not window.support_page.add_button.isEnabled()
    assert window.support_page.table.rowCount() == 1
    window.support_page.table.selectRow(0)
    assert not window.support_page.edit_button.isEnabled()
    assert "確定済みの月" in window.support_page.edit_status_label.text()

    page._start_revision()
    assert months.list_months()[0].status == "revising"
    assert page.status_label.text() == "変更編集中 (版 1 を変更中)"
    assert page.confirm_revision_button.isEnabled()
    assert page.discard_revision_button.isEnabled()
    assert not page.assignment_grid.is_read_only
    revising_cell = page.assignment_grid.item(0, 1)
    assert revising_cell is not None
    assert revising_cell.flags() & Qt.ItemFlag.ItemIsSelectable
    assert revising_cell.flags() & Qt.ItemFlag.ItemIsEditable
    assert page.request_grid.isEnabled()
    page.targets_table.selectRow(0)
    assert page.edit_notes_button.isEnabled()
    window.support_page.reload()
    assert window.support_page.add_button.isEnabled()

    target = months.list_targets(month_id)[0]
    original = months.list_assignments(target.shift_month_target_id)[0]
    snapshot = months.get_snapshot(month_id)
    alternate_shift = next(
        item.shift_type_id
        for item in snapshot.shift_types
        if item.shift_type_id != original.shift_type_id
    )
    months.save_assignments(
        month_id,
        ((target.shift_month_target_id, original.assignment_date),),
        alternate_shift,
    )
    page.reload()
    page._confirm_month()
    assert months.list_months()[0].status == "confirmed"
    assert page.status_label.text() == "確定 (版 2)"

    history_dialogs: list[VersionHistoryDialog] = []

    def inspect_history(dialog: VersionHistoryDialog) -> QDialog.DialogCode:
        history_dialogs.append(dialog)
        assert dialog.table.rowCount() == 2
        assert "交代に伴う変更" in dialog.details.toPlainText()
        assert "割当の変更" in dialog.details.toPlainText()
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(VersionHistoryDialog, "exec", inspect_history)
    page._show_version_history()
    assert len(history_dialogs) == 1

    page._start_revision()
    assert months.list_months()[0].status == "revising"
    original = next(
        item
        for item in months.list_assignments(target.shift_month_target_id)
        if item.assignment_date == original.assignment_date
    )
    months.save_assignments(
        month_id,
        ((target.shift_month_target_id, original.assignment_date),),
        None,
        is_fixed=True,
    )
    page.reload()
    question_text: list[str] = []
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda _parent, _title, text, *_args: (
            question_text.append(str(text)) or QMessageBox.StandardButton.Yes
        ),
    )
    page._discard_revision()
    assert "固定フラグ: 1 件" in question_text[0]
    assert "希望・備考・生成履歴の変更は戻りません" in question_text[0]
    assert months.list_months()[0].status == "confirmed"
    restored = months.list_assignments(target.shift_month_target_id)
    assert (
        next(item for item in restored if item.assignment_date == original.assignment_date).is_fixed
        is False
    )
    window.close()


@pytest.mark.parametrize("is_revision", [False, True])
@pytest.mark.parametrize("required_count,unconfirmed_count", [(0, 0), (1, 0), (0, 1), (1, 1)])
def test_confirmation_dialog_shows_only_required_reason_editors(
    confirmation_ui_database,
    qapp: QApplication,
    is_revision: bool,
    required_count: int,
    unconfirmed_count: int,
) -> None:
    _connection, service, _common, staff, target_ids = confirmation_ui_database
    months = service.months
    confirmations = service.confirmations
    assert months is not None and confirmations is not None
    month_id = months.create_month("2027-04", target_ids)
    months.start_drafting(month_id)
    preview = replace(
        confirmations.preview(month_id),
        required_violation_count=required_count,
        unconfirmed_support_count=unconfirmed_count,
    )
    parent = QWidget()
    dialog = ConfirmationDialog(
        preview,
        staff=staff,
        preferred_staff_id=None,
        targets=(),
        shift_types=(),
        attribute_names={},
        support_slots=(),
        is_revision=is_revision,
        parent=parent,
    )
    dialog.show()
    qapp.processEvents()

    assert dialog.change_reason.isVisible() == is_revision
    assert dialog.required_reason.isVisible() == bool(required_count)
    assert dialog.unconfirmed_reason.isVisible() == bool(unconfirmed_count)
    dialog.close()


def test_confirmation_dialog_blocks_integrity_issues_and_navigates_to_cell(
    confirmation_ui_database,
    qapp: QApplication,
) -> None:
    _connection, service, _common, staff, target_ids = confirmation_ui_database
    assert QApplication.instance() is qapp
    months = service.months
    confirmations = service.confirmations
    assert months is not None and confirmations is not None
    month_id = months.create_month("2027-04", target_ids)
    months.start_drafting(month_id)
    months.fill_default_holiday(month_id)
    preview = confirmations.preview(month_id)
    target = months.list_targets(month_id)[0]
    issue = EvaluationIssue(
        "integrity",
        None,
        target.shift_target_id,
        "2027-04-01",
        None,
        None,
        1,
        "件",
        None,
        "データ整合性に違反しています。",
    )
    evaluation = replace(preview.evaluation, issues=(issue,))
    invalid_preview = replace(
        preview,
        evaluation=evaluation,
        integrity_issues=(issue.message,),
        required_violation_count=1,
    )
    window = ShiftMainWindow(
        service,
        open_common_settings=lambda: None,
        open_backup_restore=lambda: None,
    )
    page = window.months_page
    page._evaluation = evaluation  # noqa: SLF001
    page._issue_targets = {  # noqa: SLF001
        target.shift_target_id: (target.shift_month_target_id, target.staff_name_snapshot)
    }
    snapshot = months.get_snapshot(month_id)
    page._update_issue_filters(snapshot)  # noqa: SLF001
    page._filter_issues()  # noqa: SLF001
    dialog = ConfirmationDialog(
        invalid_preview,
        staff=staff,
        preferred_staff_id=None,
        targets=(target,),
        shift_types=snapshot.shift_types,
        attribute_names={item.attribute_id: item.name for item in snapshot.attributes},
        support_slots=(),
        is_revision=False,
        parent=page,
    )
    dialog.staff_combo.setCurrentIndex(dialog.staff_combo.findData(staff[0].staff_id))
    dialog.required_reason.setPlainText("理由")
    dialog._update_validation()  # noqa: SLF001
    assert not dialog.confirm_button.isEnabled()
    dialog.integrity_issue_selected.connect(
        lambda index: page._navigate_to_confirmation_issue(invalid_preview, index)  # noqa: SLF001
    )
    dialog.integrity_issue_selected.emit(0)
    assert page.tabs.currentIndex() == 2
    assert page.assignment_grid.date_at(page.assignment_grid.currentColumn()) == "2027-04-01"
    window.close()


def test_generation_options_refresh_warnings_when_start_date_changes(qapp: QApplication) -> None:
    dialog = GenerationOptionsDialog(
        "2027-04",
        date(2027, 4, 1),
        time_limit_seconds=10,
        worker_count=2,
        warnings=("前月未確定です。",),
        preview_warnings=lambda selected: (
            "前月未確定です。",
            f"開始日前の空欄: {selected.day - 1}",
            "形式版 1 の写しです。",
        ),
    )
    assert dialog.warning_label.text() == "⚠ 前月未確定です。"
    dialog.start_date.setDate(QDate(2027, 4, 5))
    assert dialog.warning_label.text() == (
        "⚠ 前月未確定です。\n⚠ 開始日前の空欄: 4\n⚠ 形式版 1 の写しです。"
    )
    assert dialog.start_button.isEnabled()


def test_infeasibility_candidate_navigates_to_assignment_cell(
    month_ui_database, qapp: QApplication
) -> None:
    _connection, service, _common, _staff, target_ids = month_ui_database
    month_service = service.months
    assert month_service is not None
    month_id = month_service.create_month("2027-04", target_ids)
    month_service.start_drafting(month_id)
    window = ShiftMainWindow(
        service,
        open_common_settings=lambda: None,
        open_backup_restore=lambda: None,
    )
    page = window.months_page
    target = month_service.list_targets(month_id)[0]

    page.navigate_to_candidate(
        InfeasibilityCandidate(
            "shift_request",
            "request-rule",
            InfeasibilityScope.RULE_TARGET_DATE,
            target.shift_target_id,
            date(2027, 4, 2),
        )
    )

    cell = page.assignment_grid.currentItem()
    assert page.tabs.currentIndex() == 2
    assert cell is not None
    assert page.assignment_grid.date_at(cell.column()) == "2027-04-02"
    window.close()


def test_staffing_and_summary_reviews_refresh_after_support_changes(
    month_ui_database,
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, service, _, staff, target_ids = month_ui_database
    assert QApplication.instance() is qapp
    window = ShiftMainWindow(
        service,
        open_common_settings=lambda: None,
        open_backup_restore=lambda: None,
    )
    page = window.months_page
    month_service = service.months
    assert month_service is not None

    calendar_day = next(
        item
        for year in service.calendar.list_fiscal_years()
        for item in service.calendar.list_calendar_days(year.fiscal_year_id)
        if item.calendar_date == "2027-04-02"
    )
    service.calendar.save_staffing_requirements(
        calendar_day.day_type_id,
        tuple(StaffingRequirement(index, 1 if index in {18, 19} else 0) for index in range(48)),
    )
    service.constraints.save_rule(
        ConstraintRule(
            str(uuid4()),
            "preference_fulfillment_balance",
            "all",
            None,
            "preferred",
            1,
            True,
            0,
            None,
        ),
        is_new=True,
    )
    month_id = month_service.create_month("2027-04", target_ids)
    month_service.start_drafting(month_id)
    target = month_service.list_targets(month_id)[0]
    month_service.save_request(
        month_id,
        target.shift_month_target_id,
        request_date="2027-04-02",
        request_type="day_off",
        shift_type_id=None,
        start_time=None,
        end_time=None,
        ends_next_day=False,
        priority="high",
        entered_by_staff_id=staff[0].staff_id,
    )
    first_support_id = service.support_slots.save(
        support_slot_id=None,
        slot_date="2027-04-02",
        start_time="09:00",
        end_time="09:30",
        staff_count=1,
        source_name="未確定応援元",
        staff_name=None,
        notes="",
        status="unconfirmed",
        attribute_ids=(),
    )
    service.support_slots.save(
        support_slot_id=None,
        slot_date="2027-04-02",
        start_time="09:30",
        end_time="10:00",
        staff_count=1,
        source_name="中止応援元",
        staff_name=None,
        notes="",
        status="cancelled",
        attribute_ids=(),
    )

    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *_args: QMessageBox.StandardButton.Yes,
    )
    page.reload()
    page.staffing_date_edit.setDate(QDate(2027, 4, 2))
    page.tabs.setCurrentIndex(3)

    def staffing_cell_text(row: int, column: int) -> str:
        item = page.staffing_table.item(row, column)
        assert item is not None
        return item.text()

    assert page.staffing_table.rowCount() == 48
    first_interval = next(
        row
        for row in range(page.staffing_table.rowCount())
        if staffing_cell_text(row, 1) == "09:00〜09:30"
    )
    second_interval = next(
        row
        for row in range(page.staffing_table.rowCount())
        if staffing_cell_text(row, 1) == "09:30〜10:00"
    )
    assert staffing_cell_text(first_interval, 5) == "1"
    assert staffing_cell_text(first_interval, 8) == "0"
    assert staffing_cell_text(second_interval, 8) == "1"
    assert staffing_cell_text(second_interval, 11) == "中止枠あり"
    assert page.support_slot_table.rowCount() == 2
    support_header = page.assignment_grid.horizontalHeaderItem(2)
    assert support_header is not None
    assert "応援1枠" in support_header.text()
    assert "未確1" in support_header.text()
    assert "中止1" in support_header.text()
    assert "未確定応援元" in support_header.toolTip()
    assert support_header.background().color().name() == "#fde9c5"
    assert page.individual_summary_table.rowCount() == 2
    exclusions = []
    for row in range(page.balance_summary_table.rowCount()):
        item = page.balance_summary_table.item(row, 3)
        assert item is not None
        exclusions.append(item.text())
    assert any("対象者乙" in item and "努力目標の希望がありません" in item for item in exclusions)
    assert "前月の確定版がありません。" in page.warning_label.text()
    assert "前月末日からの勤務の翌日分は算入されていません。" in page.warning_label.text()
    assert "未確定の受入応援を必要人員に算入しています。" in page.warning_label.text()

    page.open_support_button.click()
    assert window.tabs.currentWidget() is window.support_page
    assert window.support_page.month_edit.date().toString("yyyy-MM") == "2027-04"
    service.support_slots.set_status(first_support_id, "confirmed")
    window.tabs.setCurrentWidget(page)

    assert page._evaluation is not None
    statuses = []
    for row in range(page.support_slot_table.rowCount()):
        item = page.support_slot_table.item(row, 5)
        assert item is not None
        statuses.append(item.text())
    assert "確定" in statuses
    first_interval = next(
        row
        for row in range(page.staffing_table.rowCount())
        if staffing_cell_text(row, 1) == "09:00〜09:30"
    )
    assert staffing_cell_text(first_interval, 4) == "1"
    assert staffing_cell_text(first_interval, 5) == "0"
    support_header = page.assignment_grid.horizontalHeaderItem(2)
    assert support_header is not None
    assert "未確" not in support_header.text()
    assert "中止1" in support_header.text()
    assert support_header.background().color().name() == "#e8e8e8"
    assert "未確定の受入応援を必要人員に算入しています。" not in page.warning_label.text()
    window.close()


def test_month_header_warns_when_assignment_crosses_daylight_saving_time(
    month_ui_database,
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, service, _, _, target_ids = month_ui_database
    assert QApplication.instance() is qapp
    monkeypatch.setattr(service, "timezone", lambda: "America/New_York")
    service.calendar.create_fiscal_year(2026)
    day_shift = next(item for item in service.list_shift_types() if item.name == "日勤")
    service.save_shift_type(
        replace(
            day_shift,
            abbreviation="DS",
            start_time="02:30",
            end_time="04:00",
            credited_hours_start="1.5",
            credited_hours_next_day="0",
        )
    )
    window = ShiftMainWindow(
        service,
        open_common_settings=lambda: None,
        open_backup_restore=lambda: None,
    )
    page = window.months_page
    month_service = service.months
    assert month_service is not None
    month_id = month_service.create_month("2027-03", target_ids)
    page.reload()
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *_args: QMessageBox.StandardButton.Yes,
    )
    page._start_drafting()
    target = month_service.list_targets(month_id)[0]
    shift_type = next(
        item
        for item in month_service.get_snapshot(month_id).shift_types
        if item.abbreviation == "DS"
    )
    month_service.save_assignments(
        month_id,
        ((target.shift_month_target_id, "2027-03-14"),),
        shift_type.shift_type_id,
    )
    page.reload()

    assert "サマータイムの影響があります。" in page.warning_label.text()
    window.close()


def test_common_reload_updates_request_staff_without_losing_editor_input(
    month_ui_database,
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, service, common, staff, target_ids = month_ui_database
    assert QApplication.instance() is qapp
    window = ShiftMainWindow(
        service,
        open_common_settings=lambda: None,
        open_backup_restore=lambda: None,
    )
    month_service = service.months
    assert month_service is not None
    month_id = month_service.create_month("2027-04", target_ids)
    window.reload()
    page = window.months_page
    page.request_staff_combo.setCurrentIndex(page.request_staff_combo.findData(staff[0].staff_id))
    dialog = ShiftRequestDialog(
        "2027-04-04",
        service.list_shift_types(),
        lambda _draft, _request_id: str(uuid4()),
        page,
    )
    dialog.type_combo.setCurrentIndex(dialog.type_combo.findData("unavailable"))
    dialog.start_time.setTime(QTime(12, 30))
    dialog.end_time.setTime(QTime(13, 30))

    active_replacement = CommonStaff(str(uuid4()), "新しい入力者", True)
    common.staff = (replace(staff[0], is_active=False), active_replacement)
    window.reload()
    assert page.request_staff_combo.count() == 1
    assert page.request_staff_combo.itemData(0) == active_replacement.staff_id
    assert service.get_last_request_staff_id() is None
    assert dialog.start_time.time() == QTime(12, 30)
    assert dialog.end_time.time() == QTime(13, 30)

    warnings: list[str] = []
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        lambda _parent, _title, text: warnings.append(text),
    )
    page.request_staff_combo.setCurrentIndex(-1)
    page._edit_requests_for_cell(0, 1)
    assert warnings == ["入力者を選択してください。"]
    assert (
        month_service.list_requests(month_service.list_targets(month_id)[0].shift_month_target_id)
        == ()
    )
    dialog.close()
    window.close()


def test_request_dialog_adds_and_deletes_a_request(
    month_ui_database,
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, service, _, staff, target_ids = month_ui_database
    assert QApplication.instance() is qapp
    month_service = service.months
    assert month_service is not None
    month_id = month_service.create_month("2027-04", target_ids)
    target = month_service.list_targets(month_id)[0]
    saved_requests: list[ShiftRequest] = []

    def save_request(draft: RequestDraft, request_id: str | None) -> str:
        identifier = request_id or str(uuid4())
        saved_requests.append(
            ShiftRequest(
                identifier,
                target.shift_month_target_id,
                draft.request_date,
                draft.request_type,
                draft.shift_type_id,
                draft.start_time,
                draft.end_time,
                draft.ends_next_day,
                draft.priority,
                staff[0].staff_id,
                staff[0].display_name,
                "2027-04-01T00:00:00Z",
            )
        )
        return identifier

    def delete_request(request_id: str) -> None:
        saved_requests[:] = [item for item in saved_requests if item.shift_request_id != request_id]

    def accept_request(dialog: ShiftRequestDialog) -> QDialog.DialogCode:
        dialog.type_combo.setCurrentIndex(dialog.type_combo.findData("day_off"))
        dialog.priority_combo.setCurrentIndex(dialog.priority_combo.findData("high"))
        dialog._save()
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(ShiftRequestDialog, "exec", accept_request)
    parent = QWidget()
    dialog = RequestsForDayDialog(
        target,
        "2027-04-05",
        (),
        service.list_shift_types(),
        save_request,
        delete_request,
        lambda: tuple(saved_requests),
        parent,
    )
    dialog._add()
    assert len(saved_requests) == 1
    assert saved_requests[0].request_type == "day_off"
    assert saved_requests[0].priority == "high"
    assert dialog.table.rowCount() == 1
    assert not dialog.edit_button.isEnabled()

    dialog.table.selectRow(0)
    assert dialog.edit_button.isEnabled()
    answers = iter((QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes))
    monkeypatch.setattr(QMessageBox, "question", lambda *_args: next(answers))
    dialog._delete()
    assert len(saved_requests) == 1
    dialog._delete()
    assert saved_requests == []
    assert dialog.table.rowCount() == 0
    dialog.close()
    parent.close()
