from __future__ import annotations

import hashlib
import io
import json
import re
import unicodedata
from dataclasses import fields, replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from bs4 import BeautifulSoup
from PIL import Image
from pypdf import PdfReader

from building_manager_mini.pdf_render.weasy_renderer import WeasyPrintRenderer
from tests.work_log_mini.test_journal_service import (
    CLIENT_ID,
    STAFF_ID,
    CommonSettings,
    _create_service,
    _incident,
    _photo_input,
    _template,
)
from work_log_mini.core.contracts import (
    ClientRecord,
    JournalFieldInput,
    JournalFieldRecord,
    JournalMeterItemRecord,
    JournalRecord,
)
from work_log_mini.core.errors import WorkLogError
from work_log_mini.core.jma_daily_parser import WeatherField, normalize_weather_value
from work_log_mini.core.jma_station_url import JmaStationKind, JmaStationReference
from work_log_mini.core.journal_document import (
    DocumentField,
    DocumentIncident,
    DocumentItem,
    DocumentMeterItem,
    DocumentPhoto,
    JournalDocument,
    JournalDocumentSnapshot,
    WeatherSource,
    _weather_document,
    build_journal_document,
    build_journal_documents,
    read_document_snapshot,
    read_document_snapshots,
)
from work_log_mini.core.output_html import render_journal_html
from work_log_mini.core.output_photos import OutputPhoto, create_output_photo
from work_log_mini.core.weather_contracts import JournalWeatherItemRecord, WeatherStationRecord
from work_log_mini.db.repositories import SQLiteJournalRepository
from work_log_mini.pdf_render.weasy_renderer import WeasyPrintPdfRenderer

ZONE = ZoneInfo("Asia/Tokyo")
DAY = date(2026, 4, 1)


def _snapshot() -> JournalDocumentSnapshot:
    return JournalDocumentSnapshot(
        "建物<script>",
        ZONE,
        JournalRecord(
            "journal",
            "client",
            DAY,
            2,
            "secret-hash",
            "2026-04-01 01:02:03",
            "変更者",
            (
                JournalFieldRecord("1", "空白", "text", 0, " ", None),
                JournalFieldRecord("2", "時刻", "time", 1, "00:00", None),
                JournalFieldRecord("3", "数量", "number", 2, "0", " "),
                JournalFieldRecord("4", "説明", "text", 3, None, '<script>"&'),
            ),
        ),
        (),
        (),
        (),
        frozenset(),
        None,
        None,
    )


def _html(documents: list[JournalDocument], kind: str = "daily") -> str:
    return render_journal_html(
        documents,
        document_kind=kind,
        exported_at=datetime(2026, 4, 2, tzinfo=UTC),
        exported_by_name='出力者"&',
        timezone=ZONE,
    )


def _weather(field: WeatherField, raw: str, *, source: str = "fetched") -> JournalWeatherItemRecord:
    value = normalize_weather_value(raw, field)
    return JournalWeatherItemRecord(
        field,
        source,
        json.dumps(
            {
                "status": value.status.value,
                "value": value.value,
                "quality": value.quality.value if value.quality else None,
                "raw": value.raw,
            },
            ensure_ascii=False,
        ),
        "private-id" if source == "fetched" else None,
        "京都" if source == "fetched" else None,
        "s1" if source == "fetched" else None,
        "61" if source == "fetched" else None,
        "47759" if source == "fetched" else None,
        DAY.isoformat() if source == "fetched" else None,
    )


def test_fields_are_saved_snapshot_and_empty_values_are_omitted() -> None:
    result = build_journal_document(_snapshot())
    assert [
        (field.label, field.input_type, field.value, field.note) for field in result.document.fields
    ] == [
        ("時刻", "time", "00:00", ""),
        ("数量", "number", "0", ""),
        ("説明", "text", "", '<script>"&'),
    ]
    assert result.document.updated_at == "2026-04-01 10:02:03"
    for document_type in (
        JournalDocument,
        DocumentField,
        DocumentItem,
        DocumentMeterItem,
        DocumentIncident,
        DocumentPhoto,
        WeatherSource,
    ):
        assert {field.name for field in fields(document_type)}.isdisjoint(
            {
                "journal_id",
                "client_id",
                "content_hash",
                "handover_notes",
                "original_filename",
                "captured_at",
                "comparison_hash",
                "station_id",
                "photo_id",
                "incident_id",
            }
        )
    assert "secret-hash" not in repr(result.document)


