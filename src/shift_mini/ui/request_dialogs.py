from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtCore import Qt, QTime
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QTimeEdit,
    QWidget,
)

from shift_mini.core.master_contracts import ShiftType
from shift_mini.core.month_contracts import ShiftMonthTarget, ShiftRequest
from shift_mini.ui import ScrollableDialog, scrollable_layout

logger = logging.getLogger(__name__)

_REQUEST_TYPES = (
    ("fixed_leave", "固定希望"),
    ("unavailable", "勤務不可"),
    ("part_available", "勤務可能時間帯"),
    ("day_off", "休み希望"),
    ("shift_type_want", "勤務種類の希望"),
    ("shift_type_avoid", "勤務種類を避ける"),
)
_PRIORITIES = (("high", "高"), ("medium", "中"), ("low", "低"))


@dataclass(frozen=True, slots=True)
class RequestDraft:
    request_date: str
    request_type: str
    shift_type_id: str | None
    start_time: str | None
    end_time: str | None
    ends_next_day: bool
    priority: str | None


SaveRequest = Callable[[RequestDraft, str | None], str]
DeleteRequest = Callable[[str], None]
ListRequests = Callable[[], tuple[ShiftRequest, ...]]


class ShiftRequestDialog(ScrollableDialog):
    def __init__(
        self,
        request_date: str,
        shift_types: tuple[ShiftType, ...],
        on_save: SaveRequest,
        parent: QWidget,
        request: ShiftRequest | None = None,
    ) -> None:
        super().__init__(parent)
        self._request_date = request_date
        self._shift_types = shift_types
        self._on_save = on_save
        self._request = request
        self.setWindowTitle("希望の編集" if request is not None else "希望の追加")
        layout = scrollable_layout(self)
        form = QFormLayout()
        self.type_combo = QComboBox(self)
        for value, label in _REQUEST_TYPES:
            self.type_combo.addItem(label, value)
        self.shift_type_combo = QComboBox(self)
        self.start_time = QTimeEdit(self)
        self.start_time.setDisplayFormat("HH:mm")
        self.start_time.setTime(QTime(9, 0))
        self.end_time = QTimeEdit(self)
        self.end_time.setDisplayFormat("HH:mm")
        self.end_time.setTime(QTime(17, 0))
        self.ends_next_day = QCheckBox("終了は翌日", self)
        self.full_day = QCheckBox("終日の勤務不可", self)
        self.priority_combo = QComboBox(self)
        self.priority_combo.addItem("選択してください", None)
        for value, label in _PRIORITIES:
            self.priority_combo.addItem(label, value)
        form.addRow("日付", QLabel(request_date, self))
        form.addRow("希望の種類", self.type_combo)
        form.addRow("勤務種類", self.shift_type_combo)
        form.addRow("開始時刻", self.start_time)
        form.addRow("終了時刻", self.end_time)
        form.addRow("", self.ends_next_day)
        form.addRow("", self.full_day)
        form.addRow("優先度", self.priority_combo)
        layout.addLayout(form)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel,
            parent=self,
        )
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.type_combo.currentIndexChanged.connect(self._update_fields)
        self.full_day.toggled.connect(self._update_fields)
        self._load_request()
        self._update_fields()

    def draft(self) -> RequestDraft:
        request_type = str(self.type_combo.currentData())
        if request_type == "unavailable" and self.full_day.isChecked():
            start_time = end_time = None
        elif request_type in {"unavailable", "part_available"}:
            start_time = self.start_time.time().toString("HH:mm")
            end_time = self.end_time.time().toString("HH:mm")
        else:
            start_time = end_time = None
        shift_type_id = (
            self.shift_type_combo.currentData()
            if request_type in {"fixed_leave", "shift_type_want", "shift_type_avoid"}
            else None
        )
        priority = (
            self.priority_combo.currentData()
            if request_type in {"day_off", "shift_type_want", "shift_type_avoid"}
            else None
        )
        return RequestDraft(
            self._request_date,
            request_type,
            None if shift_type_id is None else str(shift_type_id),
            start_time,
            end_time,
            self.ends_next_day.isChecked()
            if request_type in {"unavailable", "part_available"}
            and not (request_type == "unavailable" and self.full_day.isChecked())
            else False,
            None if priority is None else str(priority),
        )

    def _load_request(self) -> None:
        if self._request is None:
            return
        self.type_combo.setCurrentIndex(self.type_combo.findData(self._request.request_type))
        if self._request.shift_type_id is not None:
            self.shift_type_combo.setCurrentIndex(
                self.shift_type_combo.findData(self._request.shift_type_id)
            )
        if self._request.start_time is not None:
            self.start_time.setTime(QTime.fromString(self._request.start_time, "HH:mm"))
        if self._request.end_time is not None:
            self.end_time.setTime(QTime.fromString(self._request.end_time, "HH:mm"))
        self.ends_next_day.setChecked(self._request.ends_next_day)
        self.full_day.setChecked(
            self._request.request_type == "unavailable" and self._request.start_time is None
        )
        self.priority_combo.setCurrentIndex(self.priority_combo.findData(self._request.priority))

    def _update_fields(self, *_args: object) -> None:
        request_type = self.type_combo.currentData()
        if not isinstance(request_type, str):
            return
        previous = self.shift_type_combo.currentData()
        choices = (
            tuple(item for item in self._shift_types if item.fixed_preference)
            if request_type == "fixed_leave"
            else self._shift_types
        )
        self.shift_type_combo.blockSignals(True)
        self.shift_type_combo.clear()
        self.shift_type_combo.addItem("選択してください", None)
        for shift_type in choices:
            self.shift_type_combo.addItem(
                f"{shift_type.abbreviation} {shift_type.name}", shift_type.shift_type_id
            )
        index = self.shift_type_combo.findData(previous)
        self.shift_type_combo.setCurrentIndex(max(0, index))
        self.shift_type_combo.blockSignals(False)
        requires_shift = request_type in {"fixed_leave", "shift_type_want", "shift_type_avoid"}
        is_timed = request_type in {"unavailable", "part_available"}
        is_full_day = request_type == "unavailable" and self.full_day.isChecked()
        requires_priority = request_type in {"day_off", "shift_type_want", "shift_type_avoid"}
        self.shift_type_combo.setEnabled(requires_shift)
        self.start_time.setEnabled(is_timed and not is_full_day)
        self.end_time.setEnabled(is_timed and not is_full_day)
        self.ends_next_day.setEnabled(is_timed and not is_full_day)
        self.full_day.setVisible(request_type == "unavailable")
        self.priority_combo.setEnabled(requires_priority)

    def _save(self) -> None:
        try:
            self._on_save(
                self.draft(), None if self._request is None else self._request.shift_request_id
            )
        except ValueError as error:
            QMessageBox.warning(self, "希望を保存できません", str(error))
        except Exception:
            logger.exception("希望の保存に失敗しました。")
            QMessageBox.critical(self, "希望を保存できません", "予期しないエラーが発生しました。")
        else:
            self.accept()


