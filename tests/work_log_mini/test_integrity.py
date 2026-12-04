from __future__ import annotations

import hashlib
import io
import json
import sqlite3
from contextlib import closing
from datetime import date
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from PIL import Image

from building_manager_mini.core.settings_contracts import Client, Staff
from building_manager_mini.db.migrations import open_database as open_common_database
from building_manager_mini.db.settings_repository import SQLiteSettingsRepository, transaction
from work_log_mini.core.content_hash import (
    calculate_content_hash,
    calculate_meter_comparison_hash,
)
from work_log_mini.db.connection import connect
from work_log_mini.db.integrity import (
    _journal_content,
    _parse_utc,
    _validate_date,
    _validate_field_value,
    validate_against_common,
    validate_database,
)
from work_log_mini.db.migrations import create_database

JOURNAL_DATE = "2026-04-01"
CLIENT_ID = "00000000-0000-4000-8000-000000000001"
STAFF_ID = "00000000-0000-4000-8000-000000000002"
EMPTY_CONTENT = {"business_date": JOURNAL_DATE, "fields": [], "incidents": []}


def _insert_incident_and_photo(
    connection: sqlite3.Connection, *, image_data: bytes | None = None
) -> bytes:
    if image_data is None:
        image = Image.new("RGB", (10, 20), "red")
        output = io.BytesIO()
        image.save(output, format="JPEG")
        image_data = output.getvalue()
    connection.execute(
        "INSERT INTO incidents VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "incident",
            CLIENT_ID,
            "2026-04-01 00:00:00",
            "2026-04-01 01:00:00",
            "内容",
            1,
            STAFF_ID,
            "担当者",
            "2026-04-01 00:00:00",
            "2026-04-01 00:00:00",
        ),
    )
    connection.execute(
        "INSERT INTO incident_staff VALUES (?, ?, ?, ?)",
        ("incident", STAFF_ID, "担当者", 0),
    )
    connection.execute(
        "INSERT INTO incident_photos VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "photo",
            "incident",
            image_data,
            "jpeg",
            10,
            20,
            len(image_data),
            hashlib.sha256(image_data).hexdigest(),
            "photo.jpg",
            None,
            "",
            0,
            0,
        ),
    )
    return image_data


def _create_journal(
    path: Path,
    *,
    client_id: str = CLIENT_ID,
    staff_id: str = STAFF_ID,
    content_hash: str | None = None,
) -> None:
    create_database(path)
    digest = calculate_content_hash(EMPTY_CONTENT) if content_hash is None else content_hash
    with closing(connect(path)) as connection, connection:
        connection.execute(
            "INSERT INTO journals VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "journal-1",
                client_id,
                JOURNAL_DATE,
                1,
                digest,
                1,
                "2026-04-01 00:00:00",
                "2026-04-01 00:00:00",
                staff_id,
                "担当者",
            ),
        )
        connection.execute(
            "INSERT INTO journal_revisions VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "journal-1",
                1,
                "2026-04-01 00:00:00",
                staff_id,
                "担当者",
                digest,
                1,
                "journal_saved",
            ),
        )


def _create_common(path: Path) -> None:
    with closing(open_common_database(path)) as connection:
        repository = SQLiteSettingsRepository(connection)
        with transaction(connection):
            repository.insert_client(Client(CLIENT_ID, "クライアント", 0, True))
            repository.insert_staff(Staff(STAFF_ID, "担当者", True, "staff@example.com"))


def test_valid_database_passes_single_and_cross_database_validation(tmp_path: Path) -> None:
    work_log_path = tmp_path / "work_log.db"
    common_path = tmp_path / "common.db"
    _create_journal(work_log_path)
    _create_common(common_path)

    validate_database(work_log_path)
    validate_against_common(work_log_path, common_path)


def test_single_database_validation_rejects_invalid_date_and_hash_history(tmp_path: Path) -> None:
    path = tmp_path / "work_log.db"
    _create_journal(path)
    with closing(connect(path)) as connection:
        connection.execute("UPDATE journals SET business_date = '2026-02-30'")
    with pytest.raises(ValueError, match="業務日"):
        validate_database(path)

    with closing(connect(path)) as connection:
        connection.execute("UPDATE journals SET business_date = ?", (JOURNAL_DATE,))
        connection.execute("UPDATE journal_revisions SET content_hash = ?", ("f" * 64,))
    with pytest.raises(ValueError, match="一致しません"):
        validate_database(path)

    with closing(connect(path)) as connection:
        connection.execute(
            "UPDATE journal_revisions SET content_hash = (SELECT content_hash FROM journals)"
        )
        _insert_incident_and_photo(connection)
    validate_database(path)


