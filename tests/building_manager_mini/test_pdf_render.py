from __future__ import annotations

import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from weasyprint.urls import URLFetcherResponse

from building_manager_mini.pdf_render import weasy_renderer
from building_manager_mini.pdf_render.weasy_renderer import (
    FONT_RESOURCE_URI,
    PdfRenderBackendError,
    WeasyPrintRenderer,
    create_url_fetcher,
    set_minimal_metadata,
    validate_page_dimensions,
)


@dataclass
class _Page:
    width: float
    height: float
    links: list[Any] = field(default_factory=list)


@dataclass
class _Metadata:
    title: str | None = None
    authors: list[str] = field(default_factory=lambda: ["old"])
    description: str | None = "old"
    keywords: list[str] = field(default_factory=lambda: ["old"])
    generator: str | None = "old"
    created: datetime | None = datetime(2026, 1, 1)
    modified: datetime | None = datetime(2026, 1, 1)
    attachments: list[Any] = field(default_factory=lambda: [object()])
    lang: str | None = "ja"
    custom: dict[str, Any] = field(default_factory=lambda: {"old": "value"})
    xmp_metadata: list[Any] = field(default_factory=lambda: [object()])


@dataclass
class _Document:
    pages: tuple[_Page, ...]
    metadata: _Metadata
    pdf_bytes: bytes | None = b"pdf"

    def write_pdf(self) -> bytes | None:
        return self.pdf_bytes


def test_missing_weasyprint_is_reported_as_backend_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "weasyprint", None)
    with pytest.raises(PdfRenderBackendError, match="PDF 出力の実行環境がありません"):
        WeasyPrintRenderer()


def test_frozen_windows_adds_bundle_directory_for_native_dlls(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    directory_handle = object()
    added_directories: list[str] = []
    monkeypatch.setattr(weasy_renderer, "_frozen_dll_directory_handle", None)
    monkeypatch.setattr(weasy_renderer.sys, "platform", "win32")
    monkeypatch.setattr(weasy_renderer.sys, "frozen", True, raising=False)
    monkeypatch.setattr(weasy_renderer.sys, "_MEIPASS", str(tmp_path), raising=False)
    monkeypatch.setattr(
        weasy_renderer.os,
        "add_dll_directory",
        lambda directory: added_directories.append(directory) or directory_handle,
        raising=False,
    )

    weasy_renderer._add_frozen_dll_directory()
    weasy_renderer._add_frozen_dll_directory()

    assert added_directories == [str(tmp_path)]
    assert weasy_renderer._frozen_dll_directory_handle is directory_handle


@pytest.mark.parametrize("bundle_directory", [None, 123])
def test_frozen_windows_ignores_invalid_bundle_directory(
    monkeypatch: pytest.MonkeyPatch, bundle_directory: object
) -> None:
    added_directories: list[str] = []
    monkeypatch.setattr(weasy_renderer, "_frozen_dll_directory_handle", None)
    monkeypatch.setattr(weasy_renderer.sys, "platform", "win32")
    monkeypatch.setattr(weasy_renderer.sys, "frozen", True, raising=False)
    monkeypatch.setattr(weasy_renderer.sys, "_MEIPASS", bundle_directory, raising=False)
    monkeypatch.setattr(
        weasy_renderer.os,
        "add_dll_directory",
        lambda directory: added_directories.append(directory),
        raising=False,
    )

    weasy_renderer._add_frozen_dll_directory()

    assert added_directories == []
    assert weasy_renderer._frozen_dll_directory_handle is None


def test_importing_pdf_package_does_not_load_weasyprint() -> None:
    source_directory = Path(__file__).resolve().parents[2] / "src"
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys; "
                "sys.path.insert(0, sys.argv[1]); "
                "import building_manager_mini.pdf_render; "
                "assert 'weasyprint' not in sys.modules"
            ),
            str(source_directory),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def test_missing_bundled_font_is_reported_as_backend_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    monkeypatch.setattr(weasy_renderer, "FONT_PATH", tmp_path / "missing.ttf")
    with pytest.raises(PdfRenderBackendError, match="PDF 出力用フォント"):
        WeasyPrintRenderer()


