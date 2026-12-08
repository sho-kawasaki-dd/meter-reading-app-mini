from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Literal, Protocol

PdfDocumentKind = Literal["daily", "monthly"]
JournalExportKind = Literal["daily_html", "daily_pdf", "monthly_pdf"]


@dataclass(frozen=True, slots=True)
class PdfRenderResult:
    pdf_bytes: bytes
    page_count: int


class PdfRenderer(Protocol):
    def render(self, html: str, *, document_kind: PdfDocumentKind) -> PdfRenderResult: ...


@dataclass(frozen=True, slots=True)
class JournalExportPhoto:
    incident_id: str
    photo_id: str
    display_order: int
    source_sha256: str
    output_sha256: str


@dataclass(frozen=True, slots=True)
class JournalExportEntry:
    journal_id: str
    business_date: date
    revision: int
    content_hash: str
    photos: tuple[JournalExportPhoto, ...] = ()


@dataclass(frozen=True, slots=True)
class JournalExportRecord:
    export_id: str
    client_id: str
    export_type: JournalExportKind
    period_start_date: date
    period_end_date: date
    exported_at: str
    exported_by_staff_id: str
    exported_by_name: str
    file_name: str
    byte_count: int
    sha256: str
    page_count: int | None
    warnings_json: str
    entries: tuple[JournalExportEntry, ...]


@dataclass(frozen=True, slots=True)
class LatestPdfExport:
    export_id: str
    export_type: Literal["daily_pdf", "monthly_pdf"]
    revision: int
    exported_at: str
