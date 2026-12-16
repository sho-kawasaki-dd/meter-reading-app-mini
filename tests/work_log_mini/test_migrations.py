from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from importlib.resources import files
from pathlib import Path

import pytest

import work_log_mini.db.migrations as migrations
from work_log_mini.core.content_hash import calculate_content_hash
from work_log_mini.db.connection import connect
from work_log_mini.db.integrity import validate_database
from work_log_mini.db.migrations import (
    SCHEMA_SPECS,
    SCHEMA_VERSION,
    WorkLogSchemaError,
    _schema_sql,
    _statements,
    create_database,
    initialize_schema,
    migrate_database,
    open_database,
    validate_schema,
    validate_schema_file,
    validate_schema_version,
)
from work_log_mini.runtime import work_log_backup_databases


def test_database_creation_and_open_have_the_same_latest_schema(tmp_path: Path) -> None:
    created = tmp_path / "created.db"
    opened = tmp_path / "opened.db"
    create_database(created)
    with closing(open_database(opened)) as connection:
        validate_schema(connection)
        assert connection.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)
        assert connection.execute("SELECT max_photo_count FROM work_log_settings").fetchone() == (
            10,
        )
        assert connection.execute(
            "SELECT singleton, available_time FROM weather_settings"
        ).fetchone() == (1, "06:00")
    validate_schema_file(created)


def test_schema_validation_rejects_unknown_versions_and_changed_schema(tmp_path: Path) -> None:
    path = tmp_path / "work_log.db"
    create_database(path)
    with closing(connect(path)) as connection:
        connection.execute("PRAGMA user_version = 10")
        with pytest.raises(WorkLogSchemaError, match="未対応"):
            validate_schema(connection)
    with closing(connect(path)) as connection:
        connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        connection.execute("DROP TABLE handover_note_reads")
        with pytest.raises(WorkLogSchemaError, match="定義と一致"):
            validate_schema(connection)


def test_initialize_schema_rejects_nested_and_nonempty_unversioned_databases(
    tmp_path: Path,
) -> None:
    path = tmp_path / "work_log.db"
    with closing(connect(path)) as connection:
        connection.execute("BEGIN")
        with pytest.raises(WorkLogSchemaError, match="トランザクション外"):
            initialize_schema(connection)
        connection.execute("ROLLBACK")
        connection.execute("CREATE TABLE unexpected (id INTEGER)")
        with pytest.raises(WorkLogSchemaError, match="既存スキーマ"):
            initialize_schema(connection)


def test_create_database_refuses_to_replace_an_existing_database(tmp_path: Path) -> None:
    path = tmp_path / "work_log.db"
    create_database(path)
    before = path.read_bytes()

    with pytest.raises(FileExistsError, match="既に存在"):
        create_database(path)
    assert path.read_bytes() == before


def test_schema_reader_rejects_incomplete_ddl() -> None:
    from work_log_mini.db.migrations import _statements

    with pytest.raises(WorkLogSchemaError, match="不完全"):
        _statements("CREATE TABLE incomplete (")


def test_frozen_v6_schema_matches_version_specification() -> None:
    schema = files("work_log_mini.db").joinpath("schema_v6.sql").read_text(encoding="utf-8")
    with closing(sqlite3.connect(":memory:", autocommit=True)) as connection:
        for statement in migrations._statements(schema):
            connection.execute(statement)
        validate_schema_version(connection, 6)


def test_frozen_v7_schema_matches_version_specification() -> None:
    schema = files("work_log_mini.db").joinpath("schema_v7.sql").read_text(encoding="utf-8")
    with closing(sqlite3.connect(":memory:", autocommit=True)) as connection:
        for statement in migrations._statements(schema):
            connection.execute(statement)
        validate_schema_version(connection, 7)


def test_validate_schema_file_rejects_missing_file(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        validate_schema_file(tmp_path / "missing.db")


def test_open_database_does_not_initialize_an_existing_unsupported_file(tmp_path: Path) -> None:
    path = tmp_path / "existing.db"
    with closing(sqlite3.connect(path, autocommit=True)) as connection:
        connection.execute("PRAGMA user_version = 10")
    with pytest.raises(WorkLogSchemaError, match="未対応"):
        open_database(path)


def _create_v1_database(path: Path) -> None:
    schema = files("work_log_mini.db").joinpath("schema_v1.sql").read_text(encoding="utf-8")
    content_hash = calculate_content_hash(
        {"business_date": "2026-04-01", "fields": [], "incidents": []}
    )
    with closing(sqlite3.connect(path, autocommit=True)) as connection:
        for statement in migrations._statements(schema):
            connection.execute(statement)
        connection.execute("INSERT INTO work_log_settings (singleton) VALUES (1)")
        connection.execute(
            "INSERT INTO journals VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "journal-v1",
                "client",
                "2026-04-01",
                1,
                content_hash,
                1,
                "2026-04-01 00:00:00",
                "2026-04-01 00:00:00",
                "staff",
                "担当",
            ),
        )
        connection.execute(
            "INSERT INTO journal_revisions VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "journal-v1",
                1,
                "2026-04-01 00:00:00",
                "staff",
                "担当",
                content_hash,
                1,
                "journal_saved",
            ),
        )


