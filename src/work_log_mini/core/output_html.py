from __future__ import annotations

import base64
import html
from collections.abc import Sequence
from datetime import datetime
from zoneinfo import ZoneInfo

from work_log_mini.core.errors import WorkLogError
from work_log_mini.core.journal_document import JournalDocument

_STYLE = """
* { box-sizing: border-box; }
body { margin: 0; color: #263445; font-family: "Noto Sans JP", "Yu Gothic", Meiryo, sans-serif; }
main { max-width: 186mm; margin: auto; }
h1, h2, h3 { break-after: avoid; break-inside: avoid; }
h1 { margin: 0 0 3mm; padding: 4mm 5mm; color: #fff; background: #20364d; font-size: 18pt; }
h2 { margin: 0 0 3mm; padding: 2mm 3mm; border-bottom: 1px solid currentColor; font-size: 13pt; }
h3 { margin: 0 0 1mm; font-size: 11pt; }
p { margin: .25em 0; white-space: pre-wrap; overflow-wrap: anywhere; }
table { width: 100%; border-collapse: collapse; table-layout: fixed; }
th, td {
    padding: 2mm; border: 1px solid #d5dee7; text-align: left;
    vertical-align: top; overflow-wrap: anywhere;
}
th { font-weight: 700; }
thead { display: table-header-group; }
tr.breakable-row { break-inside: auto; }
.document-meta { margin-bottom: 5mm; background: #f0f3f7; }
.document-meta th { width: 32mm; color: #46596c; background: #e4eaf0; }
.content-section {
    margin: 5mm 0; padding: 3mm; border: 1px solid #d5dee7;
    border-left-width: 2mm; border-radius: 2mm;
}
.fields-section { border-left-color: #3478b8; background: #f8fbff; }
.fields-section h2 { color: #245f97; background: #eaf3fc; }
.incidents-section { border-left-color: #d1842f; background: #fffaf3; }
.incidents-section h2 { color: #995b18; background: #fff0dc; }
.meters-section { border-left-color: #32816f; background: #f6fbf9; }
.meters-section h2 { color: #246653; background: #e8f4ef; }
.weather-section { border-left-color: #3296ae; background: #f5fbfd; }
.weather-section h2 { color: #24738a; background: #e6f5f9; }
.fields-table th, .meter-table th { background: #edf4fb; }
.weather-table th { background: #e9f7fa; }
.striped tbody tr:nth-child(even) { background: #f3f6f8; }
.field-name { font-weight: 700; }
.field-type { display: block; color: #647487; font-size: 9pt; font-weight: 400; }
.empty-state {
    margin: 0; padding: 3mm; border: 1px dashed #b6c3cf; color: #617184;
    background: #f4f6f8; text-align: center;
}
.incident-card { margin: 3mm 0; border: 1px solid #e4c69f; border-radius: 2mm; background: #fff; }
.incident-meta {
    padding: 2mm 3mm; border-bottom: 1px solid #ead8c1; background: #fff2df;
    break-inside: avoid;
}
.incident-period { font-weight: 700; }
.continuation-badge {
    display: inline-block; margin-right: 1mm; padding: .5mm 2mm; border-radius: 10mm;
    color: #825016; background: #f6d8ad; font-size: 9pt;
}
.incident-staff { color: #5c6671; font-size: 9pt; }
.incident-content { padding: 3mm; }
.photos {
    columns: 2; column-gap: 4mm; padding: 3mm; border-top: 1px solid #e4c69f;
    background: #fffaf3;
}
.photo-card {
    width: 80mm; margin: 0 0 4mm; padding: 2mm; border: 1px solid #e5d7c6;
    background: #fff; break-inside: avoid;
}
.photo-card img {
    display: block; max-width: 80mm; max-height: 120mm; width: auto; height: auto;
    margin: auto;
}
.photo-card figcaption {
    margin-top: 2mm; padding: 1mm; border: 1px solid #eee2d3;
    white-space: pre-wrap; overflow-wrap: anywhere;
}
.source-notes { padding: 2mm 3mm; border: 1px solid #d8dde2; background: #f2f4f6; }
.source-notes p { margin: 1mm 0; }
@media screen {
    .pdf-page-header { display: none; }
    body { padding: 24px; background: #e9eef3; }
    main {
        max-width: 1100px; padding: 32px; border-radius: 8px; background: #fff;
        box-shadow: 0 3px 18px #20364d1a;
    }
    .content-section { padding: 16px; }
}
"""


def _escape(value: str) -> str:
    return html.escape(value, quote=True)


def render_journal_html(
    documents: Sequence[JournalDocument],
    *,
    document_kind: str,
    exported_at: datetime,
    exported_by_name: str,
    timezone: ZoneInfo,
) -> str:
    if not documents or document_kind not in {"daily", "monthly"}:
        raise WorkLogError("出力する日誌または出力形式が不正です。")
    if document_kind == "daily" and len(documents) != 1:
        raise WorkLogError("日次出力には日誌を 1 件指定してください。")
    if document_kind == "monthly" and len(documents) > 31:
        raise WorkLogError("月次出力の日誌は 31 件以下にしてください。")
    if exported_at.utcoffset() is None:
        raise WorkLogError("出力日時にタイムゾーンがありません。")
    local_exported_at = exported_at.astimezone(timezone).strftime("%Y-%m-%d %H:%M:%S")
    content = "".join(
        _render_day(
            document, local_exported_at, exported_by_name, monthly=document_kind == "monthly"
        )
        for document in documents
    )
    return (
        '<!doctype html><html lang="ja"><head><meta charset="utf-8">'
        '<meta http-equiv="Content-Security-Policy" '
        "content=\"default-src 'none'; img-src data:; style-src 'unsafe-inline'\">"
        f"<title>業務日誌</title><style>{_STYLE}</style></head><body>"
        f"<main>{content}</main></body></html>"
    )


