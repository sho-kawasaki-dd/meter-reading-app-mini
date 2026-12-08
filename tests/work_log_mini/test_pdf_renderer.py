from __future__ import annotations

import base64
import socket
import sys
from io import BytesIO
from types import SimpleNamespace
from typing import Any

import pytest
from PIL import Image
from pypdf import PdfReader
from pypdf.generic import ArrayObject, DictionaryObject
from weasyprint.urls import URLFetcherResponse

from work_log_mini.core.errors import PdfRenderError
from work_log_mini.core.output_contracts import PdfDocumentKind, PdfRenderResult
from work_log_mini.pdf_render import weasy_renderer
from work_log_mini.pdf_render.weasy_renderer import (
    FONT_RESOURCE_URL,
    MAX_PAGE_HEIGHT_PT,
    PAGE_WIDTH_MM,
    WeasyPrintPdfRenderer,
    _create_url_fetcher,
    _measured_page_height_mm,
    _validate_page_dimensions,
)

CSP = (
    '<meta http-equiv="Content-Security-Policy" '
    "content=\"default-src 'none'; img-src data:; style-src 'unsafe-inline'\">"
)
CONTINUATION = "（前ページからの続き）"


def _png_data_url(width: int = 20, height: int = 40) -> str:
    image = Image.new("RGB", (width, height), color=(30, 90, 150))
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


def _long_body(count: int = 1200) -> str:
    return "".join(f"<p>long-marker-{index:04d} journal content</p>" for index in range(count))


def _render(html: str, kind: PdfDocumentKind = "daily") -> PdfRenderResult:
    return WeasyPrintPdfRenderer().render(html, document_kind=kind)


def _element_boxes(box: Any, tag: str) -> list[Any]:
    matches = [box] if getattr(box, "element_tag", None) == tag else []
    for child in getattr(box, "children", ()):
        matches.extend(_element_boxes(child, tag))
    return matches


def _embedded_font_names(page: Any) -> set[str]:
    resources_reference = page.get("/Resources")
    assert resources_reference is not None
    resources = resources_reference.get_object()
    assert isinstance(resources, DictionaryObject)
    fonts_reference = resources.get("/Font")
    assert fonts_reference is not None
    fonts = fonts_reference.get_object()
    assert isinstance(fonts, DictionaryObject)

    names: set[str] = set()
    for reference in fonts.values():
        font = reference.get_object()
        assert isinstance(font, DictionaryObject)
        descendants = font.get("/DescendantFonts")
        if isinstance(descendants, ArrayObject) and descendants:
            descendant = descendants[0].get_object()
        else:
            descendant = font
        assert isinstance(descendant, DictionaryObject)
        descriptor_reference = descendant.get("/FontDescriptor")
        if descriptor_reference is None:
            continue
        descriptor = descriptor_reference.get_object()
        if isinstance(descriptor, DictionaryObject) and (
            descriptor.get("/FontFile2") or descriptor.get("/FontFile3")
        ):
            names.add(str(descendant.get("/BaseFont")))
    return names


def test_import_failure_is_reported_as_pdf_domain_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "weasyprint", None)
    with pytest.raises(PdfRenderError, match="PDF 出力の実行環境がありません"):
        WeasyPrintPdfRenderer().render("<main>content</main>", document_kind="daily")


def test_missing_bundled_font_is_reported_as_pdf_domain_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    monkeypatch.setattr(weasy_renderer, "FONT_PATH", tmp_path / "missing.ttf")
    with pytest.raises(PdfRenderError, match="PDF 出力用フォント"):
        WeasyPrintPdfRenderer().render("<main>content</main>", document_kind="daily")


def test_invalid_document_kind_is_rejected() -> None:
    with pytest.raises(PdfRenderError, match="出力形式が不正"):
        WeasyPrintPdfRenderer().render("<main>content</main>", document_kind="quarterly")


