from __future__ import annotations

import base64
import binascii
import math
import os
import sys
from collections.abc import Callable, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import unquote_to_bytes, urlsplit

FONT_RESOURCE_URI = "building-manager-font://noto-sans-jp"
FONT_PATH = Path(__file__).resolve().parent / "fonts" / "NotoSansJP[wght].ttf"
_frozen_dll_directory_handle: object | None = None

UrlFetcher = Callable[[str], Any]


class PdfRenderBackendError(RuntimeError):
    pass


class _PdfPage(Protocol):
    width: float
    height: float
    links: list[Any]


class _PdfMetadata(Protocol):
    title: str | None
    authors: list[str]
    description: str | None
    keywords: list[str]
    generator: str | None
    created: datetime | None
    modified: datetime | None
    attachments: list[Any]
    lang: str | None
    custom: dict[str, Any]
    xmp_metadata: list[Any]


class _PdfDocument(Protocol):
    @property
    def pages(self) -> Sequence[_PdfPage]: ...

    @property
    def metadata(self) -> _PdfMetadata: ...

    def write_pdf(self) -> bytes | None: ...


def load_weasyprint() -> tuple[Any, Any, Any]:
    try:
        _add_frozen_dll_directory()
        from weasyprint import CSS, HTML  # pyright: ignore[reportMissingTypeStubs]  # 型情報なし
        from weasyprint.urls import URLFetcherResponse  # pyright: ignore[reportMissingTypeStubs]  # 型情報なし
    except (ImportError, OSError) as exc:
        raise PdfRenderBackendError("PDF 出力の実行環境がありません") from exc
    return HTML, CSS, URLFetcherResponse


def _add_frozen_dll_directory() -> None:
    global _frozen_dll_directory_handle
    bundle_directory = getattr(sys, "_MEIPASS", None)
    if (
        isinstance(bundle_directory, str)
        and sys.platform == "win32"
        and getattr(sys, "frozen", False)
        and _frozen_dll_directory_handle is None
    ):
        _frozen_dll_directory_handle = os.add_dll_directory(bundle_directory)


def create_url_fetcher(font_data: bytes, response_type: Any) -> UrlFetcher:
    def fetch(url: str) -> Any:
        try:
            parsed = urlsplit(url)
        except ValueError as exc:
            raise PdfRenderBackendError("PDF に許可されていないリソースがあります") from exc
        if parsed.scheme.lower() == "data":
            return _fetch_data_url(url, response_type)
        if url == FONT_RESOURCE_URI:
            return response_type(
                url,
                body=font_data,
                headers={"Content-Type": "font/ttf"},
            )
        raise PdfRenderBackendError("PDF に許可されていないリソースがあります")

    return fetch


def _fetch_data_url(url: str, response_type: Any) -> Any:
    header_and_data = url.partition(":")[2]
    header, separator, payload = header_and_data.partition(",")
    if not separator or "?" in payload or "#" in payload:
        raise PdfRenderBackendError("PDF の data URL が不正です")

    parts = header.split(";")
    media_type = parts[0] or "text/plain"
    parameters = parts[1:]
    base64_flags = [index for index, value in enumerate(parameters) if value.lower() == "base64"]
    if base64_flags and base64_flags != [len(parameters) - 1]:
        raise PdfRenderBackendError("PDF の data URL が不正です")
    try:
        if base64_flags:
            data = base64.b64decode(payload, validate=True)
        else:
            data = unquote_to_bytes(payload)
    except (binascii.Error, ValueError) as exc:
        raise PdfRenderBackendError("PDF の data URL が不正です") from exc

    content_type_parameters = [value for value in parameters if value.lower() != "base64"]
    content_type = "; ".join([media_type, *content_type_parameters])
    return response_type(
        url,
        body=data,
        headers={"Content-Type": content_type},
    )


