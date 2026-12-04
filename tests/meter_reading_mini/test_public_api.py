from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from meter_reading_mini.db.connection import connect
from meter_reading_mini.db.migrations import SCHEMA_VERSION, create_schema
from meter_reading_mini.public_api import create_reader
from meter_reading_mini.public_api.contracts import (
    METER_PUBLIC_API_VERSION,
    MeterPublicApiError,
    MeterPublicApiErrorCode,
)

_SOURCE_SERIES_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
_UPDATED_SOURCE_SERIES_ID = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"


def _create_current_database(path: Path) -> sqlite3.Connection:
    connection = connect(path)
    create_schema(connection)
    connection.execute(
        "INSERT INTO meter_app_metadata (singleton, source_series_id) VALUES (1, ?)",
        (_SOURCE_SERIES_ID,),
    )
    return connection


def _reader(path: Path):
    return create_reader(
        path,
        ZoneInfo("Asia/Tokyo"),
        lambda: datetime(2026, 12, 5, tzinfo=UTC),
    )


def test_describe_uses_current_database_without_modifying_it(tmp_path: Path) -> None:
    path = tmp_path / "meter-reading.db"
    writer = _create_current_database(path)
    try:
        before = path.read_bytes()

        description = _reader(path).describe()

        assert description.source_series_id == _SOURCE_SERIES_ID
        assert description.schema_version == SCHEMA_VERSION
        assert description.api_version == METER_PUBLIC_API_VERSION
        assert writer.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)
        assert path.read_bytes() == before
    finally:
        writer.close()


def test_missing_database_is_reported_without_creating_a_file(tmp_path: Path) -> None:
    path = tmp_path / "missing.db"

    with pytest.raises(MeterPublicApiError) as error:
        _reader(path).describe()

    assert error.value.code is MeterPublicApiErrorCode.DATABASE_NOT_FOUND
    assert not path.exists()


@pytest.mark.parametrize("version", [7, 8])
def test_old_database_requires_migration_without_changing_its_version(
    tmp_path: Path,
    version: int,
) -> None:
    path = tmp_path / "old.db"
    connection = sqlite3.connect(path, autocommit=True)
    connection.execute(f"PRAGMA user_version = {version}")
    connection.close()
    before = path.read_bytes()

    with pytest.raises(MeterPublicApiError) as error:
        _reader(path).describe()

    assert error.value.code is MeterPublicApiErrorCode.MIGRATION_REQUIRED
    assert path.read_bytes() == before
    with closing(sqlite3.connect(path)) as verification:
        assert verification.execute("PRAGMA user_version").fetchone() == (version,)


@pytest.mark.parametrize("version", [0, SCHEMA_VERSION + 1])
def test_unsupported_schema_version_is_not_migrated(tmp_path: Path, version: int) -> None:
    path = tmp_path / "unsupported.db"
    connection = sqlite3.connect(path, autocommit=True)
    connection.execute(f"PRAGMA user_version = {version}")
    connection.close()
    before = path.read_bytes()

    with pytest.raises(MeterPublicApiError) as error:
        _reader(path).describe()

    assert error.value.code is MeterPublicApiErrorCode.UNSUPPORTED_SCHEMA_VERSION
    assert path.read_bytes() == before


def test_unreadable_database_is_reported_without_modifying_it(tmp_path: Path) -> None:
    path = tmp_path / "unreadable.db"
    path.write_bytes(b"not a sqlite database")

    with pytest.raises(MeterPublicApiError) as error:
        _reader(path).describe()

    assert error.value.code is MeterPublicApiErrorCode.DATABASE_UNREADABLE
    assert path.read_bytes() == b"not a sqlite database"


def test_missing_series_metadata_is_reported_as_unreadable(tmp_path: Path) -> None:
    path = tmp_path / "missing-metadata.db"
    connection = sqlite3.connect(path, autocommit=True)
    connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    connection.execute(
        "CREATE TABLE meter_app_metadata (singleton INTEGER PRIMARY KEY, source_series_id TEXT)"
    )
    connection.close()

    with pytest.raises(MeterPublicApiError) as error:
        _reader(path).describe()

    assert error.value.code is MeterPublicApiErrorCode.DATABASE_UNREADABLE


def test_invalid_series_uuid_is_reported_as_unreadable(tmp_path: Path) -> None:
    path = tmp_path / "invalid-metadata.db"
    connection = sqlite3.connect(path, autocommit=True)
    connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    connection.execute(
        "CREATE TABLE meter_app_metadata (singleton INTEGER PRIMARY KEY, source_series_id TEXT)"
    )
    connection.execute(
        "INSERT INTO meter_app_metadata (singleton, source_series_id) VALUES (1, 'invalid')"
    )
    connection.close()

    with pytest.raises(MeterPublicApiError) as error:
        _reader(path).describe()

    assert error.value.code is MeterPublicApiErrorCode.DATABASE_UNREADABLE


def test_read_snapshot_is_consistent_during_a_concurrent_wal_write(tmp_path: Path) -> None:
    path = tmp_path / "live.db"
    writer = _create_current_database(path)
    try:
        reader = _reader(path)

        def read_during_update(
            connection: sqlite3.Connection,
            _description: object,
        ) -> tuple[str, str]:
            before = str(
                connection.execute(
                    "SELECT source_series_id FROM meter_app_metadata WHERE singleton = 1"
                ).fetchone()[0]
            )
            writer.execute(
                "UPDATE meter_app_metadata SET source_series_id = ? WHERE singleton = 1",
                (_UPDATED_SOURCE_SERIES_ID,),
            )
            after = str(
                connection.execute(
                    "SELECT source_series_id FROM meter_app_metadata WHERE singleton = 1"
                ).fetchone()[0]
            )
            return before, after

        before, after = reader._read_snapshot(read_during_update)

        assert before == after == _SOURCE_SERIES_ID
        assert writer.execute(
            "SELECT source_series_id FROM meter_app_metadata WHERE singleton = 1"
        ).fetchone() == (_UPDATED_SOURCE_SERIES_ID,)
    finally:
        writer.close()


def test_reader_can_open_database_while_application_writer_connection_is_open(
    tmp_path: Path,
) -> None:
    writer = _create_current_database(tmp_path / "active.db")
    try:
        assert _reader(tmp_path / "active.db").describe().source_series_id == _SOURCE_SERIES_ID
    finally:
        writer.close()
