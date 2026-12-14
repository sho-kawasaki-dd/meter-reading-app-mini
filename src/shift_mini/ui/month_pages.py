from __future__ import annotations

import logging
from datetime import date, timedelta

from PySide6.QtCore import QDate, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QKeyEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from shift_mini.core.evaluator import EvaluationResult
from shift_mini.core.generation_contracts import InfeasibilityCandidate
from shift_mini.core.master_contracts import ShiftTarget, ShiftType
from shift_mini.core.month_contracts import ShiftMonth, ShiftMonthTarget, ShiftRequest
from shift_mini.core.month_service import MonthPreparationError
from shift_mini.core.month_snapshot import MonthSnapshot
from shift_mini.core.service import ShiftService
from shift_mini.core.support_contracts import SupportSlot
from shift_mini.ui import ScrollableDialog, scrollable_layout
from shift_mini.ui.assignment_dialogs import ShiftAssignmentDialog
from shift_mini.ui.month_conditions_dialog import MonthConditionsDialog
from shift_mini.ui.month_grid import MonthDayDecoration, MonthPersonDayGrid
from shift_mini.ui.request_dialogs import (
    MonthTargetNotesDialog,
    RequestDraft,
    RequestsForDayDialog,
)

logger = logging.getLogger(__name__)
_MONTH_STATUSES = {"preparing": "準備中", "drafting": "作成中"}
_MASTER_TABS = {"対象者", "設定", "カレンダー", "勤務種類"}
_SUBTABS = ("対象者・備考", "希望", "シフト表", "充足", "集計", "違反・警告")
_ISSUE_CATEGORIES = {
    "integrity": "データ整合性",
    "required": "必須条件",
    "effort": "努力目標",
    "warning": "警告",
}
_ATTRIBUTE_TYPE_LABELS = {
    "position": "役職",
    "qualification": "資格",
    "label": "区分ラベル",
}


class _ShiftAssignmentGrid(MonthPersonDayGrid):
    shift_type_key_pressed = Signal(str)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.modifiers() == Qt.KeyboardModifier.NoModifier and event.text().strip():
            self.shift_type_key_pressed.emit(event.text())
            event.accept()
            return
        super().keyPressEvent(event)


