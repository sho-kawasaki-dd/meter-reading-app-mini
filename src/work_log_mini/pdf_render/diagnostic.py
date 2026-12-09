from __future__ import annotations

import sys
from collections.abc import Sequence
from pathlib import Path

from work_log_mini.pdf_render.weasy_renderer import WeasyPrintPdfRenderer

_PDF_DIAGNOSTIC_OPTION = "--diagnose-pdf"
_DIAGNOSTIC_HTML = """<!doctype html>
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


def handle_pdf_diagnostic(arguments: Sequence[str]) -> int | None:
    if not arguments or arguments[0] != _PDF_DIAGNOSTIC_OPTION:
        return None
    if len(arguments) != 2 or not arguments[1]:
        sys.stderr.write(f"使用方法: {_PDF_DIAGNOSTIC_OPTION} <PDF 出力先>\n")
        return 2

    output_path = Path(arguments[1])
    error_path = output_path.with_name(f"{output_path.name}.error.txt")
    try:
        result = WeasyPrintPdfRenderer().render(_DIAGNOSTIC_HTML, document_kind="daily")
        output_path.write_bytes(result.pdf_bytes)
    except Exception as error:
        detail = f"PDF 診断に失敗しました: {type(error).__name__}: {error}"
        cause = error.__cause__
        while cause is not None:
            detail += f"\n原因: {type(cause).__name__}: {cause}"
            cause = cause.__cause__
        try:
            error_path.write_text(detail + "\n", encoding="utf-8")
        except OSError as write_error:
            sys.stderr.write(f"{detail}\n診断エラーを保存できません: {write_error}\n")
        return 1
    return 0
