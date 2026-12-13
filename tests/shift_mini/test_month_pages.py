from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest
from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox, QWidget

from shift_mini.core.common_settings import CommonStaff
from shift_mini.core.master_contracts import TargetMonthlyConditionOverrides
from shift_mini.core.service import ShiftService
from shift_mini.db.migrations import open_database
from shift_mini.db.month_repositories import SQLiteMonthRepository
from shift_mini.db.repositories import SQLiteShiftMasterRepository
from shift_mini.ui.main_window import ShiftMainWindow
from shift_mini.ui.month_pages import (
    ShiftMonthsPage,
    _MonthCreationDialog,
    _MonthTargetDialog,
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
    assert "後続 PR" in page.placeholder_pages["希望"].text()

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

    page._delete_month()
    assert month_service.list_months() == ()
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