@pytest.mark.parametrize(
    ("shift_roster", "expected"),
    [
        ("日勤: A <script>", "日勤: A &lt;script&gt;"),
        ("シフト未確定", "シフト未確定"),
        ("（該当なし）", "（該当なし）"),
    ],
)
def test_shift_roster_is_rendered_after_weather_and_escaped(
    shift_roster: str, expected: str
) -> None:
    document = build_journal_document(replace(_snapshot(), shift_roster=shift_roster)).document
    html = _html([document])

    assert f"<h2>勤務者 (シフト)</h2><p>{expected}</p>" in html
    assert html.index("<h2>天気</h2>") < html.index("<h2>勤務者 (シフト)</h2>")
    assert {field.name for field in fields(JournalDocument)}.isdisjoint(
        {"journal_id", "client_id", "content_hash", "daily_content_hash", "review"}
    )


def test_shift_section_is_omitted_without_a_saved_snapshot() -> None:
    html = _html([build_journal_document(_snapshot()).document])

    assert "勤務者 (シフト)" not in html


def test_weather_quality_hidden_manual_sources_and_status() -> None:
    samples = [
        _weather(WeatherField.WEATHER_DAY, "晴", source="manual"),
        _weather(WeatherField.WEATHER_NIGHT, "雨"),
        _weather(WeatherField.PRECIPITATION_TOTAL, "12.3)"),
        _weather(WeatherField.PRECIPITATION_MAX_1H, "1.2]"),
        _weather(WeatherField.TEMPERATURE_MAX, "×"),
        _weather(WeatherField.TEMPERATURE_AVERAGE, "///"),
        _weather(WeatherField.TEMPERATURE_MIN, "#"),
        _weather(WeatherField.HUMIDITY_AVERAGE, "--"),
        _weather(WeatherField.HUMIDITY_MINIMUM, "invalid"),
    ]
    items, legend, sources = _weather_document(
        DAY, samples, frozenset({WeatherField.WEATHER_NIGHT}), None, None
    )
    assert [item.value for item in items] == [
        "晴 (手入力)",
        "12.3 mm )",
        "1.2 mm ]",
        "× (欠測)",
        "/// (欠測または観測なし)",
        "疑問値",
        "-- (該当現象なし)",
        "未対応の表記",
    ]
    assert len(legend) == 6
    assert len(sources) == 1
    assert sources[0].station_name == "京都"
    assert "daily_s1.php" in sources[0].url
    assert "year=2026" in sources[0].url and "month=4" in sources[0].url
    manual = _weather_document(DAY, samples[:1], frozenset(), None, None)
    assert manual[2] == ()
    blank = _weather(WeatherField.TEMPERATURE_MAX, "")
    assert _weather_document(DAY, [blank], frozenset(), None, None)[0][4].value == "空欄"
    not_observed = replace(
        blank,
        value_json=json.dumps(
            {"status": "not_observed", "value": None, "quality": None, "raw": ""}
        ),
    )
    assert (
        _weather_document(DAY, [not_observed], frozenset(), None, None)[0][4].value == "観測項目外"
    )
    station = WeatherStationRecord(
        "station",
        JmaStationReference(JmaStationKind.OBSERVATORY, "61", "47759"),
        "京都",
        "京都",
        frozenset({WeatherField.WEATHER_DAY}),
        "2026-04-01 00:00:00",
        True,
    )
    missing, _, _ = _weather_document(DAY, [], frozenset(), station, station)
    assert missing[0].value == "未入力"
    assert missing[1].value == "観測項目外"
    with pytest.raises(WorkLogError, match="出典"):
        _weather_document(DAY, [replace(blank, observed_date=None)], frozenset(), None, None)
    with pytest.raises(WorkLogError, match="天気データ"):
        _weather_document(DAY, [replace(blank, source="manual")], frozenset(), None, None)


def test_html_escapes_all_user_text_and_has_no_active_content() -> None:
    document = build_journal_document(_snapshot()).document
    document = replace(
        document,
        incidents=(
            DocumentIncident(
                '期間<&"',
                "",
                '内容<script>&"',
                ('担当<&"',),
                (DocumentPhoto(b"image", '説明<script>&"'),),
            ),
        ),
    )
    text = _html([document])
    soup = BeautifulSoup(text, "html.parser")
    assert not soup.find_all(["script", "link", "a"])
    assert soup.find("meta", attrs={"http-equiv": "Content-Security-Policy"}) is not None
    assert "建物&lt;script&gt;" in text
    assert "&lt;script&gt;&quot;&amp;" in text
    assert "出力者&quot;&amp;" in text
    assert "説明&lt;script&gt;&amp;&quot;" in text
    assert 'src="http' not in text and "href=" not in text


