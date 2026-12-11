from __future__ import annotations

import sys
import traceback
from collections.abc import Sequence
from pathlib import Path

from work_log_mini.pdf_render.weasy_renderer import WeasyPrintPdfRenderer

_PDF_DIAGNOSTIC_OPTION = "--diagnose-pdf"
_DIAGNOSTIC_DAILY_HTML = """<!doctype html>
<html lang="ja">
<head><meta charset="utf-8"><title>業務日誌 PDF 診断</title></head>
<body>
<main>
  <h1>業務日誌 PDF 診断</h1>
  <p>架空の固定データです。日本語フォントと PDF 組版の動作を確認します。</p>
</main>
</body>
</html>
"""
_DIAGNOSTIC_MONTHLY_HTML = """<!doctype html>
<html lang="ja">
<head><meta charset="utf-8"><title>業務日誌 月次 PDF 診断</title></head>
<body>
<main>
  <article class="monthly-day">
    <h1>業務日誌 月次 PDF 診断 (1 日目)</h1>
    <p>架空の固定データです。日ごとの改ページと日本語フォントを確認します。</p>
  </article>
  <article class="monthly-day">
    <h1>業務日誌 月次 PDF 診断 (2 日目)</h1>
    <p>架空の固定データです。2 日目は新しいページから始まります。</p>
  </article>
</main>
</body>
</html>
"""


def _write_stderr(text: str) -> None:
    # console=False の exe では sys.stderr が None になる。
    stream = sys.stderr
    if stream is not None:
        stream.write(text)


def handle_pdf_diagnostic(arguments: Sequence[str]) -> int | None:
    if not arguments or arguments[0] != _PDF_DIAGNOSTIC_OPTION:
        return None
    if (
        len(arguments) not in (2, 3)
        or not arguments[1]
        or (len(arguments) == 3 and arguments[2] != "--monthly")
    ):
        _write_stderr(f"使用方法: {_PDF_DIAGNOSTIC_OPTION} <PDF 出力先> [--monthly]\n")
        return 2

    output_path = Path(arguments[1])
    error_path = output_path.with_name(f"{output_path.name}.error.txt")
    try:
        error_path.unlink(missing_ok=True)
        monthly = len(arguments) == 3
        result = WeasyPrintPdfRenderer().render(
            _DIAGNOSTIC_MONTHLY_HTML if monthly else _DIAGNOSTIC_DAILY_HTML,
            document_kind="monthly" if monthly else "daily",
        )
        output_path.write_bytes(result.pdf_bytes)
    except Exception as error:
        detail = f"PDF 診断に失敗しました: {type(error).__name__}: {error}"
        cause = error.__cause__
        while cause is not None:
            detail += f"\n原因: {type(cause).__name__}: {cause}"
            cause = cause.__cause__
        detail += "\n\n詳細:\n" + "".join(traceback.format_exception(error))
        try:
            error_path.write_text(detail, encoding="utf-8")
        except OSError as write_error:
            _write_stderr(f"{detail}\n診断エラーを保存できません: {write_error}\n")
        return 1
    return 0