@pytest.mark.parametrize(
    ("corruption", "message"),
    [
        ("sha256", "SHA-256"),
        ("byte_count", "バイト数"),
        ("image_format", "形式"),
        ("decode", "JPEG"),
        ("actual_format", "JPEG"),
        ("width", "寸法"),
        ("oversized", "寸法"),
        ("captured_at", "撮影日時"),
        ("display_order", "表示順"),
    ],
)
def test_single_database_validation_rejects_invalid_photo_data(
    tmp_path: Path, corruption: str, message: str
) -> None:
    path = tmp_path / "work_log.db"
    _create_journal(path)
    with closing(connect(path)) as connection:
        _insert_incident_and_photo(connection)
        if corruption == "sha256":
            connection.execute("UPDATE incident_photos SET sha256 = ?", ("0" * 64,))
        elif corruption == "byte_count":
            connection.execute("UPDATE incident_photos SET byte_count = byte_count + 1")
        elif corruption == "image_format":
            connection.execute("PRAGMA ignore_check_constraints = ON")
            connection.execute("UPDATE incident_photos SET image_format = 'png'")
        elif corruption == "decode":
            invalid_data = b"not a JPEG"
            connection.execute(
                "UPDATE incident_photos SET image_data = ?, byte_count = ?, sha256 = ?",
                (invalid_data, len(invalid_data), hashlib.sha256(invalid_data).hexdigest()),
            )
        elif corruption == "actual_format":
            image = Image.new("RGB", (10, 20), "green")
            output = io.BytesIO()
            image.save(output, format="PNG")
            invalid_data = output.getvalue()
            connection.execute(
                "UPDATE incident_photos SET image_data = ?, byte_count = ?, sha256 = ?",
                (invalid_data, len(invalid_data), hashlib.sha256(invalid_data).hexdigest()),
            )
        elif corruption == "width":
            connection.execute("UPDATE incident_photos SET width = 11")
        elif corruption == "oversized":
            connection.execute("UPDATE incident_photos SET width = 1601")
        elif corruption == "captured_at":
            connection.execute("UPDATE incident_photos SET captured_at = '2026-4-1 00:00:00'")
        elif corruption == "display_order":
            connection.execute("UPDATE incident_photos SET display_order = 1")
        else:
            pytest.fail(f"Unknown corruption: {corruption}")

    with pytest.raises(ValueError, match=message):
        validate_database(path)


@pytest.mark.parametrize(
    ("input_type", "value", "message"),
    [
        ("time", "24:00", "時刻欄"),
        ("number", "1e2", "plain decimal"),
        ("number", "-0.00", "負のゼロ"),
        ("number", "NaN", "plain decimal"),
    ],
)
def test_single_database_validation_rejects_invalid_field_values(
    tmp_path: Path, input_type: str, value: str, message: str
) -> None:
    path = tmp_path / "work_log.db"
    _create_journal(path)
    with closing(connect(path)) as connection:
        connection.execute(
            "INSERT INTO journal_fields VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("journal-1", "field", "欄", input_type, 0, value, None),
        )
    with pytest.raises(ValueError, match=message):
        validate_database(path)


def test_integrity_helpers_reject_non_string_and_unparseable_values() -> None:
    with pytest.raises(ValueError, match="不正"):
        _parse_utc(1, "日時")
    with pytest.raises(ValueError, match="UTC 形式"):
        _parse_utc("2026-02-30 00:00:00", "日時")
    with pytest.raises(ValueError, match="不正"):
        _validate_date(1, "日付")
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        _validate_date("not-a-date", "日付")
    with pytest.raises(ValueError, match="文字列"):
        _validate_field_value("text", 1, "field")


