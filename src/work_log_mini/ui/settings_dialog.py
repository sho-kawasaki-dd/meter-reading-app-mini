from __future__ import annotations

from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
)


class WorkLogSettingsDialog(QDialog):
    def __init__(self, max_photo_count: int, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("業務日誌の設定")
        self.max_photo_count_spin = QSpinBox(self)
        self.max_photo_count_spin.setRange(1, 50)
        self.max_photo_count_spin.setSuffix(" 枚")
        self.max_photo_count_spin.setValue(max_photo_count)
        self.meter_settings_button = QPushButton("検針項目の設定", self)

        form = QFormLayout()
        form.addRow("個別対応事項の写真上限", self.max_photo_count_spin)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel,
            parent=self,
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("写真上限は 1〜50 枚です。初期値は 10 枚です。", self))
        layout.addLayout(form)
        layout.addWidget(self.meter_settings_button)
        layout.addWidget(buttons)

    def photo_count_limit(self) -> int:
        return self.max_photo_count_spin.value()
