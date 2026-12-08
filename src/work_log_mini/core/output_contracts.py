from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol

PdfDocumentKind = Literal["daily", "monthly"]


@dataclass(frozen=True, slots=True)
class PdfRenderResult:
    pdf_bytes: bytes
    page_count: int


class PdfRenderer(Protocol):
    def render(self, html: str, *, document_kind: PdfDocumentKind) -> PdfRenderResult: ...