def _create_v2_database(path: Path) -> None:
    schema = files("work_log_mini.db").joinpath("schema_v2.sql").read_text(encoding="utf-8")
    content_hash = calculate_content_hash(
        {"business_date": "2026-04-01", "fields": [], "incidents": []}
    )
    with closing(sqlite3.connect(path, autocommit=True)) as connection:
        for statement in migrations._statements(schema):
            connection.execute(statement)
        connection.execute("INSERT INTO work_log_settings (singleton) VALUES (1)")
        connection.execute(
            "INSERT INTO journals VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "journal-v2",
                "client",
                "2026-04-01",
                1,
                content_hash,
                1,
                "2026-04-01 00:00:00",
                "2026-04-01 00:00:00",
                "staff",
                "担当",
            ),
        )
        connection.execute(
            "INSERT INTO journal_revisions VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "journal-v2",
                1,
                "2026-04-01 00:00:00",
                "staff",
                "担当",
                content_hash,
                1,
                "journal_saved",
            ),
        )


def test_v1_migration_preserves_journals_and_reaches_the_fresh_latest_schema(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    legacy = tmp_path / "legacy.db"
    fresh = tmp_path / "fresh.db"
    _create_v1_database(legacy)
    create_database(fresh)

    with closing(connect(legacy)) as connection:
        validate_schema_version(connection, 1)
        original_journal = connection.execute(
            "SELECT * FROM journals WHERE journal_id = 'journal-v1'"
        ).fetchone()
        original_revision = connection.execute(
            "SELECT * FROM journal_revisions WHERE journal_id = 'journal-v1'"
        ).fetchone()

    validated_versions: list[int] = []
    original_validator = migrations.validate_schema_version

    def record_validation(connection: sqlite3.Connection, version: int) -> None:
        validated_versions.append(version)
        original_validator(connection, version)

    monkeypatch.setattr(migrations, "validate_schema_version", record_validation)
    migrate_database(legacy)
    validate_database(legacy)
    assert set(range(1, SCHEMA_VERSION + 1)) <= set(validated_versions)

    with closing(connect(legacy)) as migrated, closing(connect(fresh)) as created:
        validate_schema(migrated)
        assert migrated.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)
        assert migrations._schema_objects(migrated) == SCHEMA_SPECS[SCHEMA_VERSION]
        assert migrations._schema_objects(created) == SCHEMA_SPECS[SCHEMA_VERSION]
        assert (
            migrated.execute("SELECT * FROM journals WHERE journal_id = 'journal-v1'").fetchone()
            == original_journal
        )
        assert (
            migrated.execute(
                "SELECT * FROM journal_revisions WHERE journal_id = 'journal-v1'"
            ).fetchone()
            == original_revision
        )
        migrated.execute(
            "INSERT INTO journal_revisions VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "journal-v1",
                2,
                "2026-04-02 00:00:00",
                "staff",
                "担当",
                "b" * 64,
                1,
                "meter_imported",
            ),
        )
        migrated.execute(
            "INSERT INTO journal_revisions VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "journal-v1",
                3,
                "2026-04-03 00:00:00",
                "staff",
                "担当",
                "c" * 64,
                1,
                "weather_updated",
            ),
        )


def test_v2_migration_preserves_revision_values_and_creates_weather_settings(
    tmp_path: Path,
) -> None:
    legacy = tmp_path / "legacy-v2.db"
    _create_v2_database(legacy)
    with closing(connect(legacy)) as connection:
        original_journal = connection.execute("SELECT * FROM journals").fetchone()
        original_revision = connection.execute("SELECT * FROM journal_revisions").fetchone()
        validate_schema_version(connection, 2)

    migrate_database(legacy)
    validate_database(legacy)

    with closing(connect(legacy)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)
        assert migrations._schema_objects(connection) == SCHEMA_SPECS[SCHEMA_VERSION]
        assert connection.execute("SELECT * FROM journals").fetchone() == original_journal
        assert connection.execute("SELECT * FROM journal_revisions").fetchone() == original_revision
        assert connection.execute(
            "SELECT singleton, available_time FROM weather_settings"
        ).fetchone() == (1, "06:00")
        connection.execute(
            "INSERT INTO journal_revisions VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "journal-v2",
                2,
                "2026-04-02 00:00:00",
                "staff",
                "担当",
                "b" * 64,
                1,
                "weather_updated",
            ),
        )


def test_v1_migration_rolls_back_schema_data_and_version_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "legacy.db"
    _create_v1_database(path)
    original_migration = migrations._migrate_v1_to_v2

    def fail_after_migration(connection: sqlite3.Connection) -> None:
        original_migration(connection)
        raise RuntimeError("移行後検査失敗")

    monkeypatch.setattr(migrations, "_migrate_v1_to_v2", fail_after_migration)
    with pytest.raises(RuntimeError, match="移行後検査失敗"):
        migrate_database(path)

    with closing(connect(path)) as connection:
        validate_schema_version(connection, 1)
        assert connection.execute("PRAGMA user_version").fetchone() == (1,)
        assert connection.execute(
            "SELECT revision, reason FROM journal_revisions WHERE journal_id = 'journal-v1'"
        ).fetchone() == (1, "journal_saved")
        assert (
            connection.execute(
                "SELECT name FROM sqlite_master WHERE name = 'journal_meter_items'"
            ).fetchone()
            is None
        )


