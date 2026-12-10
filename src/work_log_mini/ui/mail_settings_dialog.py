from __future__ import annotations

import logging
from datetime import date
from uuid import uuid4

from PySide6.QtCore import Qt
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from building_manager_mini.core.timeutil import utc_now
from work_log_mini.core.contracts import WorkLogPageService
from work_log_mini.core.errors import WorkLogError
from work_log_mini.core.mail_contracts import MailRecipient, MailTemplate
from work_log_mini.core.mail_service import MailService
from work_log_mini.core.mail_template import (
    DEFAULT_BODY_TEMPLATE,
    DEFAULT_SUBJECT_TEMPLATE,
    normalize_template,
    render_template,
)

logger = logging.getLogger(__name__)


def _timestamp() -> str:
    return utc_now().strftime("%Y-%m-%d %H:%M:%S")


class TemplatePreviewDialog(QDialog):
    def __init__(self, text: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("プレビュー")
        self.resize(650, 450)
        layout = QVBoxLayout(self)
        self.text = QPlainTextEdit(self)
        self.text.setReadOnly(True)
        self.text.setPlainText(text)
        layout.addWidget(self.text)
        close = QPushButton("閉じる", self)
        close.clicked.connect(self.accept)
        layout.addWidget(close)


class RecipientDialog(QDialog):
    def __init__(self, recipient: MailRecipient | None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("メール宛先")
        self.kind = QComboBox(self)
        for kind in ("to", "cc", "bcc"):
            self.kind.addItem(kind.upper(), kind)
        self.address = QLineEdit(self)
        self.name = QLineEdit(self)
        self.state = QComboBox(self)
        self.state.addItem("有効", "active")
        self.state.addItem("無効", "inactive")
        if recipient is not None:
            self.kind.setCurrentIndex(self.kind.findData(recipient.recipient_type))
            self.address.setText(recipient.address)
            self.address.setReadOnly(True)
            self.name.setText(recipient.display_name)
            self.state.setCurrentIndex(self.state.findData(recipient.state))
        form = QFormLayout()
        form.addRow("区分", self.kind)
        form.addRow("アドレス", self.address)
        form.addRow("表示名", self.name)
        form.addRow("状態", self.state)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        if recipient is not None:
            layout.addWidget(QLabel("アドレス変更は削除後に新規登録してください。", self))
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel, self
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


class MailSettingsDialog(QDialog):
    def __init__(
        self,
        mail: MailService,
        service: WorkLogPageService,
        client_id: str | None,
        staff_id: str | None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._mail = mail
        self._service = service
        self._client_id: str | None = None
        self._baseline = ("", "")
        self.setWindowTitle("メール送付の設定")
        self.resize(750, 700)
        self.clients = QComboBox(self)
        for client in service.list_clients():
            label = client.display_name if client.is_active else f"{client.display_name} (無効)"
            self.clients.addItem(label, client.client_id)
        client_index = self.clients.findData(client_id)
        self.clients.setCurrentIndex(client_index if client_index >= 0 else 0)
        self.staff = QComboBox(self)
        for staff in service.list_staff():
            self.staff.addItem(staff.display_name, staff.staff_id)
        self.staff.setCurrentIndex(self.staff.findData(staff_id))
        self.recipients = QListWidget(self)
        self.add_button = QPushButton("追加", self)
        self.edit_button = QPushButton("変更", self)
        self.delete_button = QPushButton("削除", self)
        self.up_button = QPushButton("上へ", self)
        self.down_button = QPushButton("下へ", self)
        self.template_status = QLabel(self)
        self.subject = QLineEdit(self)
        self.body = QPlainTextEdit(self)
        self.preview_button = QPushButton("架空の値でプレビュー", self)
        self.save_button = QPushButton("テンプレートを保存", self)
        self.close_button = QPushButton("閉じる", self)
        layout = QVBoxLayout(self)
        header = QFormLayout()
        header.addRow("クライアント", self.clients)
        header.addRow("更新担当者", self.staff)
        layout.addLayout(header)
        layout.addWidget(QLabel("宛先", self))
        layout.addWidget(self.recipients, 1)
        buttons = QHBoxLayout()
        for button in (
            self.add_button,
            self.edit_button,
            self.delete_button,
            self.up_button,
            self.down_button,
        ):
            buttons.addWidget(button)
        layout.addLayout(buttons)
        layout.addWidget(self.template_status)
        layout.addWidget(QLabel("件名", self))
        layout.addWidget(self.subject)
        layout.addWidget(QLabel("本文", self))
        layout.addWidget(self.body, 1)
        insert_row = QHBoxLayout()
        for name in ("クライアント名", "業務日", "添付ファイル名"):
            button = QPushButton(name, self)
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            button.clicked.connect(lambda _checked=False, value=name: self._insert(value))
            insert_row.addWidget(button)
        layout.addLayout(insert_row)
        layout.addWidget(self.preview_button)
        layout.addWidget(self.save_button)
        layout.addWidget(self.close_button)
        self.clients.currentIndexChanged.connect(self._change_client)
        self.add_button.clicked.connect(self._add)
        self.edit_button.clicked.connect(self._edit)
        self.delete_button.clicked.connect(self._delete)
        self.up_button.clicked.connect(lambda: self._move(-1))
        self.down_button.clicked.connect(lambda: self._move(1))
        self.preview_button.clicked.connect(self._preview)
        self.save_button.clicked.connect(self._save_template)
        self.close_button.clicked.connect(self.reject)
        self._change_client()

    def _dirty(self) -> bool:
        return (self.subject.text(), self.body.toPlainText()) != self._baseline

    def _confirm_discard(self) -> bool:
        return (
            not self._dirty()
            or QMessageBox.question(self, "未保存の変更", "テンプレートの変更を破棄しますか？")
            == QMessageBox.StandardButton.Yes
        )

    def reject(self) -> None:
        if self._confirm_discard():
            super().reject()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._confirm_discard():
            event.accept()
        else:
            event.ignore()

    def _change_client(self, _index: int = -1) -> None:
        selected = self.clients.currentData()
        if (
            self._client_id is not None
            and self._dirty()
            and QMessageBox.question(self, "未保存の変更", "テンプレートの変更を破棄しますか？")
            != QMessageBox.StandardButton.Yes
        ):
            self.clients.blockSignals(True)
            self.clients.setCurrentIndex(self.clients.findData(self._client_id))
            self.clients.blockSignals(False)
            return
        selected_id = selected if isinstance(selected, str) else None
        if selected_id is None:
            self._client_id = None
            self.template_status.setText("クライアントを共通設定で登録してください。")
            self._disable_editing()
            return
        try:
            client = next(
                (c for c in self._service.list_clients() if c.client_id == selected_id), None
            )
            if client is None:
                raise WorkLogError("クライアントが見つかりません。")
            template, default = self._mail.get_template(selected_id)
            recipients = self._mail.list_recipients(selected_id)
        except WorkLogError as error:
            QMessageBox.warning(self, "メール設定を確認できません", error.message)
            self._restore_client_selection()
            return
        except Exception:
            logger.error("メール設定を読み込めませんでした")
            QMessageBox.critical(
                self, "メール設定を確認できません", "メール設定の読み込みに失敗しました。"
            )
            self._restore_client_selection()
            return
        self._client_id = selected_id
        self.subject.setText(template.subject_template if template else DEFAULT_SUBJECT_TEMPLATE)
        self.body.setPlainText(template.body_template if template else DEFAULT_BODY_TEMPLATE)
        self._baseline = (self.subject.text(), self.body.toPlainText())
        self.template_status.setText("既定のテンプレート" if default else "保存済みテンプレート")
        self.subject.setReadOnly(not client.is_active)
        self.body.setReadOnly(not client.is_active)
        for button in (
            self.add_button,
            self.edit_button,
            self.delete_button,
            self.up_button,
            self.down_button,
            self.save_button,
        ):
            button.setEnabled(client.is_active)
        self._show_recipients(recipients)

    def _restore_client_selection(self) -> None:
        self.clients.blockSignals(True)
        self.clients.setCurrentIndex(self.clients.findData(self._client_id))
        self.clients.blockSignals(False)
        if self._client_id is None:
            self.template_status.setText("メール設定を確認できません。")
            self._disable_editing()

    def _disable_editing(self) -> None:
        self.subject.setReadOnly(True)
        self.body.setReadOnly(True)
        for button in (
            self.add_button,
            self.edit_button,
            self.delete_button,
            self.up_button,
            self.down_button,
            self.save_button,
        ):
            button.setEnabled(False)

    def _reload_recipients(self) -> None:
        if self._client_id is None:
            return
        self._show_recipients(self._mail.list_recipients(self._client_id))

    def _show_recipients(self, recipients: tuple[MailRecipient, ...]) -> None:
        self.recipients.clear()
        for recipient in recipients:
            state = "有効" if recipient.state == "active" else "無効"
            item = QListWidgetItem(
                f"{recipient.recipient_type.upper()}　{recipient.address}　"
                f"{recipient.display_name}　{state}"
            )
            item.setData(Qt.ItemDataRole.UserRole, recipient)
            self.recipients.addItem(item)

    def _selected(self) -> MailRecipient | None:
        item = self.recipients.currentItem()
        value = item.data(Qt.ItemDataRole.UserRole) if item else None
        return value if isinstance(value, MailRecipient) else None

    def _add(self) -> None:
        if self._client_id is None:
            return
        dialog = RecipientDialog(None, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            kind = dialog.kind.currentData()
            state = dialog.state.currentData()
            if kind not in ("to", "cc", "bcc") or state not in ("active", "inactive"):
                raise WorkLogError("宛先の区分または状態が不正です。")
            recipients = self._mail.list_recipients(self._client_id)
            timestamp = _timestamp()
            self._mail.add_recipient(
                MailRecipient(
                    str(uuid4()),
                    self._client_id,
                    kind,
                    dialog.address.text(),
                    dialog.name.text(),
                    max((item.display_order for item in recipients), default=-1) + 1,
                    state,
                    timestamp,
                    timestamp,
                )
            )
            self._reload_recipients()
        except WorkLogError as error:
            QMessageBox.warning(self, "登録できません", error.message)
        except Exception:
            logger.error("メール宛先を登録できませんでした")
            QMessageBox.critical(self, "登録できません", "メール宛先の登録に失敗しました。")

    def _edit(self) -> None:
        recipient = self._selected()
        if recipient is None:
            return
        dialog = RecipientDialog(recipient, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            kind = dialog.kind.currentData()
            if kind not in ("to", "cc", "bcc"):
                raise WorkLogError("宛先の区分が不正です。")
            self._mail.update_recipient(
                recipient.recipient_id,
                recipient_type=kind,
                display_name=dialog.name.text(),
                state=str(dialog.state.currentData()),
                updated_at=_timestamp(),
            )
            self._reload_recipients()
        except WorkLogError as error:
            QMessageBox.warning(self, "変更できません", error.message)
        except Exception:
            logger.error("メール宛先を変更できませんでした")
            QMessageBox.critical(self, "変更できません", "メール宛先の変更に失敗しました。")

    def _delete(self) -> None:
        recipient = self._selected()
        if recipient is None:
            return
        if QMessageBox.question(self, "宛先の削除", "選択した宛先を削除しますか？") != (
            QMessageBox.StandardButton.Yes
        ):
            return
        try:
            self._mail.delete_recipient(recipient.recipient_id, _timestamp())
            self._reload_recipients()
        except WorkLogError as error:
            QMessageBox.warning(self, "削除できません", error.message)
        except Exception:
            logger.error("メール宛先を削除できませんでした")
            QMessageBox.critical(self, "削除できません", "メール宛先の削除に失敗しました。")

    def _move(self, offset: int) -> None:
        if self._client_id is None:
            return
        row = self.recipients.currentRow()
        other = row + offset
        if row < 0 or other < 0 or other >= self.recipients.count():
            return
        try:
            recipients = list(self._mail.list_recipients(self._client_id))
            recipients[row], recipients[other] = recipients[other], recipients[row]
            self._mail.reorder_recipients(
                self._client_id, tuple(item.recipient_id for item in recipients), _timestamp()
            )
            self._reload_recipients()
            self.recipients.setCurrentRow(other)
        except WorkLogError as error:
            QMessageBox.warning(self, "並べ替えできません", error.message)
        except Exception:
            logger.error("メール宛先を並べ替えできませんでした")
            QMessageBox.critical(self, "並べ替えできません", "宛先の並べ替えに失敗しました。")

    def _insert(self, name: str) -> None:
        text = "{" + name + "}"
        if QApplication.focusWidget() is self.subject and not self.subject.isReadOnly():
            self.subject.insert(text)
        elif not self.body.isReadOnly():
            self.body.insertPlainText(text)

    def _preview(self) -> None:
        try:
            subject, replaced = normalize_template(self.subject.text(), subject=True)
            body, _ = normalize_template(self.body.toPlainText(), subject=False)
            preview = render_template(
                subject,
                body,
                client_name="架空建物",
                business_date=date(2026, 1, 2),
                attachment_name="架空建物_業務日誌.pdf",
            )
            notice = "件名のカンマを全角に置き換えます。\n" if replaced else ""
            TemplatePreviewDialog(f"{notice}件名: {preview.subject}\n\n{preview.body}", self).exec()
        except ValueError as error:
            QMessageBox.warning(self, "プレビューできません", str(error))

    def _save_template(self) -> None:
        if self._client_id is None:
            return
        staff_id = self.staff.currentData()
        staff = next((s for s in self._service.list_staff() if s.staff_id == staff_id), None)
        if staff is None:
            QMessageBox.warning(self, "保存できません", "更新担当者を選択してください。")
            return
        try:
            replaced = self._mail.save_template(
                MailTemplate(
                    self._client_id,
                    self.subject.text(),
                    self.body.toPlainText(),
                    _timestamp(),
                    staff.staff_id,
                    staff.display_name,
                )
            )
            template, _ = self._mail.get_template(self._client_id)
            if template is None:
                raise WorkLogError("保存したテンプレートを読み込めません。")
            self.subject.setText(template.subject_template)
            self.body.setPlainText(template.body_template)
            self._baseline = (self.subject.text(), self.body.toPlainText())
            self.template_status.setText("保存済みテンプレート")
            message = "テンプレートを保存しました。"
            if replaced:
                message += "\n件名のカンマを全角に置き換えました。"
            QMessageBox.information(self, "保存完了", message)
        except (WorkLogError, ValueError) as error:
            QMessageBox.warning(self, "保存できません", str(error))
        except Exception:
            logger.error("メールテンプレートを保存できませんでした")
            QMessageBox.critical(self, "保存できません", "テンプレートの保存に失敗しました。")
