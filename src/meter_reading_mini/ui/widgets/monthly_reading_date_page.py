"""月別検針日の一覧、指定、取消を扱うマスタ画面部品。"""

from __future__ import annotations

import calendar
from datetime import date

from PySide6.QtCore import QDate, QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from meter_reading_mini.app_context import AppContext
from meter_reading_mini.core.errors import ValidationError
from meter_reading_mini.core.meter_reading_sync_repositories import PlannedReadingTaskState
from meter_reading_mini.core.monthly_reading_dates import (
    MonthlyReadingDatePreview,
    MonthlyReadingDateRequest,
    MonthlyReadingDateRow,
)
from meter_reading_mini.ui.error_handling import run_guarded
from meter_reading_mini.ui.models.reading_overview_model import TASK_STATE_LABELS
from meter_reading_mini.ui.staff_selection_memory import StaffSelectionMemory
from meter_reading_mini.ui.widgets.form_helpers import python_date, qdate
from meter_reading_mini.ui.widgets.schedule_editor import CYCLE_LABELS
from meter_reading_mini.ui.widgets.staff_combo import StaffComboBox


def _month_start_month_end(target_month: str) -> tuple[date, date]:
    start = date.fromisoformat(target_month + "-01")
    end = date(start.year, start.month, calendar.monthrange(start.year, start.month)[1])
    return start, end


