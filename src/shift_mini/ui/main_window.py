from collections.abc import Callable

from PySide6.QtCore import QDate
from PySide6.QtWidgets import QLabel, QPushButton, QTabWidget, QVBoxLayout, QWidget

from shift_mini.core.service import ShiftService
from shift_mini.ui.calendar_pages import ShiftCalendarPage, StaffingRequirementsPage
from shift_mini.ui.constraint_pages import ConstraintRulesPage
from shift_mini.ui.master_pages import (
    EmploymentAndAttributesPage,
    ShiftSettingsPage,
    ShiftTypesPage,
)
from shift_mini.ui.month_pages import ShiftMonthsPage
from shift_mini.ui.support_pages import SupportSlotsPage
from shift_mini.ui.target_page import ShiftTargetsPage

_TAB_NAMES = (
    "月間シフト",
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
        self.months_page = ShiftMonthsPage(service, self.tabs)
        self.targets_page = ShiftTargetsPage(service, self.tabs)
        self.settings_page = ShiftSettingsPage(service, self.tabs)
        self.employment_page = EmploymentAndAttributesPage(service, self.tabs)
        self.constraint_page = ConstraintRulesPage(service, self.tabs)
        self.shift_types_page = ShiftTypesPage(
            service,
            self.tabs,
            open_constraint_rules=self._open_constraint_rules,
        )
        self.calendar_page = ShiftCalendarPage(service, self.tabs)
        self.staffing_page = StaffingRequirementsPage(service, self.tabs)
        self.support_page = SupportSlotsPage(service, self.tabs)
        self.tab_pages: dict[str, QWidget] = {}
        for name in _TAB_NAMES:
            if name == "月間シフト":
                page = self.months_page
            elif name == "対象者":
                page = self.targets_page
                target_common_button = QPushButton("共通設定を開く", page)
                target_common_button.clicked.connect(open_common_settings)
                target_layout = page.layout()
                if target_layout is None:
                    raise RuntimeError("対象者画面のレイアウトがありません。")
                target_layout.addWidget(target_common_button)
            elif name == "雇用区分と属性":
                page = self.employment_page
            elif name == "勤務種類":
                page = self.shift_types_page
            elif name == "カレンダー":
                page = self.calendar_page
            elif name == "必要人員":
                page = self.staffing_page
            elif name == "受入応援枠":
                page = self.support_page
            elif name == "制約ルール":
                page = self.constraint_page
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
        self.months_page.open_support_requested.connect(self._open_support_for_month)
        self.tabs.currentChanged.connect(self._main_tab_changed)
        self.reload()

    def reload(self) -> None:
        timezone = self._service.timezone()
        self.months_page.reload()
        self.targets_page.reload()
        if not self.settings_page.has_unsaved_changes():
            self.settings_page.reload()
        self.employment_page.reload()
        self.shift_types_page.reload()
        self.calendar_page.reload()
        self.staffing_page.reload()
        self.support_page.reload()
        self.constraint_page.reload()
        self.setToolTip(f"業務タイムゾーン: {timezone}")

    def has_unsaved_changes(self) -> bool:
        return (
            self._unsaved_changes
            or self.settings_page.has_unsaved_changes()
            or self.calendar_page.has_unsaved_changes()
            or self.staffing_page.has_unsaved_changes()
            or self.support_page.has_unsaved_changes()
        )

    def _open_constraint_rules(self, shift_type_id: str | None) -> None:
        self.constraint_page.open_for_shift_type(shift_type_id)
        self.tabs.setCurrentWidget(self.constraint_page)

    def _open_support_for_month(self, target_month: str) -> None:
        self.support_page.month_edit.setDate(QDate.fromString(f"{target_month}-01", "yyyy-MM-dd"))
        self.support_page.reload()
        self.tabs.setCurrentWidget(self.support_page)

    def _main_tab_changed(self, _index: int) -> None:
        if self.tabs.currentWidget() is self.months_page:
            self.months_page.reload()
