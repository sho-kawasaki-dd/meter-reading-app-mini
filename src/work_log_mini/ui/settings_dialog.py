from __future__ import annotations

from PySide6.QtCore import QTime
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QPushButton,
    QSpinBox,
    QTimeEdit,
    QVBoxLayout,
)


class WorkLogSettingsDialog(QDialog):
    def __init__(
        self, max_photo_count: int, parent=None, *, weather_available_time: str = "06:00"
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("業務日誌の設定")
        self.max_photo_count_spin = QSpinBox(self)
        self.max_photo_count_spin.setRange(1, 50)
        self.max_photo_count_spin.setSuffix(" 枚")
        self.max_photo_count_spin.setValue(max_photo_count)
        self.meter_settings_button = QPushButton("検針項目の設定", self)
        self.weather_settings_button = QPushButton("観測地点の設定", self)
        self.mail_settings_button = QPushButton("メール送付の設定", self)
        self.thunderbird_settings_button = QPushButton("Thunderbird の設定", self)
        self.weather_available_time_edit = QTimeEdit(self)
        self.weather_available_time_edit.setDisplayFormat("HH:mm")
        self.weather_available_time_edit.setTime(QTime.fromString(weather_available_time, "HH:mm"))

        form = QFormLayout()
        form.addRow("個別対応事項の写真上限", self.max_photo_count_spin)
        form.addRow("天気の取得可能時刻（業務日の翌日）", self.weather_available_time_edit)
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
        layout.addWidget(self.weather_settings_button)
        layout.addWidget(self.mail_settings_button)
        layout.addWidget(self.thunderbird_settings_button)
        layout.addWidget(buttons)

    def photo_count_limit(self) -> int:
        return self.max_photo_count_spin.value()

    def weather_available_time(self) -> str:
        return self.weather_available_time_edit.time().toString("HH:mm")