def test_v2_migration_rolls_back_schema_data_and_version_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "legacy-v2.db"
    _create_v2_database(path)
    original_migration = migrations._migrate_v2_to_v3

    def fail_after_migration(connection: sqlite3.Connection) -> None:
        original_migration(connection)
        raise RuntimeError("v3 移行後検査失敗")

    monkeypatch.setattr(migrations, "_migrate_v2_to_v3", fail_after_migration)
    with pytest.raises(RuntimeError, match="v3 移行後検査失敗"):
        migrate_database(path)

    with closing(connect(path)) as connection:
        validate_schema_version(connection, 2)
        assert connection.execute("PRAGMA user_version").fetchone() == (2,)
        assert connection.execute("SELECT * FROM journal_revisions").fetchone()[1] == 1
        assert (
            connection.execute(
                "SELECT name FROM sqlite_master WHERE name = 'weather_settings'"
            ).fetchone()
            is None
        )


def test_v1_migration_rolls_back_when_intermediate_v2_validation_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "legacy.db"
    _create_v1_database(path)
    original_validator = migrations.validate_schema_version

    def fail_v2_validation(connection: sqlite3.Connection, version: int) -> None:
        if version == 2:
            raise RuntimeError("中間 v2 検査失敗")
        original_validator(connection, version)

    monkeypatch.setattr(migrations, "validate_schema_version", fail_v2_validation)
    with pytest.raises(RuntimeError, match="中間 v2 検査失敗"):
        migrate_database(path)

    with closing(connect(path)) as connection:
        original_validator(connection, 1)
        assert connection.execute("PRAGMA user_version").fetchone() == (1,)


def test_v2_migration_rolls_back_when_final_schema_validation_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "legacy-v2.db"
    _create_v2_database(path)

    def fail_final_validation(_connection: sqlite3.Connection) -> None:
        raise RuntimeError("最終 v3 検査失敗")

    monkeypatch.setattr(migrations, "validate_schema", fail_final_validation)
    with pytest.raises(RuntimeError, match="最終 v3 検査失敗"):
        migrate_database(path)

    with closing(connect(path)) as connection:
        validate_schema_version(connection, 2)
        assert connection.execute("PRAGMA user_version").fetchone() == (2,)


def test_v2_backup_restore_candidate_migrates_to_latest(tmp_path: Path) -> None:
    source = tmp_path / "source-v2.db"
    candidate = tmp_path / "candidate-v2.db"
    _create_v2_database(source)
    candidate.write_bytes(source.read_bytes())
    backup_database = work_log_backup_databases(tmp_path)["work-log"]

    backup_database.migrate_candidate(candidate)
    backup_database.validate_candidate(candidate)

    with closing(connect(candidate)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)
        assert connection.execute(
            "SELECT singleton, available_time FROM weather_settings"
        ).fetchone() == (1, "06:00")


def _create_v3_database(path: Path) -> None:
    _create_v2_database(path)
    with closing(connect(path)) as connection:
        connection.execute("BEGIN IMMEDIATE")
        migrations._migrate_v2_to_v3(connection)
        connection.execute("PRAGMA user_version = 3")
        connection.execute("UPDATE weather_settings SET available_time = '07:30'")
        validate_schema_version(connection, 3)
        connection.execute("COMMIT")


def _create_v4_database(path: Path) -> None:
    _create_v3_database(path)
    with closing(connect(path)) as connection:
        connection.execute("BEGIN IMMEDIATE")
        migrations._migrate_v3_to_v4(connection)
        connection.execute("PRAGMA user_version = 4")
        validate_schema_version(connection, 4)
        station_id = "00000000-0000-4000-8000-000000000003"
        timestamp = "2026-04-02 00:00:00"
        connection.execute(
            "INSERT INTO weather_stations (station_id, station_kind, prec_no, block_no, "
            "jma_station_name, display_name, observes_weather_day, observes_weather_night, "
            "observes_temperature_max, observes_temperature_min, observes_humidity_average, "
            "observes_humidity_minimum, confirmed_at, is_active, created_at) "
            "VALUES (?, 's1', '61', '47772', '京都', '京都', 1, 1, 1, 1, 1, 1, ?, 1, ?)",
            (station_id, timestamp, timestamp),
        )
        connection.execute(
            "INSERT INTO client_weather_stations VALUES (?, ?, NULL, ?)",
            ("client", station_id, timestamp),
        )
        connection.execute(
            "INSERT INTO client_weather_hidden_items VALUES (?, ?)",
            ("client", "humidity_minimum"),
        )
        connection.execute(
            "INSERT INTO journal_weather_items "
            "(journal_id, item_id, source, value_json, station_id, station_kind, prec_no, "
            "block_no, jma_station_name, observed_date, retrieved_at, comparison_hash) "
            "VALUES (?, 'temperature_max', 'manual', ?, NULL, NULL, NULL, NULL, NULL, "
            "NULL, NULL, NULL)",
            (
                "journal-v2",
                '{"quality":null,"raw":"12.3","status":"value","value":"12.3"}',
            ),
        )
        connection.execute(
            "INSERT INTO journal_weather_item_reviews VALUES "
            "(?, 'temperature_max', 1, 'kept', 'match', ?, ?, 'staff', '担当', ?)",
            ("journal-v2", "a" * 64, "b" * 64, timestamp),
        )
        connection.execute(
            "INSERT INTO journal_weather_hidden_items VALUES (?, ?)",
            ("journal-v2", "humidity_minimum"),
        )
        connection.execute("COMMIT")


