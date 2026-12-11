from __future__ import annotations

import hashlib
import shutil
import sys
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from pathlib import Path
from threading import Lock
from typing import Literal
from uuid import UUID, uuid4

from building_manager_mini.core.sender_address import normalize_sender_address
from building_manager_mini.core.timeutil import utc_now
from work_log_mini.core.contracts import ClientRecord, StaffRecord
from work_log_mini.core.errors import WorkLogError
from work_log_mini.core.mail_contracts import (
    MailComposer,
    MailComposeRequest,
    MailComposeResult,
    MailDispatch,
    MailDispatchStatus,
    MailDispatchSummary,
    MailLaunchPending,
    MailRecipient,
    MailRepository,
    MailTemplate,
    OutboxReconciliation,
    PreparedMailDispatch,
    RecipientType,
)
from work_log_mini.core.mail_template import (
    DEFAULT_BODY_TEMPLATE,
    DEFAULT_SUBJECT_TEMPLATE,
    normalize_template,
    render_template,
)
from work_log_mini.core.mail_validation import validate_address, validate_message
from work_log_mini.core.output_contracts import JournalExportRecord
from work_log_mini.core.output_service import (
    JournalOutputService,
    OutputPlan,
    RenderedOutput,
    output_filename,
)
from work_log_mini.core.service import WorkLogService


@dataclass(frozen=True, slots=True)
class MailPreparation:
    client: ClientRecord
    staff: StaffRecord
    recipients: tuple[MailRecipient, ...]
    output_plan: OutputPlan
    subject: str
    body: str
    subject_replaced: bool
    attachment_name: str
    sender_address: str
    verification_address: str


