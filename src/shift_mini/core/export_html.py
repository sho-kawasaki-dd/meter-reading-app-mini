from __future__ import annotations

import html

from shift_mini.core.export_contracts import ExportCell, ExportCellStyle, ExportDocument

PAGE_WIDTH_MM = 297
_PAGE_MARGIN_MM = 8
_NAME_COLUMN_MM = 20
_SUMMARY_COLUMN_MM = 10
_SUMMARY_HEADERS = (
    "就業時間",
    "就業日数",
    "公休数",
    "公出数",
    "有休数（日）",
    "希望充足率（％）",
)
_SUPPORT_HEADERS = ("日付", "時間帯", "人数", "派遣元", "氏名", "属性", "状態", "備考")


def build_export_html(document: ExportDocument) -> tuple[str, str]:
    available_width = PAGE_WIDTH_MM - 2 * _PAGE_MARGIN_MM
    day_count = len(document.day_headers)
    day_width = (
        (available_width - _NAME_COLUMN_MM - len(_SUMMARY_HEADERS) * _SUMMARY_COLUMN_MM) / day_count
        if day_count
        else 0
    )
    columns = [
        f'<col style="width:{_NAME_COLUMN_MM}mm">'
        + "".join(f'<col style="width:{day_width:.4f}mm">' for _ in document.day_headers)
        + "".join(f'<col style="width:{_SUMMARY_COLUMN_MM}mm">' for _ in _SUMMARY_HEADERS)
    ]
    column_group = "".join(columns)
    header_cells = "".join(
        f'<th scope="col">{_escape(header).replace(chr(10), "<br>")}</th>'
        for header in ("対象者", *document.day_headers, *_SUMMARY_HEADERS)
    )
    if document.roster_styles and len(document.roster_styles) != len(document.roster_rows):
        raise ValueError("シフト表のセル色と出力行数が一致しません。")
    roster_rows = "".join(
        _table_row(
            row,
            row_id=f"target-{index}",
            class_name="roster-row",
            styles=document.roster_styles[index] if document.roster_styles else None,
        )
        for index, row in enumerate(document.roster_rows)
    )
    staffing_rows = "".join(
        _table_row(
            (
                *row,
                *(
                    ""
                    for _ in range(1 + len(document.day_headers) + len(_SUMMARY_HEADERS) - len(row))
                ),
            ),
            row_id=f"staffing-{index}",
            class_name="staffing-row",
        )
        for index, row in enumerate(document.staffing_rows)
    )
    support_rows = (
        "".join(
            _table_row(row, row_id=f"support-{index}", class_name="support-row")
            for index, row in enumerate(document.support_rows)
        )
        if document.support_rows
        else '<tr><td colspan="8">受入応援枠はありません。</td></tr>'
    )
    support_headers = "".join(
        f'<th scope="col">{_escape(value)}</th>' for value in _SUPPORT_HEADERS
    )
    legend = (
        '<section class="legend-section"><h2>凡例</h2><div class="legend-items">'
        + "".join(
            '<div class="legend-item">'
            f'<span class="legend-abbreviation" style="{_style_attribute(item.style)}">'
            f"{_escape(item.abbreviation)}</span><span>{_escape(item.name)}</span></div>"
            for item in document.legend
        )
        + "</div></section>"
        if document.legend
        else ""
    )
    html_text = f"""<!doctype html>
<html lang="ja">
<head><meta charset="utf-8"><title>{_escape(document.title)}</title></head>
<body>
<header class="page-header">
  <div class="page-meta">
    <strong>{_escape(document.title)}</strong>
    <span>{_escape(document.target_month)}</span>
    <span>{_escape(_export_info(document))}</span>
  </div>
  <table class="page-day-header">
    <colgroup>{column_group}</colgroup>
    <thead><tr>{header_cells}</tr></thead>
  </table>
</header>
<main>
  <table class="shift-table">
    <colgroup>{column_group}</colgroup>
    <tbody>{roster_rows}{staffing_rows}</tbody>
  </table>
  {legend}
  <section class="support-section">
    <h2>受入応援</h2>
    <table class="support-table">
    <thead><tr>{support_headers}</tr></thead>
      <tbody>{support_rows}</tbody>
    </table>
  </section>
</main>
</body>
</html>"""
    stylesheet = f"""
        @page {{
            size: A4 landscape;
            margin: 31mm {_PAGE_MARGIN_MM}mm 10mm;
            @top-center {{ content: element(shift-page-header); }}
            @bottom-right {{
                content: "ページ " counter(page) " / " counter(pages);
                font-size: 7pt;
            }}
        }}
        html, body {{ margin: 0; }}
        body {{ font-family: "Noto Sans JP", "Yu Gothic", Meiryo, sans-serif; color: #17212b; }}
        .page-header {{
            position: running(shift-page-header);
            width: 100%;
        }}
        .page-meta {{
            display: flex;
            justify-content: space-between;
            gap: 4mm;
            font-size: 7pt;
            white-space: nowrap;
        }}
        .page-day-header {{ margin-top: 1.5mm; }}
        .page-day-header th {{ height: 13mm; font-size: 4.7pt; }}
        h2 {{ font-size: 9pt; margin: 5mm 0 2mm; break-after: avoid; }}
        table {{ border-collapse: collapse; width: 100%; table-layout: fixed; }}
        thead {{ display: table-header-group; }}
        th, td {{
            border: 0.25pt solid #708090;
            padding: 0.7mm 0.25mm;
            font-size: 5.2pt;
            line-height: 1.15;
            text-align: center;
            vertical-align: middle;
            overflow-wrap: anywhere;
        }}
        th {{ background: #e8eef5; font-weight: 700; }}
        .shift-table {{ page-break-inside: auto; }}
        .shift-table td:first-child, .shift-table th:first-child {{
            text-align: left;
            font-size: 6pt;
        }}
        .roster-row, .staffing-row, .support-row {{
            break-inside: avoid-page;
            page-break-inside: avoid;
        }}
        .staffing-row td:first-child {{ text-align: left; font-weight: 700; }}
        .legend-section {{
            break-inside: avoid-page;
            page-break-inside: avoid;
        }}
        .legend-items {{ display: flex; flex-wrap: wrap; gap: 2mm 4mm; }}
        .legend-item {{
            display: inline-flex;
            align-items: center;
            gap: 1mm;
            break-inside: avoid;
            page-break-inside: avoid;
            font-size: 7pt;
        }}
        .legend-abbreviation {{
            display: inline-block;
            min-width: 7mm;
            padding: 0.5mm 1mm;
            text-align: center;
        }}
        .support-section {{ break-before: auto; }}
        .support-table th, .support-table td {{ font-size: 7pt; }}
    """
    return html_text, stylesheet