def test_single_database_validation_rejects_incident_period_without_staff(
    tmp_path: Path,
) -> None:
    path = tmp_path / "work_log.db"
    _create_journal(path)
    with closing(connect(path)) as connection:
        connection.execute(
            "INSERT INTO incidents VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "incident",
                CLIENT_ID,
                "2026-04-01 00:00:00",
                "2026-05-03 00:00:00",
                "内容",
                1,
                STAFF_ID,
                "担当者",
                "2026-04-01 00:00:00",
                "2026-04-01 00:00:00",
            ),
        )
    with pytest.raises(ValueError, match="期間"):
        validate_database(path)


def test_single_database_validation_rejects_missing_journal_revision_and_incident_staff(
    tmp_path: Path,
) -> None:
    path = tmp_path / "work_log.db"
    _create_journal(path)
    with closing(connect(path)) as connection:
        connection.execute("DELETE FROM journal_revisions")
    with pytest.raises(ValueError, match="連続していません"):
        validate_database(path)

    path = tmp_path / "incident.db"
    create_database(path)
    with closing(connect(path)) as connection:
        connection.execute(
            "INSERT INTO incidents VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "incident",
                CLIENT_ID,
                "2026-04-01 00:00:00",
                "2026-04-01 01:00:00",
                "内容",
                1,
                STAFF_ID,
                "担当者",
                "2026-04-01 00:00:00",
                "2026-04-01 00:00:00",
            ),
        )
    with pytest.raises(ValueError, match="担当者がありません"):
        validate_database(path)


def test_single_database_validation_rejects_invalid_handover_history_and_reads(
    tmp_path: Path,
) -> None:
    path = tmp_path / "work_log.db"
    create_database(path)
    with closing(connect(path)) as connection:
        connection.execute(
            "INSERT INTO handover_notes "
            "(note_id, content, due_date, state, content_version, created_by_staff_id, "
            "created_by_name, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "note",
                "申し送り",
                "2026-2-1",
                "open",
                1,
                STAFF_ID,
                "担当者",
                "2026-04-01 00:00:00",
            ),
        )
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        validate_database(path)

    with closing(connect(path)) as connection:
        connection.execute("UPDATE handover_notes SET due_date = NULL")
        connection.execute(
            "INSERT INTO handover_note_reads VALUES (?, ?, ?, ?)",
            ("note", STAFF_ID, 2, "2026-04-01 00:00:00"),
        )
    with pytest.raises(ValueError, match="既読版"):
        validate_database(path)

    with closing(connect(path)) as connection:
        connection.execute("DELETE FROM handover_note_reads")
        connection.execute(
            "INSERT INTO handover_note_history VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "note",
                2,
                "申し送り",
                "open",
                None,
                STAFF_ID,
                "担当者",
                "2026-04-01 00:00:00",
            ),
        )
    with pytest.raises(ValueError, match="変更履歴"):
        validate_database(path)


@pytest.mark.parametrize(
    ("client_id", "staff_id", "message"),
    [
        ("missing-client", STAFF_ID, "クライアント"),
        (CLIENT_ID, "missing-staff", "担当者"),
    ],
)
def test_cross_database_validation_rejects_missing_references(
    tmp_path: Path, client_id: str, staff_id: str, message: str
) -> None:
    work_log_path = tmp_path / "work_log.db"
    common_path = tmp_path / "common.db"
    _create_journal(work_log_path, client_id=client_id, staff_id=staff_id)
    _create_common(common_path)

    with pytest.raises(ValueError, match=message):
        validate_against_common(work_log_path, common_path)


def test_cross_database_validation_checks_meter_clients_and_review_staff(
    tmp_path: Path,
) -> None:
    work_log_path = tmp_path / "work_log.db"
    common_path = tmp_path / "common.db"
    _create_journal(work_log_path)
    _create_common(common_path)
    with closing(connect(work_log_path)) as connection:
        connection.execute(
            "INSERT INTO client_meter_permissions VALUES (?, ?, ?, ?)",
            ("missing-client", "series", "definition", "2026-04-01 00:00:00"),
        )
    with pytest.raises(ValueError, match="存在しないクライアント"):
        validate_against_common(work_log_path, common_path)

    with closing(connect(work_log_path)) as connection:
        connection.execute("DELETE FROM client_meter_permissions")
        _insert_meter_item(connection)
        connection.execute("UPDATE journal_meter_item_reviews SET staff_id = 'missing-staff'")
    with pytest.raises(ValueError, match="存在しない担当者"):
        validate_against_common(work_log_path, common_path)


