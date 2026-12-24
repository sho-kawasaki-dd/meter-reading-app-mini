from __future__ import annotations

from copy import copy
from decimal import Decimal
from io import BytesIO
from typing import TYPE_CHECKING, cast

from shift_mini.core.export_contracts import ExportCell, ExportCellStyle, ExportDocument

if TYPE_CHECKING:
    from openpyxl.cell.cell import Cell
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.worksheet.worksheet import Worksheet

_FORMULA_PREFIXES = frozenset({"=", "+", "-", "@", "\t", "\r"})
_ROSTER_SUMMARY_HEADERS = (
    "就業時間",
    "就業日数",
    "公休数",
    "公出数",
    "有休数（日）",
    "希望充足率（％）",
)
_DETAIL_HEADERS = (
    "日付",
    "開始時刻",
    "対象",
    "基準必要",
    "基準上限",
    "確定応援",
    "未確定応援",
    "中止応援",
    "自現場必要",
    "配置",
    "不足",
    "過剰",
)
_SUPPORT_HEADERS = ("日付", "時間帯", "人数", "派遣元", "氏名", "属性", "状態", "備考")


def render_xlsx(document: ExportDocument) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    workbook = Workbook()
    roster = workbook.create_sheet("シフト表", 0)
    workbook.remove(workbook.worksheets[-1])
    _write_heading(roster, document)
    headers = ("対象者", *document.day_headers, *_ROSTER_SUMMARY_HEADERS)
    header_row = 7
    _write_row(roster, header_row, headers)
    for row_number, values in enumerate(document.roster_rows, header_row + 1):
        _write_row(roster, row_number, values)
    summary_start = header_row + len(document.roster_rows) + 2
    for row_number, values in enumerate(document.staffing_rows, summary_start):
        _write_row(roster, row_number, (*values, *("" for _ in range(len(headers) - len(values)))))
    if document.roster_styles and len(document.roster_styles) != len(document.roster_rows):
        raise ValueError("シフト表のセル色と出力行数が一致しません。")
    for row_index, styles in enumerate(document.roster_styles):
        values = document.roster_rows[row_index]
        if len(styles) != len(values):
            raise ValueError("シフト表のセル色と出力列数が一致しません。")
        for column, style in enumerate(styles, 1):
            if style is not None:
                _apply_cell_style(
                    cast("Cell", roster.cell(header_row + row_index + 1, column)),
                    style,
                    PatternFill,
                )
    if document.legend:
        legend_start = summary_start + len(document.staffing_rows) + 1
        _write_row(roster, legend_start, ("凡例",))
        for row_number, entry in enumerate(document.legend, legend_start + 1):
            _write_row(roster, row_number, (entry.name, entry.abbreviation))
            _apply_cell_style(cast("Cell", roster.cell(row_number, 2)), entry.style, PatternFill)
    roster.freeze_panes = f"B{header_row + 1}"
    roster.column_dimensions["A"].width = 18
    for column in range(2, len(headers) + 1):
        roster.column_dimensions[get_column_letter(column)].width = 10
    roster.row_dimensions[header_row].height = 48
    _style_header(roster, header_row, len(headers), Font, PatternFill, Alignment)

    detail = workbook.create_sheet("充足詳細")
    _write_row(detail, 1, _DETAIL_HEADERS)
    for row_number, values in enumerate(document.detail_rows, 2):
        _write_row(detail, row_number, values)
    detail.freeze_panes = "A2"
    _style_header(detail, 1, len(_DETAIL_HEADERS), Font, PatternFill, Alignment)

    support = workbook.create_sheet("受入応援")
    _write_row(support, 1, _SUPPORT_HEADERS)
    for row_number, values in enumerate(document.support_rows, 2):
        _write_row(support, row_number, values)
    support.freeze_panes = "A2"
    _style_header(support, 1, len(_SUPPORT_HEADERS), Font, PatternFill, Alignment)

    info = workbook.create_sheet("出力情報")
    info_rows: tuple[tuple[ExportCell, ...], ...] = (
        ("対象月", document.target_month),
        ("種類", "確定版" if document.export_kind == "confirmed" else document.title),
        ("版", "" if document.version is None else document.version),
        ("確定日時", document.confirmed_at or ""),
        ("出力日時", document.exported_at.strftime("%Y-%m-%d %H:%M")),
        ("出力者", document.exported_by_name),
        ("写しの SHA-256", document.snapshot_sha256),
        ("内容ハッシュ", document.content_sha256),
        ("注意", "労働基準法の警告は法的適合を保証しません。"),
        ("数式の扱い", "危険な先頭文字の文字列セルは文字列として保存しています。"),
    )
    for row_number, values in enumerate(info_rows, 1):
        _write_row(info, row_number, values)
    info.column_dimensions["A"].width = 24
    info.column_dimensions["B"].width = 72
    buffer = BytesIO()
    workbook.save(buffer)
    result = buffer.getvalue()
    workbook.close()
    return result


def _write_heading(worksheet: Worksheet, document: ExportDocument) -> None:
    rows: tuple[tuple[ExportCell, ...], ...] = (
        (document.title,),
        ("対象月", document.target_month),
        ("版", "案" if document.version is None else document.version),
        ("確定日時", document.confirmed_at or ""),
        ("出力日時", document.exported_at.strftime("%Y-%m-%d %H:%M")),
        ("出力者", document.exported_by_name),
    )
    for row_number, values in enumerate(rows, 1):
        _write_row(worksheet, row_number, values)


def _write_row(worksheet: Worksheet, row_number: int, values: tuple[ExportCell, ...]) -> None:
    for column, value in enumerate(values, 1):
        cell = cast("Cell", worksheet.cell(row_number, column))
        if value is None:
            cell.value = None
        elif isinstance(value, (int, Decimal)):
            cell.value = value
        else:
            cell.value = value
            cell.data_type = "s"
            if value and value[0] in _FORMULA_PREFIXES:
                cell.quotePrefix = True


def _apply_cell_style(
    cell: Cell,
    style: ExportCellStyle,
    fill_type: type[PatternFill],
) -> None:
    if style.fill_color.upper() != "#FFFFFF":
        cell.fill = fill_type(fill_type="solid", fgColor=f"FF{style.fill_color[1:]}")
    font = cast("Font", copy(cell.font))
    font.color = f"FF{style.font_color[1:]}"
    cell.font = font


def _style_header(
    worksheet: Worksheet,
    row_number: int,
    column_count: int,
    font_type: type[Font],
    fill_type: type[PatternFill],
    alignment_type: type[Alignment],
) -> None:
    for column in range(1, column_count + 1):
        cell = cast("Cell", worksheet.cell(row_number, column))
        cell.font = font_type(bold=True, color="FFFFFF")
        cell.fill = fill_type(fill_type="solid", fgColor="4472C4")
        cell.alignment = alignment_type(horizontal="center", vertical="center", wrap_text=True)
