from collections.abc import Callable

from PySide6.QtWidgets import QLabel, QPushButton, QTabWidget, QVBoxLayout, QWidget

from shift_mini.core.service import ShiftService
from shift_mini.ui.master_pages import (
    EmploymentAndAttributesPage,
    ShiftSettingsPage,
    ShiftTypesPage,
)

_TAB_NAMES = (
    "対象者",
    "雇用区分と属性",
    "勤務種類",
    "カレンダー",
    "必要人員",
    "受入応援枠",
    "制約ルール",
    "設定",
)


class ShiftMainWindow(QWidget):
    def __init__(
        self,
        service: ShiftService,
        *,
        open_common_settings: Callable[[], None],
        open_backup_restore: Callable[[], None],
    ) -> None:
        super().__init__()
        self._service = service
        self._unsaved_changes = False
        self.setWindowTitle("シフト管理")
        layout = QVBoxLayout(self)

        self.common_settings_button = QPushButton("共通設定", self)
        self.backup_restore_button = QPushButton("バックアップ・復元", self)
        self.common_settings_button.clicked.connect(open_common_settings)
        self.backup_restore_button.clicked.connect(open_backup_restore)
        layout.addWidget(self.common_settings_button)
        layout.addWidget(self.backup_restore_button)

        self.tabs = QTabWidget(self)
        self.target_summary = QLabel(self)
        self.settings_page = ShiftSettingsPage(service, self.tabs)
        self.employment_page = EmploymentAndAttributesPage(service, self.tabs)
        self.shift_types_page = ShiftTypesPage(
            service,
            self.tabs,
            open_constraint_rules=lambda: self.tabs.setCurrentIndex(_TAB_NAMES.index("制約ルール")),
        )
        self.tab_pages: dict[str, QWidget] = {}
        for name in _TAB_NAMES:
            if name == "対象者":
                page = QWidget(self.tabs)
                page_layout = QVBoxLayout(page)
                label = self.target_summary
                page_layout.addWidget(label)
                target_common_button = QPushButton("共通設定を開く", page)
                target_common_button.clicked.connect(open_common_settings)
                page_layout.addWidget(target_common_button)
                page_layout.addStretch()
            elif name == "雇用区分と属性":
                page = self.employment_page
            elif name == "勤務種類":
                page = self.shift_types_page
            elif name == "設定":
                page = QWidget(self.tabs)
                page_layout = QVBoxLayout(page)
                page_layout.addWidget(self.settings_page)
                settings_common_button = QPushButton("共通設定を開く", page)
                settings_common_button.clicked.connect(open_common_settings)
                page_layout.addWidget(settings_common_button)
            else:
                page = QWidget(self.tabs)
                page_layout = QVBoxLayout(page)
                label = QLabel(f"{name}の管理は準備中です。", page)
                page_layout.addWidget(label)
                page_layout.addStretch()
            self.tab_pages[name] = page
            self.tabs.addTab(page, name)
        layout.addWidget(self.tabs)
        self.reload()

    def reload(self) -> None:
        active_staff_count = len(self._service.list_staff())
        staff_count = len(self._service.list_staff(include_inactive=True))
        timezone = self._service.timezone()
        self.target_summary.setText(
            f"対象者管理は後続 PR で実装します。有効な担当者 {active_staff_count} 名、"
            f"登録担当者 {staff_count} 名を参照できます。"
        )
        if not self.settings_page.has_unsaved_changes():
            self.settings_page.reload()
        self.employment_page.reload()
        self.shift_types_page.reload()
        self.setToolTip(f"業務タイムゾーン: {timezone}")

    def has_unsaved_changes(self) -> bool:
        return self._unsaved_changes or self.settings_page.has_unsaved_changes()
