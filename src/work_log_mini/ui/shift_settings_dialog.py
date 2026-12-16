from __future__ import annotations

from dataclasses import replace

from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from work_log_mini.core.shift_contracts import ClientShiftSettingRecord


class ShiftSettingsDialog(QDialog):
    def __init__(
        self, settings: tuple[ClientShiftSettingRecord, ...], parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("日報シフト設定")
        self._settings = settings
        self._checkboxes: list[QCheckBox] = []
        self.settings_table = QTableWidget(len(settings), 2, self)
        self.settings_table.setHorizontalHeaderLabels(("クライアント", "日報にシフトを記載する"))
        self.settings_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.settings_table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self.settings_table.horizontalHeader().setStretchLastSection(True)
        for row, setting in enumerate(settings):
            name = setting.client_name
            if not setting.is_active:
                name += "（無効化済み）"
            self.settings_table.setItem(
                row,
                0,
                QTableWidgetItem(name),
            )
            checkbox = QCheckBox(self.settings_table)
            checkbox.setChecked(setting.include_in_daily_report)
            checkbox.setEnabled(setting.is_active)
            checkbox.setAccessibleName(f"{setting.client_name} の日報シフト記載")
            checkbox.setToolTip(
                "既存の日誌には遡及しません。"
                if setting.is_active
                else "無効化済みクライアントの設定は変更できません。"
            )
            self.settings_table.setCellWidget(row, 1, checkbox)
            self._checkboxes.append(checkbox)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel,
            parent=self,
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(self.settings_table)
        layout.addWidget(buttons)

    def settings(self) -> tuple[ClientShiftSettingRecord, ...]:
        return tuple(
            replace(setting, include_in_daily_report=checkbox.isChecked())
            for setting, checkbox in zip(self._settings, self._checkboxes, strict=True)
        )
