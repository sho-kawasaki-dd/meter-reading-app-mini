from __future__ import annotations

from contextlib import closing
from datetime import date
from pathlib import Path

import pytest

from building_manager_mini.core.settings_contracts import Client, Staff
from building_manager_mini.db.migrations import open_database as open_common_database
from building_manager_mini.db.settings_repository import SQLiteSettingsRepository, transaction
from work_log_mini.core.content_hash import calculate_content_hash
from work_log_mini.db.connection import connect
from work_log_mini.db.integrity import (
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


def test_single_database_validation_rejects_invalid_date_hash_history_and_photo(
    tmp_path: Path,
) -> None:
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
                b"not-a-jpeg",
                "jpeg",
                1,
                1,
                10,
                "a" * 64,
                "photo.jpg",
                None,
                "",
                0,
                0,
            ),
        )
    with pytest.raises(ValueError, match="写真を含む"):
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
