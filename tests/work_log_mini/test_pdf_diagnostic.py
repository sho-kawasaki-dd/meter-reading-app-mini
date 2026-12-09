from __future__ import annotations

from io import BytesIO

import pytest
from pypdf import PdfReader

from work_log_mini.pdf_render import diagnostic
from work_log_mini.pdf_render.diagnostic import handle_pdf_diagnostic


def test_pdf_diagnostic_writes_a_fixed_sample_pdf(tmp_path) -> None:
    output = tmp_path / "diagnostic.pdf"

    assert handle_pdf_diagnostic(["--diagnose-pdf", str(output)]) == 0

    reader = PdfReader(BytesIO(output.read_bytes()))
    assert len(reader.pages) == 1
    assert "業務日誌 PDF 診断" in reader.pages[0].extract_text()
    assert not output.with_name("diagnostic.pdf.error.txt").exists()


def test_pdf_diagnostic_failure_writes_details_next_to_output(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class FailedRenderer:
        def render(self, *_args, **_kwargs):
            try:
                raise OSError("DLL がロードできません")
            except OSError as cause:
                raise RuntimeError("Pango DLL が見つかりません") from cause

    monkeypatch.setattr(diagnostic, "WeasyPrintPdfRenderer", FailedRenderer)
    output = tmp_path / "diagnostic.pdf"

    assert handle_pdf_diagnostic(["--diagnose-pdf", str(output)]) == 1

    error_file = output.with_name("diagnostic.pdf.error.txt")
    details = error_file.read_text(encoding="utf-8")
    assert "RuntimeError: Pango DLL が見つかりません" in details
    assert "OSError: DLL がロードできません" in details
    assert not output.exists()


def test_pdf_diagnostic_ignores_regular_arguments_and_rejects_missing_path(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert handle_pdf_diagnostic(["--help"]) is None
    assert handle_pdf_diagnostic(["--diagnose-pdf"]) == 2
    assert "使用方法" in capsys.readouterr().err