def test_empty_output_sections_are_explicit_and_non_empty_sections_use_tables() -> None:
    document = build_journal_document(_snapshot()).document
    empty_document = replace(
        document,
        fields=(),
        incidents=(),
        meter_items=(),
        weather_items=(),
        weather_legend=(),
        weather_sources=(),
    )
    html_text = _html([empty_document])
    soup = BeautifulSoup(html_text, "html.parser")
    for selector in (
        ".fields-section",
        ".incidents-section",
        ".meters-section",
        ".weather-section",
    ):
        section = soup.select_one(selector)
        assert section is not None
        assert section.find(string="（該当なし）") is not None
    assert soup.select_one(".document-meta") is not None
    assert soup.select_one(".source-notes") is None
    empty_pdf = WeasyPrintPdfRenderer().render(html_text, document_kind="daily")
    empty_reader = PdfReader(io.BytesIO(empty_pdf.pdf_bytes))
    assert empty_pdf.page_count == 1
    assert _pdf_body(empty_reader, [empty_document]) == _html_body(html_text)

    populated = _html(
        [
            replace(
                document,
                meter_items=(DocumentMeterItem("電力量", "数値", "12.3 kWh"),),
                weather_items=(DocumentItem("天気概況 (昼)", "晴"),),
            )
        ]
    )
    populated_soup = BeautifulSoup(populated, "html.parser")
    expected_headings = (
        (".fields-table thead th", "項目"),
        (".meter-table thead th", "項目"),
        (".weather-table thead th", "観測項目"),
    )
    for selector, expected in expected_headings:
        heading = populated_soup.select_one(selector)
        assert heading is not None
        assert heading.get_text() == expected