class MonthlyReadingDateDialog(QDialog):
    """月別検針日の一括指定または取消ダイアログ。"""

    def __init__(
        self,
        services: AppContext,
        staff_memory: StaffSelectionMemory,
        target_month: str,
        definition_ids: tuple[str, ...],
        *,
        cancel: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._services = services
        self._staff_memory = staff_memory
        self._target_month = target_month
        self._definition_ids = definition_ids
        self._cancel = cancel
        self._preview: MonthlyReadingDatePreview | None = None
        self.setWindowTitle("検針日を指定" if not cancel else "指定を取消")
        self.resize(620, 430)

        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.reading_date_edit = QDateEdit()
        self.reading_date_edit.setObjectName("monthlyReadingDate")
        self.reading_date_edit.setCalendarPopup(True)
        self.reading_date_edit.setDisplayFormat("yyyy/MM/dd")
        month_start, month_end = _month_start_month_end(target_month)
        today = services.current_datetime().date()
        self.reading_date_edit.setMinimumDate(qdate(max(month_start, today)))
        self.reading_date_edit.setMaximumDate(qdate(month_end))
        self.reading_date_edit.setDate(qdate(max(month_start, today)))
        if cancel:
            self.reading_date_edit.setEnabled(False)

        self.staff_combo = StaffComboBox(services.staff, staff_memory)
        self.staff_combo.setObjectName("monthlyReadingDateStaff")
        self.reason_edit = QLineEdit()
        self.reason_edit.setObjectName("monthlyReadingDateReason")
        form.addRow("対象月", QLabel(target_month))
        if not cancel:
            form.addRow("検針日", self.reading_date_edit)
        form.addRow("担当者", self.staff_combo)
        form.addRow("理由", self.reason_edit)
        layout.addLayout(form)

        layout.addWidget(QLabel("プレビュー"))
        self.preview_text = QPlainTextEdit()
        self.preview_text.setObjectName("monthlyReadingDatePreview")
        self.preview_text.setReadOnly(True)
        layout.addWidget(self.preview_text)

        buttons = QDialogButtonBox()
        self.preview_button = QPushButton("プレビュー")
        self.preview_button.setObjectName("monthlyReadingDatePreviewButton")
        self.apply_button = QPushButton("確定")
        self.apply_button.setObjectName("monthlyReadingDateApplyButton")
        self.apply_button.setEnabled(False)
        buttons.addButton(self.preview_button, QDialogButtonBox.ButtonRole.ActionRole)
        buttons.addButton(self.apply_button, QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton(QDialogButtonBox.StandardButton.Close)
        layout.addWidget(buttons)

        self.preview_button.clicked.connect(lambda: run_guarded(self, self._preview_request))
        self.apply_button.clicked.connect(lambda: run_guarded(self, self._apply))
        buttons.rejected.connect(self.reject)
        self.reading_date_edit.dateChanged.connect(self._invalidate_preview)
        self.staff_combo.currentIndexChanged.connect(self._invalidate_preview)
        self.reason_edit.textChanged.connect(self._invalidate_preview)

    def _request(self) -> MonthlyReadingDateRequest:
        staff_id = self.staff_combo.currentData()
        if not isinstance(staff_id, str) or not staff_id:
            raise ValidationError("担当者を選択してください。")
        reading_date = None if self._cancel else python_date(self.reading_date_edit.date())
        return MonthlyReadingDateRequest(
            measurement_definition_ids=self._definition_ids,
            target_month=self._target_month,
            reading_date=reading_date,
            staff_id=staff_id,
            reason=self.reason_edit.text() or None,
        )

    def _invalidate_preview(self, *_args: object) -> None:
        self._preview = None
        self.preview_text.clear()
        self.apply_button.setEnabled(False)

    def _preview_request(self) -> None:
        self._invalidate_preview()
        preview = self._services.monthly_reading_dates.preview(self._request())
        self._preview = preview
        lines: list[str] = []
        change_kind_labels = {"change": "変更あり", "unchanged": "変更なし", "rejected": "拒否"}
        for item in preview.items:
            label = change_kind_labels[item.change_kind]
            current = item.current_planned_date.isoformat() if item.current_planned_date else "なし"
            proposed = (
                item.proposed_planned_date.isoformat() if item.proposed_planned_date else "なし"
            )
            line = f"{item.measurement_definition_id}: {label} / {current} → {proposed}"
            if item.issues:
                line += "\n  " + "、".join(item.issues)
            lines.append(line)
        self.preview_text.setPlainText("\n".join(lines))
        self.apply_button.setEnabled(preview.can_apply)

    def _apply(self) -> None:
        if self._preview is None:
            raise ValidationError("確定前にプレビューを実行してください。")
        request = self._request()
        self._services.monthly_reading_dates.apply(
            request,
            expected_preview=self._preview,
        )
        self.accept()


class MonthlyReadingDatePage(QWidget):
    saved = Signal()

    def __init__(
        self,
        services: AppContext,
        staff_memory: StaffSelectionMemory,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._services = services
        self._staff_memory = staff_memory
        self._rows: tuple[MonthlyReadingDateRow, ...] = ()
        layout = QVBoxLayout(self)

        controls = QHBoxLayout()
        controls.addWidget(QLabel("対象月"))
        self.month_edit = QDateEdit()
        self.month_edit.setObjectName("monthlyReadingDateMonth")
        self.month_edit.setDisplayFormat("yyyy/MM")
        self.month_edit.setDateRange(QDate(1, 1, 1), QDate(9999, 12, 31))
        today = services.current_datetime().date()
        next_month = qdate(date(today.year, today.month, 1)).addMonths(1)
        self.month_edit.setDate(next_month if next_month.isValid() else qdate(today))
        controls.addWidget(self.month_edit)
        self.include_inactive = QCheckBox("無効な定義を表示")
        controls.addWidget(self.include_inactive)
        controls.addStretch()
        layout.addLayout(controls)

        self.table = QTableWidget(0, 9)
        self.table.setObjectName("monthlyReadingDateTable")
        self.table.setHorizontalHeaderLabels(
            [
                "場所",
                "測定定義",
                "周期",
                "通常の予定日",
                "月別検針日",
                "現在の予定日",
                "予定枠の状態",
                "最終更新",
                "操作可否",
            ]
        )
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.table)

        action_buttons = QHBoxLayout()
        self.register_button = QPushButton("検針日を指定…")
        self.register_button.setObjectName("monthlyReadingDateRegister")
        self.cancel_button = QPushButton("指定を取消")
        self.cancel_button.setObjectName("monthlyReadingDateCancel")
        action_buttons.addWidget(self.register_button)
        action_buttons.addWidget(self.cancel_button)
        action_buttons.addStretch()
        layout.addLayout(action_buttons)

        layout.addWidget(QLabel("履歴"))
        self.history_text = QPlainTextEdit()
        self.history_text.setObjectName("monthlyReadingDateHistory")
        self.history_text.setReadOnly(True)
        self.history_text.setMaximumHeight(180)
        layout.addWidget(self.history_text)

        self.month_edit.dateChanged.connect(lambda *_: run_guarded(self, self.reload))
        self.include_inactive.toggled.connect(lambda *_: run_guarded(self, self.reload))
        self.table.itemSelectionChanged.connect(lambda: run_guarded(self, self._selection_changed))
        self.register_button.clicked.connect(lambda: run_guarded(self, self._open_register))
        self.cancel_button.clicked.connect(lambda: run_guarded(self, self._open_cancel))
        self.reload()

    def target_month(self) -> str:
        return self.month_edit.date().toString("yyyy-MM")

    def reload(self) -> None:
        target_month = self.target_month()
        rows = self._services.monthly_reading_dates.load_month(
            target_month,
            include_inactive=self.include_inactive.isChecked(),
        )
        self._rows = tuple(rows)
        with QSignalBlocker(self.table):
            self.table.setRowCount(len(rows))
            for row_index, row in enumerate(rows):
                values = [
                    row.location_name,
                    row.display_name,
                    CYCLE_LABELS[row.reading_cycle],
                    row.regular_planned_date.isoformat() if row.regular_planned_date else "なし",
                    row.override_date.isoformat() if row.override_date else "なし",
                    row.current_planned_date.isoformat() if row.current_planned_date else "なし",
                    (
                        "、".join(
                            TASK_STATE_LABELS[PlannedReadingTaskState(state)]
                            for state in row.task_state_summary
                        )
                        if row.task_state_summary
                        else "予定なし"
                    ),
                    self._format_latest(row),
                    self._format_unavailable(row),
                ]
                for column, value in enumerate(values):
                    item = QTableWidgetItem(value)
                    if column == 0:
                        item.setData(
                            Qt.ItemDataRole.UserRole,
                            row.measurement_definition_id,
                        )
                    self.table.setItem(row_index, column, item)
        self._update_action_buttons()
        self._selection_changed()

    def _format_latest(self, row: MonthlyReadingDateRow) -> str:
        record = row.latest_record
        if record is None:
            return "未登録"
        local = record.recorded_at.astimezone(self._services.timezone_provider())
        reason = record.reason or ""
        return (f"{record.staff_name} / {local.strftime('%Y/%m/%d %H:%M')} / {reason}").rstrip()

    def _format_unavailable(self, row: MonthlyReadingDateRow) -> str:
        if not row.applicable:
            return "対象外"
        if row.unavailable_reason:
            return row.unavailable_reason
        if row.can_register:
            return "指定可能"
        if row.can_cancel:
            return "取消可能"
        return "操作不可"

    def selected_definition_ids(self) -> tuple[str, ...]:
        ids: list[str] = []
        for index in self.table.selectionModel().selectedRows():
            item = self.table.item(index.row(), 0)
            key = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
            if isinstance(key, str) and key not in ids:
                ids.append(key)
        return tuple(ids)

    def _update_action_buttons(self) -> None:
        target_month = self.target_month()
        today_month = self._services.current_datetime().strftime("%Y-%m")
        ids = self.selected_definition_ids()
        past = target_month < today_month
        selected_rows = [row for row in self._rows if row.measurement_definition_id in ids]
        self.register_button.setEnabled(
            not past and bool(selected_rows) and all(row.is_active for row in selected_rows)
        )
        self.cancel_button.setEnabled(not past and bool(selected_rows))

    def _selection_changed(self) -> None:
        ids = self.selected_definition_ids()
        if len(ids) != 1:
            self.history_text.setPlainText("1 件選択すると履歴を表示します")
            self._update_action_buttons()
            return
        records = self._services.monthly_reading_dates.list_history(ids[0], self.target_month())
        if not records:
            self.history_text.setPlainText("履歴はありません。")
        else:
            lines: list[str] = []
            for record in records:
                local = record.recorded_at.astimezone(self._services.timezone_provider())
                date_text = record.reading_date.isoformat() if record.reading_date else "取消"
                lines.append(
                    f"版{record.revision}: {date_text} / {record.staff_name} / "
                    f"{local.strftime('%Y/%m/%d %H:%M:%S')} / {record.reason or ''}"
                )
            self.history_text.setPlainText("\n".join(lines))
        self._update_action_buttons()

    def _open_register(self) -> None:
        ids = self.selected_definition_ids()
        if not ids:
            raise ValidationError("測定定義を選択してください。")
        if not self.register_button.isEnabled():
            raise ValidationError("選択した測定定義には検針日を指定できません。")
        dialog = MonthlyReadingDateDialog(
            self._services,
            self._staff_memory,
            self.target_month(),
            ids,
            parent=self,
        )
        if dialog.exec():
            self.saved.emit()

    def _open_cancel(self) -> None:
        ids = self.selected_definition_ids()
        if not ids:
            raise ValidationError("測定定義を選択してください。")
        if not self.cancel_button.isEnabled():
            raise ValidationError("選択した測定定義には指定を取消できません。")
        dialog = MonthlyReadingDateDialog(
            self._services,
            self._staff_memory,
            self.target_month(),
            ids,
            cancel=True,
            parent=self,
        )
        if dialog.exec():
            self.saved.emit()