def _create_v5_database(path: Path) -> None:
    schema = files("work_log_mini.db").joinpath("schema_v5.sql").read_text(encoding="utf-8")
    content_hash = calculate_content_hash(
        {"business_date": "2026-04-01", "fields": [], "incidents": []}
    )
    with closing(sqlite3.connect(path, autocommit=True)) as connection:
        for statement in migrations._statements(schema):
            connection.execute(statement)
        connection.execute("INSERT INTO work_log_settings (singleton) VALUES (1)")
        connection.execute("INSERT INTO weather_settings (singleton) VALUES (1)")
        connection.execute(
            "INSERT INTO journals VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "journal-v5",
                "client",
                "2026-04-01",
                1,
                content_hash,
                1,
                "2026-04-01 00:00:00",
                "2026-04-01 00:00:00",
                "staff",
                "担当",
            ),
        )
        connection.execute(
            "INSERT INTO journal_revisions VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "journal-v5",
                1,
                "2026-04-01 00:00:00",
                "staff",
                "担当",
                content_hash,
                1,
                "journal_saved",
            ),
        )


def test_v5_migration_preserves_journal_versions_and_adds_export_history(
    tmp_path: Path,
) -> None:
    path = tmp_path / "legacy-v5.db"
    _create_v5_database(path)
    with closing(connect(path)) as connection:
        validate_schema_version(connection, 5)
        original_journal = connection.execute("SELECT * FROM journals").fetchone()
        original_revision = connection.execute("SELECT * FROM journal_revisions").fetchone()

    migrate_database(path)
    validate_database(path)

    with closing(connect(path)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)
        assert connection.execute("SELECT * FROM journals").fetchone() == original_journal
        assert connection.execute("SELECT * FROM journal_revisions").fetchone() == (
            original_revision
        )
        assert connection.execute("SELECT COUNT(*) FROM journal_exports").fetchone() == (0,)
        assert connection.execute("SELECT COUNT(*) FROM journal_export_entries").fetchone() == (0,)
        assert connection.execute("SELECT COUNT(*) FROM journal_export_photos").fetchone() == (0,)


def test_v5_migration_rolls_back_schema_and_version_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "legacy-v5.db"
    _create_v5_database(path)
    original_migration = migrations._migrate_v5_to_v6

    def fail_after_migration(connection: sqlite3.Connection) -> None:
        original_migration(connection)
        raise RuntimeError("v6 移行後検査失敗")

    monkeypatch.setattr(migrations, "_migrate_v5_to_v6", fail_after_migration)
    with pytest.raises(RuntimeError, match="v6 移行後検査失敗"):
        migrate_database(path)

    with closing(connect(path)) as connection:
        validate_schema_version(connection, 5)
        assert connection.execute("PRAGMA user_version").fetchone() == (5,)
        assert (
            connection.execute(
                "SELECT name FROM sqlite_master WHERE name = 'journal_exports'"
            ).fetchone()
            is None
        )


def _create_v6_database(path: Path) -> None:
    _create_v5_database(path)
    with closing(connect(path)) as connection:
        connection.execute("BEGIN IMMEDIATE")
        migrations._migrate_v5_to_v6(connection)
        connection.execute("PRAGMA user_version = 6")
        content_hash = connection.execute("SELECT content_hash FROM journals").fetchone()[0]
        connection.execute(
            "INSERT INTO journal_exports VALUES (?, 'client', 'daily_pdf', '2026-04-01', "
            "'2026-04-01', '2026-04-02 00:00:00', 'staff', '担当', '日誌.pdf', 123, ?, 1, '[]')",
            ("00000000-0000-4000-8000-000000000010", "a" * 64),
        )
        connection.execute(
            "INSERT INTO journal_export_entries VALUES (?, 'journal-v5', '2026-04-01', 1, ?)",
            ("00000000-0000-4000-8000-000000000010", content_hash),
        )
        connection.execute("COMMIT")


