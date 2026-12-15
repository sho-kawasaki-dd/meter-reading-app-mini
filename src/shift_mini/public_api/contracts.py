"""業務日誌向けのシフト公開読取 API 契約。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from enum import StrEnum

SHIFT_PUBLIC_API_VERSION = 1
SHIFT_PUBLIC_DAY_FORMAT_VERSION = 1


class ShiftPublicDayStatus(StrEnum):
    CONFIRMED = "confirmed"
    UNCONFIRMED = "unconfirmed"


class ShiftPublicUnconfirmedReason(StrEnum):
    MONTH_MISSING = "month_missing"
    PREPARING = "preparing"
    DRAFTING = "drafting"


class ShiftPublicApiErrorCode(StrEnum):
    DATABASE_NOT_FOUND = "database_not_found"
    MIGRATION_REQUIRED = "migration_required"
    UNSUPPORTED_SCHEMA_VERSION = "unsupported_schema_version"
    DATABASE_UNREADABLE = "database_unreadable"
    DATA_INTEGRITY_ERROR = "data_integrity_error"
    INVALID_REQUEST = "invalid_request"


class ShiftPublicApiError(Exception):
    def __init__(self, code: ShiftPublicApiErrorCode, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class ShiftPublicReadRequest:
    start_date: date
    end_date: date


@dataclass(frozen=True, slots=True)
class ShiftPublicApiDescription:
    schema_version: int
    api_version: int = SHIFT_PUBLIC_API_VERSION


@dataclass(frozen=True, slots=True)
class ShiftPublicStaff:
    staff_id: str
    name: str


@dataclass(frozen=True, slots=True)
class ShiftPublicShiftType:
    shift_type_id: str
    name: str
    display_order: int
    staff: tuple[ShiftPublicStaff, ...]


@dataclass(frozen=True, slots=True)
class ShiftPublicDaySupplement:
    target_month: str
    shift_month_id: str | None
    month_status: str | None
    version: int | None
    confirmed_at: str | None
    unconfirmed_reason: ShiftPublicUnconfirmedReason | None


@dataclass(frozen=True, slots=True)
class ShiftPublicDay:
    business_date: date
    status: ShiftPublicDayStatus
    shift_types: tuple[ShiftPublicShiftType, ...]
    content_sha256: str
    format_version: int
    normalized_json: str
    supplement: ShiftPublicDaySupplement


@dataclass(frozen=True, slots=True)
class ShiftPublicReadResponse:
    description: ShiftPublicApiDescription
    days: tuple[ShiftPublicDay, ...]