def test_cross_database_validation_recalculates_journal_hash(tmp_path: Path) -> None:
    work_log_path = tmp_path / "work_log.db"
    common_path = tmp_path / "common.db"
    _create_journal(work_log_path, content_hash="b" * 64)
    _create_common(common_path)

    with pytest.raises(ValueError, match="再計算"):
        validate_against_common(work_log_path, common_path)


def test_cross_database_validation_uses_common_business_timezone(tmp_path: Path) -> None:
    work_log_path = tmp_path / "work_log.db"
    common_path = tmp_path / "common.db"
    _create_journal(work_log_path)
    _create_common(common_path)

    validate_against_common(work_log_path, common_path)


@pytest.mark.parametrize(
    ("timezone", "delete_timezone", "message"),
    [
        ("Not/A_Zone", False, "業務タイムゾーンが不正"),
        (None, True, "業務タイムゾーンがありません"),
    ],
)
def test_cross_database_validation_rejects_invalid_common_timezone(
    tmp_path: Path, timezone: str | None, delete_timezone: bool, message: str
) -> None:
    work_log_path = tmp_path / "work_log.db"
    common_path = tmp_path / "common.db"
    _create_journal(work_log_path)
    _create_common(common_path)
    with closing(open_common_database(common_path)) as connection:
        if delete_timezone:
            connection.execute("DELETE FROM common_settings")
        else:
            connection.execute(
                "UPDATE common_settings SET timezone = ? WHERE singleton = 1",
                (timezone,),
            )

    with pytest.raises(ValueError, match=message):
        validate_against_common(work_log_path, common_path)


def test_cross_database_validation_hashes_fields_and_incident_snapshots(
    tmp_path: Path,
) -> None:
    work_log_path = tmp_path / "work_log.db"
    common_path = tmp_path / "common.db"
    _create_journal(work_log_path)
    _create_common(common_path)
    with closing(open_common_database(common_path)) as connection, transaction(connection):
        SQLiteSettingsRepository(connection).set_timezone("UTC")

    with closing(connect(work_log_path)) as connection:
        connection.execute(
            "INSERT INTO journal_fields VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("journal-1", "field", "備考欄", "text", 0, "値", "記録"),
        )
        connection.execute(
            "INSERT INTO incidents VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "incident",
                CLIENT_ID,
                "2026-04-01 01:00:00",
                "2026-04-01 02:00:00",
                "対応内容",
                1,
                STAFF_ID,
                "担当者",
                "2026-04-01 00:00:00",
                "2026-04-01 00:00:00",
            ),
        )
        connection.execute(
            "INSERT INTO incident_staff VALUES (?, ?, ?, ?)",
            ("incident", STAFF_ID, "担当者", 0),
        )
        digest = calculate_content_hash(
            {
                "business_date": JOURNAL_DATE,
                "fields": [
                    {
                        "label": "備考欄",
                        "input_type": "text",
                        "display_order": 0,
                        "value": "値",
                        "note": "記録",
                    }
                ],
                "incidents": [
                    {
                        "starts_at": "2026-04-01 01:00:00",
                        "ends_at": "2026-04-01 02:00:00",
                        "content": "対応内容",
                        "staff_names": ["担当者"],
                    }
                ],
            }
        )
        connection.execute(
            "UPDATE journals SET content_hash = ? WHERE journal_id = 'journal-1'",
            (digest,),
        )
        connection.execute(
            "UPDATE journal_revisions SET content_hash = ? WHERE journal_id = 'journal-1'",
            (digest,),
        )

    validate_against_common(work_log_path, common_path)


def test_integrity_helpers_validate_canonical_values() -> None:
    assert _parse_utc("2026-04-01 00:00:00", "日時").year == 2026
    assert _validate_date("2026-04-01", "日付") == date(2026, 4, 1)
    _validate_field_value("text", "自由記述", "field")
    with pytest.raises(ValueError, match="UTC 形式"):
        _parse_utc("2026-04-01T00:00:00Z", "日時")
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        _validate_date("2026-4-1", "日付")