def test_snapshot_reads_saved_incidents_and_only_submitted_photos(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, connection, common = _create_service(tmp_path / "work_log.db")
    try:
        service.replace_template_fields(CLIENT_ID, _template())
        first = service.create_journal(CLIENT_ID, DAY, STAFF_ID)
        second = service.create_journal(CLIENT_ID, date(2026, 4, 2), STAFF_ID)
        service.save_journal(
            first.journal_id,
            [
                JournalFieldInput("time-field", "00:00", None),
                JournalFieldInput("text-field", None, "メモ"),
                JournalFieldInput("number-field", "0", None),
            ],
            STAFF_ID,
        )
        service.replace_template_fields(CLIENT_ID, [])
        data = io.BytesIO()
        Image.new("RGB", (20, 2000), "blue").save(data, format="JPEG")
        incident = service.create_incident(
            CLIENT_ID,
            _incident(
                datetime(2026, 4, 1, 23),
                datetime(2026, 4, 2, 1),
                content="提出する事項",
                photos=(
                    _photo_input(
                        None, data.getvalue(), 0, description="公開説明", include_in_submission=True
                    ),
                    _photo_input(
                        None, b"private", 1, description="秘密の説明", include_in_submission=False
                    ),
                    _photo_input(
                        None,
                        data.getvalue(),
                        2,
                        description="公開説明 2",
                        include_in_submission=True,
                    ),
                ),
            ),
            STAFF_ID,
        )
        service.create_incident(
            CLIENT_ID,
            _incident(datetime(2026, 4, 1, 22), datetime(2026, 4, 2), content="零時終了"),
            STAFF_ID,
        )
        service.create_handover_note("未完了の秘密", None, STAFF_ID)
        service.create_handover_note("期限切れの秘密", date(2020, 1, 1), STAFF_ID)
        completed = service.create_handover_note("完了した秘密", None, STAFF_ID)
        service.complete_handover_note(completed.note_id, STAFF_ID)
        common.clients[0] = ClientRecord(CLIENT_ID, "旧建物", 0, False)
        repository = SQLiteJournalRepository(connection)
        statements: list[str] = []
        connection.set_trace_callback(statements.append)
        snapshots = read_document_snapshots(
            repository, (first.journal_id, second.journal_id), common.clients[0], ZONE
        )
        connection.set_trace_callback(None)
        assert sum(statement == "BEGIN IMMEDIATE" for statement in statements) == 1
        assert sum(statement == "COMMIT" for statement in statements) == 1
        assert not connection.in_transaction
        image_calls: list[bytes] = []

        def convert(image: bytes) -> OutputPhoto:
            image_calls.append(image)
            return create_output_photo(image)

        monkeypatch.setattr("work_log_mini.core.journal_document.create_output_photo", convert)
        first_result, second_result = build_journal_documents(snapshots)
        assert image_calls == [data.getvalue()]
        assert first_result.document.client_name == "旧建物"
        assert [field.label for field in first_result.document.fields] == [
            "開始時刻",
            "作業内容",
            "数量",
        ]
        assert [entry.content for entry in first_result.document.incidents] == [
            "零時終了",
            "提出する事項",
        ]
        assert first_result.document.incidents[0].continuation == ""
        assert first_result.document.incidents[1].continuation == "翌日へ継続"
        assert len(second_result.document.incidents) == 1
        assert second_result.document.incidents[0].continuation == "前日から継続"
        assert second_result.document.incidents[0].staff_names == ("担当",)
        assert [photo.description for photo in first_result.document.incidents[1].photos] == [
            "公開説明",
            "公開説明 2",
        ]
        assert [photo.display_order for photo in first_result.photos] == [0, 1]
        assert all(photo.incident_id == incident.incident_id for photo in first_result.photos)
        assert first_result.photos[0].source_sha256 == hashlib.sha256(data.getvalue()).hexdigest()
        assert first_result.photos[0].output_sha256 == second_result.photos[0].output_sha256
        rendered = _html([first_result.document])
        assert "data:image/jpeg;base64," in rendered
        for secret in ("秘密の説明", ".jpg", "未完了の秘密", "期限切れの秘密", "完了した秘密"):
            assert secret not in rendered
        assert "2026-04-01 01:00:00" not in rendered
        assert "max-height: 120mm" in rendered
        pdf = WeasyPrintPdfRenderer().render(rendered, document_kind="daily")
        pdf_text = "\n".join(
            page.extract_text() for page in PdfReader(io.BytesIO(pdf.pdf_bytes)).pages
        )
        assert "公開説明" in pdf_text
        for secret in ("秘密の説明", ".jpg", "未完了の秘密", "期限切れの秘密", "完了した秘密"):
            assert secret not in pdf_text
        assert "2026-04-01 01:00:00" not in pdf_text
        with pytest.raises(WorkLogError):
            read_document_snapshot(repository, "missing", common.clients[0], ZONE)
        with pytest.raises(WorkLogError):
            read_document_snapshots(
                repository, (first.journal_id, first.journal_id), common.clients[0], ZONE
            )
    finally:
        connection.close()


def test_snapshot_dst_boundary_and_registration_order(tmp_path: Path) -> None:
    zone = ZoneInfo("America/New_York")
    service, connection, common = _create_service(
        tmp_path / "work_log.db", CommonSettings("America/New_York")
    )
    try:
        day = date(2026, 3, 8)
        next_day = date(2026, 3, 9)
        first = service.create_journal(CLIENT_ID, day, STAFF_ID)
        second = service.create_journal(CLIENT_ID, next_day, STAFF_ID)
        for content in ("先の登録", "後の登録"):
            service.create_incident(
                CLIENT_ID,
                _incident(datetime(2026, 3, 8, 23), datetime(2026, 3, 9), content=content),
                STAFF_ID,
            )
        repository = SQLiteJournalRepository(connection)
        snapshots = read_document_snapshots(
            repository, (first.journal_id, second.journal_id), common.clients[0], zone
        )
        documents = build_journal_documents(snapshots)
        assert [item.content for item in documents[0].document.incidents] == [
            "先の登録",
            "後の登録",
        ]
        assert all(not item.continuation for item in documents[0].document.incidents)
        assert not documents[1].document.incidents
    finally:
        connection.close()


def _meter(status: str, *, label: str, value: str | None = None) -> JournalMeterItemRecord:
    data = {
        "status": status,
        "value": value,
        "unit": "kWh",
        "decimal_places": 1,
        "missing_reasons": [],
        "warnings": [],
        "occurrence_date": None,
        "occurrence_at": None,
        "excluded_day_count": 0,
        "day_readings": [],
    }
    return JournalMeterItemRecord(
        "private-id",
        "item-id",
        0,
        label,
        "daily_usage",
        "definition",
        "target-id",
        "operational",
        True,
        "series",
        1,
        1,
        DAY.isoformat(),
        DAY.isoformat(),
        "2026-04-01 00:00:00",
        json.dumps(data),
        "private-hash",
        (),
    )


def test_meter_snapshot_uses_existing_formatter_and_excludes_non_reading_day() -> None:
    snapshot = replace(
        _snapshot(),
        meter_items=(
            _meter("確定", label="電力", value="1.25"),
            _meter("検針日以外", label="隠す"),
        ),
    )
    items = build_journal_document(snapshot).document.meter_items
    assert [(item.label, item.value) for item in items] == [("電力", "確定 / 1.25 kWh")]
    assert items[0].value_kind == "当日使用量"


def test_meter_status_warnings_missing_and_occurrence_match_screen() -> None:
    reference = _meter("参考値 (欠測あり)", label="参考", value="1.25")
    reference_data = json.loads(reference.value_json)
    reference_data["missing_reasons"] = [{"code": "MISSING_UNMEASURED", "count": 2}]
    reference_data["warnings"] = [{"code": "WARN_NEGATIVE", "count": 1}]
    unavailable_data = dict(reference_data, status="算出不可", value=None, warnings=[])
    maximum_data = dict(
        reference_data,
        status="確定",
        missing_reasons=[],
        warnings=[],
        occurrence_date="2026-04-01",
        occurrence_at="2026-04-01 02:00:00",
    )
    snapshot = replace(
        _snapshot(),
        meter_items=(
            replace(reference, value_json=json.dumps(reference_data)),
            replace(reference, label="不可", value_json=json.dumps(unavailable_data)),
            _meter("該当なし", label="対象外"),
            replace(
                reference,
                label="最大",
                value_kind="period_max",
                value_json=json.dumps(maximum_data),
            ),
            replace(
                reference,
                label="最小",
                value_kind="period_min",
                value_json=json.dumps(maximum_data),
            ),
        ),
    )
    values = [item.value for item in build_journal_document(snapshot).document.meter_items]
    assert values[0] == "参考値 (欠測あり) / 1.25 kWh / 未検針 (2 件) / 負の値 (1 件)"
    assert values[1] == "算出不可 / 未検針 (2 件)"
    assert values[2] == "該当なし"
    assert values[3] == "確定 / 1.25 kWh / 発生: 2026-04-01 11:00:00"
    assert values[4] == values[3]


def _boxes(box: Any, tag: str) -> list[Any]:
    result = [box] if getattr(box, "element_tag", None) == tag else []
    for child in getattr(box, "children", ()):
        result.extend(_boxes(child, tag))
    return result


def test_vertical_photo_stays_inside_page_and_height_limit() -> None:
    source = io.BytesIO()
    Image.new("RGB", (20, 800), "blue").save(source, format="JPEG")
    document = build_journal_document(_snapshot()).document
    document = replace(
        document,
        incidents=(
            DocumentIncident(
                "期間",
                "",
                "内容",
                (),
                (
                    DocumentPhoto(source.getvalue(), "説明 1"),
                    DocumentPhoto(source.getvalue(), "説明 2"),
                    DocumentPhoto(source.getvalue(), "説明 3"),
                ),
            ),
        ),
    )
    layout = WeasyPrintPdfRenderer()._render_daily(
        _html([document]),
        WeasyPrintRenderer(),
    )
    images = [(page, box) for page in layout.pages for box in _boxes(page._page_box, "img")]
    assert len(images) == 3
    assert images[0][0] == images[1][0]
    assert images[1][1].position_x > images[0][1].position_x
    assert images[2][1].position_x == pytest.approx(images[0][1].position_x)
    assert images[2][1].position_y > images[0][1].position_y
    for page, image in images:
        assert image.height <= 120 * 96 / 25.4 + 0.1
        assert image.position_y + image.height <= page.height


@pytest.mark.parametrize("kind", ["daily", "monthly"])
def test_html_and_pdf_share_content_without_private_values(kind: str) -> None:
    snapshot = replace(
        _snapshot(),
        weather_items=(
            _weather(WeatherField.PRECIPITATION_TOTAL, "12.3)"),
            _weather(WeatherField.WEATHER_DAY, "晴", source="manual"),
        ),
    )
    document = build_journal_document(snapshot).document
    documents = (
        [document, replace(document, business_date=date(2026, 4, 2))]
        if kind == "monthly"
        else [document]
    )
    html_text = _html(documents, kind)
    pdf = WeasyPrintPdfRenderer().render(html_text, document_kind=kind)
    reader = PdfReader(io.BytesIO(pdf.pdf_bytes))
    extracted = _pdf_body(reader, documents)
    assert extracted == _html_body(html_text)
    assert "secret-hash" not in extracted
    assert pdf.page_count == len(documents)


def _normalized(text: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))