class ShiftMonthsPage(QWidget):
    open_support_requested = Signal(str)
    generate_requested = Signal(str)
    history_requested = Signal(str)

    def __init__(self, service: ShiftService, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._service = service
        self._generation_active = False
        self._months: tuple[ShiftMonth, ...] = ()
        self._targets: tuple[ShiftMonthTarget, ...] = ()
        self._snapshot: MonthSnapshot | None = None
        layout = QVBoxLayout(self)

        controls = QHBoxLayout()
        self.month_combo = QComboBox(self)
        self.status_label = QLabel("対象月がありません。", self)
        self.create_button = QPushButton("月を作成", self)
        self.start_drafting_button = QPushButton("案の作成を開始", self)
        self.delete_button = QPushButton("月を削除", self)
        self.add_target_button = QPushButton("対象者を追加", self)
        self.remove_target_button = QPushButton("対象者を除外", self)
        self.refresh_button = QPushButton("設定を取り直す", self)
        for widget in (
            QLabel("対象月", self),
            self.month_combo,
            self.status_label,
            self.create_button,
            self.start_drafting_button,
            self.delete_button,
            self.add_target_button,
            self.remove_target_button,
            self.refresh_button,
        ):
            controls.addWidget(widget)
        layout.addLayout(controls)

        self.warning_label = QLabel(self)
        self.warning_label.setWordWrap(True)
        layout.addWidget(self.warning_label)

        self.tabs = QTabWidget(self)
        self.targets_table = QTableWidget(0, 3, self.tabs)
        self.targets_table.setHorizontalHeaderLabels(("対象者", "警告", "備考"))
        self.targets_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.targets_table.horizontalHeader().setStretchLastSection(True)
        target_page = QWidget(self.tabs)
        target_layout = QVBoxLayout(target_page)
        target_layout.addWidget(self.targets_table)
        self.edit_monthly_conditions_button = QPushButton("月間条件を編集", target_page)
        target_layout.addWidget(self.edit_monthly_conditions_button)
        self.edit_notes_button = QPushButton("備考を編集", target_page)
        target_layout.addWidget(self.edit_notes_button)
        self.tabs.addTab(target_page, _SUBTABS[0])
        request_page = QWidget(self.tabs)
        request_layout = QVBoxLayout(request_page)
        request_controls = QHBoxLayout()
        request_controls.addWidget(QLabel("入力者", request_page))
        self.request_staff_combo = QComboBox(request_page)
        request_controls.addWidget(self.request_staff_combo)
        request_controls.addStretch()
        request_layout.addLayout(request_controls)
        request_layout.addWidget(
            QLabel("セルを選択してダブルクリックすると希望を編集できます。", request_page)
        )
        self.request_grid = MonthPersonDayGrid(request_page)
        request_layout.addWidget(self.request_grid)
        self.tabs.addTab(request_page, _SUBTABS[1])

        assignment_page = QWidget(self.tabs)
        assignment_layout = QVBoxLayout(assignment_page)
        assignment_controls = QHBoxLayout()
        self.assignment_shift_type_combo = QComboBox(assignment_page)
        self.assign_button = QPushButton("選択セルに設定", assignment_page)
        self.clear_assignment_button = QPushButton("割当を解除", assignment_page)
        self.fix_assignment_button = QPushButton("固定", assignment_page)
        self.unfix_assignment_button = QPushButton("固定解除", assignment_page)
        self.fill_holiday_button = QPushButton("空欄を既定の休日で埋める", assignment_page)
        self.generate_button = QPushButton("自動生成", assignment_page)
        self.generation_history_button = QPushButton("生成履歴", assignment_page)
        for widget in (
            QLabel("勤務種類", assignment_page),
            self.assignment_shift_type_combo,
            self.assign_button,
            self.clear_assignment_button,
            self.fix_assignment_button,
            self.unfix_assignment_button,
            self.fill_holiday_button,
            self.generate_button,
            self.generation_history_button,
        ):
            assignment_controls.addWidget(widget)
        assignment_layout.addLayout(assignment_controls)
        assignment_layout.addWidget(
            QLabel(
                "セルを選択して勤務種類を設定します。ダブルクリックで1セルを編集でき、"
                "略号のキー入力でも割り当てられます。",
                assignment_page,
            )
        )
        assignment_layout.addWidget(
            QLabel("受入応援: 確定＝青 / 未確定＝橙 / 中止あり＝灰", assignment_page)
        )
        self.assignment_grid = _ShiftAssignmentGrid(assignment_page)
        self.assignment_grid.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        assignment_layout.addWidget(self.assignment_grid)
        self.tabs.addTab(assignment_page, _SUBTABS[2])

        staffing_page = QWidget(self.tabs)
        staffing_layout = QVBoxLayout(staffing_page)
        staffing_controls = QHBoxLayout()
        staffing_controls.addWidget(QLabel("日付", staffing_page))
        self.staffing_date_edit = QDateEdit(staffing_page)
        self.staffing_date_edit.setCalendarPopup(True)
        self.staffing_date_edit.setDisplayFormat("yyyy-MM-dd")
        staffing_controls.addWidget(self.staffing_date_edit)
        self.open_support_button = QPushButton("受入応援枠を開く", staffing_page)
        staffing_controls.addWidget(self.open_support_button)
        staffing_controls.addStretch()
        staffing_layout.addLayout(staffing_controls)
        self.staffing_table = QTableWidget(0, 12, staffing_page)
        self.staffing_table.setHorizontalHeaderLabels(
            (
                "対象",
                "区間",
                "基準最低人数",
                "基準上限人数",
                "確定応援",
                "未確定応援",
                "自現場必要",
                "割当",
                "不足",
                "過剰",
                "中止枠",
                "不足の区分",
            )
        )
        self.staffing_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.staffing_table.horizontalHeader().setStretchLastSection(True)
        self.staffing_table.setMaximumHeight(300)
        staffing_layout.addWidget(self.staffing_table)
        staffing_layout.addWidget(QLabel("対象月の受入応援枠", staffing_page))
        self.support_slot_table = QTableWidget(0, 6, staffing_page)
        self.support_slot_table.setHorizontalHeaderLabels(
            ("日付", "時間帯", "派遣元", "人数", "属性", "状態")
        )
        self.support_slot_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.support_slot_table.horizontalHeader().setStretchLastSection(True)
        self.support_slot_table.setMaximumHeight(180)
        staffing_layout.addWidget(self.support_slot_table)
        self.tabs.addTab(staffing_page, _SUBTABS[3])

        summary_page = QWidget(self.tabs)
        summary_layout = QVBoxLayout(summary_page)
        summary_layout.addWidget(QLabel("対象者別集計", summary_page))
        self.individual_summary_table = QTableWidget(0, 6, summary_page)
        self.individual_summary_table.setHorizontalHeaderLabels(
            ("対象者", "就業時間", "就業日数", "公休数", "公出数", "希望充足率")
        )
        self.individual_summary_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.individual_summary_table.horizontalHeader().setStretchLastSection(True)
        self.individual_summary_table.setMaximumHeight(300)
        summary_layout.addWidget(self.individual_summary_table)
        summary_layout.addWidget(QLabel("平準化と評価対象外", summary_page))
        self.balance_summary_table = QTableWidget(0, 4, summary_page)
        self.balance_summary_table.setHorizontalHeaderLabels(
            ("指標", "範囲", "評価値", "除外者・理由")
        )
        self.balance_summary_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.balance_summary_table.horizontalHeader().setStretchLastSection(True)
        summary_layout.addWidget(self.balance_summary_table)
        self.tabs.addTab(summary_page, _SUBTABS[4])

        issue_page = QWidget(self.tabs)
        issue_layout = QVBoxLayout(issue_page)
        issue_filters = QHBoxLayout()
        self.issue_category_filter = QComboBox(issue_page)
        self.issue_rule_filter = QComboBox(issue_page)
        self.issue_target_filter = QComboBox(issue_page)
        self.issue_date_filter = QComboBox(issue_page)
        for label, combo in (
            ("区分", self.issue_category_filter),
            ("ルール", self.issue_rule_filter),
            ("対象", self.issue_target_filter),
            ("日付", self.issue_date_filter),
        ):
            issue_filters.addWidget(QLabel(label, issue_page))
            issue_filters.addWidget(combo)
        issue_layout.addLayout(issue_filters)
        self.labor_law_note = QLabel("労働基準法の警告は、法的な適合を保証しません。", issue_page)
        issue_layout.addWidget(self.labor_law_note)
        self.issue_table = QTableWidget(0, 5, issue_page)
        self.issue_table.setHorizontalHeaderLabels(("区分", "ルール", "対象", "日付", "内容"))
        self.issue_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.issue_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.issue_table.horizontalHeader().setStretchLastSection(True)
        issue_layout.addWidget(self.issue_table)
        self.tabs.addTab(issue_page, _SUBTABS[5])

        self._evaluation: EvaluationResult | None = None
        self._issue_targets: dict[str, tuple[str, str]] = {}
        self._shift_types_by_id: dict[str, ShiftType] = {}
        self._issue_rule_labels: dict[str, str] = {}
        self._assigned_grid_cells: set[tuple[int, int]] = set()
        self._typed_abbreviation = ""
        self._abbreviation_timer = QTimer(self)
        self._abbreviation_timer.setSingleShot(True)
        self._abbreviation_timer.timeout.connect(self._commit_abbreviation)

        layout.addWidget(self.tabs)

        self.create_button.clicked.connect(self._create_month)
        self.start_drafting_button.clicked.connect(self._start_drafting)
        self.delete_button.clicked.connect(self._delete_month)
        self.add_target_button.clicked.connect(self._add_target)
        self.remove_target_button.clicked.connect(self._remove_target)
        self.refresh_button.clicked.connect(self._refresh_month)
        self.month_combo.currentIndexChanged.connect(self._month_changed)
        self.targets_table.itemSelectionChanged.connect(self._selection_changed)
        self.edit_monthly_conditions_button.clicked.connect(self._edit_monthly_conditions)
        self.edit_notes_button.clicked.connect(self._edit_notes)
        self.request_staff_combo.currentIndexChanged.connect(self._request_staff_changed)
        self.request_grid.cellDoubleClicked.connect(self._edit_requests_for_cell)
        self.assign_button.clicked.connect(self._assign_selected_cells)
        self.clear_assignment_button.clicked.connect(self._clear_selected_assignments)
        self.fix_assignment_button.clicked.connect(self._fix_selected_assignments)
        self.unfix_assignment_button.clicked.connect(self._unfix_selected_assignments)
        self.fill_holiday_button.clicked.connect(self._fill_default_holiday)
        self.generate_button.clicked.connect(self._request_generation)
        self.generation_history_button.clicked.connect(self._request_history)
        self.assignment_grid.shift_type_key_pressed.connect(self._assign_by_abbreviation)
        self.assignment_grid.cellDoubleClicked.connect(self._edit_assignment_for_cell)
        for combo in (
            self.issue_category_filter,
            self.issue_rule_filter,
            self.issue_target_filter,
            self.issue_date_filter,
        ):
            combo.currentIndexChanged.connect(self._filter_issues)
        self.issue_table.cellClicked.connect(self._navigate_to_issue)
        self._update_enabled()
        self.reload()
        self.staffing_date_edit.dateChanged.connect(self._show_staffing_review)
        self.open_support_button.clicked.connect(self._open_support_page)

    def reload(self) -> None:
        month_service = self._service.months
        self._reload_request_staff()
        if month_service is None:
            self._months = ()
            self._targets = ()
            self.month_combo.clear()
            self.status_label.setText("月間シフトの実行情報がありません。")
            self.warning_label.clear()
            self.request_grid.clear_month()
            self._update_enabled()
            return

        selected_id = self._selected_month_id()
        try:
            self._months = month_service.list_months()
            self.month_combo.blockSignals(True)
            self.month_combo.clear()
            for month in self._months:
                status = _MONTH_STATUSES.get(month.status, "未対応")
                self.month_combo.addItem(f"{month.target_month} ({status})", month.shift_month_id)
            selected_index = next(
                (
                    index
                    for index, month in enumerate(self._months)
                    if month.shift_month_id == selected_id
                ),
                0,
            )
            if self._months:
                self.month_combo.setCurrentIndex(selected_index)
            self.month_combo.blockSignals(False)
            self._month_changed()
        except Exception:
            self.month_combo.blockSignals(False)
            logger.exception("月間シフトを読み込めませんでした。")
            self._months = ()
            self._targets = ()
            self.month_combo.clear()
            self.status_label.setText("月間シフトを読み込めません。")
            self.warning_label.clear()
            self.targets_table.setRowCount(0)
            self._update_enabled()
            QMessageBox.critical(self, "月間シフトを表示できません", "一覧を読み込めませんでした。")

    def has_unsaved_changes(self) -> bool:
        return False

    def selected_month(self) -> ShiftMonth | None:
        return self._selected_month()

    def set_generation_active(self, active: bool) -> None:
        self._generation_active = active
        self._update_enabled()

    def _selected_month_id(self) -> str | None:
        value = self.month_combo.currentData()
        return None if value is None else str(value)

    def _selected_month(self) -> ShiftMonth | None:
        identifier = self._selected_month_id()
        return next((month for month in self._months if month.shift_month_id == identifier), None)

    def _selected_target(self) -> ShiftMonthTarget | None:
        row = self.targets_table.currentRow()
        if row < 0:
            return None
        item = self.targets_table.item(row, 0)
        if item is None:
            return None
        identifier = item.data(Qt.ItemDataRole.UserRole)
        return next(
            (target for target in self._targets if target.shift_month_target_id == identifier),
            None,
        )

    def _month_changed(self, *_: object) -> None:
        month = self._selected_month()
        month_service = self._service.months
        self.targets_table.setRowCount(0)
        self._targets = ()
        if month is None or month_service is None:
            self.status_label.setText("対象月がありません。")
            self.warning_label.clear()
            self._snapshot = None
            self.request_grid.clear_month()
            self.assignment_grid.clear_month()
            self.issue_table.setRowCount(0)
            self._evaluation = None
            self._refresh_review_views()
            self._update_enabled()
            return
        try:
            self._targets = month_service.list_targets(month.shift_month_id)
            self.status_label.setText(_MONTH_STATUSES.get(month.status, "未対応"))
            self._show_targets()
            self._show_requests(month)
            self._show_assignments(month)
            self._show_warnings(month)
        except Exception:
            logger.exception("対象月の詳細を読み込めませんでした。")
            self.status_label.setText("対象月の詳細を読み込めません。")
            self.warning_label.clear()
            self._snapshot = None
            self.request_grid.clear_month()
            self.assignment_grid.clear_month()
            self.issue_table.setRowCount(0)
            self._evaluation = None
            self._refresh_review_views()
            QMessageBox.critical(
                self, "対象月を表示できません", "対象月の詳細を読み込めませんでした。"
            )
        self._update_enabled()

    def _show_targets(self) -> None:
        staff_by_id = {
            staff.staff_id: staff for staff in self._service.list_staff(include_inactive=True)
        }
        self.targets_table.setRowCount(len(self._targets))
        for row, target in enumerate(self._targets):
            staff = staff_by_id.get(target.staff_id)
            display_name = staff.display_name if staff is not None else target.staff_name_snapshot
            warning = (
                "担当者が無効、または見つかりません。"
                if staff is None or not staff.is_active
                else ""
            )
            values = (
                display_name,
                warning,
                target.notes,
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setData(Qt.ItemDataRole.UserRole, target.shift_month_target_id)
                self.targets_table.setItem(row, column, item)
                if warning:
                    item.setToolTip("共通担当者が無効、または見つかりません。")
        self._selection_changed()

    def _show_requests(self, month: ShiftMonth) -> None:
        month_service = self._service.months
        if month_service is None:
            self.request_grid.clear_month()
            return
        snapshot = month_service.get_snapshot(month.shift_month_id)
        staff_by_id = {
            staff.staff_id: staff for staff in self._service.list_staff(include_inactive=True)
        }
        shift_types = {item.shift_type_id: item for item in snapshot.shift_types}
        request_labels = {
            "fixed_leave": "固定",
            "unavailable": "勤務不可",
            "part_available": "勤務可能",
            "day_off": "休み",
            "shift_type_want": "希望",
            "shift_type_avoid": "回避",
        }
        cell_texts: dict[tuple[str, str], str] = {}
        for target in self._targets:
            for request in month_service.list_requests(target.shift_month_target_id):
                details = [request_labels[request.request_type]]
                shift_type = shift_types.get(request.shift_type_id or "")
                if shift_type is not None:
                    details.append(shift_type.abbreviation)
                elif request.request_type == "unavailable" and request.start_time is None:
                    details.append("終日")
                elif request.start_time is not None:
                    details.append(f"{request.start_time}〜{request.end_time}")
                    if request.ends_next_day:
                        details.append("翌日")
                if request.priority is not None:
                    details.append({"high": "高", "medium": "中", "low": "低"}[request.priority])
                key = (target.shift_month_target_id, request.request_date)
                cell_texts[key] = "\n".join(
                    filter(
                        None,
                        (
                            cell_texts.get(key),
                            " ".join(details),
                        ),
                    )
                )
        self.request_grid.set_month(
            self._targets,
            snapshot.calendar_days,
            {item.day_type_id: item.name for item in snapshot.day_types},
            {
                target.shift_month_target_id: (
                    staff_by_id[target.staff_id].display_name
                    if target.staff_id in staff_by_id
                    else target.staff_name_snapshot
                )
                for target in self._targets
            },
            {
                target_row.shift_month_target_id: (
                    snapshot_target.employment_start_date,
                    snapshot_target.employment_end_date,
                )
                for target_row in self._targets
                for snapshot_target in snapshot.targets
                if snapshot_target.shift_target_id == target_row.shift_target_id
            },
            cell_texts,
        )

    def _show_assignments(self, month: ShiftMonth) -> None:
        month_service = self._service.months
        if month_service is None:
            self.assignment_grid.clear_month()
            self._evaluation = None
            return
        snapshot = month_service.get_snapshot(month.shift_month_id)
        self._snapshot = snapshot
        first_date = QDate.fromString(
            snapshot.calendar_days[0].calendar_date, Qt.DateFormat.ISODate
        )
        last_date = QDate.fromString(
            snapshot.calendar_days[-1].calendar_date, Qt.DateFormat.ISODate
        )
        selected_date = self.staffing_date_edit.date()
        self.staffing_date_edit.blockSignals(True)
        self.staffing_date_edit.setDateRange(first_date, last_date)
        if not first_date <= selected_date <= last_date:
            self.staffing_date_edit.setDate(first_date)
        self.staffing_date_edit.blockSignals(False)
        self._shift_types_by_id = {item.shift_type_id: item for item in snapshot.shift_types}
        self.assignment_shift_type_combo.blockSignals(True)
        self.assignment_shift_type_combo.clear()
        for shift_type in snapshot.shift_types:
            self.assignment_shift_type_combo.addItem(
                f"{shift_type.abbreviation} — {shift_type.name}", shift_type.shift_type_id
            )
        self.assignment_shift_type_combo.blockSignals(False)

        staff_by_id = {
            staff.staff_id: staff for staff in self._service.list_staff(include_inactive=True)
        }
        snapshot_targets = {item.shift_target_id: item for item in snapshot.targets}
        self._assigned_grid_cells.clear()
        self._issue_targets = {
            item.shift_target_id: (
                target.shift_month_target_id,
                (
                    staff_by_id[target.staff_id].display_name
                    if target.staff_id in staff_by_id
                    else target.staff_name_snapshot
                ),
            )
            for target in self._targets
            if (item := snapshot_targets.get(target.shift_target_id)) is not None
        }
        assignments_by_cell = {
            (target.shift_month_target_id, item.assignment_date): item
            for target in self._targets
            for item in month_service.list_assignments(target.shift_month_target_id)
        }
        requests_by_cell = {
            (target.shift_month_target_id, item.request_date)
            for target in self._targets
            for item in month_service.list_requests(target.shift_month_target_id)
        }
        support_slots = self._service.support_slots.list_month(month.target_month)
        cell_texts: dict[tuple[str, str], str] = {key: "希" for key in requests_by_cell}
        for (target_id, assignment_date), assignment in assignments_by_cell.items():
            shift_type = self._shift_types_by_id.get(assignment.shift_type_id)
            if shift_type is None:
                continue
            markers = []
            if assignment.is_fixed:
                markers.append("◆")
            if (target_id, assignment_date) in requests_by_cell:
                markers.append("希")
            cell_texts[(target_id, assignment_date)] = shift_type.abbreviation + (
                " " + " ".join(markers) if markers else ""
            )
        self.assignment_grid.set_month(
            self._targets,
            snapshot.calendar_days,
            {item.day_type_id: item.name for item in snapshot.day_types},
            {
                target.shift_month_target_id: (
                    staff_by_id[target.staff_id].display_name
                    if target.staff_id in staff_by_id
                    else target.staff_name_snapshot
                )
                for target in self._targets
            },
            {
                target.shift_month_target_id: (
                    snapshot_target.employment_start_date,
                    snapshot_target.employment_end_date,
                )
                for target in self._targets
                if (snapshot_target := snapshot_targets.get(target.shift_target_id)) is not None
            },
            cell_texts,
            _support_day_decorations(support_slots),
        )
        for (target_id, assignment_date), assignment in assignments_by_cell.items():
            row = next(
                (
                    index
                    for index, target in enumerate(self._targets)
                    if target.shift_month_target_id == target_id
                ),
                None,
            )
            column = next(
                (
                    index
                    for index in range(1, self.assignment_grid.columnCount())
                    if self.assignment_grid.date_at(index) == assignment_date
                ),
                None,
            )
            if row is None or column is None:
                continue
            self._assigned_grid_cells.add((row, column))
            item = self.assignment_grid.item(row, column)
            shift_type = self._shift_types_by_id.get(assignment.shift_type_id)
            if item is not None and shift_type is not None:
                item.setBackground(QBrush(QColor(shift_type.display_color)))
                item.setToolTip(
                    f"{shift_type.name}"
                    f"{'・固定' if assignment.is_fixed else ''}"
                    f"{'・希望あり' if (target_id, assignment_date) in requests_by_cell else ''}"
                )

        self.assignment_grid.setEnabled(month.status == "drafting")
        self._evaluation = (
            self._service.evaluate_month(month.shift_month_id)
            if month.status == "drafting"
            else None
        )
        self._update_issue_filters(snapshot)
        if self._evaluation is not None:
            self._highlight_issue_cells()
        self._filter_issues()
        self._refresh_review_views()

    def _refresh_review_views(self) -> None:
        self._show_staffing_review()
        self._show_summary_review()

    def _show_staffing_review(self, *_args: object) -> None:
        self.staffing_table.setRowCount(0)
        month = self._selected_month()
        if month is None:
            self.support_slot_table.setRowCount(0)
            return

        attributes = (
            {}
            if self._snapshot is None
            else {
                item.attribute_id: (
                    f"{_ATTRIBUTE_TYPE_LABELS.get(item.attribute_type, item.attribute_type)}: "
                    f"{item.name}"
                )
                for item in self._snapshot.attributes
            }
        )
        date_text = self.staffing_date_edit.date().toString(Qt.DateFormat.ISODate)
        points = (
            ()
            if self._evaluation is None
            else tuple(item for item in self._evaluation.staffing if item.date == date_text)
        )
        self.staffing_table.setRowCount(len(points))
        for row, point in enumerate(points):
            start_minute = point.interval_index * 30
            end_minute = start_minute + 30
            target_label = (
                "一般"
                if point.attribute_id is None
                else attributes.get(point.attribute_id, point.attribute_id)
            )
            shortage_reason = (
                {
                    "unconfirmed_support": "未確定応援を含めても不足",
                    "cancelled_support": "中止枠あり",
                    "shortage": "通常不足",
                }.get(point.shortage_source or "", "")
                if point.shortage
                else ""
            )
            values = (
                target_label,
                (
                    f"{start_minute // 60:02}:{start_minute % 60:02}〜"
                    f"{end_minute // 60:02}:{end_minute % 60:02}"
                ),
                str(point.minimum_staff),
                "—" if point.maximum_staff is None else str(point.maximum_staff),
                str(point.confirmed_support),
                str(point.unconfirmed_support),
                str(point.own_required),
                str(point.assigned_staff),
                str(point.shortage),
                str(point.excess),
                str(point.cancelled_support),
                shortage_reason or "—",
            )
            for column, value in enumerate(values):
                self.staffing_table.setItem(row, column, QTableWidgetItem(value))

        try:
            slots = self._service.support_slots.list_month(month.target_month)
        except Exception:
            logger.exception("受入応援枠の一覧を読み込めませんでした。")
            self.support_slot_table.setRowCount(0)
            QMessageBox.critical(self, "受入応援枠を表示できません", "一覧を読み込めませんでした。")
            return
        self.support_slot_table.setRowCount(len(slots))
        attribute_names = {
            item.attribute_id: item.name
            for item in (() if self._snapshot is None else self._snapshot.attributes)
        }
        for row, slot in enumerate(slots):
            values = (
                slot.slot_date,
                f"{slot.start_time}〜{slot.end_time}",
                slot.source_name,
                str(slot.staff_count),
                "、".join(
                    attribute_names.get(identifier, identifier) for identifier in slot.attribute_ids
                ),
                _support_status_label(slot.status),
            )
            for column, value in enumerate(values):
                self.support_slot_table.setItem(row, column, QTableWidgetItem(value))

    def _show_summary_review(self) -> None:
        self.individual_summary_table.setRowCount(0)
        self.balance_summary_table.setRowCount(0)
        if self._evaluation is None:
            return

        conversion_unit = (
            2 if self._snapshot is None or self._snapshot.settings.conversion_unit == "1" else 1
        )
        self.individual_summary_table.setRowCount(len(self._evaluation.individuals))
        for row, summary in enumerate(self._evaluation.individuals):
            target_name = self._issue_targets.get(summary.target_id, ("", summary.target_id))[1]
            preference_rate = (
                "—"
                if summary.preference_fulfillment_per_mille is None
                else f"{_format_per_mille(summary.preference_fulfillment_per_mille)}"
                f" ({summary.fulfilled_preference_weight}/{summary.total_preference_weight})"
            )
            values = (
                target_name,
                _format_minutes(summary.work_minutes),
                _format_workday_units(summary.workday_units, conversion_unit),
                str(summary.days_off),
                str(summary.public_work_days),
                preference_rate,
            )
            for column, value in enumerate(values):
                self.individual_summary_table.setItem(row, column, QTableWidgetItem(value))

        if not self._evaluation.balances:
            self.balance_summary_table.setRowCount(1)
            self.balance_summary_table.setItem(0, 0, QTableWidgetItem("平準化ルールがありません。"))
            return

        display_names = {
            target_id: name for target_id, (_row_id, name) in self._issue_targets.items()
        }
        self.balance_summary_table.setRowCount(len(self._evaluation.balances))
        for row, balance in enumerate(self._evaluation.balances):
            metric_label = {
                "work_hours_balance": "就業時間の平準化",
                "preference_fulfillment_balance": "希望充足率の平準化",
            }.get(balance.metric, balance.metric)
            range_text = (
                "—"
                if balance.range_per_mille is None
                else _format_per_mille(balance.range_per_mille)
            )
            values_text = (
                "、".join(
                    f"{display_names.get(item.target_id, item.target_id)} "
                    f"{_format_per_mille(item.per_mille)}"
                    for item in balance.values
                )
                or "—"
            )
            excluded_text = (
                "、".join(
                    f"{display_names.get(item.target_id, item.target_id)}: {item.reason}"
                    for item in balance.excluded
                )
                or "—"
            )
            for column, value in enumerate((metric_label, range_text, values_text, excluded_text)):
                self.balance_summary_table.setItem(row, column, QTableWidgetItem(value))

    def _open_support_page(self) -> None:
        month = self._selected_month()
        if month is not None:
            self.open_support_requested.emit(month.target_month)

    def _update_issue_filters(self, snapshot: MonthSnapshot) -> None:
        issues = () if self._evaluation is None else self._evaluation.issues
        categories = sorted({item.category for item in issues})
        rules = sorted({item.rule_id for item in issues if item.rule_id is not None})
        targets = sorted({item.target_id for item in issues if item.target_id is not None})
        dates = sorted({item.date for item in issues if item.date is not None})
        self._issue_rule_labels = {
            item.constraint_rule_id: item.rule_type for item in snapshot.constraint_rules
        }
        self._set_filter_items(
            self.issue_category_filter,
            tuple((value, _ISSUE_CATEGORIES.get(value, value)) for value in categories),
        )
        self._set_filter_items(
            self.issue_rule_filter,
            tuple((value, self._issue_rule_labels.get(value, value)) for value in rules),
        )
        self._set_filter_items(
            self.issue_target_filter,
            tuple((value, self._issue_targets.get(value, ("", value))[1]) for value in targets),
        )
        self._set_filter_items(
            self.issue_date_filter,
            tuple((value, value) for value in dates),
        )

    @staticmethod
    def _set_filter_items(combo: QComboBox, values: tuple[tuple[str, str], ...]) -> None:
        selected = combo.currentData()
        combo.blockSignals(True)
        combo.clear()
        combo.addItem("すべて", None)
        for value, label in values:
            combo.addItem(label, value)
        index = combo.findData(selected)
        combo.setCurrentIndex(index if index >= 0 else 0)
        combo.blockSignals(False)

    def _highlight_issue_cells(self) -> None:
        if self._evaluation is None:
            return
        cell_messages: dict[tuple[int, int], set[str]] = {}
        for issue in self._evaluation.issues:
            target_row_id = (
                None
                if issue.target_id is None
                else self._issue_targets.get(issue.target_id, (None, ""))[0]
            )
            rows = tuple(
                range(self.assignment_grid.rowCount())
                if target_row_id is None
                else (
                    index
                    for index, target in enumerate(self._targets)
                    if target.shift_month_target_id == target_row_id
                )
            )
            columns = tuple(
                range(1, self.assignment_grid.columnCount())
                if issue.date is None
                else (
                    index
                    for index in range(1, self.assignment_grid.columnCount())
                    if self.assignment_grid.date_at(index) == issue.date
                )
            )
            background = QColor("#fff2cc" if issue.category == "warning" else "#ffd6d6")
            for row in rows:
                for column in columns:
                    item = self.assignment_grid.item(row, column)
                    if item is None or not item.flags() & Qt.ItemFlag.ItemIsEnabled:
                        continue
                    if (row, column) not in self._assigned_grid_cells:
                        item.setBackground(QBrush(background))
                    foreground = QColor("#855800" if issue.category == "warning" else "#a00000")
                    item.setForeground(QBrush(foreground))
                    font: QFont = item.font()
                    font.setBold(True)
                    item.setFont(font)
                    if not item.text().startswith("⚠ "):
                        item.setText(f"⚠ {item.text()}")
                    messages = cell_messages.setdefault((row, column), set())
                    if issue.message not in messages:
                        item.setToolTip("\n".join(filter(None, (item.toolTip(), issue.message))))
                        messages.add(issue.message)

    def _filter_issues(self, *_args: object) -> None:
        self.issue_table.setRowCount(0)
        if self._evaluation is None:
            return
        selected = (
            self.issue_category_filter.currentData(),
            self.issue_rule_filter.currentData(),
            self.issue_target_filter.currentData(),
            self.issue_date_filter.currentData(),
        )
        for issue_index, issue in enumerate(self._evaluation.issues):
            values = (issue.category, issue.rule_id, issue.target_id, issue.date)
            if any(
                wanted is not None and wanted != value
                for wanted, value in zip(selected, values, strict=True)
            ):
                continue
            row = self.issue_table.rowCount()
            self.issue_table.insertRow(row)
            target_name = (
                "全体"
                if issue.target_id is None
                else self._issue_targets.get(issue.target_id, ("", issue.target_id))[1]
            )
            display_values = (
                _ISSUE_CATEGORIES.get(issue.category, issue.category),
                self._issue_rule_labels.get(issue.rule_id or "", issue.rule_id or "—"),
                target_name,
                issue.date or "—",
                issue.message,
            )
            for column, value in enumerate(display_values):
                item = QTableWidgetItem(value)
                item.setData(Qt.ItemDataRole.UserRole, issue_index)
                self.issue_table.setItem(row, column, item)

    def _navigate_to_issue(self, row: int, _column: int) -> None:
        if self._evaluation is None:
            return
        item = self.issue_table.item(row, 0)
        if item is None:
            return
        issue_index = item.data(Qt.ItemDataRole.UserRole)
        if type(issue_index) is not int or not 0 <= issue_index < len(self._evaluation.issues):
            return
        issue = self._evaluation.issues[issue_index]
        target_row_id = (
            None
            if issue.target_id is None
            else self._issue_targets.get(issue.target_id, (None, ""))[0]
        )
        target_row = next(
            (
                index
                for index, target in enumerate(self._targets)
                if target.shift_month_target_id == target_row_id
            ),
            0,
        )
        column = next(
            (
                index
                for index in range(1, self.assignment_grid.columnCount())
                if self.assignment_grid.date_at(index) == issue.date
            ),
            None,
        )
        if column is None:
            return
        cell = self.assignment_grid.item(target_row, column)
        if cell is not None:
            self.tabs.setCurrentIndex(2)
            self.assignment_grid.setCurrentCell(target_row, column)
            self.assignment_grid.scrollToItem(cell)

    def _selected_assignment_cells(self) -> tuple[tuple[str, str], ...]:
        cells = {
            (target_id, assignment_date)
            for index in self.assignment_grid.selectionModel().selectedIndexes()
            if index.column() > 0
            and (target_id := self.assignment_grid.target_id_at(index.row())) is not None
            and (assignment_date := self.assignment_grid.date_at(index.column())) is not None
        }
        return tuple(sorted(cells))

    def _save_assignment_cells(
        self,
        cells: tuple[tuple[str, str], ...],
        *,
        shift_type_id: str | None,
        is_fixed: bool | None = None,
    ) -> None:
        month_service = self._service.months
        month = self._selected_month()
        if month_service is None or month is None:
            return
        if not cells:
            QMessageBox.information(
                self, "割当を編集できません", "編集するセルを選択してください。"
            )
            return
        try:
            month_service.save_assignments(
                month.shift_month_id,
                cells,
                shift_type_id,
                is_fixed=is_fixed,
                skip_outside_employment=True,
            )
            self.reload()
        except ValueError as error:
            QMessageBox.warning(self, "割当を保存できません", str(error))
        except Exception:
            logger.exception("割当の保存に失敗しました。")
            QMessageBox.critical(self, "割当を保存できません", "予期しないエラーが発生しました。")

    def _save_assignment_changes(
        self,
        *,
        shift_type_id: str | None,
        is_fixed: bool | None = None,
    ) -> None:
        self._save_assignment_cells(
            self._selected_assignment_cells(),
            shift_type_id=shift_type_id,
            is_fixed=is_fixed,
        )

    def _edit_assignment_for_cell(self, row: int, column: int) -> None:
        month_service = self._service.months
        month = self._selected_month()
        target_id = self.assignment_grid.target_id_at(row)
        assignment_date = self.assignment_grid.date_at(column)
        name_item = self.assignment_grid.item(row, 0)
        cell = self.assignment_grid.item(row, column)
        if (
            month_service is None
            or month is None
            or month.status != "drafting"
            or self._generation_active
            or self._snapshot is None
            or target_id is None
            or assignment_date is None
            or name_item is None
            or cell is None
            or not cell.flags() & Qt.ItemFlag.ItemIsEnabled
        ):
            return
        target = next(
            (item for item in self._targets if item.shift_month_target_id == target_id),
            None,
        )
        snapshot_target = (
            None
            if target is None
            else next(
                (
                    item
                    for item in self._snapshot.targets
                    if item.shift_target_id == target.shift_target_id
                ),
                None,
            )
        )
        if snapshot_target is None:
            QMessageBox.critical(
                self, "勤務種類を編集できません", "対象者の月設定を読み込めませんでした。"
            )
            return
        try:
            current = next(
                (
                    item
                    for item in month_service.list_assignments(target_id)
                    if item.assignment_date == assignment_date
                ),
                None,
            )
            dialog = ShiftAssignmentDialog(
                target_name=name_item.text(),
                assignment_date=assignment_date,
                shift_types=self._snapshot.shift_types,
                assignable_shift_type_ids=frozenset(
                    item.shift_type_id for item in snapshot_target.shift_type_preferences
                ),
                current_shift_type_id=None if current is None else current.shift_type_id,
                is_fixed=False if current is None else current.is_fixed,
                parent=self,
            )
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return
            self._save_assignment_cells(
                ((target_id, assignment_date),),
                shift_type_id=dialog.selected_shift_type_id(),
            )
        except Exception:
            logger.exception("勤務種類の編集画面を開けませんでした。")
            QMessageBox.critical(
                self, "勤務種類を編集できません", "勤務種類を読み込めませんでした。"
            )

    def _assign_selected_cells(self) -> None:
        shift_type_id = self.assignment_shift_type_combo.currentData()
        if not isinstance(shift_type_id, str):
            QMessageBox.information(self, "勤務種類を選択できません", "勤務種類がありません。")
            return
        self._save_assignment_changes(shift_type_id=shift_type_id)

    def _clear_selected_assignments(self) -> None:
        self._save_assignment_changes(shift_type_id=None)

    def _fix_selected_assignments(self) -> None:
        self._save_assignment_changes(shift_type_id=None, is_fixed=True)

    def _unfix_selected_assignments(self) -> None:
        self._save_assignment_changes(shift_type_id=None, is_fixed=False)

    def _assign_by_abbreviation(self, key: str) -> None:
        key = key.strip().casefold()
        if not key:
            return
        abbreviation = f"{self._typed_abbreviation}{key}"
        matches = [
            item
            for item in self._shift_types_by_id.values()
            if item.abbreviation.casefold().startswith(abbreviation)
        ]
        if not matches:
            abbreviation = key
            matches = [
                item
                for item in self._shift_types_by_id.values()
                if item.abbreviation.casefold().startswith(abbreviation)
            ]
        if not matches:
            self._typed_abbreviation = ""
            self._abbreviation_timer.stop()
            return
        self._typed_abbreviation = abbreviation
        exact = [item for item in matches if item.abbreviation.casefold() == abbreviation]
        if exact and len(matches) == len(exact):
            self._commit_abbreviation()
        else:
            self._abbreviation_timer.start(700)

    def _commit_abbreviation(self) -> None:
        matches = [
            item
            for item in self._shift_types_by_id.values()
            if item.abbreviation.casefold() == self._typed_abbreviation
        ]
        self._typed_abbreviation = ""
        if len(matches) != 1:
            return
        index = self.assignment_shift_type_combo.findData(matches[0].shift_type_id)
        if index >= 0:
            self.assignment_shift_type_combo.setCurrentIndex(index)
            self._assign_selected_cells()

    def _fill_default_holiday(self) -> None:
        month_service = self._service.months
        month = self._selected_month()
        if month_service is None or month is None:
            return
        try:
            month_service.fill_default_holiday(month.shift_month_id)
            self.reload()
        except ValueError as error:
            QMessageBox.warning(self, "既定の休日を割り当てできません", str(error))
        except Exception:
            logger.exception("既定の休日の一括割当に失敗しました。")
            QMessageBox.critical(
                self, "既定の休日を割り当てできません", "予期しないエラーが発生しました。"
            )

    def _request_generation(self) -> None:
        month = self._selected_month()
        if month is not None and month.status == "drafting" and not self._generation_active:
            self.generate_requested.emit(month.shift_month_id)

    def _request_history(self) -> None:
        month = self._selected_month()
        if month is not None and not self._generation_active:
            self.history_requested.emit(month.shift_month_id)

    def _start_drafting(self) -> None:
        month_service = self._service.months
        month = self._selected_month()
        if month_service is None or month is None:
            return
        if (
            QMessageBox.question(
                self,
                "案の作成を開始",
                f"{month.target_month} を作成中にし、空欄のシフト表を開きます。",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        try:
            month_service.start_drafting(month.shift_month_id)
            self.reload()
        except ValueError as error:
            QMessageBox.warning(self, "案の作成を開始できません", str(error))
        except Exception:
            logger.exception("案の作成開始に失敗しました。")
            QMessageBox.critical(
                self, "案の作成を開始できません", "予期しないエラーが発生しました。"
            )

    def _reload_request_staff(self) -> None:
        current_id = self.request_staff_combo.currentData()
        selected_id = current_id if isinstance(current_id, str) else None
        available = self._service.list_staff()
        available_ids = {item.staff_id for item in available}
        preferred_id = (
            selected_id
            if selected_id in available_ids
            else self._service.get_last_request_staff_id()
        )
        self.request_staff_combo.blockSignals(True)
        self.request_staff_combo.clear()
        for staff in available:
            self.request_staff_combo.addItem(staff.display_name, staff.staff_id)
        self.request_staff_combo.setCurrentIndex(self.request_staff_combo.findData(preferred_id))
        self.request_staff_combo.blockSignals(False)

    def _request_staff_changed(self, *_args: object) -> None:
        staff_id = self.request_staff_combo.currentData()
        if not isinstance(staff_id, str):
            return
        try:
            self._service.set_last_request_staff_id(staff_id)
        except ValueError as error:
            QMessageBox.warning(self, "入力者を選択できません", str(error))
            self._reload_request_staff()
        except Exception:
            logger.exception("希望の入力者の記憶に失敗しました。")
            QMessageBox.critical(self, "入力者を記憶できません", "設定を保存できませんでした。")
            self._reload_request_staff()

    def _show_warnings(self, month: ShiftMonth) -> None:
        month_service = self._service.months
        if month_service is None:
            self.warning_label.clear()
            return
        warnings: list[str] = []
        staff_by_id = {
            staff.staff_id: staff for staff in self._service.list_staff(include_inactive=True)
        }
        if any(
            target.staff_id not in staff_by_id or not staff_by_id[target.staff_id].is_active
            for target in self._targets
        ):
            warnings.append("無効化された担当者が月に含まれています。")
        year, month_number = (int(value) for value in month.target_month.split("-"))
        previous = date(year, month_number, 1) - timedelta(days=1)
        prior_month = f"{previous.year:04d}-{previous.month:02d}"
        has_confirmed_previous = any(
            item.target_month == prior_month and item.status == "confirmed"
            for item in month_service.list_months()
        )
        if not has_confirmed_previous:
            warnings.append("前月の確定版がありません。")
            warnings.append("前月末日からの勤務の翌日分は算入されていません。")
        if any(
            slot.status == "unconfirmed"
            for slot in self._service.support_slots.list_month(month.target_month)
        ):
            warnings.append("未確定の受入応援を必要人員に算入しています。")
        if self._evaluation is not None and any(
            "サマータイムの影響" in item.message for item in self._evaluation.warnings
        ):
            warnings.append("勤務時間にサマータイムの影響があります。")
        self.warning_label.setText("　".join(f"⚠ {warning}" for warning in warnings))

    def _update_enabled(self) -> None:
        month = self._selected_month()
        editable = (
            month is not None
            and month.status in {"preparing", "drafting"}
            and not self._generation_active
        )
        available = self._service.months is not None and not self._generation_active
        self.create_button.setEnabled(available)
        self.delete_button.setEnabled(editable)
        self.start_drafting_button.setEnabled(
            available and month is not None and month.status == "preparing"
        )
        self.add_target_button.setEnabled(editable)
        self.refresh_button.setEnabled(editable)
        self.remove_target_button.setEnabled(editable and self._selected_target() is not None)
        self.edit_monthly_conditions_button.setEnabled(
            editable and self._selected_target() is not None
        )
        self.edit_notes_button.setEnabled(editable and self._selected_target() is not None)
        self.staffing_date_edit.setEnabled(month is not None and not self._generation_active)
        self.open_support_button.setEnabled(month is not None and not self._generation_active)
        drafting = available and month is not None and month.status == "drafting"
        for widget in (
            self.assignment_shift_type_combo,
            self.assign_button,
            self.clear_assignment_button,
            self.fix_assignment_button,
            self.unfix_assignment_button,
            self.fill_holiday_button,
        ):
            widget.setEnabled(drafting)
        self.generate_button.setEnabled(drafting)
        self.generation_history_button.setEnabled(available and month is not None)
        self.assignment_grid.setEnabled(drafting)
        self.month_combo.setEnabled(available and bool(self._months))

    def navigate_to_candidate(self, candidate: InfeasibilityCandidate) -> None:
        target_row = next(
            (
                index
                for index, target in enumerate(self._targets)
                if target.shift_target_id == candidate.shift_target_id
            ),
            None,
        )
        target_filter = candidate.shift_target_id
        date_filter = (
            None if candidate.assignment_date is None else candidate.assignment_date.isoformat()
        )
        if target_row is not None and date_filter is not None:
            column = next(
                (
                    index
                    for index in range(1, self.assignment_grid.columnCount())
                    if self.assignment_grid.date_at(index) == date_filter
                ),
                None,
            )
            if column is not None:
                cell = self.assignment_grid.item(target_row, column)
                if cell is not None:
                    self.tabs.setCurrentIndex(2)
                    self.assignment_grid.setCurrentCell(target_row, column)
                    self.assignment_grid.scrollToItem(cell)
                    return
        self.issue_rule_filter.setCurrentIndex(
            max(0, self.issue_rule_filter.findData(candidate.rule_id))
        )
        self.issue_target_filter.setCurrentIndex(
            max(0, self.issue_target_filter.findData(target_filter))
        )
        self.issue_date_filter.setCurrentIndex(max(0, self.issue_date_filter.findData(date_filter)))
        self.tabs.setCurrentIndex(5)

    def _selection_changed(self) -> None:
        month = self._selected_month()
        self.remove_target_button.setEnabled(
            self._service.months is not None
            and not self._generation_active
            and month is not None
            and month.status in {"preparing", "drafting"}
            and self._selected_target() is not None
        )
        self.edit_notes_button.setEnabled(
            self._service.months is not None
            and not self._generation_active
            and month is not None
            and month.status in {"preparing", "drafting"}
            and self._selected_target() is not None
        )
        self.edit_monthly_conditions_button.setEnabled(
            self._service.months is not None
            and not self._generation_active
            and month is not None
            and month.status in {"preparing", "drafting"}
            and self._selected_target() is not None
        )

    def _edit_monthly_conditions(self) -> None:
        month_service = self._service.months
        month = self._selected_month()
        target = self._selected_target()
        if month_service is None or month is None or target is None:
            return
        try:
            snapshot = month_service.get_snapshot(month.shift_month_id)
            snapshot_target = next(
                item for item in snapshot.targets if item.shift_target_id == target.shift_target_id
            )
            dialog = MonthConditionsDialog(
                target.staff_name_snapshot,
                snapshot_target.monthly_conditions.conditions,
                lambda values: month_service.save_target_monthly_conditions(
                    month.shift_month_id,
                    target.shift_month_target_id,
                    values,
                ),
                self,
            )
            if dialog.exec() == QDialog.DialogCode.Accepted:
                self.reload()
        except ValueError as error:
            QMessageBox.warning(self, "月間条件を編集できません", str(error))
        except Exception:
            logger.exception("月の月間条件編集に失敗しました。")
            QMessageBox.critical(
                self, "月間条件を編集できません", "予期しないエラーが発生しました。"
            )

    def _edit_notes(self) -> None:
        month_service = self._service.months
        month = self._selected_month()
        target = self._selected_target()
        if month_service is None or month is None or target is None:
            return
        dialog = MonthTargetNotesDialog(target, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            month_service.save_target_notes(
                month.shift_month_id, target.shift_month_target_id, dialog.value()
            )
            self.reload()
        except ValueError as error:
            QMessageBox.warning(self, "備考を保存できません", str(error))
        except Exception:
            logger.exception("月の備考保存に失敗しました。")
            QMessageBox.critical(self, "備考を保存できません", "予期しないエラーが発生しました。")

    def _edit_requests_for_cell(self, row: int, column: int) -> None:
        month_service = self._service.months
        month = self._selected_month()
        staff_id = self.request_staff_combo.currentData()
        target_id = self.request_grid.target_id_at(row)
        request_date = self.request_grid.date_at(column)
        if (
            month_service is None
            or month is None
            or target_id is None
            or request_date is None
            or month.status not in {"preparing", "drafting"}
        ):
            return
        if not isinstance(staff_id, str):
            QMessageBox.warning(self, "希望を編集できません", "入力者を選択してください。")
            return
        target = next(
            (item for item in self._targets if item.shift_month_target_id == target_id), None
        )
        if target is None:
            return
        try:
            snapshot = month_service.get_snapshot(month.shift_month_id)
            actor_id = staff_id

            def save_request(draft: RequestDraft, request_id: str | None) -> str:
                return month_service.save_request(
                    month.shift_month_id,
                    target_id,
                    request_date=draft.request_date,
                    request_type=draft.request_type,
                    shift_type_id=draft.shift_type_id,
                    start_time=draft.start_time,
                    end_time=draft.end_time,
                    ends_next_day=draft.ends_next_day,
                    priority=draft.priority,
                    entered_by_staff_id=actor_id,
                    request_id=request_id,
                )

            def list_day_requests() -> tuple[ShiftRequest, ...]:
                return tuple(
                    request
                    for request in month_service.list_requests(target_id)
                    if request.request_date == request_date
                )

            dialog = RequestsForDayDialog(
                target,
                request_date,
                list_day_requests(),
                snapshot.shift_types,
                save_request,
                lambda request_id: month_service.delete_request(
                    month.shift_month_id, target_id, request_id
                ),
                list_day_requests,
                self,
            )
            dialog.exec()
            self.reload()
        except ValueError as error:
            QMessageBox.warning(self, "希望を表示できません", str(error))
        except Exception:
            logger.exception("希望の編集画面を開けませんでした。")
            QMessageBox.critical(self, "希望を表示できません", "希望を読み込めませんでした。")

    def _create_month(self) -> None:
        month_service = self._service.months
        if month_service is None:
            return
        dialog = _MonthCreationDialog(self._service, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        target_month = dialog.target_month()
        target_ids = dialog.selected_target_ids()
        try:
            preview = month_service.preview_creation(target_month, target_ids)
            details = [f"{len(preview.preparation.days)} 日分、{len(target_ids)} 人で作成します。"]
            if preview.preparation.unconfigured_shift_types:
                names = "、".join(
                    item.name for item in preview.preparation.unconfigured_shift_types
                )
                details.append(f"割当に使えない勤務種類: {names}")
            if preview.result.excluded_rules:
                details.append(
                    f"写しに含まれない制約ルール: {len(preview.result.excluded_rules)} 件"
                )
            answer = QMessageBox.question(
                self,
                "対象月の作成",
                "\n".join(details),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
            month_id = month_service.create_month(target_month, target_ids)
            self.reload()
            index = self.month_combo.findData(month_id)
            if index >= 0:
                self.month_combo.setCurrentIndex(index)
        except MonthPreparationError as error:
            self._show_preparation_error(error)
        except ValueError as error:
            QMessageBox.warning(self, "対象月を作成できません", str(error))
        except Exception:
            logger.exception("対象月の作成に失敗しました。")
            QMessageBox.critical(self, "対象月を作成できません", "予期しないエラーが発生しました。")

    def _show_preparation_error(self, error: MonthPreparationError) -> None:
        if error.tab in _MASTER_TABS:
            main_window = self.window()
            tab_pages = getattr(main_window, "tab_pages", {})
            target_page = tab_pages.get(error.tab)
            if target_page is not None:
                tabs = getattr(main_window, "tabs", None)
                if tabs is not None:
                    tabs.setCurrentWidget(target_page)
            message = f"{error}\n「{error.tab}」タブを開きました。"
        else:
            message = str(error)
        QMessageBox.warning(self, "対象月を作成できません", message)

    def _delete_month(self) -> None:
        month_service = self._service.months
        month = self._selected_month()
        if month_service is None or month is None:
            return
        try:
            preview = month_service.deletion_preview(month.shift_month_id)
            message = (
                f"{month.target_month} を削除します。\n"
                f"対象者 {preview.target_count} 人、希望 {preview.request_count} 件、"
                f"割当 {preview.assignment_count} 件も削除されます。"
            )
            if (
                QMessageBox.question(
                    self,
                    "対象月の削除",
                    message,
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                != QMessageBox.StandardButton.Yes
            ):
                return
            month_service.delete_month(month.shift_month_id)
            self.reload()
        except ValueError as error:
            QMessageBox.warning(self, "対象月を削除できません", str(error))
        except Exception:
            logger.exception("対象月の削除に失敗しました。")
            QMessageBox.critical(self, "対象月を削除できません", "予期しないエラーが発生しました。")

    def _add_target(self) -> None:
        month_service = self._service.months
        month = self._selected_month()
        if month_service is None or month is None:
            return
        try:
            current_ids = {
                item.shift_target_id for item in month_service.list_targets(month.shift_month_id)
            }
            candidates = tuple(
                item
                for item in month_service.eligible_targets(month.target_month)
                if item.shift_target_id not in current_ids
            )
            if not candidates:
                QMessageBox.information(
                    self, "対象者を追加できません", "追加できる対象者がいません。"
                )
                return
            dialog = _MonthTargetDialog(candidates, self)
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return
            target_id = dialog.selected_target_id()
            if target_id is None:
                return
            month_service.add_target(month.shift_month_id, target_id)
            self.reload()
        except ValueError as error:
            QMessageBox.warning(self, "対象者を追加できません", str(error))
        except Exception:
            logger.exception("月の対象者追加に失敗しました。")
            QMessageBox.critical(self, "対象者を追加できません", "予期しないエラーが発生しました。")

    def _remove_target(self) -> None:
        month_service = self._service.months
        month = self._selected_month()
        target = self._selected_target()
        if month_service is None or month is None or target is None:
            return
        try:
            preview = month_service.removal_preview(
                month.shift_month_id, target.shift_month_target_id
            )
            message = (
                f"{target.staff_name_snapshot} を月から除外します。\n"
                f"希望 {preview.request_count} 件、"
                f"割当 {preview.assignment_count} 件も削除されます。"
            )
            if (
                QMessageBox.question(
                    self,
                    "対象者の除外",
                    message,
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                != QMessageBox.StandardButton.Yes
            ):
                return
            month_service.remove_target(month.shift_month_id, target.shift_month_target_id)
            self.reload()
        except ValueError as error:
            QMessageBox.warning(self, "対象者を除外できません", str(error))
        except Exception:
            logger.exception("月の対象者除外に失敗しました。")
            QMessageBox.critical(self, "対象者を除外できません", "予期しないエラーが発生しました。")

    def _refresh_month(self) -> None:
        month_service = self._service.months
        month = self._selected_month()
        if month_service is None or month is None:
            return
        try:
            preview = month_service.preview_refresh(month.shift_month_id)
            details: list[str] = []
            if preview.changed_sections:
                details.append(f"変更: {'、'.join(preview.changed_sections)}")
            else:
                details.append("写しに変更はありません。")
            if preview.excluded_rules:
                details.append(f"写しに含まれない制約ルール: {len(preview.excluded_rules)} 件")
            if preview.affected_cells:
                details.append(f"解除する希望・割当のあるセル: {len(preview.affected_cells)} 件")
                details.extend(
                    f"・{cell.date}: {'、'.join(cell.reasons)}"
                    for cell in preview.affected_cells[:10]
                )
                if len(preview.affected_cells) > 10:
                    details.append(f"ほか {len(preview.affected_cells) - 10} 件")
            message = "\n".join(details)
            if preview.affected_cells:
                message += "\n影響セルを解除して取り直します。続行しますか？"
            else:
                message += "\nこの内容で取り直しますか？"
            if (
                QMessageBox.question(
                    self,
                    "月の設定を取り直す",
                    message,
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                != QMessageBox.StandardButton.Yes
            ):
                return
            month_service.refresh_month(preview, clear_affected=bool(preview.affected_cells))
            self.reload()
        except MonthPreparationError as error:
            self._show_preparation_error(error)
        except ValueError as error:
            QMessageBox.warning(self, "設定を取り直せません", str(error))
        except Exception:
            logger.exception("月の設定取り直しに失敗しました。")
            QMessageBox.critical(self, "設定を取り直せません", "予期しないエラーが発生しました。")


class _MonthCreationDialog(ScrollableDialog):
    def __init__(self, service: ShiftService, parent: QWidget) -> None:
        super().__init__(parent)
        self._service = service
        self.setWindowTitle("対象月の作成")
        self.resize(520, 520)
        layout = scrollable_layout(self)
        form = QFormLayout()
        self.month_edit = QDateEdit(self)
        self.month_edit.setCalendarPopup(True)
        self.month_edit.setDisplayFormat("yyyy-MM")
        self.month_edit.setDate(QDate.currentDate().addMonths(1))
        form.addRow("対象月", self.month_edit)
        layout.addLayout(form)
        layout.addWidget(QLabel("対象者を選択してください。", self))
        self.target_table = QTableWidget(0, 3, self)
        self.target_table.setHorizontalHeaderLabels(("対象者", "雇用区分", "在籍期間"))
        self.target_table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.target_table)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            parent=self,
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.month_edit.dateChanged.connect(self._reload_candidates)
        self._reload_candidates()

    def target_month(self) -> str:
        return self.month_edit.date().toString("yyyy-MM")

    def selected_target_ids(self) -> tuple[str, ...]:
        selected: list[str] = []
        for row in range(self.target_table.rowCount()):
            item = self.target_table.item(row, 0)
            if item is not None and item.checkState() == Qt.CheckState.Checked:
                target_id = item.data(Qt.ItemDataRole.UserRole)
                if target_id is not None:
                    selected.append(str(target_id))
        return tuple(selected)

    def _reload_candidates(self) -> None:
        month_service = self._service.months
        self.target_table.setRowCount(0)
        if month_service is None:
            return
        try:
            candidates = month_service.eligible_targets(self.target_month())
        except ValueError as error:
            QMessageBox.warning(self, "対象者候補を表示できません", str(error))
            return
        categories = {
            item.employment_category_id: item for item in self._service.list_employment_categories()
        }
        self.target_table.setRowCount(len(candidates))
        for row, target in enumerate(candidates):
            category = categories.get(target.employment_category_id)
            values = (
                target.current_staff_name or target.staff_name_snapshot,
                category.name if category is not None else "不明",
                f"{target.employment_start_date or '開始日未設定'}〜"
                f"{target.employment_end_date or '終了日未設定'}",
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setData(Qt.ItemDataRole.UserRole, target.shift_target_id)
                self.target_table.setItem(row, column, item)
            name_item = self.target_table.item(row, 0)
            if name_item is None:
                raise RuntimeError("対象者候補のセルがありません。")
            name_item.setFlags(name_item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            name_item.setCheckState(Qt.CheckState.Checked)


class _MonthTargetDialog(ScrollableDialog):
    def __init__(self, candidates: tuple[ShiftTarget, ...], parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle("対象者の追加")
        layout = scrollable_layout(self)
        form = QFormLayout()
        self.target_combo = QComboBox(self)
        for target in candidates:
            name = target.current_staff_name or target.staff_name_snapshot
            self.target_combo.addItem(name, target.shift_target_id)
        form.addRow("対象者", self.target_combo)
        layout.addLayout(form)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            parent=self,
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def selected_target_id(self) -> str | None:
        value = self.target_combo.currentData()
        return None if value is None else str(value)


def _format_minutes(value: int) -> str:
    hours, minutes = divmod(value, 60)
    return f"{hours}時間{minutes:02}分"


def _format_workday_units(value: int, conversion_unit: int) -> str:
    whole, half = divmod(value * conversion_unit, 2)
    return f"{whole}.5" if half else str(whole)


def _format_per_mille(value: int) -> str:
    whole, tenth = divmod(value, 10)
    return f"{whole}.{tenth}%"


def _support_status_label(value: str) -> str:
    return {
        "confirmed": "確定",
        "unconfirmed": "未確定",
        "cancelled": "中止",
    }.get(value, value)


def _support_day_decorations(
    slots: tuple[SupportSlot, ...],
) -> dict[str, MonthDayDecoration]:
    by_date: dict[str, list[SupportSlot]] = {}
    for slot in slots:
        by_date.setdefault(slot.slot_date, []).append(slot)
    decorations: dict[str, MonthDayDecoration] = {}
    for slot_date, day_slots in by_date.items():
        ordered = sorted(
            day_slots,
            key=lambda slot: (
                slot.start_time,
                slot.end_time,
                slot.source_name,
                slot.support_slot_id,
            ),
        )
        confirmed = sum(slot.status == "confirmed" for slot in ordered)
        unconfirmed = sum(slot.status == "unconfirmed" for slot in ordered)
        cancelled = sum(slot.status == "cancelled" for slot in ordered)
        active = confirmed + unconfirmed
        suffix = [f"応援{active}枠" if active else "応援なし"]
        if unconfirmed:
            suffix.append(f"未確{unconfirmed}")
        if cancelled:
            suffix.append(f"中止{cancelled}")
        details = ["受入応援枠"]
        for slot in ordered:
            name = f" / {slot.staff_name}" if slot.staff_name else ""
            details.append(
                f"{slot.start_time}〜{slot.end_time} / {slot.source_name}{name} / "
                f"{slot.staff_count}人 / {_support_status_label(slot.status)}"
            )
        decorations[slot_date] = MonthDayDecoration(
            "\n".join(suffix),
            "\n".join(details),
            "#fde9c5" if unconfirmed else "#e8e8e8" if cancelled else "#dceaf7",
        )
    return decorations
