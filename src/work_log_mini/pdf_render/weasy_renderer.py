from __future__ import annotations

import base64
import binascii
import math
import os
import re
import sys
from collections import defaultdict
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import unquote_to_bytes, urlsplit

from work_log_mini.core.errors import PdfRenderError
from work_log_mini.core.output_contracts import PdfDocumentKind, PdfRenderResult

PAGE_WIDTH_MM = 210
MAX_PAGE_HEIGHT_PT = 14_400
MAX_MONTH_DAYS = 31
PAGE_MARGIN_TOP_MM = 16
PAGE_MARGIN_BOTTOM_MM = 17
PAGE_HEIGHT_EXTRA_MM = 5
FONT_RESOURCE_URL = "work-log-font://noto-sans-jp"
FONT_PATH = Path(__file__).resolve().parent / "fonts" / "NotoSansJP[wght].ttf"
_MONTH_PAGE_NAME = "journal-month-{}"
_FROZEN_DLL_DIRECTORY_HANDLE: object | None = None

UrlFetcher = Callable[[str], Any]


class WeasyPrintPdfRenderer:
    def render(self, html: str, *, document_kind: str) -> PdfRenderResult:
        html_type, css_type, response_type = _load_weasyprint()
        try:
            font_data = FONT_PATH.read_bytes()
        except OSError as exc:
            raise PdfRenderError("PDF 出力用フォントを読み込めません") from exc

        url_fetcher = _create_url_fetcher(font_data, response_type)
        if document_kind == "daily":
            document = self._render_daily(html, html_type, css_type, url_fetcher)
        elif document_kind == "monthly":
            document = self._render_monthly(html, html_type, css_type, url_fetcher)
        else:
            raise PdfRenderError("PDF の出力形式が不正です")

        _validate_page_dimensions(document.pages)
        _remove_link_annotations(document.pages)
        _set_minimal_metadata(document)
        try:
            pdf_bytes = document.write_pdf()
        except OSError as exc:
            raise PdfRenderError("PDF 出力の実行環境がありません") from exc
        if not isinstance(pdf_bytes, bytes):
            raise PdfRenderError("PDF を生成できません")
        return PdfRenderResult(pdf_bytes=pdf_bytes, page_count=len(document.pages))

    def _render_daily(
        self,
        html: str,
        html_type: Any,
        css_type: Any,
        url_fetcher: UrlFetcher,
    ) -> Any:
        measured = self._layout(
            html,
            html_type,
            css_type,
            url_fetcher,
            document_kind="daily",
        )
        if len(measured.pages) > 1:
            page_height_mm = _max_page_height_mm()
        else:
            main_box = _find_element_box(measured.pages[0]._page_box, "main")
            if main_box is None:
                raise PdfRenderError("PDF の本文領域を測定できません")
            page_height_mm = _measured_page_height_mm(
                main_box.position_y,
                main_box.height,
            )
            if page_height_mm * 72 / 25.4 > MAX_PAGE_HEIGHT_PT:
                page_height_mm = _max_page_height_mm()

        return self._layout(
            html,
            html_type,
            css_type,
            url_fetcher,
            document_kind="daily",
            daily_height_mm=page_height_mm,
        )

    def _render_monthly(
        self,
        html: str,
        html_type: Any,
        css_type: Any,
        url_fetcher: UrlFetcher,
    ) -> Any:
        measured = self._layout(
            html,
            html_type,
            css_type,
            url_fetcher,
            document_kind="monthly",
        )
        pages_by_day: dict[int, list[Any]] = defaultdict(list)
        for page in measured.pages:
            page_type = getattr(page._page_box, "page_type", None)
            name = getattr(page_type, "name", "")
            match = re.fullmatch(r"journal-month-(\d+)", name)
            if match is not None:
                pages_by_day[int(match.group(1))].append(page)
        if not pages_by_day:
            raise PdfRenderError("月次 PDF に日誌がありません")

        day_heights_mm: dict[int, float] = {}
        for day_number, pages in pages_by_day.items():
            if len(pages) > 1:
                day_heights_mm[day_number] = _max_page_height_mm()
                continue
            article_box = _find_monthly_day_box(pages[0]._page_box)
            if article_box is None:
                raise PdfRenderError("月次 PDF の日誌本文を測定できません")
            page_height_mm = _measured_page_height_mm(
                article_box.position_y,
                article_box.height,
            )
            if page_height_mm * 72 / 25.4 > MAX_PAGE_HEIGHT_PT:
                page_height_mm = _max_page_height_mm()
            day_heights_mm[day_number] = page_height_mm

        return self._layout(
            html,
            html_type,
            css_type,
            url_fetcher,
            document_kind="monthly",
            monthly_heights_mm=day_heights_mm,
        )

    def _layout(
        self,
        html: str,
        html_type: Any,
        css_type: Any,
        url_fetcher: UrlFetcher,
        *,
        document_kind: PdfDocumentKind,
        daily_height_mm: float | None = None,
        monthly_heights_mm: dict[int, float] | None = None,
    ) -> Any:
        from weasyprint.text.fonts import FontConfiguration

        font_config = FontConfiguration()
        stylesheet = css_type(
            string=_stylesheet_text(
                document_kind,
                daily_height_mm=daily_height_mm,
                monthly_heights_mm=monthly_heights_mm,
            ),
            url_fetcher=url_fetcher,
            font_config=font_config,
        )
        try:
            return html_type(string=html, url_fetcher=url_fetcher).render(
                stylesheets=[stylesheet], font_config=font_config
            )
        except OSError as exc:
            raise PdfRenderError("PDF 出力の実行環境がありません") from exc


