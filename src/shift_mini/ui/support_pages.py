from __future__ import annotations

import logging
from dataclasses import dataclass

from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from shift_mini.core.service import ShiftService
from shift_mini.core.support_contracts import SupportSlot
from shift_mini.ui import ScrollableDialog, scrollable_layout

logger = logging.getLogger(__name__)
_STATUSES = (
    ("unconfirmed", "未確定"),
    ("confirmed", "確定"),
    ("cancelled", "中止"),
)
_ATTRIBUTE_TYPES = (
    ("position", "役職"),
    ("qualification", "資格"),
    ("label", "区分ラベル"),
)


@dataclass(frozen=True, slots=True)
class _SupportSlotFormValues:
    slot_date: str
    start_time: str
    end_time: str
    staff_count: int
    source_name: str
    staff_name: str | None
    notes: str
    status: str
    attribute_ids: tuple[str, ...]


class SupportSlotsPage(QWidget):
    def __init__(self, service: ShiftService, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._service = service
        self._slots: tuple[SupportSlot, ...] = ()
        layout = QVBoxLayout(self)

        month_row = QHBoxLayout()
        self.month_edit = QDateEdit(self)
        self.month_edit.setCalendarPopup(True)
        self.month_edit.setDisplayFormat("yyyy-MM")
        self.reload_button = QPushButton("月一覧を表示", self)
        month_row.addWidget(QLabel("対象月", self))
        month_row.addWidget(self.month_edit)
        month_row.addWidget(self.reload_button)
        month_row.addStretch()
        layout.addLayout(month_row)
        self.edit_status_label = QLabel(self)
        self.edit_status_label.setWordWrap(True)
        layout.addWidget(self.edit_status_label)

        self.table = QTableWidget(0, 8, self)
        self.table.setHorizontalHeaderLabels(
            ("日付", "時間帯", "派遣元", "氏名", "人数", "属性", "状態", "備考")
        )
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.table)

        actions = QHBoxLayout()
        self.add_button = QPushButton("追加", self)
        self.edit_button = QPushButton("編集", self)
        self.delete_button = QPushButton("削除", self)
        for button in (self.add_button, self.edit_button, self.delete_button):
            actions.addWidget(button)
        actions.addStretch()
        layout.addLayout(actions)
        self.edit_button.setEnabled(False)
        self.delete_button.setEnabled(False)
        self.add_button.clicked.connect(self._add)
        self.edit_button.clicked.connect(self._edit)
        self.delete_button.clicked.connect(self._delete)
        self.reload_button.clicked.connect(self.reload)
        self.month_edit.dateChanged.connect(self.reload)
        self.table.itemSelectionChanged.connect(self._selection_changed)

        preview_row = QHBoxLayout()
        self.preview_date = QDateEdit(self)
        self.preview_date.setCalendarPopup(True)
        self.preview_date.setDisplayFormat("yyyy-MM-dd")
        self.preview_button = QPushButton("必要人員プレビュー", self)
        preview_row.addWidget(QLabel("プレビュー日", self))
        preview_row.addWidget(self.preview_date)
        preview_row.addWidget(self.preview_button)
        preview_row.addStretch()
        layout.addLayout(preview_row)

        self.preview_table = QTableWidget(0, 6, self)
        self.preview_table.setHorizontalHeaderLabels(
            ("対象", "区間", "基準必要人数", "確定応援", "未確定応援", "自現場必要人数")
        )
        self.preview_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.preview_table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.preview_table)
        self.preview_button.clicked.connect(self._reload_preview)
        self.reload()

    def reload(self) -> None:
        selected_id = self._selected_slot_id()
        year_month = self.month_edit.date().toString("yyyy-MM")
        try:
            months = () if self._service.months is None else self._service.months.list_months()
            selected_month = next(
                (item for item in months if item.target_month == year_month),
                None,
            )
            self._slots = self._service.support_slots.list_month(year_month)
            attributes = {
                item.attribute_id: item
                for kind, _label in _ATTRIBUTE_TYPES
                for item in self._service.list_attributes(kind)
            }
        except Exception:
            logger.exception("受入応援枠の一覧を読み込めませんでした。")
            QMessageBox.critical(self, "受入応援枠を表示できません", "一覧を読み込めませんでした。")
            return
        if selected_month is not None and selected_month.status == "confirmed":
            self.edit_status_label.setText(
                "確定済みの月の受入応援枠は編集できません。月間シフトで変更編集を開始してください。"
            )
        elif selected_month is not None and selected_month.status == "revising":
            self.edit_status_label.setText(
                "変更編集中の月です。変更確定または変更破棄で反映してください。"
            )
        else:
            self.edit_status_label.clear()
        self.add_button.setEnabled(selected_month is None or selected_month.status != "confirmed")
        self.table.setRowCount(len(self._slots))
        for row, slot in enumerate(self._slots):
            values = (
                slot.slot_date,
                f"{slot.start_time}〜{slot.end_time}",
                slot.source_name,
                slot.staff_name or "",
                str(slot.staff_count),
                "、".join(
                    attributes[item].name for item in slot.attribute_ids if item in attributes
                ),
                _status_label(slot.status),
                slot.notes,
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setData(Qt.ItemDataRole.UserRole, slot.support_slot_id)
                self.table.setItem(row, column, item)
        if selected_id is not None:
            for row, slot in enumerate(self._slots):
                if slot.support_slot_id == selected_id:
                    self.table.selectRow(row)
                    break
        self._selection_changed()

    def has_unsaved_changes(self) -> bool:
        return False

    def _selected_slot_id(self) -> str | None:
        item = self.table.item(self.table.currentRow(), 0)
        if item is None:
            return None
        value = item.data(Qt.ItemDataRole.UserRole)
        return None if value is None else str(value)

    def _selected_slot(self) -> SupportSlot | None:
        identifier = self._selected_slot_id()
        return next((slot for slot in self._slots if slot.support_slot_id == identifier), None)

    def _selection_changed(self) -> None:
        slot = self._selected_slot()
        locked = slot is not None and self._is_confirmed_month(slot.slot_date)
        if locked:
            self.edit_status_label.setText(
                "この受入応援枠は確定済みの月に属するため編集できません。変更編集を開始してください。"
            )
        self.edit_button.setEnabled(slot is not None and not locked)
        self.delete_button.setEnabled(slot is not None and not locked)

    def _is_confirmed_month(self, slot_date: str) -> bool:
        months = self._service.months
        if months is None:
            return False
        target_month = slot_date[:7]
        return any(
            item.target_month == target_month and item.status == "confirmed"
            for item in months.list_months()
        )

    def _add(self) -> None:
        dialog = _SupportSlotDialog(
            self._service,
            self,
            default_date=self.month_edit.date(),
        )
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._save_dialog(dialog, None)

    def _edit(self) -> None:
        slot = self._selected_slot()
        if slot is None:
            return
        dialog = _SupportSlotDialog(
            self._service,
            self,
            slot,
            default_date=self.month_edit.date(),
        )
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._save_dialog(dialog, slot)

    def _save_dialog(self, dialog: _SupportSlotDialog, slot: SupportSlot | None) -> None:
        try:
            values = dialog.values()
            identifier = self._service.support_slots.save(
                support_slot_id=None if slot is None else slot.support_slot_id,
                slot_date=values.slot_date,
                start_time=values.start_time,
                end_time=values.end_time,
                staff_count=values.staff_count,
                source_name=values.source_name,
                staff_name=values.staff_name,
                notes=values.notes,
                status=values.status,
                attribute_ids=values.attribute_ids,
            )
            self.month_edit.setDate(dialog.slot_date.date())
            self.reload()
            for row, item in enumerate(self._slots):
                if item.support_slot_id == identifier:
                    self.table.selectRow(row)
                    break
        except ValueError as error:
            QMessageBox.warning(self, "受入応援枠を保存できません", str(error))
        except Exception:
            logger.exception("受入応援枠の保存に失敗しました。")
            QMessageBox.critical(self, "受入応援枠を保存できません", "保存に失敗しました。")

    def _delete(self) -> None:
        slot_id = self._selected_slot_id()
        if slot_id is None:
            return
        answer = QMessageBox.question(
            self,
            "受入応援枠の削除",
            "選択した受入応援枠を削除しますか？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self._service.support_slots.delete(slot_id)
            self.reload()
        except ValueError as error:
            QMessageBox.warning(self, "受入応援枠を削除できません", str(error))
        except Exception:
            logger.exception("受入応援枠の削除に失敗しました。")
            QMessageBox.critical(self, "受入応援枠を削除できません", "削除に失敗しました。")

    def _reload_preview(self) -> None:
        slot_date = self.preview_date.date().toString(Qt.DateFormat.ISODate)
        try:
            values = self._service.support_slots.preview(slot_date)
        except ValueError as error:
            self.preview_table.setRowCount(0)
            QMessageBox.warning(self, "必要人員をプレビューできません", str(error))
            return
        except Exception:
            logger.exception("必要人員プレビューの読み込みに失敗しました。")
            QMessageBox.critical(self, "必要人員をプレビューできません", "読み込みに失敗しました。")
            return
        self.preview_table.setRowCount(len(values))
        for row, value in enumerate(values):
            start_minute = value.interval_index * 30
            end_minute = start_minute + 30
            interval = (
                f"{start_minute // 60:02}:{start_minute % 60:02}〜"
                f"{end_minute // 60:02}:{end_minute % 60:02}"
            )
            columns = (
                value.target_name,
                interval,
                str(value.minimum_staff),
                str(value.confirmed_support),
                str(value.unconfirmed_support),
                str(value.own_required),
            )
            for column, text in enumerate(columns):
                self.preview_table.setItem(row, column, QTableWidgetItem(text))


class _SupportSlotDialog(ScrollableDialog):
    def __init__(
        self,
        service: ShiftService,
        parent: QWidget,
        slot: SupportSlot | None = None,
        *,
        default_date: QDate,
    ) -> None:
        super().__init__(parent)
        self._service = service
        self._slot = slot
        self.setWindowTitle("受入応援枠の編集" if slot is not None else "受入応援枠の追加")
        layout = scrollable_layout(self)
        form = QFormLayout()
        self.slot_date = QDateEdit(self)
        self.slot_date.setCalendarPopup(True)
        self.slot_date.setDisplayFormat("yyyy-MM-dd")
        self.start_time = _time_combo(self, "00:00", last="23:30")
        self.end_time = _time_combo(self, "00:30", last="24:00")
        self.staff_count = QSpinBox(self)
        self.staff_count.setRange(1, 99)
        self.source_name = QLineEdit(self)
        self.staff_name = QLineEdit(self)
        self.notes = QLineEdit(self)
        self.status = QComboBox(self)
        for code, label in _STATUSES:
            self.status.addItem(label, code)
        form.addRow("日付", self.slot_date)
        form.addRow("開始時刻", self.start_time)
        form.addRow("終了時刻", self.end_time)
        form.addRow("人数", self.staff_count)
        form.addRow("派遣元", self.source_name)
        form.addRow("氏名", self.staff_name)
        form.addRow("備考", self.notes)
        form.addRow("状態", self.status)
        layout.addLayout(form)

        self.attribute_checks: dict[str, QCheckBox] = {}
        for kind, label in _ATTRIBUTE_TYPES:
            for attribute in service.list_attributes(kind):
                check = QCheckBox(f"{label}: {attribute.name}", self)
                selected = slot is not None and attribute.attribute_id in slot.attribute_ids
                check.setChecked(selected)
                check.setEnabled(attribute.is_active or selected)
                self.attribute_checks[attribute.attribute_id] = check
                layout.addWidget(check)
        if slot is None:
            self.slot_date.setDate(default_date)
        else:
            self.slot_date.setDate(_qdate(slot.slot_date))
            self.start_time.setCurrentText(slot.start_time)
            self.end_time.setCurrentText(slot.end_time)
            self.staff_count.setValue(slot.staff_count)
            self.source_name.setText(slot.source_name)
            self.staff_name.setText(slot.staff_name or "")
            self.notes.setText(slot.notes)
            self.status.setCurrentIndex(self.status.findData(slot.status))

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel,
            parent=self,
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def values(self) -> _SupportSlotFormValues:
        staff_name = self.staff_name.text().strip()
        return _SupportSlotFormValues(
            self.slot_date.date().toString(Qt.DateFormat.ISODate),
            self.start_time.currentText(),
            self.end_time.currentText(),
            self.staff_count.value(),
            self.source_name.text(),
            staff_name or None,
            self.notes.text(),
            str(self.status.currentData()),
            tuple(
                identifier
                for identifier, check in self.attribute_checks.items()
                if check.isChecked()
            ),
        )


def _time_combo(parent: QWidget, first: str, *, last: str) -> QComboBox:
    combo = QComboBox(parent)
    start = _clock_minutes(first)
    end = _clock_minutes(last)
    for minute in range(start, end + 1, 30):
        combo.addItem("24:00" if minute == 1440 else f"{minute // 60:02}:{minute % 60:02}")
    return combo


def _clock_minutes(value: str) -> int:
    if value == "24:00":
        return 1440
    hour, minute = (int(part) for part in value.split(":"))
    return hour * 60 + minute


def _qdate(value: str) -> QDate:
    return QDate.fromString(value, Qt.DateFormat.ISODate)


def _status_label(value: str) -> str:
    return next((label for code, label in _STATUSES if code == value), value)