def _create_v7_database(path: Path) -> None:
    _create_v6_database(path)
    with closing(connect(path)) as connection:
        connection.execute("BEGIN IMMEDIATE")
        migrations._migrate_v6_to_v7(connection)
        connection.execute("PRAGMA user_version = 7")
        export_id = "00000000-0000-4000-8000-000000000010"
        content_hash = connection.execute(
            "SELECT content_hash FROM journals WHERE journal_id = 'journal-v5'"
        ).fetchone()[0]
        connection.execute(
            "INSERT INTO journal_export_photos VALUES (?, ?, 'incident', 'photo', 0, ?, ?)",
            (export_id, "journal-v5", "a" * 64, "b" * 64),
        )
        recipient_id = "00000000-0000-4000-8000-000000000020"
        dispatch_id = "00000000-0000-4000-8000-000000000021"
        timestamp = "2026-04-02 00:00:00"
        connection.execute(
            "INSERT INTO client_mail_recipients VALUES (?, 'client', 'to', "
            "'to@example.invalid', '宛先', 0, 'active', ?, ?)",
            (recipient_id, timestamp, timestamp),
        )
        connection.execute(
            "INSERT INTO mail_dispatches (dispatch_id, client_id, journal_id, revision, "
            "content_hash, export_id, export_type, pdf_sha256, pdf_byte_count, attachment_name, "
            "dispatched_by_staff_id, dispatched_by_name, sender_address, subject, body, "
            "subject_replaced, body_method, transport, created_at, state) "
            "VALUES (?, 'client', 'journal-v5', 1, ?, ?, 'daily_pdf', ?, 123, '日誌.pdf', "
            "'staff', '担当', 'sender@example.invalid', '日誌', '本文', 0, 'manual_copy', "
            "'thunderbird', ?, 'composing')",
            (dispatch_id, content_hash, export_id, "a" * 64, timestamp),
        )
        connection.execute(
            "INSERT INTO mail_dispatch_recipients VALUES "
            "(?, ?, 'client', 'to', 'to@example.invalid', '宛先', 0)",
            (dispatch_id, recipient_id),
        )
        connection.execute("COMMIT")


def test_v6_migration_preserves_output_history_and_journal(tmp_path: Path) -> None:
    path = tmp_path / "legacy-v6.db"
    _create_v6_database(path)
    with closing(connect(path)) as connection:
        before = {
            table: connection.execute(f"SELECT * FROM {table}").fetchall()
            for table in (
                "journals",
                "journal_revisions",
                "journal_exports",
                "journal_export_entries",
            )
        }
    migrate_database(path)
    validate_database(path)
    with closing(connect(path)) as connection:
        validate_schema_version(connection, SCHEMA_VERSION)
        for table, rows in before.items():
            assert connection.execute(f"SELECT * FROM {table}").fetchall() == rows


def test_v6_backup_candidate_migrates_without_changing_original(tmp_path: Path) -> None:
    source = tmp_path / "source-v6.db"
    candidate = tmp_path / "candidate-v6.db"
    _create_v6_database(source)
    with (
        closing(sqlite3.connect(source, autocommit=True)) as original,
        closing(sqlite3.connect(candidate, autocommit=True)) as copy,
    ):
        original.backup(copy)
    backup_database = work_log_backup_databases(tmp_path)["work-log"]
    backup_database.migrate_candidate(candidate)
    backup_database.validate_candidate(candidate)
    validate_schema_file(source, 6)
    validate_schema_file(candidate, SCHEMA_VERSION)


