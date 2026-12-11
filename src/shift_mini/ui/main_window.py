from collections.abc import Callable

from PySide6.QtWidgets import QLabel, QPushButton, QTabWidget, QVBoxLayout, QWidget

from shift_mini.core.service import ShiftService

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
        self.settings_summary = QLabel(self)
        self.tab_pages: dict[str, QWidget] = {}
        for name in _TAB_NAMES:
            page = QWidget(self.tabs)
            page_layout = QVBoxLayout(page)
            if name == "対象者":
                label = self.target_summary
            elif name == "設定":
                label = self.settings_summary
            else:
                label = QLabel(f"{name}の管理は準備中です。", page)
            page_layout.addWidget(label)
            if name == "対象者":
                target_common_button = QPushButton("共通設定を開く", page)
                target_common_button.clicked.connect(open_common_settings)
                page_layout.addWidget(target_common_button)
            elif name == "設定":
                settings_common_button = QPushButton("共通設定を開く", page)
                settings_common_button.clicked.connect(open_common_settings)
                page_layout.addWidget(settings_common_button)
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
            f"対象者管理は準備中です。有効な担当者 {active_staff_count} 名、"
            f"登録担当者 {staff_count} 名を参照できます。"
        )
        self.settings_summary.setText(f"アプリ設定は準備中です。業務タイムゾーン: {timezone}")

    def has_unsaved_changes(self) -> bool:
        return self._unsaved_changes