def test_url_fetcher_allows_data_and_only_the_bundled_font() -> None:
    fetcher = _create_url_fetcher(
        b"font bytes",
        URLFetcherResponse,
    )
    font = fetcher(FONT_RESOURCE_URL)
    image = fetcher("data:image/png;base64,YWJj")
    text = fetcher("data:text/plain;charset=utf-8,hello%20world")

    try:
        assert isinstance(font, URLFetcherResponse)
        assert font.read() == b"font bytes"
        assert font.content_type == "font/ttf"
        assert isinstance(image, URLFetcherResponse)
        assert image.read() == b"abc"
        assert image.content_type == "image/png"
        assert isinstance(text, URLFetcherResponse)
        assert text.read() == b"hello world"
        assert text.content_type == "text/plain"
        assert text.charset == "utf-8"
    finally:
        font.close()
        image.close()
        text.close()

    for url in (
        "http://example.invalid/image.png",
        "https://example.invalid/image.png",
        "file:///private/image.png",
        "unknown://resource",
        "http://[",
    ):
        with pytest.raises(PdfRenderError, match="許可されていない"):
            fetcher(url)

    for url in ("data:image/png;base64,!", "data:image/png;base64"):
        with pytest.raises(PdfRenderError, match="data URL"):
            fetcher(url)


