from __future__ import annotations

import math
import re
from collections import defaultdict
from typing import Any

from building_manager_mini.pdf_render.weasy_renderer import (
    PdfRenderBackendError,
    WeasyPrintRenderer,
)
from work_log_mini.core.errors import PdfRenderError
from work_log_mini.core.output_contracts import PdfDocumentKind, PdfRenderResult

PAGE_WIDTH_MM = 210
MAX_PAGE_HEIGHT_PT = 14_400
MAX_MONTH_DAYS = 31
PAGE_MARGIN_TOP_MM = 16
PAGE_MARGIN_BOTTOM_MM = 17
PAGE_HEIGHT_EXTRA_MM = 5
_MONTH_PAGE_NAME = "journal-month-{}"


class WeasyPrintPdfRenderer:
    def render(self, html: str, *, document_kind: str) -> PdfRenderResult:
        try:
            renderer = WeasyPrintRenderer()
            if document_kind == "daily":
                document = self._render_daily(html, renderer)
            elif document_kind == "monthly":
                document = self._render_monthly(html, renderer)
            else:
                raise PdfRenderError("PDF の出力形式が不正です")
            pdf_bytes, page_count = renderer.write_pdf(
                document,
                title="業務日誌",
                expected_width_mm=PAGE_WIDTH_MM,
                max_height_pt=MAX_PAGE_HEIGHT_PT,
            )
        except PdfRenderBackendError as exc:
            raise PdfRenderError(str(exc)) from exc
        return PdfRenderResult(pdf_bytes=pdf_bytes, page_count=page_count)

    def _render_daily(self, html: str, renderer: WeasyPrintRenderer | None = None) -> Any:
        pdf_renderer = renderer or WeasyPrintRenderer()
        measured = self._layout(
            html,
            pdf_renderer,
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
            pdf_renderer,
            document_kind="daily",
            daily_height_mm=page_height_mm,
        )

    def _render_monthly(self, html: str, renderer: WeasyPrintRenderer | None = None) -> Any:
        pdf_renderer = renderer or WeasyPrintRenderer()
        measured = self._layout(
            html,
            pdf_renderer,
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
            pdf_renderer,
            document_kind="monthly",
            monthly_heights_mm=day_heights_mm,
        )

    def _layout(
        self,
        html: str,
        renderer: WeasyPrintRenderer,
        *,
        document_kind: PdfDocumentKind,
        daily_height_mm: float | None = None,
        monthly_heights_mm: dict[int, float] | None = None,
    ) -> Any:
        try:
            return renderer.render_layout(
                html,
                _stylesheet_text(
                    document_kind,
                    daily_height_mm=daily_height_mm,
                    monthly_heights_mm=monthly_heights_mm,
                ),
            )
        except PdfRenderBackendError as exc:
            raise PdfRenderError(str(exc)) from exc


def _stylesheet_text(
    document_kind: PdfDocumentKind,
    *,
    daily_height_mm: float | None = None,
    monthly_heights_mm: dict[int, float] | None = None,
) -> str:
    css = """
        html, body { margin: 0; }
        body { font-family: "Noto Sans JP", "Yu Gothic", Meiryo, sans-serif; }
        header.pdf-page-header {
            position: running(pdf-page-header);
            font-size: 8pt;
        }
        figure, .photo, .photo-card, img, thead, tr:not(.breakable-row) {
            break-inside: avoid;
        }
        tr.breakable-row { break-inside: auto; }
        img {
            display: block;
            max-height: 120mm;
            max-width: 100%;
            object-fit: contain;
        }
        thead { display: table-header-group; }
        p { orphans: 2; widows: 2; }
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