def _insert_meter_item(connection: sqlite3.Connection) -> None:
    value = {
        "status": "該当なし",
        "value": None,
        "unit": "kWh",
        "decimal_places": 2,
        "missing_reasons": [],
        "warnings": [],
        "occurrence_date": None,
        "occurrence_at": None,
        "excluded_day_count": 0,
        "day_readings": [],
    }
    sources = [
        {
            "measurement_definition_id": "definition-1",
            "formula_effective_from_date": None,
        }
    ]
    value_json = json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    connection.execute(
        "INSERT INTO journal_meter_items "
        "(journal_meter_item_id, journal_id, client_meter_item_id, display_order, label, "
        "value_kind, target_type, target_id, purpose, show_on_reading_days_only, "
        "source_application, source_series_id, source_schema_version, source_api_version, "
        "period_start_date, period_end_date, retrieved_at, value_json, comparison_hash) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "meter-item",
            "journal-1",
            "client-item",
            0,
            "検針値",
            "day_readings",
            "definition",
            "definition-1",
            "operational",
            0,
            "meter-reading",
            "series-1",
            7,
            1,
            "2026-04-01",
            "2026-04-02",
            "2026-04-01 01:00:00",
            value_json,
            calculate_meter_comparison_hash(value, sources),
        ),
    )
    connection.execute(
        "INSERT INTO journal_meter_item_sources VALUES (?, ?, ?, ?)",
        ("source-1", "meter-item", "definition-1", None),
    )
    connection.execute(
        "INSERT INTO journal_meter_item_reviews VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "meter-item",
            1,
            "kept",
            "比較状態は契約側で拡張可能",
            None,
            STAFF_ID,
            "担当者",
            "2026-04-01 01:00:00",
        ),
    )


def test_meter_item_integrity_checks_normalization_hash_and_related_rows(
    tmp_path: Path,
) -> None:
    path = tmp_path / "work_log.db"
    _create_journal(path)
    with closing(connect(path)) as connection:
        _insert_meter_item(connection)

    validate_database(path)


def test_meter_items_participate_in_content_hash_and_tampering_is_rejected(
    tmp_path: Path,
) -> None:
    work_log_path = tmp_path / "work_log.db"
    common_path = tmp_path / "common.db"
    _create_journal(work_log_path)
    _create_common(common_path)
    with closing(connect(work_log_path)) as connection:
        assert (
            _journal_content(
                connection, "journal-1", date.fromisoformat(JOURNAL_DATE), ZoneInfo("Asia/Tokyo")
            )
            == EMPTY_CONTENT
        )
        _insert_meter_item(connection)
        content = _journal_content(
            connection, "journal-1", date.fromisoformat(JOURNAL_DATE), ZoneInfo("Asia/Tokyo")
        )
        assert content["meter_items"]
        digest = calculate_content_hash(content)
        connection.execute("UPDATE journals SET content_hash = ?", (digest,))
        connection.execute("UPDATE journal_revisions SET content_hash = ?", (digest,))

    validate_against_common(work_log_path, common_path)
    with closing(connect(work_log_path)) as connection:
        connection.execute("UPDATE journal_meter_items SET label = '改ざん'")
    with pytest.raises(ValueError, match="内容ハッシュ"):
        validate_against_common(work_log_path, common_path)


@pytest.mark.parametrize(
    "corruption",
    ["status", "missing_code", "warning_code", "missing_field", "extra_field", "reading", "value"],
)
def test_meter_item_integrity_rejects_invalid_public_contract_values(
    tmp_path: Path, corruption: str
) -> None:
    path = tmp_path / "work_log.db"
    _create_journal(path)
    with closing(connect(path)) as connection:
        _insert_meter_item(connection)
        raw = connection.execute("SELECT value_json FROM journal_meter_items").fetchone()
        assert raw is not None
        value = json.loads(raw[0])
        if corruption == "status":
            value["status"] = "不明"
        elif corruption == "missing_code":
            value["missing_reasons"] = [{"code": "MISSING_UNKNOWN", "count": 1}]
        elif corruption == "warning_code":
            value["warnings"] = [{"code": "WARN_UNKNOWN", "count": 1}]
        elif corruption == "missing_field":
            del value["day_readings"]
        elif corruption == "extra_field":
            value["extra"] = "unexpected"
        elif corruption == "reading":
            value["status"] = "確定"
            value["day_readings"] = [
                {
                    "reading_session": "08:00",
                    "scheduled_at": "2026-04-01 01:00:00",
                    "status": "measured",
                    "decimal_value": None,
                    "display_value": None,
                    "replacement_role": None,
                }
            ]
        elif corruption == "value":
            value["value"] = "3"
        sources = [
            {"measurement_definition_id": "definition-1", "formula_effective_from_date": None}
        ]
        connection.execute(
            "UPDATE journal_meter_items SET value_json = ?, comparison_hash = ?",
            (
                json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
                calculate_meter_comparison_hash(value, sources),
            ),
        )
    with pytest.raises(ValueError, match="検針"):
        validate_database(path)


