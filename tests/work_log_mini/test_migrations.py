from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from work_log_mini.db.connection import connect
from work_log_mini.db.migrations import (
    SCHEMA_VERSION,
    WorkLogSchemaError,
    create_database,
    initialize_schema,
    open_database,
    validate_schema,
    validate_schema_file,
)


def test_database_creation_and_open_have_the_same_v1_schema(tmp_path: Path) -> None:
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
        connection.execute("PRAGMA user_version = 2")
        with pytest.raises(WorkLogSchemaError, match="未対応"):
            validate_schema(connection)
    with closing(connect(path)) as connection:
        connection.execute("PRAGMA user_version = 1")
        connection.execute("DROP TABLE handover_note_reads")
        with pytest.raises(WorkLogSchemaError, match="版の定義"):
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
