from __future__ import annotations

import sqlite3
from typing import Literal

from work_log_mini.core.errors import WorkLogError
from work_log_mini.core.mail_contracts import (
    DispatchState,
    MailDispatch,
    MailDispatchSummary,
    MailRecipient,
    MailTemplate,
    RecipientState,
    RecipientType,
)
from work_log_mini.core.mail_template import normalize_template
from work_log_mini.core.mail_validation import (
    validate_address,
    validate_display_name,
    validate_message,
    validate_utc,
)
from work_log_mini.db.connection import transaction

LiteralActiveState = Literal["active", "inactive"]


def _recipient_type(value: object) -> RecipientType:
    if value == "to":
        return "to"
    if value == "cc":
        return "cc"
    if value == "bcc":
        return "bcc"
    raise WorkLogError("メール宛先の区分が不正です。")


def _recipient_state(value: object) -> RecipientState:
    if value == "active":
        return "active"
    if value == "inactive":
        return "inactive"
    if value == "deleted":
        return "deleted"
    raise WorkLogError("メール宛先の状態が不正です。")


def _dispatch_state(value: object) -> DispatchState:
    if value == "composing":
        return "composing"
    if value == "launch_requested":
        return "launch_requested"
    if value == "launch_failed":
        return "launch_failed"
    if value == "sent_confirmed":
        return "sent_confirmed"
    if value == "not_sent":
        return "not_sent"
    raise WorkLogError("メール送付記録の状態が不正です。")


