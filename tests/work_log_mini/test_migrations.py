from __future__ import annotations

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
    create_database,
    initialize_schema,
    migrate_database,
    open_database,
    validate_schema,
    validate_schema_file,
    validate_schema_version,
)


def test_database_creation_and_open_have_the_same_v2_schema(tmp_path: Path) -> None:
    created = tmp_path / "created.db"
    opened = tmp_path / "opened.db"
    create_database(created)
    with closing(open_database(opened)) as connection:
        validate_schema(connection)
        assert connection.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)
        assert connection.execute("SELECT max_photo_count FROM work_log_settings").fetchone() == (
            10,
        )
    validate_schema_file(created)


def test_schema_validation_rejects_unknown_versions_and_changed_schema(tmp_path: Path) -> None:
    path = tmp_path / "work_log.db"
    create_database(path)
    with closing(connect(path)) as connection:
        connection.execute("PRAGMA user_version = 9")
        with pytest.raises(WorkLogSchemaError, match="未対応"):
            validate_schema(connection)
    with closing(connect(path)) as connection:
        connection.execute("PRAGMA user_version = 2")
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


def test_validate_schema_file_rejects_missing_file(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        validate_schema_file(tmp_path / "missing.db")


def test_open_database_does_not_initialize_an_existing_unsupported_file(tmp_path: Path) -> None:
    path = tmp_path / "existing.db"
    with closing(sqlite3.connect(path, autocommit=True)) as connection:
        connection.execute("PRAGMA user_version = 9")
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


def test_v1_migration_preserves_journals_and_reaches_the_fresh_v2_schema(
    tmp_path: Path,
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

    migrate_database(legacy)
    validate_database(legacy)

    with closing(connect(legacy)) as migrated, closing(connect(fresh)) as created:
        validate_schema(migrated)
        assert migrated.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)
        assert migrations._schema_objects(migrated) == SCHEMA_SPECS[2]
        assert migrations._schema_objects(created) == SCHEMA_SPECS[2]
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
