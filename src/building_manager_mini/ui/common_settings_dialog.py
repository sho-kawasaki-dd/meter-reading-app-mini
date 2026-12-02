from __future__ import annotations

import logging
from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from building_manager_mini.core.settings_contracts import CommonSettingsError
from building_manager_mini.core.settings_service import SettingsService

logger = logging.getLogger(__name__)


class CommonSettingsDialog(QDialog):
    def __init__(
        self,
        service: SettingsService,
        *,
        on_saved: Callable[[], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._service = service
        self._on_saved = on_saved
        self.setWindowTitle("共通設定")
        self.resize(800, 650)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("担当者・クライアント・業務タイムゾーンは全アプリで共通です。"))
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs)

        staff_page = QWidget()
        staff_layout = QVBoxLayout(staff_page)
        self.show_inactive = QCheckBox("無効な担当者も表示")
        staff_layout.addWidget(self.show_inactive)
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(("氏名", "状態", "差出人メールアドレス"))
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setStretchLastSection(True)
        staff_layout.addWidget(self.table)
        form = QFormLayout()
        self.staff_id = QLineEdit()
        self.staff_id.setReadOnly(True)
        self.name_edit = QLineEdit()
        self.sender_edit = QLineEdit()
        self.sender_edit.setPlaceholderText("任意・空欄で解除")
        self.active_check = QCheckBox("有効")
        self.active_check.setChecked(True)
        form.addRow("UUID（選択してコピーできます）", self.staff_id)
        form.addRow("氏名", self.name_edit)
        form.addRow("差出人メールアドレス", self.sender_edit)
        form.addRow("状態", self.active_check)
        staff_layout.addLayout(form)
        buttons = QHBoxLayout()
        self.new_button = QPushButton("新規追加")
        self.save_staff_button = QPushButton("担当者を保存")
        buttons.addWidget(self.new_button)
        buttons.addWidget(self.save_staff_button)
        staff_layout.addLayout(buttons)
        self.tabs.addTab(staff_page, "担当者")

        client_page = QWidget()
        client_layout = QVBoxLayout(client_page)
        self.show_inactive_clients = QCheckBox("無効なクライアントも表示")
        client_layout.addWidget(self.show_inactive_clients)
        self.client_table = QTableWidget(0, 3)
        self.client_table.setHorizontalHeaderLabels(("クライアント名", "状態", "表示順"))
        self.client_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.client_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.client_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.client_table.horizontalHeader().setStretchLastSection(True)
        client_layout.addWidget(self.client_table)
        client_form = QFormLayout()
        self.client_id = QLineEdit()
        self.client_id.setReadOnly(True)
        self.client_name_edit = QLineEdit()
        self.client_order_edit = QLineEdit()
        self.client_order_edit.setPlaceholderText("整数")
        self.client_active_check = QCheckBox("有効")
        self.client_active_check.setChecked(True)
        client_form.addRow("UUID（選択してコピーできます）", self.client_id)
        client_form.addRow("クライアント名", self.client_name_edit)
        client_form.addRow("表示順", self.client_order_edit)
        client_form.addRow("状態", self.client_active_check)
        client_layout.addLayout(client_form)
        client_buttons = QHBoxLayout()
        self.new_client_button = QPushButton("新規追加")
        self.save_client_button = QPushButton("クライアントを保存")
        client_buttons.addWidget(self.new_client_button)
        client_buttons.addWidget(self.save_client_button)
        client_layout.addLayout(client_buttons)
        self.tabs.addTab(client_page, "クライアント")

        timezone_page = QWidget()
        timezone_layout = QVBoxLayout(timezone_page)
        self.timezone_edit = QLineEdit(service.get_timezone().key)
        timezone_form = QFormLayout()
        timezone_form.addRow("業務タイムゾーン", self.timezone_edit)
        timezone_layout.addLayout(timezone_form)
        timezone_layout.addWidget(
            QLabel("業務日依存データがある場合、タイムゾーンは変更できません。")
        )
        self.save_timezone_button = QPushButton("タイムゾーンを保存")
        timezone_layout.addWidget(self.save_timezone_button)
        self.tabs.addTab(timezone_page, "業務タイムゾーン")

        close_button = QPushButton("閉じる")
        close_button.clicked.connect(self.accept)
        layout.addWidget(close_button)
        self.show_inactive.toggled.connect(lambda: self._run(self.reload))
        self.table.itemSelectionChanged.connect(lambda: self._run(self._select_staff))
        self.show_inactive_clients.toggled.connect(lambda: self._run(self.reload_clients))
        self.client_table.itemSelectionChanged.connect(lambda: self._run(self._select_client))
        self.new_button.clicked.connect(self._new_staff)
        self.save_staff_button.clicked.connect(lambda: self._run(self._save_staff))
        self.new_client_button.clicked.connect(self._new_client)
        self.save_client_button.clicked.connect(lambda: self._run(self._save_client))
        self.save_timezone_button.clicked.connect(lambda: self._run(self._save_timezone))
        self.reload()
        self.reload_clients()

    def _run(self, action: Callable[[], None]) -> None:
        try:
            action()
        except CommonSettingsError as error:
            QMessageBox.warning(self, "共通設定を保存・表示できません", str(error))
        except Exception:
            logger.exception("共通設定の操作に失敗しました")
            QMessageBox.critical(
                self, "エラー", "予期しないエラーが発生しました。詳細はログを確認してください。"
            )

    def reload(self) -> None:
        staff = self._service.list_staff(include_inactive=self.show_inactive.isChecked())
        self.table.setRowCount(0)
        for row, item in enumerate(staff):
            self.table.insertRow(row)
            for column, value in enumerate(
                (item.display_name, "有効" if item.is_active else "無効", item.sender_address)
            ):
                cell = QTableWidgetItem(value)
                cell.setData(Qt.ItemDataRole.UserRole, item.staff_id)
                self.table.setItem(row, column, cell)
        self._new_staff()

    def _new_staff(self) -> None:
        self.table.clearSelection()
        self.staff_id.clear()
        self.name_edit.clear()
        self.sender_edit.clear()
        self.active_check.setChecked(True)
        self.active_check.setEnabled(False)

    def _select_staff(self) -> None:
        row = self.table.currentRow()
        cell = self.table.item(row, 0)
        if cell is None or not self.table.selectedItems():
            return
        staff_id = cell.data(Qt.ItemDataRole.UserRole)
        if not isinstance(staff_id, str):
            raise CommonSettingsError("担当者 ID を取得できません。")
        item = self._service.get_staff(staff_id)
        if item is None:
            raise CommonSettingsError("担当者が見つかりません。")
        self.staff_id.setText(item.staff_id)
        self.name_edit.setText(item.display_name)
        self.sender_edit.setText(item.sender_address)
        self.active_check.setEnabled(True)
        self.active_check.setChecked(item.is_active)

    def _save_staff(self) -> None:
        if self.staff_id.text():
            self._service.update_staff(
                self.staff_id.text(),
                self.name_edit.text(),
                is_active=self.active_check.isChecked(),
                sender_address=self.sender_edit.text(),
            )
        else:
            self._service.create_staff(
                self.name_edit.text(), sender_address=self.sender_edit.text()
            )
        self._notify_saved()
        self.reload()

    def reload_clients(self) -> None:
        clients = self._service.list_clients(
            include_inactive=self.show_inactive_clients.isChecked()
        )
        all_clients = self._service.list_clients(include_inactive=True)
        self._next_client_order = max((item.display_order for item in all_clients), default=-1) + 1
        self.client_table.setRowCount(0)
        for row, item in enumerate(clients):
            self.client_table.insertRow(row)
            for column, value in enumerate(
                (
                    item.display_name,
                    "有効" if item.is_active else "無効",
                    str(item.display_order),
                )
            ):
                cell = QTableWidgetItem(value)
                cell.setData(Qt.ItemDataRole.UserRole, item.client_id)
                self.client_table.setItem(row, column, cell)
        self._new_client()

    def _new_client(self) -> None:
        self.client_table.clearSelection()
        self.client_id.clear()
        self.client_name_edit.clear()
        self.client_order_edit.setText(str(self._next_client_order))
        self.client_active_check.setChecked(True)
        self.client_active_check.setEnabled(False)

    def _select_client(self) -> None:
        row = self.client_table.currentRow()
        cell = self.client_table.item(row, 0)
        if cell is None or not self.client_table.selectedItems():
            return
        client_id = cell.data(Qt.ItemDataRole.UserRole)
        if not isinstance(client_id, str):
            raise CommonSettingsError("クライアント ID を取得できません。")
        item = self._service.get_client(client_id)
        if item is None:
            raise CommonSettingsError("クライアントが見つかりません。")
        self.client_id.setText(item.client_id)
        self.client_name_edit.setText(item.display_name)
        self.client_order_edit.setText(str(item.display_order))
        self.client_active_check.setEnabled(True)
        self.client_active_check.setChecked(item.is_active)

    def _save_client(self) -> None:
        try:
            display_order = int(self.client_order_edit.text())
        except ValueError as error:
            raise CommonSettingsError("クライアントの表示順は整数で指定してください。") from error
        if self.client_id.text():
            self._service.update_client(
                self.client_id.text(),
                self.client_name_edit.text(),
                display_order=display_order,
                is_active=self.client_active_check.isChecked(),
            )
        else:
            self._service.create_client(self.client_name_edit.text(), display_order=display_order)
        self._notify_saved()
        self.reload_clients()

    def _save_timezone(self) -> None:
        timezone = self._service.save_timezone(self.timezone_edit.text())
        self.timezone_edit.setText(timezone.key)
        self._notify_saved()

    def _notify_saved(self) -> None:
        try:
            self._on_saved()
        except Exception:
            logger.exception("共通設定保存後の画面再読込に失敗しました")
            QMessageBox.critical(
                self,
                "共通設定の再読込",
                "設定は保存されましたが、画面の再読込に失敗しました。"
                "アプリを再起動してください。詳細はログを確認してください。",
            )
