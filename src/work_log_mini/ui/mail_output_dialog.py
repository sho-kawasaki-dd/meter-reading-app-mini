from __future__ import annotations

import logging

from PySide6.QtCore import QElapsedTimer, Qt, QTimer, Slot
from PySide6.QtGui import QCloseEvent, QGuiApplication
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from building_manager_mini.core.timeutil import utc_now
from work_log_mini.core.errors import WorkLogError
from work_log_mini.core.mail_contracts import MailComposeResult, MailLaunchPending
from work_log_mini.core.mail_service import MailPreparation, MailService
from work_log_mini.core.output_service import JournalOutputService, RenderedOutput
from work_log_mini.ui.output_dialog import OutputDialog, OutputDirectory

logger = logging.getLogger(__name__)


def _copy_body(parent: QWidget, body: str) -> None:
    try:
        clipboard = QGuiApplication.clipboard()
        clipboard.setText(body)
        copied = clipboard.text() == body
    except Exception:
        logger.error("メール本文をコピーできませんでした")
        copied = False
    if not copied:
        QMessageBox.warning(
            parent, "コピーできません", "本文を選択し、手動でコピーして貼り付けてください。"
        )


class ManualBodyDialog(QDialog):
    def __init__(self, body: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("本文の手動貼り付け")
        self.resize(600, 400)
        layout = QVBoxLayout(self)
        layout.addWidget(
            QLabel("本文をコピーし、Thunderbird の作成画面に貼り付けてください。", self)
        )
        text = QPlainTextEdit(self)
        text.setPlainText(body)
        text.setReadOnly(True)
        layout.addWidget(text)
        copy = QPushButton("本文をコピー", self)
        copy.clicked.connect(lambda: _copy_body(self, body))
        layout.addWidget(copy)
        close = QPushButton("閉じる", self)
        close.clicked.connect(self.accept)
        layout.addWidget(close)


class MailConfirmationDialog(QDialog):
    def __init__(
        self,
        mail: MailService,
        preparation: MailPreparation,
        output: RenderedOutput,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("メール送付の確認")
        self.resize(700, 650)
        self._preparation = preparation
        journal = preparation.output_plan.snapshots[0].journal
        status = mail.dispatch_status(journal.journal_id, journal.revision)
        self.recipient_checks: list[tuple[str, QCheckBox]] = []
        layout = QVBoxLayout(self)
        client = QLabel(f"クライアント: {preparation.client.display_name}", self)
        client.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(client)
        sender = QLabel(
            f"差出人: {preparation.staff.display_name} <{preparation.verification_address}>"
            " (Thunderbird の ID と一致)",
            self,
        )
        sender.setTextFormat(Qt.TextFormat.PlainText)
        sender.setWordWrap(True)
        layout.addWidget(sender)
        layout.addWidget(QLabel("登録済みの有効な宛先 (除外する場合はチェックを外す)", self))
        recipients_widget = QWidget(self)
        recipients_layout = QVBoxLayout(recipients_widget)
        for recipient in preparation.recipients:
            name = f" ({recipient.display_name})" if recipient.display_name else ""
            label = f"{recipient.recipient_type.upper()}　{recipient.address}{name}"
            check = QCheckBox(label.replace("&", "&&"), recipients_widget)
            check.setChecked(True)
            recipients_layout.addWidget(check)
            self.recipient_checks.append((recipient.recipient_id, check))
        recipients_scroll = QScrollArea(self)
        recipients_scroll.setWidgetResizable(True)
        recipients_scroll.setWidget(recipients_widget)
        layout.addWidget(recipients_scroll, 1)
        subject = QLabel(f"件名: {preparation.subject}", self)
        subject.setWordWrap(True)
        subject.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(subject)
        if preparation.subject_replaced:
            layout.addWidget(QLabel("差込値の記号を置き換えました。", self))
        body = QPlainTextEdit(self)
        body.setPlainText(preparation.body)
        body.setReadOnly(True)
        layout.addWidget(QLabel("本文", self))
        layout.addWidget(body, 1)
        self.copy_button = QPushButton("本文をコピー", self)
        self.copy_button.clicked.connect(lambda: _copy_body(self, preparation.body))
        if mail.uses_manual_body_copy():
            layout.addWidget(
                QLabel("本文は自動で渡せません。コピーして作成画面に貼り付けてください。", self)
            )
            layout.addWidget(self.copy_button)
        attachment = QLabel(
            f"添付: {preparation.attachment_name}　"
            f"{len(output.data):,} バイト　版 {journal.revision}",
            self,
        )
        attachment.setTextFormat(Qt.TextFormat.PlainText)
        attachment.setWordWrap(True)
        layout.addWidget(attachment)
        if status.has_unconfirmed_dispatch:
            layout.addWidget(QLabel("この日誌に結果が未確認の送付記録があります。", self))
        self.resend_check = QCheckBox("同じ版の再送であることを確認しました。", self)
        self.resend_check.setVisible(status.same_revision_sent)
        layout.addWidget(self.resend_check)
        buttons = QHBoxLayout()
        self.launch_button = QPushButton("Thunderbird で作成画面を開く", self)
        self.cancel_button = QPushButton("取消", self)
        buttons.addWidget(self.launch_button)
        buttons.addWidget(self.cancel_button)
        layout.addLayout(buttons)
        self.launch_button.clicked.connect(self._accept_if_valid)
        self.cancel_button.clicked.connect(self.reject)

    def recipient_ids(self) -> tuple[str, ...]:
        return tuple(
            recipient_id for recipient_id, check in self.recipient_checks if check.isChecked()
        )

    def _accept_if_valid(self) -> None:
        selected = set(self.recipient_ids())
        if not any(
            recipient.recipient_type == "to" and recipient.recipient_id in selected
            for recipient in self._preparation.recipients
        ):
            QMessageBox.warning(self, "送付できません", "To 宛先を 1 件以上選択してください。")
            return
        if not self.resend_check.isHidden() and not self.resend_check.isChecked():
            QMessageBox.warning(self, "送付できません", "同じ版の再送を確認してください。")
            return
        self.accept()


class MailLaunchMonitor(QDialog):
    def __init__(
        self, mail: MailService, pending: MailLaunchPending, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self._mail = mail
        self._pending = pending
        self.outcome: MailComposeResult | None = None
        self.setWindowTitle("Thunderbird の起動を確認中")
        self.setWindowModality(Qt.WindowModality.ApplicationModal)
        self.setWindowFlag(Qt.WindowType.WindowCloseButtonHint, False)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("起動要求の状態を確認しています。しばらくお待ちください。", self))
        progress = QProgressBar(self)
        progress.setRange(0, 0)
        layout.addWidget(progress)
        self._elapsed = QElapsedTimer()
        self._elapsed.start()
        self._timer = QTimer(self)
        self._timer.setInterval(100)
        self._timer.timeout.connect(self._poll)
        self._timer.start()

    def reject(self) -> None:
        # 監視中は Esc やウィンドウの閉鎖を受け付けない。
        pass

    def closeEvent(self, event: QCloseEvent) -> None:
        event.ignore()

    def _poll(self) -> None:
        try:
            code = self._pending.process.poll()
        except Exception:
            self._timer.stop()
            logger.error("Thunderbird の起動状態を確認できませんでした")
            self._mail.abandon_launch(self._pending)
            QMessageBox.critical(
                self,
                "起動結果を確認してください",
                "起動状態を確認できません。送付履歴と Thunderbird を確認してください。",
            )
            super().accept()
            return
        try:
            if code is None and self._elapsed.elapsed() < 5000:
                return
            self._timer.stop()
            self.outcome = self._mail.complete_launch(self._pending, code)
        except WorkLogError as error:
            self._timer.stop()
            QMessageBox.warning(self, "起動結果を確認してください", error.message)
        except Exception:
            self._timer.stop()
            logger.error("Thunderbird の起動状態を確認できませんでした")
            QMessageBox.critical(
                self,
                "起動結果を確認してください",
                "起動状態を確認できません。送付履歴と Thunderbird を確認してください。",
            )
        super().accept()


class MailOutputDialog(OutputDialog):
    def __init__(
        self,
        mail: MailService,
        output: JournalOutputService,
        preparation: MailPreparation,
        parent: QWidget | None = None,
    ) -> None:
        self._mail = mail
        self._preparation = preparation
        super().__init__(
            output,
            preparation.client.client_id,
            preparation.output_plan.period_start,
            "daily_pdf",
            preparation.staff.staff_id,
            OutputDirectory(),
            parent,
        )
        self.output_button.setText("PDF を生成してメールを確認")

    def _start_fetch(self) -> None:
        if self._closed:
            return
        self.status.setText("検針・天気を再確認し、出力用画像を準備しています。")
        self._start_worker(plan=self._preparation.output_plan)

    def _start_render(self) -> None:
        confirmation = self._confirmation
        if confirmation is None or confirmation.revoked:
            return
        self.output_button.setEnabled(False)
        self.status.setText("メール添付用 PDF を生成しています。")
        self._start_worker(confirmation=confirmation, exported_at=utc_now())

    @Slot(int, object, object)
    def _finished(self, generation: int, result: object, error: object) -> None:
        if not isinstance(result, RenderedOutput) or error is not None:
            super()._finished(generation, result, error)
            return
        if generation != self._generation or self._cancel is None:
            return
        self._cancel = None
        self._worker = None
        self.progress_bar.hide()
        try:
            confirmation = MailConfirmationDialog(self._mail, self._preparation, result, self)
            if confirmation.exec() != QDialog.DialogCode.Accepted:
                self.reject()
                return
            dispatch = self._mail.save_dispatch(
                self._preparation, result, confirmation.recipient_ids(), warnings_confirmed=True
            )
            launch = self._mail.request_compose(dispatch)
            if isinstance(launch, MailLaunchPending):
                monitor = MailLaunchMonitor(self._mail, launch, self)
                monitor.exec()
                launch = monitor.outcome
            if launch is None:
                self.reject()
                return
            if launch.state == "launch_failed":
                reason = {
                    "executable_missing": "Thunderbird の実行ファイルを確認できません。",
                    "profile_unavailable": "Thunderbird のプロファイルを確認できません。",
                    "identity_mismatch": "差出人と一致する ID がありません。",
                    "invalid_arguments": "宛先・件名または起動引数を確認してください。",
                    "process_error": "Thunderbird のプロセスを起動できません。",
                    "thunderbird_running": (
                        "Thunderbird が起動中です。すべて終了してからやり直してください。"
                    ),
                    "process_check_failed": (
                        "Thunderbird の起動状態を確認できません。確認後にやり直してください。"
                    ),
                    "abnormal_exit": "Thunderbird の起動プロセスが異常終了しました。",
                }.get(launch.failure or "", "Thunderbird の起動要求に失敗しました。")
                QMessageBox.warning(
                    self,
                    "起動できません",
                    f"{reason}\n送付履歴を確認してください。",
                )
            else:
                message = (
                    "作成画面の起動を要求しました。Thunderbird で内容を確認して送信し、"
                    "送信後にメール送付履歴で結果を記録してください。"
                )
                if dispatch.body_for_manual_copy is not None:
                    message += "\n本文を手動で貼り付けてください。"
                QMessageBox.information(self, "起動要求", message)
                if dispatch.body_for_manual_copy is not None:
                    ManualBodyDialog(dispatch.body_for_manual_copy, self).exec()
            self.accept()
        except WorkLogError as exc:
            self._show_error(exc)
        except Exception as exc:
            self._show_unexpected(exc)
