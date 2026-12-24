from __future__ import annotations

from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Literal, Protocol

from shift_mini.core.confirmation_contracts import VersionReference, VersionTarget
from shift_mini.core.support_contracts import SupportSlot

ExportKind = Literal["confirmed", "draft"]
ExportFormat = Literal["csv", "xlsx", "pdf"]
ExportCell = str | int | Decimal | None


@dataclass(frozen=True, slots=True)
class ExportCellStyle:
    fill_color: str
    font_color: str


@dataclass(frozen=True, slots=True)
class ExportLegendEntry:
    name: str
    abbreviation: str
    style: ExportCellStyle


@dataclass(frozen=True, slots=True)
class ExportDocument:
    shift_month_id: str
    target_month: str
    export_kind: ExportKind
    version: int | None
    confirmed_at: str | None
    exported_at: datetime
    exported_by_name: str
    snapshot_sha256: str
    content_sha256: str
    title: str
    day_headers: tuple[str, ...]
    roster_rows: tuple[tuple[ExportCell, ...], ...]
    staffing_rows: tuple[tuple[ExportCell, ...], ...]
    detail_rows: tuple[tuple[ExportCell, ...], ...]
    support_rows: tuple[tuple[ExportCell, ...], ...]
    roster_styles: tuple[tuple[ExportCellStyle | None, ...], ...] = ()
    legend: tuple[ExportLegendEntry, ...] = ()


@dataclass(frozen=True, slots=True)
class ExportHistoryEntry:
    export_id: str
    shift_month_id: str
    export_kind: ExportKind
    version: int | None
    format: ExportFormat
    content_sha256: str
    file_name: str
    byte_count: int
    file_sha256: str
    page_count: int | None
    exported_by_staff_id: str
    exported_by_name_snapshot: str
    exported_at: str


@dataclass(frozen=True, slots=True)
class ExportRecord:
    export_id: str
    shift_month_id: str
    export_kind: ExportKind
    version: int | None
    format: ExportFormat
    content_sha256: str
    file_name: str
    byte_count: int
    file_sha256: str
    page_count: int | None
    exported_by_staff_id: str
    exported_by_name_snapshot: str
    exported_at: str


@dataclass(frozen=True, slots=True)
class ExportSource:
    shift_month_id: str
    target_month: str
    export_kind: ExportKind
    version: int | None
    confirmed_at: str | None
    snapshot_sha256: str
    content_sha256: str
    previous_reference: VersionReference | None
    next_reference: VersionReference | None
    targets: tuple[VersionTarget, ...]
    support_slots: tuple[tuple[SupportSlot, tuple[tuple[str, str], ...]], ...]


class ExportRepository(Protocol):
    def transaction(self) -> AbstractContextManager[None]: ...

    def record_export(self, record: ExportRecord) -> None: ...

    def list_exports(self, shift_month_id: str) -> tuple[ExportHistoryEntry, ...]: ...


class XlsxRenderer(Protocol):
    def __call__(self, document: ExportDocument, /) -> bytes: ...


class PdfRenderer(Protocol):
    def __call__(self, document: ExportDocument, /) -> tuple[bytes, int]: ...
