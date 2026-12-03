from __future__ import annotations

from uuid import uuid4

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from work_log_mini.core.contracts import TemplateFieldRecord


class TemplateEditorDialog(QDialog):
    def __init__(
        self,
        fields: list[TemplateFieldRecord],
        parent: QWidget | None = None,
        client_name: str | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("テンプレート記入欄")
        self.client_label = QLabel(self)
        if client_name:
            self.client_label.setText(f"対象クライアント: {client_name}")
        self.client_label.setStyleSheet("font-weight: bold;")
        self.client_label.setVisible(bool(client_name))
        self.scope_note_label = QLabel(
            "この設定は選択中のクライアント専用です。"
            "変更は新しく作成する日誌に適用され、作成済みの日誌には反映されません。",
            self,
        )
        self.scope_note_label.setWordWrap(True)
        self.table = QTableWidget(0, 2, self)
        self.table.setHorizontalHeaderLabels(["ラベル", "入力型"])
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        for field in fields:
            self._append_field(field)

        add_button = QPushButton("欄を追加", self)
        remove_button = QPushButton("削除", self)
        up_button = QPushButton("上へ", self)
        down_button = QPushButton("下へ", self)
        add_button.clicked.connect(self._add_field)
        remove_button.clicked.connect(self._remove_field)
        up_button.clicked.connect(lambda: self._move_field(-1))
        down_button.clicked.connect(lambda: self._move_field(1))
        controls = QHBoxLayout()
        controls.addWidget(add_button)
        controls.addWidget(remove_button)
        controls.addWidget(up_button)
        controls.addWidget(down_button)
        controls.addStretch(1)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel,
            parent=self,
        )
        buttons.accepted.connect(self._accept_if_valid)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(self.client_label)
        layout.addWidget(self.scope_note_label)
        layout.addWidget(self.table)
        layout.addLayout(controls)
        layout.addWidget(buttons)
        self.resize(560, 360)

    def fields(self) -> list[TemplateFieldRecord]:
        result: list[TemplateFieldRecord] = []
        for row in range(self.table.rowCount()):
            label_item = self.table.item(row, 0)
            input_combo = self.table.cellWidget(row, 1)
            if label_item is None or not isinstance(input_combo, QComboBox):
                raise RuntimeError("テンプレート欄の画面状態が不正です。")
            result.append(
                TemplateFieldRecord(
                    str(label_item.data(Qt.ItemDataRole.UserRole)),
                    label_item.text().strip(),
                    str(input_combo.currentData()),
                    row,
                )
            )
        return result

    def _append_field(self, field: TemplateFieldRecord) -> None:
        row = self.table.rowCount()
        self.table.insertRow(row)
        label = QTableWidgetItem(field.label)
        label.setData(Qt.ItemDataRole.UserRole, field.field_id)
        self.table.setItem(row, 0, label)
        input_combo = QComboBox(self.table)
        for text, value in (("時刻", "time"), ("テキスト", "text"), ("数値", "number")):
            input_combo.addItem(text, value)
        index = input_combo.findData(field.input_type)
        if index >= 0:
            input_combo.setCurrentIndex(index)
        self.table.setCellWidget(row, 1, input_combo)

    def _add_field(self) -> None:
        self._append_field(TemplateFieldRecord(str(uuid4()), "", "text", self.table.rowCount()))
        row = self.table.rowCount() - 1
        self.table.selectRow(row)
        item = self.table.item(row, 0)
        if item is None:
            raise RuntimeError("新しいテンプレート欄を作成できません。")
        self.table.editItem(item)

    def _remove_field(self) -> None:
        row = self.table.currentRow()
        if row >= 0:
            self.table.removeRow(row)

    def _move_field(self, offset: int) -> None:
        source = self.table.currentRow()
        target = source + offset
        if source < 0 or target < 0 or target >= self.table.rowCount():
            return
        source_label = self.table.item(source, 0)
        source_combo = self.table.cellWidget(source, 1)
        target_label = self.table.item(target, 0)
        target_combo = self.table.cellWidget(target, 1)
        if not (
            isinstance(source_label, QTableWidgetItem)
            and isinstance(source_combo, QComboBox)
            and isinstance(target_label, QTableWidgetItem)
            and isinstance(target_combo, QComboBox)
        ):
            raise RuntimeError("テンプレート欄の画面状態が不正です。")
        source_field = TemplateFieldRecord(
            str(source_label.data(Qt.ItemDataRole.UserRole)),
            source_label.text(),
            str(source_combo.currentData()),
            target,
        )
        target_field = TemplateFieldRecord(
            str(target_label.data(Qt.ItemDataRole.UserRole)),
            target_label.text(),
            str(target_combo.currentData()),
            source,
        )
        self._set_row(source, target_field)
        self._set_row(target, source_field)
        self.table.selectRow(target)

    def _set_row(self, row: int, field: TemplateFieldRecord) -> None:
        label_item = self.table.item(row, 0)
        combo = self.table.cellWidget(row, 1)
        if label_item is None or not isinstance(combo, QComboBox):
            raise RuntimeError("テンプレート欄の画面状態が不正です。")
        label_item.setText(field.label)
        label_item.setData(Qt.ItemDataRole.UserRole, field.field_id)
        index = combo.findData(field.input_type)
        if index < 0:
            raise RuntimeError(f"テンプレートの入力型が不正です: {field.input_type}")
        combo.setCurrentIndex(index)

    def _accept_if_valid(self) -> None:
        if any(not field.label for field in self.fields()):
            QMessageBox.warning(self, "入力内容", "すべての欄にラベルを入力してください。")
            return
        self.accept()