@pytest.mark.parametrize(
    ("corruption", "message"),
    [
        ("invalid_json", "JSON の形式"),
        ("non_object", "JSON がオブジェクト"),
        ("non_canonical", "正規化形式"),
        ("float", "浮動小数点数"),
        ("nonfinite", "JSON の形式"),
        ("decimal", "Decimal"),
        ("date", "YYYY-MM-DD"),
        ("datetime", "UTC 形式"),
        ("hash", "比較用ハッシュ"),
        ("formula_kind", "写しが不正"),
        ("missing_source", "使用元測定定義がありません"),
        ("review_selection", "確認記録が不正"),
    ],
)
def test_meter_item_integrity_rejects_malformed_values(
    tmp_path: Path, corruption: str, message: str
) -> None:
    path = tmp_path / "work_log.db"
    _create_journal(path)
    with closing(connect(path)) as connection:
        _insert_meter_item(connection)
        if corruption == "invalid_json":
            connection.execute(
                "UPDATE journal_meter_items SET value_json = ?",
                ("{invalid",),
            )
        elif corruption == "non_object":
            connection.execute("UPDATE journal_meter_items SET value_json = '[]'")
        elif corruption == "non_canonical":
            connection.execute(
                "UPDATE journal_meter_items SET value_json = ?",
                ('{ "value": "0" }',),
            )
        elif corruption == "float":
            connection.execute(
                "UPDATE journal_meter_items SET value_json = ?",
                ('{"value":0.5}',),
            )
        elif corruption == "nonfinite":
            connection.execute(
                "UPDATE journal_meter_items SET value_json = ?",
                ('{"value":NaN}',),
            )
        elif corruption == "decimal":
            connection.execute(
                "UPDATE journal_meter_items SET value_json = ?",
                ('{"value":"1e2"}',),
            )
        elif corruption == "date":
            connection.execute(
                "UPDATE journal_meter_items SET value_json = ?",
                ('{"date":"2026-4-1"}',),
            )
        elif corruption == "datetime":
            connection.execute(
                "UPDATE journal_meter_items SET value_json = ?",
                ('{"timestamp":"2026-04-01T01:00:00Z"}',),
            )
        elif corruption == "hash":
            connection.execute(
                "UPDATE journal_meter_items SET comparison_hash = ?",
                ("0" * 64,),
            )
        elif corruption == "formula_kind":
            connection.execute("PRAGMA ignore_check_constraints = ON")
            connection.execute("UPDATE journal_meter_items SET target_type = 'formula'")
        elif corruption == "missing_source":
            connection.execute("DELETE FROM journal_meter_item_sources")
        elif corruption == "review_selection":
            connection.execute("PRAGMA ignore_check_constraints = ON")
            connection.execute("UPDATE journal_meter_item_reviews SET selection = 'invalid'")
        else:
            pytest.fail(f"Unknown corruption: {corruption}")

    with pytest.raises(ValueError, match=message):
        validate_database(path)


def test_meter_item_integrity_checks_source_dates_and_review_hashes(tmp_path: Path) -> None:
    path = tmp_path / "work_log.db"
    _create_journal(path)
    with closing(connect(path)) as connection:
        _insert_meter_item(connection)
        connection.execute("PRAGMA ignore_check_constraints = ON")
        connection.execute(
            "UPDATE journal_meter_item_sources SET formula_effective_from_date = ?",
            ("2026-2-1",),
        )
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        validate_database(path)

    with closing(connect(path)) as connection:
        connection.execute(
            "UPDATE journal_meter_item_sources SET formula_effective_from_date = NULL"
        )
        connection.execute("PRAGMA ignore_check_constraints = ON")
        connection.execute(
            "UPDATE journal_meter_item_reviews SET reviewed_latest_hash = ?",
            ("z" * 64,),
        )
    with pytest.raises(ValueError, match="確認記録が不正"):
        validate_database(path)
