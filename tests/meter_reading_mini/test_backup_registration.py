from __future__ import annotations

import sqlite3
import zipfile
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import pytest

from building_manager_mini.core.backup_bundle import inspect_bundle_archive
from building_manager_mini.db.backup_bundle import create_backup_bundle
from building_manager_mini.db.migrations import create_database
from building_manager_mini.paths import AppPaths, ensure_dirs
from building_manager_mini.startup import register_backup_databases
from meter_reading_mini import initial_migration
from meter_reading_mini.db.migrations import SCHEMA_SPECS, SCHEMA_VERSION, open_database
from meter_reading_mini.runtime import (
    meter_backup_databases,
    migrate_meter_backup_candidate,
    validate_meter_backup_against_common,
    validate_meter_backup_candidate,
)

MISSING_STAFF_ID = "22222222-2222-4222-8222-222222222222"


def _environment(tmp_path: Path) -> AppPaths:
    paths = AppPaths.from_root(tmp_path / "data")
    ensure_dirs(paths)
    create_database(paths.common_db_path)
    with closing(open_database(paths.db_path, paths.backup_dir, backup_timestamp=lambda: "t")):
        pass
    return paths


def _create(paths: AppPaths, destination: Path):
    return create_backup_bundle(
        destination,
        register_backup_databases(paths, meter_backup_databases(paths.data_dir)),
        kind="user",
        app_version="0.3.0",
        now=lambda: datetime(2026, 12, 1, tzinfo=UTC),
    )


def test_meter_registration_exposes_the_current_database_only(tmp_path: Path) -> None:
    paths = AppPaths.from_root(tmp_path)

    databases = meter_backup_databases(paths.data_dir)

    assert list(databases) == ["meter-reading"]
    assert databases["meter-reading"].path == paths.db_path


def test_zip_contains_common_and_meter_databases_at_the_current_schema(tmp_path: Path) -> None:
    paths = _environment(tmp_path)
    destination = tmp_path / "backup.zip"

    manifest = _create(paths, destination)

    assert inspect_bundle_archive(destination) == manifest
    meter = manifest.database("meter-reading")
    assert meter is not None
    assert meter.schema_version == SCHEMA_VERSION
    with zipfile.ZipFile(destination) as archive:
        extracted = tmp_path / "extracted"
        archive.extract(meter.archive_path, extracted)
    validate_meter_backup_candidate(extracted / meter.archive_path)


def test_zip_contains_only_common_database_before_meter_database_is_created(
    tmp_path: Path,
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    ensure_dirs(paths)
    create_database(paths.common_db_path)

    manifest = _create(paths, tmp_path / "backup.zip")

    assert [item.database_id for item in manifest.databases] == ["common"]


def test_rejects_meter_database_that_references_staff_missing_from_common(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = _environment(tmp_path)
    monkeypatch.setattr(
        initial_migration, "list_correction_staff_ids", lambda _c: [MISSING_STAFF_ID]
    )
    destination = tmp_path / "backup.zip"

    with pytest.raises(Exception, match=MISSING_STAFF_ID):
        _create(paths, destination)

    assert not destination.exists()
    with pytest.raises(ValueError, match=MISSING_STAFF_ID):
        validate_meter_backup_against_common(paths.db_path, paths.common_db_path)


def test_candidate_migration_accepts_only_the_current_meter_schema(tmp_path: Path) -> None:
    paths = _environment(tmp_path)
    migrate_meter_backup_candidate(paths.db_path)

    legacy = tmp_path / "legacy.db"
    with closing(sqlite3.connect(legacy, autocommit=True)) as connection:
        spec = SCHEMA_SPECS[6]
        for definition in (*spec.tables, *spec.indexes, *spec.triggers):
            connection.execute(definition.sql)
        connection.execute("PRAGMA user_version = 6")

    for check in (migrate_meter_backup_candidate, validate_meter_backup_candidate):
        with pytest.raises(ValueError, match="スキーマ版"):
            check(legacy)