def test_v7_migration_preserves_export_and_mail_foreign_key_chains(tmp_path: Path) -> None:
    path = tmp_path / "legacy-v7.db"
    _create_v7_database(path)
    tables = (
        "journal_revisions",
        "journal_export_entries",
        "journal_export_photos",
        "mail_dispatches",
        "mail_dispatch_recipients",
    )
    with closing(connect(path)) as connection:
        original_rows = {
            table: connection.execute(f"SELECT * FROM {table}").fetchall() for table in tables
        }
        validate_schema_version(connection, 7)

    migrate_database(path)
    validate_database(path)

    with closing(connect(path)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        for table, rows in original_rows.items():
            assert connection.execute(f"SELECT * FROM {table}").fetchall() == rows
        connection.execute(
            "UPDATE journal_revisions SET reason = 'shift_imported' "
            "WHERE journal_id = 'journal-v5' AND revision = 1"
        )


def test_v7_backup_candidate_migrates_without_changing_original(tmp_path: Path) -> None:
    source = tmp_path / "source-v7.db"
    candidate = tmp_path / "candidate-v7.db"
    _create_v7_database(source)
    with (
        closing(sqlite3.connect(source, autocommit=True)) as original,
        closing(sqlite3.connect(candidate, autocommit=True)) as copy,
    ):
        original.backup(copy)

    backup_database = work_log_backup_databases(tmp_path)["work-log"]
    backup_database.migrate_candidate(candidate)
    backup_database.validate_candidate(candidate)
    validate_schema_file(source, 7)
    validate_schema_file(candidate, SCHEMA_VERSION)


def _create_v8_database(path: Path) -> None:
    value = {
        "format_version": 1,
        "business_date": "2027-04-01",
        "status": "unconfirmed",
        "shift_types": [],
    }
    value_json = json.dumps(
        value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
    )
    with closing(sqlite3.connect(path, autocommit=True)) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        for statement in _statements(_schema_sql(8)):
            connection.execute(statement)
        connection.execute("INSERT INTO work_log_settings (singleton) VALUES (1)")
        connection.execute("INSERT INTO weather_settings (singleton) VALUES (1)")
        connection.execute(
            "INSERT INTO journals VALUES (?, ?, ?, 1, ?, 1, ?, ?, ?, ?)",
            (
                "journal-v8",
                "client",
                "2027-04-01",
                "a" * 64,
                "2027-04-01 00:00:00",
                "2027-04-01 00:00:00",
                "staff",
                "担当",
            ),
        )
        connection.execute(
            "INSERT INTO journal_shift_snapshots "
            "(journal_id, source_application, source_schema_version, source_api_version, status, "
            "target_month, shift_month_id, version, confirmed_at, unconfirmed_reason, value_json, "
            "daily_content_hash, retrieved_at) "
            "VALUES ('journal-v8', 'shift', 7, 1, 'unconfirmed', '2027-04', NULL, NULL, NULL, "
            "'no_month', ?, ?, '2027-04-01 00:00:00')",
            (value_json, calculate_content_hash(value)),
        )
        connection.execute(
            "INSERT INTO journal_shift_auto_import_opt_outs VALUES "
            "('journal-v8', '2027-04-01 00:00:00')"
        )


def test_v8_migration_rebinds_auto_import_opt_out_to_journal(tmp_path: Path) -> None:
    path = tmp_path / "legacy-v8.db"
    _create_v8_database(path)
    with closing(connect(path)) as connection:
        validate_schema_version(connection, 8)
        before = connection.execute(
            "SELECT journal_id, recorded_at FROM journal_shift_auto_import_opt_outs"
        ).fetchall()

    migrate_database(path)

    with closing(connect(path)) as connection:
        validate_schema_version(connection, 9)
        assert (
            connection.execute(
                "SELECT journal_id, recorded_at FROM journal_shift_auto_import_opt_outs"
            ).fetchall()
            == before
        )
        foreign_key = connection.execute(
            "PRAGMA foreign_key_list(journal_shift_auto_import_opt_outs)"
        ).fetchone()
        assert foreign_key is not None
        assert foreign_key[2] == "journals"
        connection.execute("DELETE FROM journal_shift_snapshots WHERE journal_id = 'journal-v8'")
        assert connection.execute(
            "SELECT journal_id FROM journal_shift_auto_import_opt_outs"
        ).fetchone() == ("journal-v8",)
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []


@pytest.mark.parametrize("failure_point", ["migration", "validation"])
def test_v8_migration_failure_rolls_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure_point: str
) -> None:
    path = tmp_path / "legacy-v8.db"
    _create_v8_database(path)
    original_migration = migrations._migrate_v8_to_v9
    original_validation = migrations.validate_schema_version

    def fail_migration(connection: sqlite3.Connection) -> None:
        original_migration(connection)
        raise RuntimeError("v9 移行後検査失敗")

    def fail_validation(connection: sqlite3.Connection, version: int) -> None:
        if version == 9:
            raise RuntimeError("v9 版別検査失敗")
        original_validation(connection, version)

    if failure_point == "migration":
        monkeypatch.setattr(migrations, "_migrate_v8_to_v9", fail_migration)
    else:
        monkeypatch.setattr(migrations, "validate_schema_version", fail_validation)
    with pytest.raises(RuntimeError):
        migrate_database(path)

    with closing(connect(path)) as connection:
        validate_schema_version(connection, 8)
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        assert connection.execute(
            "SELECT journal_id FROM journal_shift_auto_import_opt_outs"
        ).fetchone() == ("journal-v8",)


@pytest.mark.parametrize("failure_point", ["migration", "validation"])
def test_v7_migration_failure_rolls_back_all_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure_point: str
) -> None:
    path = tmp_path / "legacy-v7.db"
    _create_v7_database(path)
    tables = (
        "journal_revisions",
        "journal_export_entries",
        "journal_export_photos",
        "mail_dispatches",
        "mail_dispatch_recipients",
    )
    with closing(connect(path)) as connection:
        original_rows = {
            table: connection.execute(f"SELECT * FROM {table}").fetchall() for table in tables
        }
    original_migration = migrations._migrate_v7_to_v8
    original_validation = migrations.validate_schema_version

    def fail_migration(connection: sqlite3.Connection) -> None:
        original_migration(connection)
        raise RuntimeError("v8 移行後検査失敗")

    def fail_validation(connection: sqlite3.Connection, version: int) -> None:
        if version == 8:
            raise RuntimeError("v8 版別検査失敗")
        original_validation(connection, version)

    if failure_point == "migration":
        monkeypatch.setattr(migrations, "_migrate_v7_to_v8", fail_migration)
    else:
        monkeypatch.setattr(migrations, "validate_schema_version", fail_validation)
    with pytest.raises(RuntimeError):
        migrate_database(path)

    with closing(connect(path)) as connection:
        validate_schema_version(connection, 7)
        assert connection.execute("PRAGMA user_version").fetchone() == (7,)
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        for table, rows in original_rows.items():
            assert connection.execute(f"SELECT * FROM {table}").fetchall() == rows
        assert (
            connection.execute(
                "SELECT name FROM sqlite_master WHERE name = 'journal_shift_snapshots'"
            ).fetchone()
            is None
        )


