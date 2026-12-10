from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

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