def _load_weasyprint() -> tuple[Any, Any, Any]:
    try:
        _add_frozen_dll_directory()
        from weasyprint import CSS, HTML
        from weasyprint.urls import URLFetcherResponse
    except (ImportError, OSError) as exc:
        raise PdfRenderError("PDF 出力の実行環境がありません") from exc
    return HTML, CSS, URLFetcherResponse


def _add_frozen_dll_directory() -> None:
    global _FROZEN_DLL_DIRECTORY_HANDLE
    bundle_directory = getattr(sys, "_MEIPASS", None)
    if (
        sys.platform == "win32"
        and getattr(sys, "frozen", False)
        and _FROZEN_DLL_DIRECTORY_HANDLE is None
        and isinstance(bundle_directory, str)
    ):
        _FROZEN_DLL_DIRECTORY_HANDLE = os.add_dll_directory(bundle_directory)


def _create_url_fetcher(font_data: bytes, response_type: Any) -> UrlFetcher:
    def fetch(url: str) -> Any:
        try:
            parsed = urlsplit(url)
        except ValueError as exc:
            raise PdfRenderError("PDF に許可されていないリソースがあります") from exc
        if parsed.scheme.lower() == "data":
            return _fetch_data_url(url, response_type)
        if url == FONT_RESOURCE_URL:
            return response_type(
                url,
                body=font_data,
                headers={"Content-Type": "font/ttf"},
            )
        raise PdfRenderError("PDF に許可されていないリソースがあります")

    return fetch


def _fetch_data_url(url: str, response_type: Any) -> Any:
    header_and_data = url.partition(":")[2]
    header, separator, payload = header_and_data.partition(",")
    if not separator or "?" in payload or "#" in payload:
        raise PdfRenderError("PDF の data URL が不正です")

    parts = header.split(";")
    media_type = parts[0] or "text/plain"
    parameters = parts[1:]
    base64_flags = [index for index, value in enumerate(parameters) if value.lower() == "base64"]
    if base64_flags and base64_flags != [len(parameters) - 1]:
        raise PdfRenderError("PDF の data URL が不正です")
    try:
        if base64_flags:
            data = base64.b64decode(payload, validate=True)
        else:
            data = unquote_to_bytes(payload)
    except (binascii.Error, ValueError) as exc:
        raise PdfRenderError("PDF の data URL が不正です") from exc

    content_type_parameters = [value for value in parameters if value.lower() != "base64"]
    content_type = "; ".join([media_type, *content_type_parameters])
    return response_type(
        url,
        body=data,
        headers={"Content-Type": content_type},
    )


