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


class CommonSettingsReader(Protocol):
    def list_clients(self, *, include_inactive: bool = False) -> list[ClientRecord]: ...

    def get_timezone(self) -> str: ...


class JournalReader(Protocol):
    def list_journals(self, client_id: str) -> list[JournalListRecord]: ...


class WorkLogPageService(Protocol):
    def list_clients(self) -> list[ClientRecord]: ...

    def list_journals(self, client_id: str) -> list[JournalListRecord]: ...