def _html_body(html_text: str) -> str:
    soup = BeautifulSoup(html_text, "html.parser")
    for header in soup.select(".pdf-page-header"):
        header.decompose()
    main = soup.find("main")
    assert main is not None
    return _normalized(main.get_text())


def _pdf_body(reader: PdfReader, documents: list[JournalDocument]) -> str:
    text = "\n".join(page.extract_text() for page in reader.pages)
    text = unicodedata.normalize("NFKC", text)
    for document in documents:
        header = (
            f"{document.client_name} / {document.business_date.isoformat()} / v{document.revision}"
        )
        text = text.replace(unicodedata.normalize("NFKC", header), "")
    text = re.sub(r"ページ\s+\d+\s*/\s*\d+", "", text)
    text = text.replace("(前ページからの続き)", "")
    return _normalized(text)


@pytest.mark.parametrize("kind", ["daily", "monthly"])
def test_long_text_has_no_loss_in_html_or_pdf(kind: str) -> None:
    snapshot = _snapshot()
    long_text = "\n".join(f"行{index:04d} 内容" for index in range(1600))
    field = JournalFieldRecord("long", "長文", "text", 0, long_text, "")
    document = build_journal_document(
        replace(snapshot, journal=replace(snapshot.journal, fields=(field,)))
    ).document
    documents = [document]
    if kind == "monthly":
        documents.insert(0, replace(document, business_date=date(2026, 3, 31), fields=()))
    html_text = _html(documents, kind)
    pdf = WeasyPrintPdfRenderer().render(html_text, document_kind=kind)
    reader = PdfReader(io.BytesIO(pdf.pdf_bytes))
    assert pdf.page_count > len(documents)
    assert _pdf_body(reader, documents) == _html_body(html_text)


