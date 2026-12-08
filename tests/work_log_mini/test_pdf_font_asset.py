from __future__ import annotations

import base64
import hashlib
from io import BytesIO
from pathlib import Path

from pypdf import PdfReader
from pypdf.generic import ArrayObject, DictionaryObject
from weasyprint import CSS, HTML
from weasyprint.text.fonts import FontConfiguration

FONT_DIRECTORY = (
    Path(__file__).resolve().parents[2] / "src" / "work_log_mini" / "pdf_render" / "fonts"
)
FONT_PATH = FONT_DIRECTORY / "NotoSansJP[wght].ttf"
FONT_SHA256 = "c2f3b4d463500a2ddcd3849cded1fceeb9fd6d1c32e6cbecd568453ba50fc68f"


def test_noto_sans_jp_font_matches_pinned_sha256() -> None:
    assert hashlib.sha256(FONT_PATH.read_bytes()).hexdigest() == FONT_SHA256


def test_weasyprint_embeds_regular_and_bold_font_subsets() -> None:
    font_uri = "data:font/ttf;base64," + base64.b64encode(FONT_PATH.read_bytes()).decode("ascii")
    font_config = FontConfiguration()
    stylesheet = CSS(
        string=f"""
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
            body {{ font-family: "Noto Sans JP"; font-size: 24pt; }}
            .bold {{ font-weight: 700; }}
        """,
        font_config=font_config,
    )
    pdf = HTML(string="<p>Regular 日本語 ABC</p><p class='bold'>Bold 日本語 ABC</p>").write_pdf(
        stylesheets=[stylesheet], font_config=font_config
    )
    assert pdf is not None

    reader = PdfReader(BytesIO(pdf))
    assert len(reader.pages) == 1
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
