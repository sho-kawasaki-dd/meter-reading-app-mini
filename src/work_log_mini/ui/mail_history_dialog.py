from __future__ import annotations

import logging
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from building_manager_mini.core.timeutil import format_local_utc
from work_log_mini.core.contracts import WorkLogPageService
from work_log_mini.core.errors import WorkLogError
from work_log_mini.core.mail_contracts import MailDispatchSummary
from work_log_mini.core.mail_service import MailService

logger = logging.getLogger(__name__)
_STATE_LABELS = {
    "composing": "作成中 (起動結果不明)",
    "launch_requested": "起動要求済み (未確認)",
    "launch_failed": "起動失敗",
    "sent_confirmed": "送信済み (利用者確認)",
    "not_sent": "送信しなかった",
}


class MailHistoryDialog(QDialog):
    def __init__(
        self,
        mail: MailService,
        service: WorkLogPageService,
        selected_staff_id: str | None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._mail = mail
        self._service = service
        self.setWindowTitle("メール送付履歴")
        self.resize(800, 550)
        self.unconfirmed_only = QCheckBox("未確認のみ", self)
        self.dispatches = QListWidget(self)
        self.staff = QComboBox(self)
        for staff in service.list_staff():
            self.staff.addItem(staff.display_name, staff.staff_id)
        self.staff.setCurrentIndex(self.staff.findData(selected_staff_id))
        self.sent_button = QPushButton("送信済みを記録", self)
        self.not_sent_button = QPushButton("送信しなかったことを記録", self)
        self.retry_button = QPushButton("一時ファイルの削除を再試行", self)
        self.orphans = QListWidget(self)
        self.delete_orphan_button = QPushButton("選択した記録のない一時ファイルを削除", self)
        self.close_button = QPushButton("閉じる", self)

        layout = QVBoxLayout(self)
        layout.addWidget(self.unconfirmed_only)
        layout.addWidget(self.dispatches, 1)
        staff_row = QHBoxLayout()
        staff_row.addWidget(QLabel("記録担当者", self))
        staff_row.addWidget(self.staff)
        staff_row.addWidget(self.sent_button)
        staff_row.addWidget(self.not_sent_button)
        layout.addLayout(staff_row)
        layout.addWidget(self.retry_button)
        layout.addWidget(QLabel("記録のない一時ファイル (送付には使用しません)", self))
        layout.addWidget(self.orphans)
        layout.addWidget(self.delete_orphan_button)
        layout.addWidget(self.close_button)

        self.unconfirmed_only.toggled.connect(self._refresh)
        self.dispatches.currentItemChanged.connect(self._update_actions)
        self.orphans.currentItemChanged.connect(self._update_actions)
        self.sent_button.clicked.connect(lambda: self._record("sent_confirmed"))
        self.not_sent_button.clicked.connect(lambda: self._record("not_sent"))
        self.retry_button.clicked.connect(self._retry)
        self.delete_orphan_button.clicked.connect(self._delete_orphan)
        self.close_button.clicked.connect(self.accept)
        self._refresh()

    def _selected_dispatch(self) -> MailDispatchSummary | None:
        item = self.dispatches.currentItem()
        value = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        return value if isinstance(value, MailDispatchSummary) else None

    def _refresh(self) -> None:
        self.dispatches.clear()
        self.orphans.clear()
        try:
            reconciliation = self._mail.reconcile_outbox()
            timezone = ZoneInfo(self._service.business_timezone_name())
            clients = {item.client_id: item.display_name for item in self._service.list_clients()}
            dates = {
                journal.journal_id: journal.business_date.isoformat()
                for client_id in clients
                for journal in self._service.list_journals(client_id)
            }
            for dispatch in self._mail.list_dispatches(
                unconfirmed_only=self.unconfirmed_only.isChecked()
            ):
                if dispatch.client_id not in clients or dispatch.journal_id not in dates:
                    raise WorkLogError("送付履歴に対応するクライアントまたは日誌がありません。")
                missing = (
                    "　一時ファイルなし (復元等)"
                    if dispatch.dispatch_id in reconciliation.missing_dispatch_ids
                    else ""
                )
                cleanup = (
                    "　一時ファイル削除未完了"
                    if dispatch.state in ("launch_failed", "sent_confirmed", "not_sent")
                    and dispatch.files_deleted_at is None
                    else ""
                )
                item = QListWidgetItem(
                    f"{dates[dispatch.journal_id]}　{clients[dispatch.client_id]}　"
                    f"v{dispatch.revision}　{_STATE_LABELS[dispatch.state]}　"
                    f"{dispatch.dispatched_by_name}　"
                    f"{format_local_utc(dispatch.created_at, timezone)}{missing}{cleanup}"
                )
                item.setData(Qt.ItemDataRole.UserRole, dispatch)
                self.dispatches.addItem(item)
            for path in reconciliation.orphan_directories:
                item = QListWidgetItem(path.name)
                item.setData(Qt.ItemDataRole.UserRole, path)
                self.orphans.addItem(item)
        except WorkLogError as error:
            QMessageBox.warning(self, "履歴を確認できません", error.message)
        except Exception:
            logger.error("メール送付履歴を確認できませんでした")
            QMessageBox.critical(
                self, "履歴を確認できません", "メール送付履歴の確認に失敗しました。"
            )
        self._update_actions()

    def _update_actions(self) -> None:
        dispatch = self._selected_dispatch()
        pending = dispatch is not None and dispatch.state in ("composing", "launch_requested")
        self.sent_button.setEnabled(pending)
        self.not_sent_button.setEnabled(pending)
        self.retry_button.setEnabled(
            dispatch is not None
            and dispatch.state in ("launch_failed", "sent_confirmed", "not_sent")
            and dispatch.files_deleted_at is None
        )
        self.delete_orphan_button.setEnabled(self.orphans.currentItem() is not None)

    def _record(self, state: Literal["sent_confirmed", "not_sent"]) -> None:
        dispatch = self._selected_dispatch()
        staff_id = self.staff.currentData()
        if dispatch is None or dispatch.state not in ("composing", "launch_requested"):
            return
        if not isinstance(staff_id, str):
            QMessageBox.warning(self, "記録できません", "記録担当者を選択してください。")
            return
        note = (
            "起動結果が不明です。Thunderbird の送信済みフォルダーを確認してください。\n"
            if dispatch.state == "composing"
            else ""
        )
        label = "送信済み" if state == "sent_confirmed" else "送信しなかった"
        if QMessageBox.question(self, "結果の記録", f"{note}「{label}」を記録しますか？") != (
            QMessageBox.StandardButton.Yes
        ):
            return
        try:
            self._mail.record_result(dispatch.dispatch_id, state, staff_id)
        except WorkLogError as error:
            QMessageBox.warning(self, "記録または削除を確認してください", error.message)
        except Exception:
            logger.error("メール送付結果を記録できませんでした")
            QMessageBox.critical(self, "記録できません", "メール送付結果の記録に失敗しました。")
        self._refresh()

    def _retry(self) -> None:
        dispatch = self._selected_dispatch()
        if dispatch is None:
            return
        try:
            self._mail.retry_file_cleanup(dispatch.dispatch_id)
        except WorkLogError as error:
            QMessageBox.warning(self, "削除できません", error.message)
        except Exception:
            logger.error("メール送付一時ファイルを削除できませんでした")
            QMessageBox.critical(self, "削除できません", "一時ファイルの削除に失敗しました。")
        self._refresh()

    def _delete_orphan(self) -> None:
        item = self.orphans.currentItem()
        path = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        if not isinstance(path, Path):
            return
        if QMessageBox.question(
            self, "一時ファイルの削除", "選択した一時ファイルを削除しますか？"
        ) != (QMessageBox.StandardButton.Yes):
            return
        try:
            self._mail.delete_orphan_directory(path)
        except WorkLogError as error:
            QMessageBox.warning(self, "削除できません", error.message)
        except Exception:
            logger.error("記録のないメール送付一時ファイルを削除できませんでした")
            QMessageBox.critical(self, "削除できません", "一時ファイルの削除に失敗しました。")
        self._refresh()