def test_long_photo_description_does_not_disappear_from_pdf() -> None:
    source = io.BytesIO()
    Image.new("RGB", (20, 40), "blue").save(source, format="JPEG")
    description = "\n".join(f"写真説明{index:04d}" for index in range(1600))
    document = build_journal_document(_snapshot()).document
    document = replace(
        document,
        incidents=(
            DocumentIncident(
                "期間",
                "",
                "内容",
                (),
                (DocumentPhoto(source.getvalue(), description),),
            ),
        ),
    )
    html_text = _html([document])
    layout = WeasyPrintPdfRenderer()._render_daily(
        html_text,
        WeasyPrintRenderer(),
    )
    assert len(layout.pages) > 1
    for page in layout.pages:
        for box in _boxes(page._page_box, "figcaption"):
            assert box.position_x + box.width <= page.width + 0.1
            assert box.position_y + box.height <= page.height + 0.1
    pdf_bytes = layout.write_pdf()
    assert _pdf_body(PdfReader(io.BytesIO(pdf_bytes)), [document]) == _html_body(html_text)


def test_long_incident_content_does_not_disappear_from_pdf() -> None:
    content = "\n".join(f"対応{index:04d} 内容" for index in range(1600))
    document = build_journal_document(_snapshot()).document
    document = replace(document, incidents=(DocumentIncident("期間", "", content, ("担当",), ()),))
    html_text = _html([document])
    pdf = WeasyPrintPdfRenderer().render(html_text, document_kind="daily")
    assert pdf.page_count > 1
    assert _pdf_body(PdfReader(io.BytesIO(pdf.pdf_bytes)), [document]) == _html_body(html_text)


def test_invalid_html_input_is_rejected() -> None:
    doc = build_journal_document(_snapshot()).document
    with pytest.raises(WorkLogError):
        _html([])
    with pytest.raises(WorkLogError):
        _html([doc, doc])
    with pytest.raises(WorkLogError):
        render_journal_html(
            [doc],
            document_kind="daily",
            exported_at=datetime(2026, 4, 1),
            exported_by_name="担当",
            timezone=ZONE,
        )