def _render_day(
    document: JournalDocument, exported_at: str, exported_by_name: str, *, monthly: bool
) -> str:
    name = _escape(document.client_name)
    date_text = document.business_date.isoformat()
    header = f"{name} / {date_text} / v{document.revision}"
    parts = [
        f'<header class="pdf-page-header">{header}</header>',
        "<h1>業務日誌</h1>",
        '<table class="document-meta"><tbody>',
        f"<tr><th>クライアント</th><td>{name}</td></tr>",
        f"<tr><th>業務日</th><td>{date_text}</td></tr>",
        f"<tr><th>版</th><td>{document.revision}</td></tr>",
        "<tr><th>最終変更</th><td>"
        f"{_escape(document.updated_at)} / {_escape(document.updated_by_name)}</td></tr>",
        f"<tr><th>出力</th><td>{_escape(exported_at)} / {_escape(exported_by_name)}</td></tr>",
        "</tbody></table>",
        '<section class="content-section fields-section"><h2>記入欄</h2>',
    ]
    if document.fields:
        parts.extend(
            [
                '<table class="fields-table"><thead><tr><th>項目</th>'
                "<th>値</th><th>備考</th></tr></thead><tbody>"
            ]
        )
        input_type_names = {"time": "時刻", "text": "テキスト", "number": "数値"}
        for field in document.fields:
            input_type = input_type_names.get(field.input_type, field.input_type)
            parts.append(
                '<tr class="breakable-row">'
                f'<th scope="row"><span class="field-name">{_escape(field.label)}</span>'
                f'<span class="field-type">{_escape(input_type)}</span></th>'
                f"<td>{_escape(field.value)}</td><td>{_escape(field.note)}</td></tr>"
            )
        parts.append("</tbody></table>")
    else:
        parts.append('<p class="empty-state">（該当なし）</p>')
    parts.append(
        '</section><section class="content-section incidents-section"><h2>個別対応事項</h2>'
    )
    if not document.incidents:
        parts.append('<p class="empty-state">（該当なし）</p>')
    for incident in document.incidents:
        parts.append(
            '<section class="incident-card"><div class="incident-meta">'
            f'<p class="incident-period">{_escape(incident.period)}</p>'
        )
        if incident.continuation:
            parts.append(
                f'<p><span class="continuation-badge">{_escape(incident.continuation)}</span></p>'
            )
        parts.append(
            f'<p class="incident-staff">担当者: {_escape("、".join(incident.staff_names))}</p>'
            f'</div><div class="incident-content"><p>{_escape(incident.content)}</p></div>'
        )
        for index in range(0, len(incident.photos), 2):
            parts.append('<div class="photos">')
            for photo in incident.photos[index : index + 2]:
                encoded = base64.b64encode(photo.image_data).decode("ascii")
                parts.append(
                    f'<figure class="photo-card"><img src="data:image/jpeg;base64,{encoded}" '
                    'alt="提出写真">'
                    f"<figcaption>{_escape(photo.description)}</figcaption></figure>"
                )
            parts.append("</div>")
        parts.append("</section>")
    parts.append('</section><section class="content-section meters-section"><h2>検針データ</h2>')
    if document.meter_items:
        parts.append(
            '<table class="meter-table striped"><thead><tr><th>項目</th>'
            "<th>値の種類</th><th>結果・状態</th></tr></thead><tbody>"
        )
        for item in document.meter_items:
            parts.append(
                f'<tr><th scope="row">{_escape(item.label)}</th>'
                f"<td>{_escape(item.value_kind)}</td><td>{_escape(item.value)}</td></tr>"
            )
        parts.append("</tbody></table>")
    else:
        parts.append('<p class="empty-state">（該当なし）</p>')
    parts.append('</section><section class="content-section weather-section"><h2>天気</h2>')
    if document.weather_items:
        parts.append(
            '<table class="weather-table striped"><thead><tr>'
            "<th>観測項目</th><th>値・状態</th></tr></thead><tbody>"
        )
        for item in document.weather_items:
            parts.append(
                f'<tr><th scope="row">{_escape(item.label)}</th><td>{_escape(item.value)}</td></tr>'
            )
        parts.append("</tbody></table>")
    else:
        parts.append('<p class="empty-state">（該当なし）</p>')
    parts.append("</section>")
    if document.shift_roster is not None:
        parts.append(
            '<section class="content-section shift-section"><h2>勤務者 (シフト)</h2>'
            f"<p>{_escape(document.shift_roster)}</p></section>"
        )
    if document.weather_legend or document.weather_sources:
        parts.append('<section class="content-section source-notes"><h2>出典・注記</h2>')
    for legend in document.weather_legend:
        parts.append(f"<p>{_escape(legend)}</p>")
    if document.weather_sources:
        parts.append("<p>出典: 気象庁ホームページ『過去の気象データ検索』</p>")
        for source in document.weather_sources:
            parts.append(f"<p>{_escape(source.station_name)}: {_escape(source.url)}</p>")
        parts.append("<p>品質記号の説明・単位を付けるなど加工して作成</p>")
    if document.weather_legend or document.weather_sources:
        parts.append("</section>")
    body = "".join(parts)
    return f'<article class="monthly-day">{body}</article>' if monthly else body
