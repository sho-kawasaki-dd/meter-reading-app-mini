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
        self.resize(800, 600)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("担当者と業務タイムゾーンは全アプリで共通です。"))
        self.show_inactive = QCheckBox("無効な担当者も表示")
        layout.addWidget(self.show_inactive)
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(("氏名", "状態", "差出人メールアドレス"))
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.table)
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
        layout.addLayout(form)
        buttons = QHBoxLayout()
        self.new_button = QPushButton("新規追加")
        self.save_staff_button = QPushButton("担当者を保存")
        buttons.addWidget(self.new_button)
        buttons.addWidget(self.save_staff_button)
        layout.addLayout(buttons)
        self.timezone_edit = QLineEdit(service.get_timezone().key)
        timezone_form = QFormLayout()
        timezone_form.addRow("業務タイムゾーン", self.timezone_edit)
        layout.addLayout(timezone_form)
        layout.addWidget(QLabel("業務日依存データがある場合、タイムゾーンは変更できません。"))
        self.save_timezone_button = QPushButton("タイムゾーンを保存")
        layout.addWidget(self.save_timezone_button)
        close_button = QPushButton("閉じる")
        close_button.clicked.connect(self.accept)
        layout.addWidget(close_button)
        self.show_inactive.toggled.connect(lambda: self._run(self.reload))
        self.table.itemSelectionChanged.connect(lambda: self._run(self._select_staff))
        self.new_button.clicked.connect(self._new_staff)
        self.save_staff_button.clicked.connect(lambda: self._run(self._save_staff))
        self.save_timezone_button.clicked.connect(lambda: self._run(self._save_timezone))
        self.reload()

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