def _stylesheet_text(
    document_kind: PdfDocumentKind,
    *,
    daily_height_mm: float | None = None,
    monthly_heights_mm: dict[int, float] | None = None,
) -> str:
    font_uri = FONT_RESOURCE_URL
    css = f"""
        @font-face {{
            font-family: "Noto Sans JP";
            src: url("{font_uri}") format("truetype");
            font-weight: 400;
        }}
        @font-face {{
            font-family: "Noto Sans JP";
            src: url("{font_uri}") format("truetype");
            font-weight: 700;
        }}
        html, body {{ margin: 0; }}
        body {{ font-family: "Noto Sans JP", "Yu Gothic", Meiryo, sans-serif; }}
        header.pdf-page-header {{
            position: running(pdf-page-header);
            font-size: 8pt;
        }}
        figure, .photo, .photo-card, img, thead, tr:not(.breakable-row) {{
            break-inside: avoid;
        }}
        tr.breakable-row {{ break-inside: auto; }}
        img {{
            display: block;
            max-height: 120mm;
            max-width: 100%;
            object-fit: contain;
        }}
        thead {{ display: table-header-group; }}
        p {{ orphans: 2; widows: 2; }}
    """
    if document_kind == "daily":
        height = (
            f"{daily_height_mm:.2f}mm" if daily_height_mm is not None else f"{MAX_PAGE_HEIGHT_PT}pt"
        )
        return (
            css
            + _page_rule("journal-daily", height)
            + """
            main { page: journal-daily; }
            @page journal-daily:nth(1 of journal-daily) {
                @bottom-left { content: none; }
            }
        """
        )

    css += """
        main > article.monthly-day { break-before: page; }
        main > article.monthly-day:nth-of-type(1) { break-before: auto; }
    """
    for day_number in range(1, MAX_MONTH_DAYS + 1):
        page_name = _MONTH_PAGE_NAME.format(day_number)
        height_mm = (monthly_heights_mm or {}).get(day_number)
        height = f"{height_mm:.2f}mm" if height_mm is not None else f"{MAX_PAGE_HEIGHT_PT}pt"
        css += f"""
            main > article.monthly-day:nth-of-type({day_number}) {{
                page: {page_name};
            }}
        """
        css += _page_rule(page_name, height)
        css += f"""
            @page {page_name}:nth(1 of {page_name}) {{
                @bottom-left {{ content: none; }}
            }}
        """
    return css


def _page_rule(page_name: str, height: str) -> str:
    return f"""
        @page {page_name} {{
            size: {PAGE_WIDTH_MM}mm {height};
            margin: {PAGE_MARGIN_TOP_MM}mm 12mm {PAGE_MARGIN_BOTTOM_MM}mm;
            @top-center {{ content: element(pdf-page-header); }}
            @top-right {{ content: "ページ " counter(page) " / " counter(pages); }}
            @bottom-left {{ content: "（前ページからの続き）"; font-size: 8pt; }}
        }}
    """


def _max_page_height_mm() -> float:
    return MAX_PAGE_HEIGHT_PT * 25.4 / 72


def _measured_page_height_mm(content_position_y_px: float, content_height_px: float) -> float:
    if (
        not math.isfinite(content_position_y_px)
        or not math.isfinite(content_height_px)
        or content_position_y_px < 0
        or content_height_px <= 0
    ):
        raise PdfRenderError("PDF の本文領域を測定できません")
    return (
        (content_position_y_px + content_height_px) * 25.4 / 96
        + PAGE_MARGIN_BOTTOM_MM
        + PAGE_HEIGHT_EXTRA_MM
    )


def _validate_page_dimensions(pages: Sequence[Any]) -> None:
    if not pages:
        raise PdfRenderError("PDF にページがありません")
    expected_width_pt = PAGE_WIDTH_MM * 72 / 25.4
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
            raise PdfRenderError("PDF ページの寸法を検査できません")
        if abs(width * 0.75 - expected_width_pt) > 0.1:
            raise PdfRenderError("PDF ページの幅が 210mm を超えています")
        if height * 0.75 > MAX_PAGE_HEIGHT_PT + 0.01:
            raise PdfRenderError("PDF ページの高さが 14400pt を超えています")


def _remove_link_annotations(pages: Sequence[Any]) -> None:
    for page in pages:
        page.links.clear()


def _find_element_box(box: Any, tag: str) -> Any | None:
    if getattr(box, "element_tag", None) == tag:
        return box
    for child in getattr(box, "children", ()):
        found = _find_element_box(child, tag)
        if found is not None:
            return found
    return None


def _find_monthly_day_box(box: Any) -> Any | None:
    if getattr(box, "element_tag", None) == "article":
        element = getattr(box, "element", None)
        if element is not None and "monthly-day" in element.get("class", "").split():
            return box
    for child in getattr(box, "children", ()):
        found = _find_monthly_day_box(child)
        if found is not None:
            return found
    return None


def _set_minimal_metadata(document: Any) -> None:
    metadata = document.metadata
    metadata.title = "業務日誌"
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
