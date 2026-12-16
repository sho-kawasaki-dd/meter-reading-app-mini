from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from typing import Protocol


class ShiftReadErrorCode(StrEnum):
    DATABASE_NOT_FOUND = "database_not_found"
    MIGRATION_REQUIRED = "migration_required"
    UNSUPPORTED_SCHEMA_VERSION = "unsupported_schema_version"
    DATABASE_UNREADABLE = "database_unreadable"
    DATA_INTEGRITY_ERROR = "data_integrity_error"
    INVALID_REQUEST = "invalid_request"


class ShiftReadError(Exception):
    def __init__(self, code: ShiftReadErrorCode, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class ShiftApiDescription:
    schema_version: int
    api_version: int


@dataclass(frozen=True, slots=True)
class ShiftReadDay:
    business_date: date
    source_schema_version: int
    source_api_version: int
    status: str
    target_month: str
    shift_month_id: str | None
    version: int | None
    confirmed_at: str | None
    unconfirmed_reason: str | None
    value_json: str
    daily_content_hash: str
    retrieved_at: str


@dataclass(frozen=True, slots=True)
class ShiftReadResponse:
    description: ShiftApiDescription
    days: tuple[ShiftReadDay, ...]


@dataclass(frozen=True, slots=True)
class JournalShiftSnapshotRecord:
    journal_id: str
    source_schema_version: int
    source_api_version: int
    status: str
    target_month: str
    shift_month_id: str | None
    version: int | None
    confirmed_at: str | None
    unconfirmed_reason: str | None
    value_json: str
    daily_content_hash: str
    retrieved_at: str


@dataclass(frozen=True, slots=True)
class ClientShiftSettingRecord:
    client_id: str
    client_name: str
    is_active: bool
    include_in_daily_report: bool


class ShiftReader(Protocol):
    def describe(self) -> ShiftApiDescription: ...

    def read_days(self, start: date, end: date) -> ShiftReadResponse: ...


class ShiftSettingsService(Protocol):
    @property
    def shift_integration_enabled(self) -> bool: ...

    def list_client_shift_settings(self) -> tuple[ClientShiftSettingRecord, ...]: ...

    def save_client_shift_settings(self, settings: Sequence[ClientShiftSettingRecord]) -> None: ...

    def get_client_shift_setting(self, client_id: str) -> bool: ...

    def get_journal_shift_snapshot(self, journal_id: str) -> JournalShiftSnapshotRecord | None: ...

    def is_journal_shift_auto_import_opted_out(self, journal_id: str) -> bool: ...

    def fetch_journal_shift_snapshot(self, journal_id: str) -> JournalShiftSnapshotRecord: ...
