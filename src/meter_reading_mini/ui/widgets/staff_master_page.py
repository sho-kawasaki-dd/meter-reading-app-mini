"""共通設定 DB に登録された担当者の参照画面。"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QCheckBox, QLabel, QPushButton, QVBoxLayout, QWidget

from meter_reading_mini.app_context import AppContext
from meter_reading_mini.ui.widgets.master_common import (
    make_table,
    populate_table,
    selected_id,
)


class StaffMasterPage(QWidget):
    saved = Signal()

    def __init__(
        self,
        services: AppContext,
        parent: QWidget | None = None,
        *,
        open_common_settings: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self._services = services
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("担当者の追加・変更は共通設定から行います。"))
        self.common_settings_button = QPushButton("共通設定を開く")
        self.common_settings_button.setEnabled(open_common_settings is not None)
        if open_common_settings is not None:
            self.common_settings_button.clicked.connect(open_common_settings)
        layout.addWidget(self.common_settings_button)
        self.show_inactive = QCheckBox("無効な担当者も表示")
        layout.addWidget(self.show_inactive)
        self.table = make_table(("担当者名", "状態", "ID"))
        self.table.setObjectName("staffMasterTable")
        layout.addWidget(self.table)
        self.show_inactive.toggled.connect(self.reload)
        self.reload()

    def reload(self) -> None:
        staff = self._services.staff.list_staff(include_inactive=self.show_inactive.isChecked())
        rows = [
            (
                item.staff_id,
                (item.display_name, "有効" if item.is_active else "無効", item.staff_id),
            )
            for item in staff
        ]
        populate_table(self.table, rows, selected_id(self.table))
