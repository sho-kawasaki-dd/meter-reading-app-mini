from __future__ import annotations

import sys
from io import BytesIO

import pytest
from pypdf import PdfReader

from work_log_mini.pdf_render import diagnostic
from work_log_mini.pdf_render.diagnostic import handle_pdf_diagnostic


def test_pdf_diagnostic_writes_fixed_daily_and_monthly_sample_pdfs(tmp_path) -> None:
    output = tmp_path / "diagnostic.pdf"
    stale_error = tmp_path / "diagnostic.pdf.error.txt"
    stale_error.write_text("前回の失敗", encoding="utf-8")

    assert handle_pdf_diagnostic(["--diagnose-pdf", str(output)]) == 0

    reader = PdfReader(BytesIO(output.read_bytes()))
    assert len(reader.pages) == 1
    assert "業務日誌 PDF 診断" in reader.pages[0].extract_text()
    monthly_output = tmp_path / "diagnostic-monthly.pdf"
    assert handle_pdf_diagnostic(["--diagnose-pdf", str(monthly_output), "--monthly"]) == 0
    monthly = PdfReader(BytesIO(monthly_output.read_bytes()))
    assert len(monthly.pages) == 2
    assert "2 日目" in monthly.pages[1].extract_text()
    assert not stale_error.exists()


def test_pdf_diagnostic_failure_writes_details_next_to_output(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class FailedRenderer:
        def render(self, *_args, document_kind: str, **_kwargs):
            if document_kind == "daily":
                return type("Result", (), {"pdf_bytes": b"%PDF-daily"})()
            try:
                raise OSError("DLL がロードできません")
            except OSError as cause:
                raise RuntimeError("Pango DLL が見つかりません") from cause

    monkeypatch.setattr(diagnostic, "WeasyPrintPdfRenderer", FailedRenderer)
    output = tmp_path / "diagnostic.pdf"
    output.write_bytes(b"%PDF-stale")

    assert handle_pdf_diagnostic(["--diagnose-pdf", str(output), "--monthly"]) == 1

    error_file = output.with_name("diagnostic.pdf.error.txt")
    details = error_file.read_text(encoding="utf-8")
    assert "RuntimeError: Pango DLL が見つかりません" in details
    assert "OSError: DLL がロードできません" in details
    assert "Traceback" in details
    assert output.read_bytes() == b"%PDF-stale"


def test_pdf_diagnostic_without_console_streams_does_not_raise(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class FailedRenderer:
        def render(self, *_args, **_kwargs):
            raise RuntimeError("PDF を生成できません")

    monkeypatch.setattr(diagnostic, "WeasyPrintPdfRenderer", FailedRenderer)
    monkeypatch.setattr(sys, "stderr", None)
    output = tmp_path / "failure.pdf"
    missing_directory = tmp_path / "missing" / "diagnostic.pdf"

    assert handle_pdf_diagnostic(["--diagnose-pdf"]) == 2
    assert handle_pdf_diagnostic(["--diagnose-pdf", str(output)]) == 1
    assert "PDF を生成できません" in (tmp_path / "failure.pdf.error.txt").read_text(
        encoding="utf-8"
    )
    assert handle_pdf_diagnostic(["--diagnose-pdf", str(missing_directory)]) == 1


def test_pdf_diagnostic_ignores_regular_arguments_and_rejects_missing_path(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert handle_pdf_diagnostic(["--help"]) is None
    assert handle_pdf_diagnostic(["--diagnose-pdf"]) == 2
    assert handle_pdf_diagnostic(["--diagnose-pdf", "output.pdf", "--invalid"]) == 2
    assert "使用方法" in capsys.readouterr().err
