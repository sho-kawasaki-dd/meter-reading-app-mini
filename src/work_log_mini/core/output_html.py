from __future__ import annotations

import base64
import html
from collections.abc import Sequence
from datetime import datetime
from zoneinfo import ZoneInfo

from work_log_mini.core.errors import WorkLogError
from work_log_mini.core.journal_document import DocumentItem, JournalDocument

_STYLE = """
body { font-family: "Noto Sans JP", "Yu Gothic", Meiryo, sans-serif; color: #222; }
main { max-width: 186mm; margin: auto; }
h1 { font-size: 18pt; } h2 { font-size: 13pt; margin-top: 1em; }
h3 { font-size: 11pt; margin-bottom: .2em; }
h1, h2, h3 { break-after: avoid; break-inside: avoid; }
p { margin: .25em 0; white-space: pre-wrap; overflow-wrap: anywhere; }
.item { margin: .5em 0; }
.photos { columns: 2; column-gap: 4mm; }
.photo-card { width: 80mm; margin: 0 0 4mm; break-inside: avoid; }
.photo-card img { max-width: 80mm; max-height: 120mm; width: auto; height: auto; }
.photo-card figcaption { white-space: pre-wrap; overflow-wrap: anywhere; }
@media screen { .pdf-page-header { display: none; } }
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
        f"<h1>業務日誌</h1><p>クライアント: {name}</p>",
        f"<p>業務日: {date_text} / 版: {document.revision}</p>",
        f"<p>最終変更: {_escape(document.updated_at)} / {_escape(document.updated_by_name)}</p>",
        f"<p>出力: {_escape(exported_at)} / {_escape(exported_by_name)}</p>",
        "<h2>記入欄</h2>",
    ]
    for field in document.fields:
        parts.append(
            f'<section class="item"><h3>{_escape(field.label)}</h3>'
            f"<p>値: {_escape(field.value)}</p><p>備考: {_escape(field.note)}</p></section>"
        )
    parts.append("<h2>個別対応事項</h2>")
    for incident in document.incidents:
        parts.append(
            f'<section class="item"><p>{_escape(incident.period)}</p>'
            f"<p>{_escape(incident.continuation)}</p><p>{_escape(incident.content)}</p>"
            f"<p>担当者: {_escape('、'.join(incident.staff_names))}</p>"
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
    parts.append("<h2>検針データ</h2>")
    for item in document.meter_items:
        parts.append(
            f'<section class="item"><h3>{_escape(item.label)}</h3>'
            f"<p>種類: {_escape(item.value_kind)}</p><p>{_escape(item.value)}</p></section>"
        )
    parts.append("<h2>天気</h2>")
    parts.extend(_render_items(document.weather_items))
    if document.weather_legend or document.weather_sources:
        parts.append("<h2>出典・注記</h2>")
    for legend in document.weather_legend:
        parts.append(f"<p>{_escape(legend)}</p>")
    if document.weather_sources:
        parts.append("<p>出典: 気象庁ホームページ『過去の気象データ検索』</p>")
        for source in document.weather_sources:
            parts.append(f"<p>{_escape(source.station_name)}: {_escape(source.url)}</p>")
        parts.append("<p>品質記号の説明・単位を付けるなど加工して作成</p>")
    body = "".join(parts)
    return f'<article class="monthly-day">{body}</article>' if monthly else body


def _render_items(items: Sequence[DocumentItem]) -> list[str]:
    return [
        f'<section class="item"><h3>{_escape(item.label)}</h3>'
        f"<p>{_escape(item.value)}</p></section>"
        for item in items
    ]