class SQLiteMailRepository:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def list_recipients(self, client_id: str) -> tuple[MailRecipient, ...]:
        try:
            rows = self._connection.execute(
                "SELECT recipient_id, client_id, recipient_type, address, display_name, "
                "display_order, state, created_at, updated_at FROM client_mail_recipients "
                "WHERE client_id = ? AND state != 'deleted' ORDER BY display_order",
                (client_id,),
            ).fetchall()
            return tuple(
                MailRecipient(
                    str(row[0]),
                    str(row[1]),
                    _recipient_type(row[2]),
                    str(row[3]),
                    str(row[4]),
                    int(row[5]),
                    _recipient_state(row[6]),
                    str(row[7]),
                    str(row[8]),
                )
                for row in rows
            )
        except sqlite3.DatabaseError as error:
            raise WorkLogError("メール宛先の読み込みに失敗しました。") from error

    def get_recipient(self, recipient_id: str) -> MailRecipient | None:
        try:
            row = self._connection.execute(
                "SELECT recipient_id, client_id, recipient_type, address, display_name, "
                "display_order, state, created_at, updated_at FROM client_mail_recipients "
                "WHERE recipient_id = ?",
                (recipient_id,),
            ).fetchone()
            if row is None:
                return None
            return MailRecipient(
                str(row[0]),
                str(row[1]),
                _recipient_type(row[2]),
                str(row[3]),
                str(row[4]),
                int(row[5]),
                _recipient_state(row[6]),
                str(row[7]),
                str(row[8]),
            )
        except sqlite3.DatabaseError as error:
            raise WorkLogError("メール宛先の読み込みに失敗しました。") from error

    def add_recipient(self, recipient: MailRecipient) -> None:
        try:
            validate_address(recipient.address)
            validate_display_name(recipient.display_name)
            validate_utc(recipient.created_at)
            validate_utc(recipient.updated_at)
            if recipient.state == "deleted":
                raise ValueError("削除済み宛先は登録できません。")
            with transaction(self._connection):
                self._connection.execute(
                    "INSERT INTO client_mail_recipients VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        recipient.recipient_id,
                        recipient.client_id,
                        recipient.recipient_type,
                        recipient.address,
                        recipient.display_name,
                        recipient.display_order,
                        recipient.state,
                        recipient.created_at,
                        recipient.updated_at,
                    ),
                )
        except (sqlite3.DatabaseError, ValueError) as error:
            raise WorkLogError("メール宛先を登録できません。") from error

    def update_recipient(
        self,
        recipient_id: str,
        *,
        recipient_type: RecipientType,
        display_name: str,
        state: LiteralActiveState,
        updated_at: str,
    ) -> None:
        try:
            validate_display_name(display_name)
            validate_utc(updated_at)
            if state not in ("active", "inactive"):
                raise ValueError("宛先の状態が不正です。")
            with transaction(self._connection):
                cursor = self._connection.execute(
                    "UPDATE client_mail_recipients SET recipient_type = ?, display_name = ?, "
                    "state = ?, updated_at = ? WHERE recipient_id = ? AND state != 'deleted'",
                    (recipient_type, display_name, state, updated_at, recipient_id),
                )
                if cursor.rowcount != 1:
                    raise WorkLogError("変更対象のメール宛先がありません。")
        except (sqlite3.DatabaseError, ValueError) as error:
            raise WorkLogError("メール宛先を変更できません。") from error

    def reorder_recipients(
        self, client_id: str, recipient_ids: tuple[str, ...], updated_at: str
    ) -> None:
        try:
            validate_utc(updated_at)
            with transaction(self._connection):
                rows = self._connection.execute(
                    "SELECT recipient_id, display_order FROM client_mail_recipients "
                    "WHERE client_id = ? AND state != 'deleted'",
                    (client_id,),
                ).fetchall()
                if len(recipient_ids) != len(rows) or set(recipient_ids) != {
                    row[0] for row in rows
                }:
                    raise WorkLogError("並べ替えるメール宛先が一致しません。")
                occupied = {int(row[1]) for row in rows}
                temporary_orders: list[int] = []
                candidate = len(rows)
                while len(temporary_orders) < len(rows):
                    if candidate not in occupied:
                        temporary_orders.append(candidate)
                    candidate += 1
                for temporary_order, recipient_id in zip(
                    temporary_orders, recipient_ids, strict=True
                ):
                    self._connection.execute(
                        "UPDATE client_mail_recipients SET display_order = ? "
                        "WHERE recipient_id = ?",
                        (temporary_order, recipient_id),
                    )
                for index, recipient_id in enumerate(recipient_ids):
                    self._connection.execute(
                        "UPDATE client_mail_recipients SET display_order = ?, updated_at = ? "
                        "WHERE recipient_id = ?",
                        (index, updated_at, recipient_id),
                    )
        except (sqlite3.DatabaseError, ValueError) as error:
            raise WorkLogError("メール宛先を並べ替えできません。") from error

    def delete_recipient(self, recipient_id: str, updated_at: str) -> None:
        try:
            validate_utc(updated_at)
            with transaction(self._connection):
                row = self._connection.execute(
                    "SELECT state FROM client_mail_recipients WHERE recipient_id = ?",
                    (recipient_id,),
                ).fetchone()
                if row is None or row[0] == "deleted":
                    raise WorkLogError("削除対象のメール宛先がありません。")
                referenced = self._connection.execute(
                    "SELECT 1 FROM mail_dispatch_recipients WHERE recipient_id = ? LIMIT 1",
                    (recipient_id,),
                ).fetchone()
                if referenced is None:
                    self._connection.execute(
                        "DELETE FROM client_mail_recipients WHERE recipient_id = ?", (recipient_id,)
                    )
                else:
                    self._connection.execute(
                        "UPDATE client_mail_recipients SET state = 'deleted', updated_at = ? "
                        "WHERE recipient_id = ?",
                        (updated_at, recipient_id),
                    )
        except (sqlite3.DatabaseError, ValueError) as error:
            raise WorkLogError("メール宛先を削除できません。") from error

    def save_template(self, template: MailTemplate) -> None:
        try:
            subject_template, _ = normalize_template(template.subject_template, subject=True)
            body_template, _ = normalize_template(template.body_template, subject=False)
            validate_utc(template.updated_at)
            with transaction(self._connection):
                self._connection.execute(
                    "INSERT INTO client_mail_templates VALUES (?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(client_id) DO UPDATE SET "
                    "subject_template = excluded.subject_template, "
                    "body_template = excluded.body_template, updated_at = excluded.updated_at, "
                    "updated_by_staff_id = excluded.updated_by_staff_id, "
                    "updated_by_name = excluded.updated_by_name",
                    (
                        template.client_id,
                        subject_template,
                        body_template,
                        template.updated_at,
                        template.updated_by_staff_id,
                        template.updated_by_name,
                    ),
                )
        except (sqlite3.DatabaseError, ValueError) as error:
            raise WorkLogError("メールテンプレートを保存できません。") from error

    def get_template(self, client_id: str) -> MailTemplate | None:
        try:
            row = self._connection.execute(
                "SELECT client_id, subject_template, body_template, updated_at, "
                "updated_by_staff_id, updated_by_name FROM client_mail_templates "
                "WHERE client_id = ?",
                (client_id,),
            ).fetchone()
            return None if row is None else MailTemplate(*(str(value) for value in row))
        except sqlite3.DatabaseError as error:
            raise WorkLogError("メールテンプレートの読み込みに失敗しました。") from error

    def record_dispatch_in_transaction(
        self, dispatch: MailDispatch, recipient_ids: tuple[str, ...]
    ) -> None:
        if not self._connection.in_transaction:
            raise WorkLogError("送付記録の保存にはトランザクションが必要です。")
        try:
            validate_address(dispatch.sender_address)
            validate_message(dispatch.subject, dispatch.body)
            validate_utc(dispatch.created_at)
            if not recipient_ids or len(recipient_ids) != len(set(recipient_ids)):
                raise WorkLogError("送付先の指定が不正です。")
            recipients = {
                recipient.recipient_id: recipient
                for recipient in self.list_recipients(dispatch.client_id)
                if recipient.state == "active"
            }
            if any(recipient_id not in recipients for recipient_id in recipient_ids):
                raise WorkLogError("有効な登録済み宛先を選択してください。")
            selected = tuple(recipients[recipient_id] for recipient_id in recipient_ids)
            if not any(recipient.recipient_type == "to" for recipient in selected):
                raise WorkLogError("To 宛先を選択してください。")
            export = self._connection.execute(
                "SELECT e.client_id, e.export_type, e.sha256, e.byte_count, e.file_name, "
                "i.revision, i.content_hash, r.content_hash FROM journal_exports e "
                "JOIN journal_export_entries i ON i.export_id = e.export_id "
                "JOIN journal_revisions r ON r.journal_id = i.journal_id "
                "AND r.revision = i.revision "
                "WHERE e.export_id = ? AND i.journal_id = ?",
                (dispatch.export_id, dispatch.journal_id),
            ).fetchone()
            if export != (
                dispatch.client_id,
                "daily_pdf",
                dispatch.pdf_sha256,
                dispatch.pdf_byte_count,
                dispatch.attachment_name,
                dispatch.revision,
                dispatch.content_hash,
                dispatch.content_hash,
            ):
                raise WorkLogError("送付記録と出力履歴が一致しません。")
            self._connection.execute(
                "INSERT INTO mail_dispatches (dispatch_id, client_id, journal_id, revision, "
                "content_hash, export_id, export_type, pdf_sha256, pdf_byte_count, "
                "attachment_name, "
                "dispatched_by_staff_id, dispatched_by_name, sender_address, subject, body, "
                "subject_replaced, body_method, transport, created_at, state) "
                "VALUES (?, ?, ?, ?, ?, ?, 'daily_pdf', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, "
                "'thunderbird', ?, 'composing')",
                (
                    dispatch.dispatch_id,
                    dispatch.client_id,
                    dispatch.journal_id,
                    dispatch.revision,
                    dispatch.content_hash,
                    dispatch.export_id,
                    dispatch.pdf_sha256,
                    dispatch.pdf_byte_count,
                    dispatch.attachment_name,
                    dispatch.dispatched_by_staff_id,
                    dispatch.dispatched_by_name,
                    dispatch.sender_address,
                    dispatch.subject,
                    dispatch.body,
                    int(dispatch.subject_replaced),
                    dispatch.body_method,
                    dispatch.created_at,
                ),
            )
            self._connection.executemany(
                "INSERT INTO mail_dispatch_recipients VALUES (?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        dispatch.dispatch_id,
                        recipient.recipient_id,
                        recipient.client_id,
                        recipient.recipient_type,
                        recipient.address,
                        recipient.display_name,
                        recipient.display_order,
                    )
                    for recipient in selected
                ],
            )
        except (sqlite3.DatabaseError, ValueError) as error:
            raise WorkLogError("メール送付記録を保存できません。") from error

    def transition(
        self,
        dispatch_id: str,
        state: DispatchState,
        timestamp: str,
        *,
        failure: str | None = None,
        staff_id: str | None = None,
        staff_name: str | None = None,
    ) -> None:
        try:
            validate_utc(timestamp)
            with transaction(self._connection):
                if (
                    state == "launch_requested"
                    and failure is None
                    and staff_id is None
                    and staff_name is None
                ):
                    cursor = self._connection.execute(
                        "UPDATE mail_dispatches SET state = ?, launch_requested_at = ? "
                        "WHERE dispatch_id = ? AND state = 'composing'",
                        (state, timestamp, dispatch_id),
                    )
                elif (
                    state == "launch_failed" and failure and staff_id is None and staff_name is None
                ):
                    cursor = self._connection.execute(
                        "UPDATE mail_dispatches SET state = ?, launch_failure = ? "
                        "WHERE dispatch_id = ? AND state = 'composing'",
                        (state, failure, dispatch_id),
                    )
                elif (
                    state in ("sent_confirmed", "not_sent")
                    and failure is None
                    and staff_id
                    and staff_name
                ):
                    cursor = self._connection.execute(
                        "UPDATE mail_dispatches SET state = ?, confirmed_at = ?, "
                        "confirmed_by_staff_id = ?, confirmed_by_name = ? "
                        "WHERE dispatch_id = ? AND state IN ('composing', 'launch_requested')",
                        (state, timestamp, staff_id, staff_name, dispatch_id),
                    )
                else:
                    raise WorkLogError("送付記録の状態変更が不正です。")
                if cursor.rowcount != 1:
                    raise WorkLogError("送付記録の状態を変更できません。")
        except (sqlite3.DatabaseError, ValueError) as error:
            raise WorkLogError("送付記録の状態を変更できません。") from error

    def get_dispatch_state(self, dispatch_id: str) -> DispatchState | None:
        try:
            row = self._connection.execute(
                "SELECT state FROM mail_dispatches WHERE dispatch_id = ?", (dispatch_id,)
            ).fetchone()
            return None if row is None else _dispatch_state(row[0])
        except sqlite3.DatabaseError as error:
            raise WorkLogError("メール送付記録の状態を読み込めません。") from error

    def mark_files_deleted(self, dispatch_id: str, timestamp: str) -> None:
        try:
            validate_utc(timestamp)
            with transaction(self._connection):
                cursor = self._connection.execute(
                    "UPDATE mail_dispatches SET files_deleted_at = ? WHERE dispatch_id = ? "
                    "AND state IN ('launch_failed', 'sent_confirmed', 'not_sent') "
                    "AND files_deleted_at IS NULL",
                    (timestamp, dispatch_id),
                )
                if cursor.rowcount != 1:
                    raise WorkLogError("一時ファイルの削除状態を記録できません。")
        except (sqlite3.DatabaseError, ValueError) as error:
            raise WorkLogError("一時ファイルの削除状態を記録できません。") from error

    def list_dispatches(self, *, unconfirmed_only: bool = False) -> tuple[MailDispatchSummary, ...]:
        try:
            rows = self._connection.execute(
                "SELECT dispatch_id, client_id, journal_id, revision, state, dispatched_by_name, "
                "created_at, files_deleted_at FROM mail_dispatches "
                "WHERE ? = 0 OR state IN ('composing', 'launch_requested') "
                "ORDER BY created_at DESC, rowid DESC",
                (int(unconfirmed_only),),
            ).fetchall()
            return tuple(
                MailDispatchSummary(
                    str(row[0]),
                    str(row[1]),
                    str(row[2]),
                    int(row[3]),
                    _dispatch_state(row[4]),
                    str(row[5]),
                    str(row[6]),
                    None if row[7] is None else str(row[7]),
                )
                for row in rows
            )
        except sqlite3.DatabaseError as error:
            raise WorkLogError("メール送付履歴の読み込みに失敗しました。") from error

    def latest_sent_revision(self, journal_id: str) -> int | None:
        try:
            row = self._connection.execute(
                "SELECT revision FROM mail_dispatches WHERE journal_id = ? "
                "AND state = 'sent_confirmed' ORDER BY confirmed_at DESC, rowid DESC LIMIT 1",
                (journal_id,),
            ).fetchone()
            return None if row is None else int(row[0])
        except sqlite3.DatabaseError as error:
            raise WorkLogError("送付済み履歴の読み込みに失敗しました。") from error