@pytest.mark.parametrize("failure_point", ["migration", "validation"])
def test_v6_migration_failure_rolls_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure_point: str
) -> None:
    path = tmp_path / "legacy-v6.db"
    _create_v6_database(path)
    original_migration = migrations._migrate_v6_to_v7
    original_validation = migrations.validate_schema_version

    def fail_migration(connection: sqlite3.Connection) -> None:
        original_migration(connection)
        raise RuntimeError("移行失敗")

    def fail_validation(connection: sqlite3.Connection, version: int) -> None:
        if version == 7:
            raise RuntimeError("検査失敗")
        original_validation(connection, version)

    if failure_point == "migration":
        monkeypatch.setattr(migrations, "_migrate_v6_to_v7", fail_migration)
    else:
        monkeypatch.setattr(migrations, "validate_schema_version", fail_validation)
    with pytest.raises(RuntimeError):
        migrate_database(path)
    with closing(connect(path)) as connection:
        original_validation(connection, 6)
        assert connection.execute("SELECT count(*) FROM journal_exports").fetchone() == (1,)
        assert (
            connection.execute(
                "SELECT name FROM sqlite_master WHERE name = 'mail_dispatches'"
            ).fetchone()
            is None
        )


@pytest.mark.parametrize("target_version", [2, 3, 4, 5, 6, 7, 8])
@pytest.mark.parametrize("failure_point", ["migration", "validation"])
def test_v1_multistage_failure_rolls_back_every_stage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target_version: int, failure_point: str
) -> None:
    path = tmp_path / "legacy-v1.db"
    _create_v1_database(path)
    original_validator = migrations.validate_schema_version
    with closing(connect(path)) as connection:
        original_journal = connection.execute("SELECT * FROM journals").fetchall()
        original_revision = connection.execute("SELECT * FROM journal_revisions").fetchall()
    if failure_point == "migration":
        name = f"_migrate_v{target_version - 1}_to_v{target_version}"
        original_step = getattr(migrations, name)

        def fail_step(connection: sqlite3.Connection) -> None:
            original_step(connection)
            raise RuntimeError("移行途中の失敗")

        monkeypatch.setattr(migrations, name, fail_step)
    else:

        def fail_validation(connection: sqlite3.Connection, version: int) -> None:
            original_validator(connection, version)
            if version == target_version:
                raise RuntimeError("版別検査の失敗")

        monkeypatch.setattr(migrations, "validate_schema_version", fail_validation)
    with pytest.raises(RuntimeError):
        migrate_database(path)
    with closing(connect(path)) as connection:
        original_validator(connection, 1)
        assert connection.execute("SELECT * FROM journals").fetchall() == original_journal
        assert connection.execute("SELECT * FROM journal_revisions").fetchall() == original_revision


@pytest.mark.parametrize("target_version", [2, 3, 4, 5, 6, 7, 8, None])
def test_version_update_or_commit_failure_rolls_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target_version: int | None
) -> None:
    import work_log_mini.db.connection as connection_module

    path = tmp_path / "legacy-v1.db"
    _create_v1_database(path)
    original_connect = connection_module.connect

    def failing_connect(database_path: Path) -> sqlite3.Connection:
        connection = original_connect(database_path)

        def authorize(
            action: int, first: str | None, second: str | None, _db: str | None, _source: str | None
        ) -> int:
            if (
                target_version is not None
                and action == sqlite3.SQLITE_PRAGMA
                and first == "user_version"
                and second == str(target_version)
            ) or (
                target_version is None
                and action == sqlite3.SQLITE_TRANSACTION
                and first == "COMMIT"
            ):
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        connection.set_authorizer(authorize)
        return connection

    monkeypatch.setattr(connection_module, "connect", failing_connect)
    with pytest.raises(sqlite3.DatabaseError):
        migrate_database(path)
    with closing(connect(path)) as connection:
        validate_schema_version(connection, 1)
        assert connection.execute("SELECT count(*) FROM journal_revisions").fetchone() == (1,)


def test_v5_backup_restore_candidate_migrates_to_latest(tmp_path: Path) -> None:
    candidate = tmp_path / "candidate-v5.db"
    _create_v5_database(candidate)
    backup_database = work_log_backup_databases(tmp_path)["work-log"]

    backup_database.migrate_candidate(candidate)
    backup_database.validate_candidate(candidate)

    with closing(connect(candidate)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)
        assert migrations._schema_objects(connection) == SCHEMA_SPECS[SCHEMA_VERSION]


def test_v3_migration_adds_hidden_item_tables_and_keeps_existing_journals_visible(
    tmp_path: Path,
) -> None:
    legacy = tmp_path / "legacy-v3.db"
    _create_v3_database(legacy)
    with closing(connect(legacy)) as connection:
        original_journal = connection.execute("SELECT * FROM journals").fetchone()
        original_revision = connection.execute("SELECT * FROM journal_revisions").fetchone()

    migrate_database(legacy)
    validate_database(legacy)

    with closing(connect(legacy)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)
        assert migrations._schema_objects(connection) == SCHEMA_SPECS[SCHEMA_VERSION]
        assert connection.execute("SELECT * FROM journals").fetchone() == original_journal
        assert connection.execute("SELECT * FROM journal_revisions").fetchone() == original_revision
        assert connection.execute("SELECT available_time FROM weather_settings").fetchone() == (
            "07:30",
        )
        assert connection.execute(
            "SELECT COUNT(*) FROM client_weather_hidden_items"
        ).fetchone() == (0,)
        assert connection.execute(
            "SELECT COUNT(*) FROM journal_weather_hidden_items"
        ).fetchone() == (0,)