def font_face_stylesheet() -> str:
    return f"""
        @font-face {{
            font-family: "Noto Sans JP";
            src: url("{FONT_RESOURCE_URI}") format("truetype");
            font-weight: 400;
        }}
        @font-face {{
            font-family: "Noto Sans JP";
            src: url("{FONT_RESOURCE_URI}") format("truetype");
            font-weight: 700;
        }}
    """


def validate_page_dimensions(
    pages: Sequence[_PdfPage],
    *,
    expected_width_mm: float,
    max_height_pt: float,
) -> None:
    if (
        not math.isfinite(expected_width_mm)
        or expected_width_mm <= 0
        or not math.isfinite(max_height_pt)
        or max_height_pt <= 0
    ):
        raise PdfRenderBackendError("PDF のページ寸法条件が不正です")
    if not pages:
        raise PdfRenderBackendError("PDF にページがありません")

    expected_width_pt = expected_width_mm * 72 / 25.4
    for page in pages:
        width = getattr(page, "width", None)
        height = getattr(page, "height", None)
        if (
            not isinstance(width, (int, float))
            or not isinstance(height, (int, float))
            or not math.isfinite(width)
            or not math.isfinite(height)
            or width <= 0
            or height <= 0
        ):
            raise PdfRenderBackendError("PDF ページの寸法を検査できません")
        if abs(width * 0.75 - expected_width_pt) > 0.1:
            raise PdfRenderBackendError("PDF ページの幅が指定した幅を超えています")
        if height * 0.75 > max_height_pt + 0.01:
            raise PdfRenderBackendError("PDF ページの高さが指定した上限を超えています")


def remove_link_annotations(pages: Sequence[_PdfPage]) -> None:
    for page in pages:
        page.links.clear()


def set_minimal_metadata(document: _PdfDocument, *, title: str) -> None:
    metadata = document.metadata
    metadata.title = title
    metadata.authors = []
    metadata.description = None
    metadata.keywords = []
    metadata.generator = None
    metadata.created = None
    metadata.modified = None
    metadata.attachments = []
    metadata.lang = None
    metadata.custom = {}
    metadata.xmp_metadata = []


class WeasyPrintRenderer:
    def __init__(self) -> None:
        html_type, css_type, response_type = load_weasyprint()
        try:
            font_data = FONT_PATH.read_bytes()
        except OSError as exc:
            raise PdfRenderBackendError("PDF 出力用フォントを読み込めません") from exc
        self._html_type = html_type
        self._css_type = css_type
        self._url_fetcher = create_url_fetcher(font_data, response_type)

    def render_layout(self, html: str, stylesheet_text: str) -> Any:
        try:
            from weasyprint.text.fonts import FontConfiguration  # pyright: ignore[reportMissingTypeStubs]  # 型情報なし

            font_config = FontConfiguration()
            stylesheet = self._css_type(
                string=font_face_stylesheet() + stylesheet_text,
                url_fetcher=self._url_fetcher,
                font_config=font_config,
            )
            return self._html_type(string=html, url_fetcher=self._url_fetcher).render(
                stylesheets=[stylesheet],
                font_config=font_config,
            )
        except (ImportError, OSError) as exc:
            raise PdfRenderBackendError("PDF 出力の実行環境がありません") from exc

    def write_pdf(
        self,
        document: _PdfDocument,
        *,
        title: str,
        expected_width_mm: float,
        max_height_pt: float,
    ) -> tuple[bytes, int]:
        validate_page_dimensions(
            document.pages,
            expected_width_mm=expected_width_mm,
            max_height_pt=max_height_pt,
        )
        remove_link_annotations(document.pages)
        set_minimal_metadata(document, title=title)
        try:
            pdf_bytes = document.write_pdf()
        except OSError as exc:
            raise PdfRenderBackendError("PDF 出力の実行環境がありません") from exc
        if not isinstance(pdf_bytes, bytes):
            raise PdfRenderBackendError("PDF を生成できません")
        return pdf_bytes, len(document.pages)