def _table_row(
    values: tuple[ExportCell, ...],
    *,
    row_id: str,
    class_name: str,
    styles: tuple[ExportCellStyle | None, ...] | None = None,
) -> str:
    if styles is not None and len(styles) != len(values):
        raise ValueError("シフト表のセル色と出力列数が一致しません。")
    cells_list: list[str] = []
    for index, value in enumerate(values):
        style = styles[index] if styles is not None else None
        style_attribute = "" if style is None else f' style="{_style_attribute(style)}"'
        cells_list.append(f"<td{style_attribute}>{_escape(value)}</td>")
    cells = "".join(cells_list)
    return f'<tr id="{row_id}" class="{class_name}">{cells}</tr>'


def _style_attribute(style: ExportCellStyle) -> str:
    declarations: list[str] = []
    if style.fill_color.upper() != "#FFFFFF":
        declarations.append(f"background-color:{_escape(style.fill_color)}")
    declarations.append(f"color:{_escape(style.font_color)}")
    return ";".join(declarations)


def _export_info(document: ExportDocument) -> str:
    date_text = document.exported_at.strftime("%Y-%m-%d %H:%M")
    confirmed = f"確定日時 {document.confirmed_at} / " if document.confirmed_at else ""
    return f"{confirmed}出力 {date_text} / {document.exported_by_name}"


def _escape(value: ExportCell) -> str:
    return html.escape("" if value is None else str(value), quote=True)
