from __future__ import annotations

import csv
import io
from decimal import Decimal

from shift_mini.core.export_contracts import ExportCell, ExportDocument

_FORMULA_PREFIXES = frozenset({"=", "+", "-", "@", "\t", "\r"})
_ROSTER_SUMMARY_HEADERS = (
    "就業時間",
    "就業日数",
    "公休数",
    "公出数",
    "有休数（日）",
    "希望充足率（％）",
)


def render_csv(document: ExportDocument) -> bytes:
    output = io.StringIO(newline="")
    writer = csv.writer(output, lineterminator="\r\n")
    writer.writerow((document.title,))
    writer.writerow(("対象月", document.target_month))
    writer.writerow(
        (
            "版",
            "案" if document.version is None else document.version,
            "確定日時",
            document.confirmed_at or "",
        )
    )
    writer.writerow(("出力日時", _datetime_text(document)))
    writer.writerow(("出力者", document.exported_by_name))
    writer.writerow(())
    writer.writerow(("対象者", *document.day_headers, *_ROSTER_SUMMARY_HEADERS))
    for row in document.roster_rows:
        writer.writerow(_csv_row(row))
    writer.writerow(())
    width = 1 + len(document.day_headers) + len(_ROSTER_SUMMARY_HEADERS)
    for row in document.staffing_rows:
        writer.writerow(_csv_row((*row, *("" for _ in range(width - len(row))))))
    return output.getvalue().encode("utf-8-sig")


def _csv_row(values: tuple[ExportCell, ...]) -> tuple[str | int, ...]:
    return tuple(_csv_cell(value) for value in values)


def _csv_cell(value: ExportCell) -> str | int:
    if value is None:
        return ""
    if isinstance(value, Decimal):
        rendered = format(value.normalize(), "f")
    elif isinstance(value, int):
        return value
    else:
        rendered = value
    if rendered and rendered[0] in _FORMULA_PREFIXES:
        return f"'{rendered}"
    return rendered


def _datetime_text(document: ExportDocument) -> str:
    return document.exported_at.strftime("%Y-%m-%d %H:%M")
