from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Protocol


@dataclass(frozen=True, slots=True)
class ClientRecord:
    client_id: str
    display_name: str
    display_order: int
    is_active: bool


@dataclass(frozen=True, slots=True)
class JournalListRecord:
    journal_id: str
    business_date: date
    revision: int
    updated_at: str
    updated_by_name: str


@dataclass(frozen=True, slots=True)
class StaffRecord:
    staff_id: str
    display_name: str
    is_active: bool


@dataclass(frozen=True, slots=True)
class TemplateFieldRecord:
    field_id: str
    label: str
    input_type: str
    display_order: int


@dataclass(frozen=True, slots=True)
class JournalFieldRecord:
    field_id: str
    label: str
    input_type: str
    display_order: int
    value: str | None
    note: str | None


@dataclass(frozen=True, slots=True)
class JournalRecord:
    journal_id: str
    client_id: str
    business_date: date
    revision: int
    content_hash: str
    updated_at: str
    updated_by_name: str
    fields: tuple[JournalFieldRecord, ...]


@dataclass(frozen=True, slots=True)
class JournalFieldInput:
    field_id: str
    value: str | None
    note: str | None


class CommonSettingsReader(Protocol):
    def list_clients(self, *, include_inactive: bool = False) -> list[ClientRecord]: ...

    def list_staff(self, *, include_inactive: bool = False) -> list[StaffRecord]: ...

    def get_timezone(self) -> str: ...


class JournalReader(Protocol):
    def list_journals(self, client_id: str) -> list[JournalListRecord]: ...

    def list_template_fields(self, client_id: str) -> list[TemplateFieldRecord]: ...

    def get_journal(self, client_id: str, business_date: date) -> JournalRecord | None: ...


class WorkLogPageService(Protocol):
    def list_clients(self) -> list[ClientRecord]: ...

    def list_staff(self) -> list[StaffRecord]: ...

    def list_journals(self, client_id: str) -> list[JournalListRecord]: ...

    def list_template_fields(self, client_id: str) -> list[TemplateFieldRecord]: ...

    def get_journal(self, client_id: str, business_date: date) -> JournalRecord | None: ...

    def replace_template_fields(
        self, client_id: str, fields: list[TemplateFieldRecord]
    ) -> None: ...

    def create_journal(
        self, client_id: str, business_date: date, staff_id: str
    ) -> JournalRecord: ...

    def save_journal(
        self,
        journal_id: str,
        fields: list[JournalFieldInput],
        staff_id: str,
    ) -> JournalRecord: ...

    def get_last_saved_staff_id(self) -> str | None: ...

    def set_last_saved_staff_id(self, staff_id: str) -> None: ...

    def business_date_today(self) -> date: ...
