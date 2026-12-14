from __future__ import annotations

from datetime import date

from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from shift_mini.core.master_contracts import ShiftType

_WEEKDAYS = ("月", "火", "水", "木", "金", "土", "日")


class ShiftAssignmentDialog(QDialog):
    def __init__(
        self,
        *,
        target_name: str,
        assignment_date: str,
        shift_types: tuple[ShiftType, ...],
        assignable_shift_type_ids: frozenset[str],
        current_shift_type_id: str | None,
        is_fixed: bool,
        parent: QWidget,
    ) -> None:
        super().__init__(parent)
        self._clear_requested = False
        self._assignable_shift_type_ids = assignable_shift_type_ids
        self.setWindowTitle("勤務種類の編集")

        layout = QVBoxLayout(self)
        form = QFormLayout()
        day = date.fromisoformat(assignment_date)
        form.addRow("対象者", QLabel(target_name, self))
        form.addRow(
            "日付",
            QLabel(
                f"{day.year}年{day.month}月{day.day}日 ({_WEEKDAYS[day.weekday()]})",
                self,
            ),
        )
        self.fixed_label = QLabel("固定中" if is_fixed else "固定なし", self)
        form.addRow("固定", self.fixed_label)
        self.shift_type_combo = QComboBox(self)
        for shift_type in shift_types:
            label = f"{shift_type.abbreviation} — {shift_type.name}"
            if shift_type.shift_type_id not in assignable_shift_type_ids:
                label += "［割当不可］"
            self.shift_type_combo.addItem(label, shift_type.shift_type_id)
        selected_index = self.shift_type_combo.findData(current_shift_type_id)
        if selected_index >= 0:
            self.shift_type_combo.setCurrentIndex(selected_index)
        form.addRow("勤務種類", self.shift_type_combo)
        layout.addLayout(form)

        self.warning_label = QLabel(self)
        self.warning_label.setWordWrap(True)
        layout.addWidget(self.warning_label)

        self.clear_button = QPushButton("割当を解除", self)
        self.clear_button.clicked.connect(self._clear_assignment)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel,
            parent=self,
        )
        buttons.addButton(self.clear_button, QDialogButtonBox.ButtonRole.DestructiveRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self.shift_type_combo.currentIndexChanged.connect(self._update_warning)
        self._update_warning()

    def selected_shift_type_id(self) -> str | None:
        if self._clear_requested:
            return None
        value = self.shift_type_combo.currentData()
        return value if isinstance(value, str) else None

    def _clear_assignment(self) -> None:
        self._clear_requested = True
        self.accept()

    def _update_warning(self) -> None:
        value = self.shift_type_combo.currentData()
        if isinstance(value, str) and value not in self._assignable_shift_type_ids:
            self.warning_label.setText(
                "この勤務種類は対象者の割当可能な種類に含まれません。"
                "保存すると必須条件違反として表示されます。"
            )
        else:
            self.warning_label.clear()
