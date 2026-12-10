from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

RecipientType = Literal["to", "cc", "bcc"]
RecipientState = Literal["active", "inactive", "deleted"]
DispatchState = Literal[
    "composing", "launch_requested", "launch_failed", "sent_confirmed", "not_sent"
]


@dataclass(frozen=True, slots=True)
class MailRecipient:
    recipient_id: str
    client_id: str
    recipient_type: RecipientType
    address: str
    display_name: str
    display_order: int
    state: RecipientState
    created_at: str
    updated_at: str


@dataclass(frozen=True, slots=True)
class MailTemplate:
    client_id: str
    subject_template: str
    body_template: str
    updated_at: str
    updated_by_staff_id: str
    updated_by_name: str


@dataclass(frozen=True, slots=True)
class MailDispatch:
    dispatch_id: str
    client_id: str
    journal_id: str
    revision: int
    content_hash: str
    export_id: str
    pdf_sha256: str
    pdf_byte_count: int
    attachment_name: str
    dispatched_by_staff_id: str
    dispatched_by_name: str
    sender_address: str
    subject: str
    body: str
    subject_replaced: bool
    body_method: Literal["message_file", "manual_copy"]
    created_at: str


@dataclass(frozen=True, slots=True)
class MailDispatchSummary:
    dispatch_id: str
    client_id: str
    journal_id: str
    revision: int
    state: DispatchState
    dispatched_by_name: str
    created_at: str
    files_deleted_at: str | None


@dataclass(frozen=True, slots=True)
class MailTemplateResult:
    subject: str
    body: str
    subject_replaced: bool


@dataclass(frozen=True, slots=True)
class MailComposerVerification:
    identity_address: str | None
    failure: (
        Literal[
            "executable_missing",
            "profile_unavailable",
            "identity_mismatch",
        ]
        | None
    ) = None


@dataclass(frozen=True, slots=True)
class MailComposeRequest:
    sender_address: str
    to: tuple[str, ...]
    cc: tuple[str, ...]
    bcc: tuple[str, ...]
    subject: str
    body_path: Path | None
    attachment_path: Path


@dataclass(frozen=True, slots=True)
class MailComposeResult:
    state: Literal["launch_requested", "launch_failed"]
    failure: MailComposeFailure | None = None

    def __post_init__(self) -> None:
        if (self.state == "launch_requested") == (self.failure is not None):
            raise ValueError("起動結果と失敗理由が一致しません。")


MailComposeFailure = Literal[
    "executable_missing",
    "profile_unavailable",
    "identity_mismatch",
    "invalid_arguments",
    "process_error",
    "thunderbird_running",
    "process_check_failed",
    "abnormal_exit",
]


class MailLaunchProcess(Protocol):
    def poll(self) -> int | None: ...


@dataclass(frozen=True, slots=True)
class MailComposeStartResult:
    process: MailLaunchProcess | None
    failure: MailComposeFailure | None = None

    def __post_init__(self) -> None:
        if (self.process is None) == (self.failure is None):
            raise ValueError("起動プロセスまたは失敗理由のいずれかが必要です。")


@dataclass(frozen=True, slots=True)
class MailLaunchPending:
    dispatch_id: str
    process: MailLaunchProcess


class MailComposer(Protocol):
    def verify_sender(self, sender_address: str) -> MailComposerVerification: ...

    def request_compose(self, request: MailComposeRequest) -> MailComposeStartResult: ...


class MailRepository(Protocol):
    def list_recipients(self, client_id: str) -> tuple[MailRecipient, ...]: ...

    def get_recipient(self, recipient_id: str) -> MailRecipient | None: ...

    def add_recipient(self, recipient: MailRecipient) -> None: ...

    def update_recipient(
        self,
        recipient_id: str,
        *,
        recipient_type: RecipientType,
        display_name: str,
        state: Literal["active", "inactive"],
        updated_at: str,
    ) -> None: ...

    def reorder_recipients(
        self, client_id: str, recipient_ids: tuple[str, ...], updated_at: str
    ) -> None: ...

    def delete_recipient(self, recipient_id: str, updated_at: str) -> None: ...

    def get_template(self, client_id: str) -> MailTemplate | None: ...

    def save_template(self, template: MailTemplate) -> None: ...

    def record_dispatch_in_transaction(
        self, dispatch: MailDispatch, recipient_ids: tuple[str, ...]
    ) -> None: ...

    def transition(
        self,
        dispatch_id: str,
        state: DispatchState,
        timestamp: str,
        *,
        failure: str | None = None,
        staff_id: str | None = None,
        staff_name: str | None = None,
    ) -> None: ...

    def get_dispatch_state(self, dispatch_id: str) -> DispatchState | None: ...

    def mark_files_deleted(self, dispatch_id: str, timestamp: str) -> None: ...

    def list_dispatches(
        self, *, unconfirmed_only: bool = False
    ) -> tuple[MailDispatchSummary, ...]: ...

    def latest_sent_revision(self, journal_id: str) -> int | None: ...


@dataclass(frozen=True, slots=True)
class PreparedMailDispatch:
    dispatch_id: str
    sender_address: str
    pdf_sha256: str
    recipients: tuple[MailRecipient, ...]
    subject: str
    body: str
    body_method: Literal["message_file", "manual_copy"]
    attachment_path: Path
    body_path: Path | None
    body_for_manual_copy: str | None


@dataclass(frozen=True, slots=True)
class OutboxReconciliation:
    missing_dispatch_ids: tuple[str, ...]
    orphan_directories: tuple[Path, ...]


@dataclass(frozen=True, slots=True)
class MailDispatchStatus:
    latest_sent_revision: int | None
    same_revision_sent: bool
    newer_than_sent: bool
    has_unconfirmed_dispatch: bool