def test_daily_pdf_has_measured_page_metadata_and_no_active_links_or_attachments(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def reject_socket(*args: object, **kwargs: object) -> None:
        assert isinstance(args, tuple) and isinstance(kwargs, dict)
        raise AssertionError("PDF 組版中にソケットを作成しました")

    monkeypatch.setattr(socket, "socket", reject_socket)
    html = (
        f"<!doctype html><html><head>{CSP}"
        '<link rel="attachment" href="data:text/plain;base64,SGVsbG8=">'
        "</head><body><main>"
        '<header class="pdf-page-header">Client A / 2026-01-01 / v1</header>'
        "<h1>Daily report</h1><p>Japanese: 日本語の文章</p>"
        f'<figure class="photo"><img src="{_png_data_url()}" alt="photo">'
        "<figcaption>Photo caption</figcaption></figure>"
        '<a href="https://example.invalid/">External link text</a>'
        "<script>document.write('not rendered')</script>"
        "</main></body></html>"
    )

    result = WeasyPrintPdfRenderer().render(html, document_kind="daily")
    reader = PdfReader(BytesIO(result.pdf_bytes))
    page = reader.pages[0]
    extracted = page.extract_text()

    assert result.page_count == 1
    assert len(reader.pages) == 1
    assert float(page.mediabox.width) == pytest.approx(PAGE_WIDTH_MM * 72 / 25.4, abs=0.1)
    assert float(page.mediabox.height) < MAX_PAGE_HEIGHT_PT
    assert "Client A / 2026-01-01 / v1" in extracted
    assert "日本語の文章" in extracted
    assert "ページ 1 / 1" in extracted
    assert "Photo caption" in extracted
    assert "External link text" in extracted
    metadata = reader.metadata
    assert metadata is not None
    assert metadata.title == "業務日誌"
    assert metadata.author is None
    assert metadata.subject is None
    assert metadata.creator is None
    assert set(map(str, metadata.keys())) == {"/Producer", "/Title"}
    assert reader.root_object.get("/Names") is None
    assert reader.root_object.get("/OpenAction") is None
    assert page.get("/Annots") is None
    assert len(page.images) == 1
    embedded_font_names = _embedded_font_names(page)
    assert any(
        "+Noto-Sans-JP" in name and not name.endswith("-Bold") for name in embedded_font_names
    )
    assert any(name.endswith("Noto-Sans-JP-Bold") for name in embedded_font_names)
    assert CSP in html
    assert "@font-face" not in html
    assert "@page" not in html


def test_daily_long_text_is_split_without_loss_and_has_running_headers() -> None:
    html = (
        "<main><header class='pdf-page-header'>Client Long / 2026-03-31 / v9</header>"
        + _long_body()
        + "</main>"
    )
    result = _render(html)
    reader = PdfReader(BytesIO(result.pdf_bytes))
    page_texts = [page.extract_text() for page in reader.pages]
    document_text = "\n".join(page_texts)

    assert result.page_count == len(reader.pages)
    assert len(reader.pages) > 1
    assert all(float(page.mediabox.height) <= MAX_PAGE_HEIGHT_PT for page in reader.pages)
    assert "long-marker-0000" in document_text
    assert "long-marker-1199" in document_text
    assert document_text.count("long-marker-") == 1200
    for index, text in enumerate(page_texts, start=1):
        assert "Client Long / 2026-03-31 / v9" in text
        assert f"ページ {index} / {len(reader.pages)}" in text
        assert (CONTINUATION in text) is (index > 1)


def test_photo_near_page_break_is_kept_whole_on_the_next_page() -> None:
    html = (
        "<main><header class='pdf-page-header'>Client Photo / 2026-03-31 / v1</header>"
        + _long_body(700)
        + f'<figure class="photo"><img src="{_png_data_url(800, 800)}" alt="photo"></figure></main>'
    )
    html_type, css_type, response_type = weasy_renderer._load_weasyprint()
    document = WeasyPrintPdfRenderer()._render_daily(
        html,
        html_type,
        css_type,
        _create_url_fetcher(weasy_renderer.FONT_PATH.read_bytes(), response_type),
    )

    image_boxes = [
        (page_index, page, image_box)
        for page_index, page in enumerate(document.pages)
        for image_box in _element_boxes(page._page_box, "img")
    ]

    assert len(document.pages) > 1
    assert len(image_boxes) == 1
    page_index, page, image_box = image_boxes[0]
    assert page_index > 0
    assert image_box.position_x >= 0
    assert image_box.position_x + image_box.width <= page.width
    assert image_box.position_y >= 0
    assert image_box.position_y + image_box.height <= page.height


def test_monthly_pdf_uses_variable_day_heights_and_continues_long_days() -> None:
    html = (
        "<main>"
        '<article class="monthly-day">'
        '<header class="pdf-page-header">Client M / 2026-04-01 / v2</header>'
        "<h1>Day One</h1><p>Short content. 日本語</p></article>"
        '<article class="monthly-day">'
        '<header class="pdf-page-header">Client M / 2026-04-02 / v4</header>'
        "<h1>Day Two</h1>" + _long_body() + "</article></main>"
    )
    result = _render(html, "monthly")
    reader = PdfReader(BytesIO(result.pdf_bytes))
    page_texts = [page.extract_text() for page in reader.pages]

    assert result.page_count == 4
    assert len(reader.pages) == result.page_count
    assert float(reader.pages[0].mediabox.height) < float(reader.pages[1].mediabox.height)
    assert all(float(page.mediabox.height) <= MAX_PAGE_HEIGHT_PT for page in reader.pages)
    assert "Day One" in page_texts[0]
    assert "日本語" in page_texts[0]
    embedded_font_names = _embedded_font_names(reader.pages[0])
    assert any(
        "+Noto-Sans-JP" in name and not name.endswith("-Bold") for name in embedded_font_names
    )
    assert any(name.endswith("Noto-Sans-JP-Bold") for name in embedded_font_names)
    assert "Client M / 2026-04-01 / v2" in page_texts[0]
    assert "Day Two" in page_texts[1]
    for index, text in enumerate(page_texts, start=1):
        assert f"ページ {index} / 4" in text
    assert "Client M / 2026-04-02 / v4" in page_texts[1]
    assert "Client M / 2026-04-02 / v4" in page_texts[2]
    assert "Client M / 2026-04-02 / v4" in page_texts[3]
    assert CONTINUATION not in page_texts[0]
    assert CONTINUATION not in page_texts[1]
    assert CONTINUATION in page_texts[2]
    assert CONTINUATION in page_texts[3]
    assert "long-marker-0000" in "\n".join(page_texts)
    assert "long-marker-1199" in page_texts[-1]


def test_monthly_pdf_without_marked_days_is_rejected() -> None:
    with pytest.raises(PdfRenderError, match="月次 PDF に日誌がありません"):
        _render("<main><p>no daily sections</p></main>", "monthly")


def test_daily_pdf_without_main_is_rejected() -> None:
    with pytest.raises(PdfRenderError, match="本文領域を測定"):
        _render("<p>no main element</p>")


def test_page_dimensions_accept_limit_and_reject_invalid_or_oversized_pages() -> None:
    valid_width = PAGE_WIDTH_MM * 96 / 25.4
    _validate_page_dimensions([SimpleNamespace(width=valid_width, height=19_200)])

    with pytest.raises(PdfRenderError, match="ページがありません"):
        _validate_page_dimensions([])
    with pytest.raises(PdfRenderError, match="寸法を検査"):
        _validate_page_dimensions([SimpleNamespace(width=valid_width, height=float("nan"))])
    with pytest.raises(PdfRenderError, match="幅が 210mm"):
        _validate_page_dimensions([SimpleNamespace(width=700, height=100)])
    with pytest.raises(PdfRenderError, match="高さが 14400pt"):
        _validate_page_dimensions([SimpleNamespace(width=valid_width, height=19_201)])


def test_measured_height_rejects_non_positive_or_non_finite_content() -> None:
    for position_y, height in ((0, 0), (-1, 10), (float("nan"), 10), (1, float("inf"))):
        with pytest.raises(PdfRenderError, match="本文領域を測定"):
            _measured_page_height_mm(position_y, height)