class RequestsForDayDialog(ScrollableDialog):
    def __init__(
        self,
        target: ShiftMonthTarget,
        request_date: str,
        requests: tuple[ShiftRequest, ...],
        shift_types: tuple[ShiftType, ...],
        on_save: SaveRequest,
        on_delete: DeleteRequest,
        list_requests: ListRequests,
        parent: QWidget,
    ) -> None:
        super().__init__(parent)
        self._target = target
        self._request_date = request_date
        self._requests = requests
        self._shift_types = shift_types
        self._on_save = on_save
        self._on_delete = on_delete
        self._list_requests = list_requests
        self.setWindowTitle(f"{target.staff_name_snapshot} — {request_date} の希望")
        self.resize(620, 320)
        layout = scrollable_layout(self)
        self.table = QTableWidget(0, 3, self)
        self.table.setHorizontalHeaderLabels(("種類", "勤務種類・時間帯", "優先度"))
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.table)
        actions = QHBoxLayout()
        self.add_button = QPushButton("追加", self)
        self.edit_button = QPushButton("編集", self)
        self.delete_button = QPushButton("削除", self)
        for button in (self.add_button, self.edit_button, self.delete_button):
            actions.addWidget(button)
        layout.addLayout(actions)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, parent=self)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.add_button.clicked.connect(self._add)
        self.edit_button.clicked.connect(self._edit)
        self.delete_button.clicked.connect(self._delete)
        self.table.itemSelectionChanged.connect(self._update_buttons)
        self.refresh()

    def refresh(self, requests: tuple[ShiftRequest, ...] | None = None) -> None:
        if requests is not None:
            self._requests = requests
        type_names = dict(_REQUEST_TYPES)
        shift_types = {item.shift_type_id: item for item in self._shift_types}
        self.table.setRowCount(len(self._requests))
        for row, request in enumerate(self._requests):
            shift_type = shift_types.get(request.shift_type_id or "")
            details = "" if shift_type is None else f"{shift_type.abbreviation} {shift_type.name}"
            if request.start_time is None:
                if request.request_type == "unavailable":
                    details = "終日"
            else:
                details = f"{request.start_time}〜{request.end_time}"
                if request.ends_next_day:
                    details += " (翌日)"
            priority = dict(_PRIORITIES).get(request.priority or "", "")
            for column, value in enumerate((type_names[request.request_type], details, priority)):
                item = QTableWidgetItem(value)
                item.setData(Qt.ItemDataRole.UserRole, request.shift_request_id)
                self.table.setItem(row, column, item)
        self._update_buttons()

    def _selected_request(self) -> ShiftRequest | None:
        row = self.table.currentRow()
        if row < 0:
            return None
        item = self.table.item(row, 0)
        if item is None:
            return None
        identifier = item.data(Qt.ItemDataRole.UserRole)
        return next(
            (request for request in self._requests if request.shift_request_id == identifier), None
        )

    def _update_buttons(self) -> None:
        selected = self._selected_request() is not None
        self.edit_button.setEnabled(selected)
        self.delete_button.setEnabled(selected)

    def _add(self) -> None:
        self._edit_request(None)

    def _edit(self) -> None:
        request = self._selected_request()
        if request is not None:
            self._edit_request(request)

    def _edit_request(self, request: ShiftRequest | None) -> None:
        dialog = ShiftRequestDialog(
            self._request_date, self._shift_types, self._save_request, self, request
        )
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.refresh(self._list_requests())

    def _save_request(self, draft: RequestDraft, request_id: str | None) -> str:
        return self._on_save(draft, request_id)

    def _delete(self) -> None:
        request = self._selected_request()
        if request is None:
            return
        if (
            QMessageBox.question(
                self,
                "希望の削除",
                "選択した希望を削除しますか？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        try:
            self._on_delete(request.shift_request_id)
        except ValueError as error:
            QMessageBox.warning(self, "希望を削除できません", str(error))
        except Exception:
            logger.exception("希望の削除に失敗しました。")
            QMessageBox.critical(self, "希望を削除できません", "予期しないエラーが発生しました。")
        else:
            self.refresh(self._list_requests())


class MonthTargetNotesDialog(ScrollableDialog):
    def __init__(self, target: ShiftMonthTarget, parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"{target.staff_name_snapshot} — 備考")
        layout = scrollable_layout(self)
        self.notes = QTextEdit(self)
        self.notes.setPlainText(target.notes)
        layout.addWidget(self.notes)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel,
            parent=self,
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def value(self) -> str:
        return self.notes.toPlainText()