class MailService:
    def __init__(
        self,
        service: WorkLogService,
        output_service: JournalOutputService,
        repository: MailRepository,
        outbox_dir: Path,
        composer: MailComposer,
        *,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._service = service
        self._output = output_service
        self._repository = repository
        self._outbox_dir = outbox_dir
        self._composer = composer
        self._clock = clock
        self._launch_lock = Lock()
        self._launching: set[str] = set()

    def list_recipients(self, client_id: str) -> tuple[MailRecipient, ...]:
        self._require_client(client_id)
        return self._repository.list_recipients(client_id)

    def list_dispatches(self, *, unconfirmed_only: bool = False) -> tuple[MailDispatchSummary, ...]:
        return self._repository.list_dispatches(unconfirmed_only=unconfirmed_only)

    def uses_manual_body_copy(self) -> bool:
        return _unsafe_message_path(
            self._outbox_dir / "00000000-0000-0000-0000-000000000000" / "body.txt"
        )

    def is_launching(self) -> bool:
        with self._launch_lock:
            return bool(self._launching)

    def add_recipient(self, recipient: MailRecipient) -> None:
        self._require_active_client(recipient.client_id)
        try:
            address = normalize_sender_address(recipient.address)
        except ValueError as error:
            raise WorkLogError("メールアドレスの形式が不正です。") from error
        self._repository.add_recipient(replace(recipient, address=address))

    def update_recipient(
        self,
        recipient_id: str,
        *,
        recipient_type: RecipientType,
        display_name: str,
        state: str,
        updated_at: str,
    ) -> None:
        self._require_recipient_client_active(recipient_id)
        active_state = _editable_recipient_state(state)
        self._repository.update_recipient(
            recipient_id,
            recipient_type=recipient_type,
            display_name=display_name,
            state=active_state,
            updated_at=updated_at,
        )

    def reorder_recipients(
        self, client_id: str, recipient_ids: tuple[str, ...], updated_at: str
    ) -> None:
        self._require_active_client(client_id)
        self._repository.reorder_recipients(client_id, recipient_ids, updated_at)

    def delete_recipient(self, recipient_id: str, updated_at: str) -> None:
        self._require_recipient_client_active(recipient_id)
        self._repository.delete_recipient(recipient_id, updated_at)

    def get_template(self, client_id: str) -> tuple[MailTemplate | None, bool]:
        self._require_client(client_id)
        template = self._repository.get_template(client_id)
        return template, template is None

    def save_template(self, template: MailTemplate) -> bool:
        self._require_active_client(template.client_id)
        subject, subject_replaced = normalize_template(template.subject_template, subject=True)
        body, _ = normalize_template(template.body_template, subject=False)
        self._repository.save_template(
            replace(template, subject_template=subject, body_template=body)
        )
        return subject_replaced

    def prepare(self, client_id: str, business_date: date, staff_id: str) -> MailPreparation:
        client = self._require_active_client(client_id)
        staff = self._require_active_staff(staff_id)
        try:
            sender_address = normalize_sender_address(staff.sender_address)
        except ValueError as error:
            raise WorkLogError("差出人アドレスを共通設定で登録してください。") from error
        if not sender_address:
            raise WorkLogError("差出人アドレスを共通設定で登録してください。")
        recipients = tuple(
            recipient
            for recipient in self._repository.list_recipients(client_id)
            if recipient.state == "active"
        )
        if not any(recipient.recipient_type == "to" for recipient in recipients):
            raise WorkLogError("有効な To 宛先を 1 件以上登録してください。")

        verification = self._composer.verify_sender(sender_address)
        if verification.failure is not None:
            raise WorkLogError(_verification_error(verification.failure))
        if (
            verification.identity_address is None
            or verification.identity_address.casefold() != sender_address.casefold()
        ):
            raise WorkLogError("Thunderbird に差出人と一致する ID がありません。")

        output_plan = self._output.prepare(client_id, business_date, "daily_pdf", staff_id)
        if len(output_plan.snapshots) != 1:
            raise WorkLogError("1 日分の日誌だけをメール送付できます。")
        attachment_name = output_filename(output_plan)
        template = self._repository.get_template(client_id)
        subject_template = (
            template.subject_template if template is not None else DEFAULT_SUBJECT_TEMPLATE
        )
        body_template = template.body_template if template is not None else DEFAULT_BODY_TEMPLATE
        try:
            rendered = render_template(
                subject_template,
                body_template,
                client_name=client.display_name,
                business_date=business_date,
                attachment_name=attachment_name,
            )
        except ValueError as error:
            raise WorkLogError(str(error)) from error
        return MailPreparation(
            client,
            staff,
            recipients,
            output_plan,
            rendered.subject,
            rendered.body,
            rendered.subject_replaced,
            attachment_name,
            sender_address,
            verification.identity_address,
        )

    def save_dispatch(
        self,
        preparation: MailPreparation,
        output: RenderedOutput,
        recipient_ids: tuple[str, ...],
        *,
        warnings_confirmed: bool = False,
    ) -> PreparedMailDispatch:
        if output.confirmation.work.plan != preparation.output_plan:
            raise WorkLogError("メール送付用の日誌出力内容が一致しません。")
        if preparation.output_plan.kind != "daily_pdf":
            raise WorkLogError("日次 PDF 以外はメール送付できません。")
        self._validate_preparation(preparation, recipient_ids)
        if output.confirmation.revoked:
            raise WorkLogError("提出許可が取り消された検針項目があります。")
        if output.confirmation.warnings and not warnings_confirmed:
            raise WorkLogError("出力前の警告を確認してください。")
        dispatch_id = str(uuid4())
        if self._outbox_dir.is_symlink() or (
            self._outbox_dir.exists() and not self._outbox_dir.is_dir()
        ):
            raise WorkLogError("送付一時ファイルの保存先が不正です。")
        dispatch_dir = self._outbox_dir / dispatch_id
        attachment_path = dispatch_dir / preparation.attachment_name
        body_path = dispatch_dir / "body.txt"
        body_method = "manual_copy" if _unsafe_message_path(body_path) else "message_file"
        persisted_body_path = body_path if body_method == "message_file" else None
        timestamp = self._timestamp(self._clock())
        plan = preparation.output_plan
        journal = plan.snapshots[0].journal

        def record_dispatch(export: JournalExportRecord) -> None:
            if persisted_body_path is not None:
                persisted_body_path.write_text(preparation.body, encoding="utf-8", newline="\n")
            dispatch = MailDispatch(
                dispatch_id=dispatch_id,
                client_id=preparation.client.client_id,
                journal_id=journal.journal_id,
                revision=journal.revision,
                content_hash=journal.content_hash,
                export_id=export.export_id,
                pdf_sha256=export.sha256,
                pdf_byte_count=export.byte_count,
                attachment_name=preparation.attachment_name,
                dispatched_by_staff_id=preparation.staff.staff_id,
                dispatched_by_name=preparation.staff.display_name,
                sender_address=preparation.verification_address,
                subject=preparation.subject,
                body=preparation.body,
                subject_replaced=preparation.subject_replaced,
                body_method=body_method,
                created_at=timestamp,
            )
            self._repository.record_dispatch_in_transaction(dispatch, recipient_ids)

        output_result = self._output.save(
            output,
            attachment_path,
            record_in_transaction=record_dispatch,
            additional_file_paths=(body_path,) if persisted_body_path is not None else (),
            create_destination_parent=True,
        )
        selected = tuple(
            recipient
            for recipient in preparation.recipients
            if recipient.recipient_id in recipient_ids
        )
        return PreparedMailDispatch(
            dispatch_id,
            preparation.verification_address,
            output_result.sha256,
            selected,
            preparation.subject,
            preparation.body,
            body_method,
            attachment_path,
            persisted_body_path,
            preparation.body if body_method == "manual_copy" else None,
        )

    def request_compose(
        self, dispatch: PreparedMailDispatch
    ) -> MailLaunchPending | MailComposeResult:
        with self._launch_lock:
            if (
                not _is_uuid(dispatch.dispatch_id)
                or dispatch.dispatch_id in self._launching
                or self._repository.get_dispatch_state(dispatch.dispatch_id) != "composing"
            ):
                raise WorkLogError("作成画面の起動対象となる未処理記録がありません。")
            if not self._valid_compose_dispatch(dispatch):
                result = MailComposeResult("launch_failed", "invalid_arguments")
                self._complete_launch(dispatch.dispatch_id, result)
                return result

            verification = self._composer.verify_sender(dispatch.sender_address)
            if verification.failure is not None:
                result = MailComposeResult("launch_failed", verification.failure)
                self._complete_launch(dispatch.dispatch_id, result)
                return result
            if (
                verification.identity_address is None
                or verification.identity_address.casefold() != dispatch.sender_address.casefold()
            ):
                result = MailComposeResult("launch_failed", "identity_mismatch")
                self._complete_launch(dispatch.dispatch_id, result)
                return result

            request = MailComposeRequest(
                sender_address=verification.identity_address,
                to=tuple(r.address for r in dispatch.recipients if r.recipient_type == "to"),
                cc=tuple(r.address for r in dispatch.recipients if r.recipient_type == "cc"),
                bcc=tuple(r.address for r in dispatch.recipients if r.recipient_type == "bcc"),
                subject=dispatch.subject,
                body_path=dispatch.body_path,
                attachment_path=dispatch.attachment_path,
            )
            start = self._composer.request_compose(request)
            if start.process is None and start.failure is not None:
                result = MailComposeResult("launch_failed", start.failure)
                self._complete_launch(dispatch.dispatch_id, result)
                return result
            if start.process is None or start.failure is not None:
                raise WorkLogError("Thunderbird 起動要求の結果が不正です。")
            self._launching.add(dispatch.dispatch_id)
            return MailLaunchPending(dispatch.dispatch_id, start.process)

    def complete_launch(
        self, pending: MailLaunchPending, exit_code: int | None
    ) -> MailComposeResult:
        if exit_code is not None and type(exit_code) is not int:
            raise WorkLogError("Thunderbird の終了コードが不正です。")
        with self._launch_lock:
            if pending.dispatch_id not in self._launching:
                raise WorkLogError("監視中の Thunderbird 起動要求がありません。")
            result = (
                MailComposeResult("launch_failed", "abnormal_exit")
                if exit_code is not None and exit_code != 0
                else MailComposeResult("launch_requested")
            )
            try:
                self._complete_launch(pending.dispatch_id, result)
            finally:
                self._launching.remove(pending.dispatch_id)
            return result

    def abandon_launch(self, pending: MailLaunchPending) -> None:
        with self._launch_lock:
            if pending.dispatch_id not in self._launching:
                raise WorkLogError("監視中の Thunderbird 起動要求がありません。")
            self._launching.remove(pending.dispatch_id)

    def _valid_compose_dispatch(self, dispatch: PreparedMailDispatch) -> bool:
        dispatch_dir = self._outbox_dir / dispatch.dispatch_id
        if (
            self._outbox_dir.is_symlink()
            or dispatch_dir.is_symlink()
            or not dispatch_dir.is_dir()
            or dispatch.attachment_path.parent != dispatch_dir
            or dispatch.attachment_path.is_symlink()
            or not dispatch.attachment_path.is_file()
        ):
            return False
        if not any(recipient.recipient_type == "to" for recipient in dispatch.recipients):
            return False
        try:
            with dispatch.attachment_path.open("rb") as attachment:
                digest = hashlib.file_digest(attachment, "sha256").hexdigest()
            if digest != dispatch.pdf_sha256:
                return False
            validate_address(dispatch.sender_address)
            for recipient in dispatch.recipients:
                validate_address(recipient.address)
            validate_message(dispatch.subject, dispatch.body)
        except (OSError, ValueError):
            return False
        if dispatch.body_method == "message_file":
            if not (
                dispatch.body_path is not None
                and dispatch.body_path.parent == dispatch_dir
                and not dispatch.body_path.is_symlink()
                and dispatch.body_path.is_file()
            ):
                return False
            try:
                return dispatch.body_path.read_text(encoding="utf-8") == dispatch.body
            except (OSError, UnicodeError):
                return False
        return (
            dispatch.body_path is None
            and dispatch.body_for_manual_copy == dispatch.body
            and _unsafe_message_path(dispatch_dir / "body.txt")
        )

    def record_result(
        self,
        dispatch_id: str,
        state: Literal["sent_confirmed", "not_sent"],
        staff_id: str,
    ) -> None:
        with self._launch_lock:
            if self._launching:
                raise WorkLogError("Thunderbird の起動を確認中は結果を記録できません。")
            staff = self._require_active_staff(staff_id)
            self._repository.transition(
                dispatch_id,
                state,
                self._timestamp(self._clock()),
                staff_id=staff.staff_id,
                staff_name=staff.display_name,
            )
            self.retry_file_cleanup(dispatch_id)

    def retry_file_cleanup(self, dispatch_id: str) -> None:
        summary = next(
            (
                item
                for item in self._repository.list_dispatches()
                if item.dispatch_id == dispatch_id
            ),
            None,
        )
        if summary is None or summary.state not in (
            "launch_failed",
            "sent_confirmed",
            "not_sent",
        ):
            raise WorkLogError("削除対象の送付記録がありません。")
        if summary.files_deleted_at is not None:
            return
        self._remove_dispatch_directory(dispatch_id)
        self._repository.mark_files_deleted(dispatch_id, self._timestamp(self._clock()))

    def reconcile_outbox(self) -> OutboxReconciliation:
        pending = {
            item.dispatch_id for item in self._repository.list_dispatches(unconfirmed_only=True)
        }
        outbox = self._outbox_dir
        if outbox.is_symlink():
            raise WorkLogError("送付一時ファイルの保存先を安全に確認できません。")
        if not outbox.exists():
            return OutboxReconciliation(tuple(sorted(pending)), ())
        if not outbox.is_dir():
            raise WorkLogError("送付一時ファイルの保存先が不正です。")
        directories = tuple(item for item in outbox.iterdir() if item.is_dir() or item.is_symlink())
        present = {item.name for item in directories if item.is_dir() and not item.is_symlink()}
        missing = tuple(sorted(pending - present))
        orphaned = tuple(
            sorted(
                (item for item in directories if item.name not in pending),
                key=lambda item: item.name,
            )
        )
        return OutboxReconciliation(missing, orphaned)

    def dispatch_status(self, journal_id: str, revision: int) -> MailDispatchStatus:
        latest = self._repository.latest_sent_revision(journal_id)
        dispatches = self._repository.list_dispatches()
        return MailDispatchStatus(
            latest_sent_revision=latest,
            same_revision_sent=any(
                item.journal_id == journal_id
                and item.revision == revision
                and item.state == "sent_confirmed"
                for item in dispatches
            ),
            newer_than_sent=latest is not None and revision > latest,
            has_unconfirmed_dispatch=any(
                item.journal_id == journal_id
                for item in self._repository.list_dispatches(unconfirmed_only=True)
            ),
        )

    def delete_orphan_directory(self, directory: Path) -> None:
        outbox = self._outbox_dir
        if directory.parent != outbox or not directory.name:
            raise WorkLogError("削除対象の一時ファイルが不正です。")
        if directory.is_symlink() or not directory.is_dir():
            raise WorkLogError("削除対象の一時ファイルが通常のフォルダーではありません。")
        pending = {
            item.dispatch_id for item in self._repository.list_dispatches(unconfirmed_only=True)
        }
        if directory.name in pending:
            raise WorkLogError("未確認の送付記録に対応する一時ファイルは削除できません。")
        try:
            shutil.rmtree(directory)
        except OSError as error:
            raise WorkLogError("記録のない一時ファイルを削除できません。") from error

    def _complete_launch(self, dispatch_id: str, result: MailComposeResult) -> None:
        if result.state == "launch_requested" and result.failure is None:
            self._repository.transition(
                dispatch_id, "launch_requested", self._timestamp(self._clock())
            )
        elif result.state == "launch_failed" and result.failure is not None:
            stored_failure = (
                "process_error"
                if result.failure in {"thunderbird_running", "process_check_failed"}
                else result.failure
            )
            self._repository.transition(
                dispatch_id,
                "launch_failed",
                self._timestamp(self._clock()),
                failure=stored_failure,
            )
            self.retry_file_cleanup(dispatch_id)
        else:
            raise WorkLogError("Thunderbird 起動要求の結果が不正です。")

    def _validate_preparation(
        self, preparation: MailPreparation, recipient_ids: tuple[str, ...]
    ) -> None:
        client = self._require_active_client(preparation.client.client_id)
        staff = self._require_active_staff(preparation.staff.staff_id)
        if client != preparation.client or staff != preparation.staff:
            raise WorkLogError("クライアントまたは担当者が変更されています。再確認してください。")
        if not recipient_ids or len(recipient_ids) != len(set(recipient_ids)):
            raise WorkLogError("送付先の指定が不正です。")
        if any(
            recipient_id not in {r.recipient_id for r in preparation.recipients}
            for recipient_id in recipient_ids
        ):
            raise WorkLogError("登録済みの有効な宛先を選択してください。")
        current = {
            recipient.recipient_id: recipient
            for recipient in self._repository.list_recipients(preparation.client.client_id)
        }
        selected = tuple(current.get(recipient_id) for recipient_id in recipient_ids)
        prior = {recipient.recipient_id: recipient for recipient in preparation.recipients}
        if any(
            recipient is None or recipient.state != "active" or recipient != prior[recipient_id]
            for recipient_id, recipient in zip(recipient_ids, selected, strict=True)
        ):
            raise WorkLogError("選択した宛先が変更または無効化されています。")
        if not any(recipient.recipient_type == "to" for recipient in selected if recipient):
            raise WorkLogError("To 宛先を 1 件以上選択してください。")

    def _require_client(self, client_id: str) -> ClientRecord:
        client = next(
            (item for item in self._service.list_clients() if item.client_id == client_id), None
        )
        if client is None:
            raise WorkLogError("クライアントが見つかりません。")
        return client

    def _require_active_client(self, client_id: str) -> ClientRecord:
        client = self._require_client(client_id)
        if not client.is_active:
            raise WorkLogError("無効化済みクライアントは閲覧のみです。")
        return client

    def _require_active_staff(self, staff_id: str) -> StaffRecord:
        staff = next(
            (item for item in self._service.list_staff() if item.staff_id == staff_id), None
        )
        if staff is None:
            raise WorkLogError("有効な送付担当者を選択してください。")
        return staff

    def _require_recipient_client_active(self, recipient_id: str) -> None:
        recipient = self._repository.get_recipient(recipient_id)
        if recipient is None:
            raise WorkLogError("メール宛先が見つかりません。")
        self._require_active_client(recipient.client_id)

    def _remove_dispatch_directory(self, dispatch_id: str) -> None:
        if not _is_uuid(dispatch_id):
            raise WorkLogError("送付 ID が不正です。")
        outbox = self._outbox_dir
        directory = outbox / dispatch_id
        if outbox.is_symlink() or directory.is_symlink():
            raise WorkLogError("送付一時ファイルを安全に削除できません。")
        if directory.exists():
            if not directory.is_dir():
                raise WorkLogError("送付一時ファイルの保存先が不正です。")
            try:
                shutil.rmtree(directory)
            except OSError as error:
                raise WorkLogError("送付一時ファイルを削除できません。") from error

    @staticmethod
    def _timestamp(value: datetime) -> str:
        if value.utcoffset() is None:
            raise WorkLogError("送付日時にタイムゾーンがありません。")
        return value.astimezone(UTC).replace(microsecond=0).strftime("%Y-%m-%d %H:%M:%S")


def _unsafe_message_path(path: Path) -> bool:
    value = str(path)
    return any(char in "'\";\u2028\u2029" or unicodedata.category(char) == "Cc" for char in value)


def _verification_error(failure: str) -> str:
    if failure == "executable_missing" and sys.platform != "win32":
        return "Thunderbird 連携は Windows 以外に対応していません。"
    messages = {
        "executable_missing": "Thunderbird を検出できません。設定を確認してください。",
        "profile_unavailable": "Thunderbird のプロファイルを特定できません。",
        "identity_mismatch": "Thunderbird に差出人と一致する ID がありません。",
    }
    return messages.get(failure, "Thunderbird の差出人を確認できません。")


def _is_uuid(value: str) -> bool:
    try:
        return str(UUID(value)) == value
    except ValueError:
        return False


def _editable_recipient_state(value: str) -> Literal["active", "inactive"]:
    if value == "active":
        return "active"
    if value == "inactive":
        return "inactive"
    raise WorkLogError("メール宛先の状態が不正です。")
