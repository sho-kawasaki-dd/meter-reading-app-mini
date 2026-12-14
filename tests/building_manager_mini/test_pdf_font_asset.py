from __future__ import annotations

import hashlib
from io import BytesIO

from pypdf import PdfReader
from pypdf.generic import ArrayObject, DictionaryObject

from building_manager_mini.pdf_render.weasy_renderer import (
    FONT_PATH,
    WeasyPrintRenderer,
)

FONT_SHA256 = "c2f3b4d463500a2ddcd3849cded1fceeb9fd6d1c32e6cbecd568453ba50fc68f"


def test_noto_sans_jp_font_matches_pinned_sha256() -> None:
    assert hashlib.sha256(FONT_PATH.read_bytes()).hexdigest() == FONT_SHA256


def test_weasyprint_embeds_regular_and_bold_font_subsets() -> None:
    renderer = WeasyPrintRenderer()
    document = renderer.render_layout(
        "<p>Regular 日本語 ABC</p><p class='bold'>Bold 日本語 ABC</p>",
        """
            @page { size: 210mm 297mm; }
            body { font-family: "Noto Sans JP"; font-size: 24pt; }
            .bold { font-weight: 700; }
        """,
    )
    pdf, page_count = renderer.write_pdf(
        document,
        title="font test",
        expected_width_mm=210,
        max_height_pt=1_000,
    )

    reader = PdfReader(BytesIO(pdf))
    assert page_count == 1
    assert len(reader.pages) == page_count
    assert len(pdf) < 1_000_000
    assert "Regular 日本語 ABC" in reader.pages[0].extract_text()
    assert "Bold 日本語 ABC" in reader.pages[0].extract_text()

    resource_reference = reader.pages[0].get("/Resources")
    assert resource_reference is not None
    resources = resource_reference.get_object()
    assert isinstance(resources, DictionaryObject)
    font_resources_reference = resources.get("/Font")
    assert font_resources_reference is not None
    font_resources = font_resources_reference.get_object()
    assert isinstance(font_resources, DictionaryObject)

    embedded_font_names: set[str] = set()
    for reference in font_resources.values():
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
        if not isinstance(descriptor, DictionaryObject):
            continue
        if descriptor.get("/FontFile2") or descriptor.get("/FontFile3"):
            embedded_font_names.add(str(descendant.get("/BaseFont")))

    assert any(
        "Noto-Sans-JP" in name and not name.endswith("-Bold") for name in embedded_font_names
    )
    assert any(name.endswith("Noto-Sans-JP-Bold") for name in embedded_font_names)