def test_v4_migration_preserves_weather_data_and_defaults_new_station_flags(
    tmp_path: Path,
) -> None:
    legacy = tmp_path / "legacy-v4.db"
    _create_v4_database(legacy)
    with closing(connect(legacy)) as connection:
        original_item = connection.execute(
            "SELECT * FROM journal_weather_items WHERE journal_id = 'journal-v2'"
        ).fetchone()
        original_review = connection.execute(
            "SELECT * FROM journal_weather_item_reviews WHERE journal_id = 'journal-v2'"
        ).fetchone()

    migrate_database(legacy)

    with closing(connect(legacy)) as connection:
        validate_schema(connection)
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        assert connection.execute(
            "SELECT observes_weather_day, observes_temperature_max, "
            "observes_precipitation_total, observes_precipitation_max_1h, "
            "observes_temperature_average FROM weather_stations"
        ).fetchone() == (1, 1, 0, 0, 0)
        assert (
            connection.execute(
                "SELECT * FROM journal_weather_items WHERE journal_id = 'journal-v2'"
            ).fetchone()
            == original_item
        )
        assert (
            connection.execute(
                "SELECT * FROM journal_weather_item_reviews WHERE journal_id = 'journal-v2'"
            ).fetchone()
            == original_review
        )
        assert connection.execute("SELECT item_id FROM client_weather_hidden_items").fetchone() == (
            "humidity_minimum",
        )
        assert connection.execute(
            "SELECT item_id FROM journal_weather_hidden_items"
        ).fetchone() == ("humidity_minimum",)
        connection.execute(
            "INSERT INTO client_weather_hidden_items VALUES (?, ?)",
            ("client", "precipitation_total"),
        )


def test_v4_migration_rolls_back_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "legacy-v4.db"
    _create_v4_database(path)
    original_migration = migrations._migrate_v4_to_v5

    def fail_after_migration(connection: sqlite3.Connection) -> None:
        original_migration(connection)
        raise RuntimeError("v5 移行後検査失敗")

    monkeypatch.setattr(migrations, "_migrate_v4_to_v5", fail_after_migration)
    with pytest.raises(RuntimeError, match="v5 移行後検査失敗"):
        migrate_database(path)

    with closing(connect(path)) as connection:
        validate_schema_version(connection, 4)
        assert connection.execute(
            "SELECT item_id FROM journal_weather_items WHERE journal_id = 'journal-v2'"
        ).fetchone() == ("temperature_max",)
        assert (
            connection.execute(
                "SELECT name FROM pragma_table_info('weather_stations') "
                "WHERE name = 'observes_precipitation_total'"
            ).fetchone()
            is None
        )


def test_v3_migration_rolls_back_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "legacy-v3.db"
    _create_v3_database(path)
    original_migration = migrations._migrate_v3_to_v4

    def fail_after_migration(connection: sqlite3.Connection) -> None:
        original_migration(connection)
        raise RuntimeError("v4 移行後検査失敗")

    monkeypatch.setattr(migrations, "_migrate_v3_to_v4", fail_after_migration)
    with pytest.raises(RuntimeError, match="v4 移行後検査失敗"):
        migrate_database(path)

    with closing(connect(path)) as connection:
        validate_schema_version(connection, 3)
        assert (
            connection.execute(
                "SELECT name FROM sqlite_master WHERE name = 'journal_weather_hidden_items'"
            ).fetchone()
            is None
        )


def test_v3_backup_restore_candidate_migrates_to_latest(tmp_path: Path) -> None:
    candidate = tmp_path / "candidate-v3.db"
    _create_v3_database(candidate)
    backup_database = work_log_backup_databases(tmp_path)["work-log"]

    backup_database.migrate_candidate(candidate)
    backup_database.validate_candidate(candidate)

    with closing(connect(candidate)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)


def test_v4_backup_restore_candidate_migrates_to_latest(tmp_path: Path) -> None:
    candidate = tmp_path / "candidate-v4.db"
    _create_v4_database(candidate)
    backup_database = work_log_backup_databases(tmp_path)["work-log"]

    backup_database.migrate_candidate(candidate)
    backup_database.validate_candidate(candidate)

    with closing(connect(candidate)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)
        assert connection.execute(
            "SELECT observes_precipitation_total, observes_precipitation_max_1h, "
            "observes_temperature_average FROM weather_stations"
        ).fetchone() == (0, 0, 0)


def test_v2_meter_item_schema_rejects_formula_extrema(tmp_path: Path) -> None:
    path = tmp_path / "work_log.db"
    create_database(path)
    with closing(connect(path)) as connection:
        connection.execute(
            "INSERT INTO client_meter_items VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("item", "client", "series", "formula", "target", "period_total", 0, "合計", 0),
        )
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "INSERT INTO client_meter_items VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    "invalid-item",
                    "client",
                    "series",
                    "formula",
                    "target",
                    "period_max",
                    0,
                    "最大",
                    1,
                ),
            )
