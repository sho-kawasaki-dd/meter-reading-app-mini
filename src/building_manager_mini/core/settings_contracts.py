from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


class CommonSettingsError(Exception):
    def __init__(self, message: str) -> None:
        self.message = message
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class Staff:
    staff_id: str
    display_name: str
    is_active: bool
    sender_address: str


@dataclass(frozen=True, slots=True)
class Client:
    client_id: str
    display_name: str
    display_order: int
    is_active: bool


class SettingsRepository(Protocol):
    def list_staff(self, *, include_inactive: bool) -> list[Staff]: ...
    def get_staff(self, staff_id: str) -> Staff | None: ...
    def insert_staff(self, staff: Staff) -> None: ...
    def update_staff(self, staff: Staff) -> None: ...
    def list_clients(self, *, include_inactive: bool) -> list[Client]: ...
    def get_client(self, client_id: str) -> Client | None: ...
    def insert_client(self, client: Client) -> None: ...
    def update_client(self, client: Client) -> None: ...
    def get_timezone(self) -> str: ...
    def set_timezone(self, timezone: str) -> None: ...
    def insert_legacy_staff_mapping(
        self, source_application: str, source_database_id: str, legacy_staff_id: int, staff_id: str
    ) -> None: ...
    def list_legacy_staff_id_map(
        self, source_application: str, source_database_id: str
    ) -> dict[int, str]: ...