def test_url_fetcher_allows_data_and_only_the_common_font() -> None:
    fetcher = create_url_fetcher(b"font bytes", URLFetcherResponse)
    font = fetcher(FONT_RESOURCE_URI)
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
        with pytest.raises(PdfRenderBackendError, match="許可されていない"):
            fetcher(url)

    for url in (
        "data:image/png;base64,!",
        "data:image/png;base64",
        "data:image/png;base64;charset=utf-8,YWJj",
    ):
        with pytest.raises(PdfRenderBackendError, match="data URL"):
            fetcher(url)


def test_page_dimensions_use_caller_supplied_limits() -> None:
    valid_width = 210 * 96 / 25.4
    valid_page = _Page(width=valid_width, height=19_200)
    validate_page_dimensions(
        [valid_page],
        expected_width_mm=210,
        max_height_pt=14_400,
    )

    with pytest.raises(PdfRenderBackendError, match="ページがありません"):
        validate_page_dimensions([], expected_width_mm=210, max_height_pt=14_400)
    with pytest.raises(PdfRenderBackendError, match="寸法を検査"):
        validate_page_dimensions(
            [_Page(width=valid_width, height=float("nan"))],
            expected_width_mm=210,
            max_height_pt=14_400,
        )
    with pytest.raises(PdfRenderBackendError, match="指定した幅"):
        validate_page_dimensions(
            [_Page(width=700, height=100)],
            expected_width_mm=210,
            max_height_pt=14_400,
        )
    with pytest.raises(PdfRenderBackendError, match="指定した上限"):
        validate_page_dimensions(
            [_Page(width=valid_width, height=19_201)],
            expected_width_mm=210,
            max_height_pt=14_400,
        )
    with pytest.raises(PdfRenderBackendError, match="寸法条件"):
        validate_page_dimensions(
            [valid_page],
            expected_width_mm=float("inf"),
            max_height_pt=14_400,
        )


def test_metadata_title_is_supplied_by_the_caller() -> None:
    metadata = _Metadata()
    set_minimal_metadata(_Document(pages=(), metadata=metadata), title="共通 PDF")

    assert metadata.title == "共通 PDF"
    assert metadata.authors == []
    assert metadata.description is None
    assert metadata.keywords == []
    assert metadata.generator is None
    assert metadata.created is None
    assert metadata.modified is None
    assert metadata.attachments == []
    assert metadata.lang is None
    assert metadata.custom == {}
    assert metadata.xmp_metadata == []


def test_render_layout_reports_backend_io_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    renderer = WeasyPrintRenderer()

    def fail_css(**kwargs: object) -> None:
        raise OSError("CSS backend unavailable")

    monkeypatch.setattr(renderer, "_css_type", fail_css)
    with pytest.raises(PdfRenderBackendError, match="PDF 出力の実行環境がありません"):
        renderer.render_layout("<main>content</main>", "")


def test_write_pdf_reports_backend_errors_and_invalid_results(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    renderer = WeasyPrintRenderer()
    page = _Page(width=210 * 96 / 25.4, height=100)
    document = _Document(pages=(page,), metadata=_Metadata())

    def fail_write() -> bytes:
        raise OSError("PDF backend unavailable")

    monkeypatch.setattr(document, "write_pdf", fail_write)
    with pytest.raises(PdfRenderBackendError, match="PDF 出力の実行環境がありません"):
        renderer.write_pdf(
            document,
            title="共通 PDF",
            expected_width_mm=210,
            max_height_pt=1_000,
        )

    invalid_document = _Document(pages=(page,), metadata=_Metadata(), pdf_bytes=None)
    with pytest.raises(PdfRenderBackendError, match="PDF を生成できません"):
        renderer.write_pdf(
            invalid_document,
            title="共通 PDF",
            expected_width_mm=210,
            max_height_pt=1_000,
        )
