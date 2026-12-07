from __future__ import annotations

import sqlite3
import zipfile
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime
from importlib.resources import files
from pathlib import Path

import pytest

from building_manager_mini.core.backup_bundle import (
    BackupBundleError,
    BundleLineageChoiceRequired,
    inspect_bundle_archive,
)
from building_manager_mini.db.backup_bundle import create_backup_bundle
from building_manager_mini.db.backup_bundle_recovery import apply_prepared_bundle_restore
from building_manager_mini.db.backup_bundle_restore import prepare_restore_bundle
from building_manager_mini.db.migrations import create_database
from building_manager_mini.paths import AppPaths, ensure_dirs
from building_manager_mini.startup import (
    StartupDatabaseError,
    StartupDatabaseState,
    migrate_registered_application_database,
    register_backup_databases,
    register_recovery_databases,
    validate_application_migration_rollback,
    validate_recovery_databases,
    validate_registered_database_state,
)
from meter_reading_mini import initial_migration
from meter_reading_mini.db.backup import copy_database
from meter_reading_mini.db.migrations import SCHEMA_SPECS, SCHEMA_VERSION, open_database
from meter_reading_mini.runtime import (
    meter_backup_databases,
    meter_recovery_databases,
    migrate_meter_backup_candidate,
    register_application,
    validate_meter_backup_against_common,
    validate_meter_backup_candidate,
)

MISSING_STAFF_ID = "22222222-2222-4222-8222-222222222222"
STAFF_ID = "33333333-3333-4333-8333-333333333333"
METER_SERIES_ID = "44444444-4444-4444-8444-444444444444"
COMMON_SERIES_ID = "55555555-5555-4555-8555-555555555555"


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


def _create_common_v1(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, autocommit=True)) as connection:
        connection.executescript(
            files("building_manager_mini.db").joinpath("schema_v1.sql").read_text(encoding="utf-8")
        )
        connection.execute(
            "INSERT INTO common_settings (singleton, timezone) VALUES (1, 'Asia/Tokyo')"
        )
        connection.execute("PRAGMA user_version = 1")


def test_meter_registration_exposes_the_current_database_only(tmp_path: Path) -> None:
    paths = AppPaths.from_root(tmp_path)

    databases = meter_backup_databases(paths.data_dir)

    assert list(databases) == ["meter-reading"]
    assert databases["meter-reading"].path == paths.db_path


def _insert_link_history(paths: AppPaths) -> None:
    with closing(sqlite3.connect(paths.db_path, autocommit=True)) as conn:
        conn.execute(
            "INSERT INTO physical_meters "
            "(meter_id, location_id, location_name, meter_name, category) "
            "VALUES ('meter', 'l', '場所', '計器', 'water')"
        )
        for definition_id in ("source", "linked"):
            conn.execute(
                "INSERT INTO measurement_definitions "
                "(measurement_definition_id, location_id, display_name, category, unit, "
                "value_schema, multiplier, calculation_method, reading_cycle, purpose, "
                "generation_start_date) "
                "VALUES (?, 'l', '測定', 'water', 'm3', 'decimal_string', '1', "
                "'delta', 'daily_1x', 'operational', '2026-01-01')",
                (definition_id,),
            )
            conn.execute(
                "INSERT INTO meter_assignments "
                "(measurement_definition_id, meter_id, effective_from, multiplier) "
                "VALUES (?, 'meter', '2025-12-31 15:00:00', '1')",
                (definition_id,),
            )
            conn.execute(
                "INSERT INTO measurement_definition_schedules VALUES (?, '2026-01-01', ?, "
                "'2025-12-31 15:00:00')",
                (definition_id, '{"reading_sessions":[{"reading_session":"08:00"}]}'),
            )
        conn.execute(
            "INSERT INTO measurement_definition_links VALUES "
            "('linked', '2026-01-01', 'source', ?, '担当者', NULL, '2026-01-01 00:00:00')",
            (MISSING_STAFF_ID,),
        )


def test_link_history_staff_must_exist_in_common_database(tmp_path: Path) -> None:
    paths = _environment(tmp_path)
    _insert_link_history(paths)
    recovery = meter_recovery_databases(paths.data_dir)["meter-reading"]
    assert recovery.validate_against_common is not None
    with pytest.raises(ValueError, match="共通 DB がありません"):
        recovery.validate_against_common(paths.db_path, None)
    with pytest.raises(ValueError, match="連動履歴の担当者 ID"):
        validate_meter_backup_against_common(paths.db_path, paths.common_db_path)
    with closing(sqlite3.connect(paths.common_db_path, autocommit=True)) as conn:
        conn.execute("INSERT INTO staff VALUES (?, '担当者', 1, '')", (MISSING_STAFF_ID,))
    validate_meter_backup_against_common(paths.db_path, paths.common_db_path)


def test_recovery_database_validation_checks_link_history_against_common(tmp_path: Path) -> None:
    paths = _environment(tmp_path)
    _insert_link_history(paths)
    databases = register_recovery_databases(
        paths,
        meter_recovery_databases(paths.data_dir),
        register_application(initialize_ui=False).database_migrations,
    )
    with pytest.raises(ValueError, match="連動履歴の担当者 ID"):
        validate_recovery_databases(databases)
    with closing(sqlite3.connect(paths.common_db_path, autocommit=True)) as conn:
        conn.execute("INSERT INTO staff VALUES (?, '担当者', 1, '')", (MISSING_STAFF_ID,))
    validate_recovery_databases(databases)


def test_linked_database_is_restored_from_common_zip(tmp_path: Path) -> None:
    paths = _environment(tmp_path)
    _insert_link_history(paths)
    with closing(sqlite3.connect(paths.common_db_path, autocommit=True)) as common:
        common.execute("INSERT INTO staff VALUES (?, '担当者', 1, '')", (MISSING_STAFF_ID,))
    source = tmp_path / "linked.zip"
    _create(paths, source)
    with closing(sqlite3.connect(paths.db_path, autocommit=True)) as meter:
        meter.execute("UPDATE measurement_definitions SET display_name = '変更後'")
    backup_databases = register_backup_databases(paths, meter_backup_databases(paths.data_dir))
    recovery_databases = register_recovery_databases(
        paths,
        meter_recovery_databases(paths.data_dir),
        register_application(initialize_ui=False).database_migrations,
    )
    dependencies = {"meter-reading": lambda: False}
    with prepare_restore_bundle(
        source,
        backup_databases,
        paths.data_dir,
        business_date_dependencies=dependencies,
        safety_margin_bytes=0,
        safety_margin_ratio=0,
    ) as prepared:
        apply_prepared_bundle_restore(
            prepared,
            backup_databases,
            recovery_databases,
            paths.recovery_pending_path,
            paths.safety_backup_root,
            paths.backup_root,
            paths.data_dir,
            operation_id="e" * 32,
            app_version="0.3.0",
            now=lambda: datetime(2026, 12, 1, tzinfo=UTC),
            business_date_dependencies=dependencies,
            skip_automatic_backup=lambda _snapshots: False,
            copy_database=lambda source, destination: copy_database(source, destination),
            validate_set=lambda: validate_recovery_databases(recovery_databases),
        )
    with closing(sqlite3.connect(paths.db_path)) as meter:
        assert meter.execute(
            "SELECT display_name FROM measurement_definitions "
            "WHERE measurement_definition_id='linked'"
        ).fetchone() == ("測定",)
        assert meter.execute("SELECT COUNT(*) FROM measurement_definition_links").fetchone() == (1,)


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


@pytest.mark.parametrize("fail_after_migration", [False, True])
def test_v8_registered_migration_preserves_backup_and_recovers_on_failure(
    tmp_path: Path, fail_after_migration: bool
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    ensure_dirs(paths)
    create_database(paths.common_db_path)
    with closing(sqlite3.connect(paths.db_path, autocommit=True)) as connection:
        connection.executescript(
            files("meter_reading_mini.db").joinpath("schema_v8.sql").read_text(encoding="utf-8")
        )
        connection.execute("PRAGMA user_version = 8")

    registration = register_application(initialize_ui=False)
    original = registration.database_migrations["meter-reading"]
    recovery = register_recovery_databases(
        paths, registration.recovery_databases(paths.data_dir), registration.database_migrations
    )
    backups = register_backup_databases(paths, registration.backup_databases(paths.data_dir))

    def migrate(path: Path) -> None:
        assert paths.recovery_pending_path.exists()
        original.migrate(path)
        if fail_after_migration:
            raise RuntimeError("移行後の検査に失敗")

    migration = replace(original, migrate=migrate)
    migrations = {"meter-reading": migration}

    def validate_set() -> StartupDatabaseState:
        return validate_registered_database_state(
            paths, (registration,), recovery, backups, migrations
        )

    def validate_completed_set() -> None:
        assert validate_set() == StartupDatabaseState.READY

    assert validate_set() == StartupDatabaseState.APPLICATION_MIGRATION_REQUIRED

    def run() -> bool:
        return migrate_registered_application_database(
            paths,
            "meter-reading",
            migration,
            recovery,
            backups,
            app_version="0.3.0",
            validate_set=validate_completed_set,
            validate_rollback_set=lambda: validate_application_migration_rollback(
                paths, recovery, backups, migrations
            ),
        )

    if fail_after_migration:
        with pytest.raises(StartupDatabaseError, match="移行前の DB 状態へ戻しました"):
            run()
        assert original.read_schema_version(paths.db_path) == 8
        assert validate_set() == StartupDatabaseState.APPLICATION_MIGRATION_REQUIRED
    else:
        assert run()
        assert original.read_schema_version(paths.db_path) == SCHEMA_VERSION
        assert validate_set() == StartupDatabaseState.READY

    assert not paths.recovery_pending_path.exists()
    archives = list(paths.backup_root.glob("automatic-*.zip"))
    assert len(archives) == 1
    meter = inspect_bundle_archive(archives[0]).database("meter-reading")
    assert meter is not None and meter.schema_version == 8


def test_v1_common_backup_keeps_v1_and_migrates_only_restore_candidate(tmp_path: Path) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    ensure_dirs(paths)
    _create_common_v1(paths.common_db_path)
    with closing(open_database(paths.db_path, paths.backup_dir, backup_timestamp=lambda: "t")):
        pass
    before = paths.common_db_path.read_bytes()
    databases = register_backup_databases(
        paths,
        meter_backup_databases(paths.data_dir),
    )
    destination = tmp_path / "v1-common-backup.zip"

    manifest = create_backup_bundle(
        destination,
        databases,
        kind="automatic",
        app_version="0.3.0",
        now=lambda: datetime(2026, 12, 1, tzinfo=UTC),
    )

    common = manifest.database("common")
    assert common is not None
    assert common.schema_version == 1
    assert paths.common_db_path.read_bytes() == before

    with prepare_restore_bundle(
        destination,
        databases,
        paths.data_dir,
        business_date_dependencies={"meter-reading": lambda: False},
        safety_margin_bytes=0,
        safety_margin_ratio=0,
    ) as prepared:
        candidate = prepared.preview.databases[0]
        assert candidate.source_schema_version == 1
        assert candidate.candidate_schema_version == 2
        with closing(sqlite3.connect(prepared.candidate_paths["common"])) as connection:
            assert connection.execute("PRAGMA user_version").fetchone() == (2,)

    assert paths.common_db_path.read_bytes() == before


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


def test_restore_candidate_rejects_meter_and_common_with_missing_staff_reference(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = _environment(tmp_path)
    source = tmp_path / "backup.zip"
    _create(paths, source)
    monkeypatch.setattr(
        initial_migration, "list_correction_staff_ids", lambda _connection: [MISSING_STAFF_ID]
    )
    databases = register_backup_databases(
        paths,
        meter_backup_databases(paths.data_dir),
    )
    before = {path: path.read_bytes() for path in (paths.common_db_path, paths.db_path)}

    with pytest.raises(BackupBundleError, match=MISSING_STAFF_ID):
        prepare_restore_bundle(
            source,
            databases,
            paths.data_dir,
            business_date_dependencies={"meter-reading": lambda: False},
            safety_margin_bytes=0,
            safety_margin_ratio=0,
        )

    assert {path: path.read_bytes() for path in before} == before
    assert not list(paths.data_dir.glob(".restore-bundle-*"))


def test_rejects_meter_and_common_databases_from_different_series(tmp_path: Path) -> None:
    paths = _environment(tmp_path)
    with closing(sqlite3.connect(paths.common_db_path, autocommit=True)) as common:
        common.execute(
            "INSERT INTO staff (staff_id, display_name, is_active) VALUES (?, '担当A', 1)",
            (STAFF_ID,),
        )
        common.execute(
            "INSERT INTO staff_legacy_id_map "
            "(source_application, source_database_id, legacy_staff_id, staff_id) "
            "VALUES ('meter-reading', ?, 1, ?)",
            (COMMON_SERIES_ID, STAFF_ID),
        )
    with closing(sqlite3.connect(paths.db_path, autocommit=True)) as meter:
        meter.execute(
            "UPDATE meter_app_metadata SET source_series_id = ? WHERE singleton = 1",
            (METER_SERIES_ID,),
        )

    with pytest.raises(ValueError, match="系統 UUID"):
        validate_meter_backup_against_common(paths.db_path, paths.common_db_path)


def test_accepts_matching_series_with_other_historical_series_mappings(
    tmp_path: Path,
) -> None:
    paths = _environment(tmp_path)
    historical_staff_id = "66666666-6666-4666-8666-666666666666"
    with closing(sqlite3.connect(paths.common_db_path, autocommit=True)) as common:
        for staff_id, name in ((STAFF_ID, "担当A"), (historical_staff_id, "担当B")):
            common.execute(
                "INSERT INTO staff (staff_id, display_name, is_active) VALUES (?, ?, 1)",
                (staff_id, name),
            )
        for series_id, staff_id in (
            (METER_SERIES_ID, STAFF_ID),
            (COMMON_SERIES_ID, historical_staff_id),
        ):
            common.execute(
                "INSERT INTO staff_legacy_id_map "
                "(source_application, source_database_id, legacy_staff_id, staff_id) "
                "VALUES ('meter-reading', ?, 1, ?)",
                (series_id, staff_id),
            )
    with closing(sqlite3.connect(paths.db_path, autocommit=True)) as meter:
        meter.execute(
            "UPDATE meter_app_metadata SET source_series_id = ? WHERE singleton = 1",
            (METER_SERIES_ID,),
        )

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


@pytest.mark.parametrize("version", [7, 8])
def test_zip_with_old_meter_database_is_migrated_only_in_the_restore_candidate(
    tmp_path: Path,
    version: int,
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    ensure_dirs(paths)
    create_database(paths.common_db_path)
    with closing(sqlite3.connect(paths.db_path, autocommit=True)) as connection:
        connection.executescript(
            files("meter_reading_mini.db")
            .joinpath(f"schema_v{version}.sql")
            .read_text(encoding="utf-8")
        )
        connection.execute(f"PRAGMA user_version = {version}")
    before = paths.db_path.read_bytes()
    databases = register_backup_databases(paths, meter_backup_databases(paths.data_dir))
    destination = tmp_path / f"v{version}-backup.zip"

    manifest = create_backup_bundle(
        destination,
        databases,
        kind="user",
        app_version="0.3.0",
        now=lambda: datetime(2026, 12, 1, tzinfo=UTC),
    )

    meter = manifest.database("meter-reading")
    assert meter is not None and meter.schema_version == version
    assert paths.db_path.read_bytes() == before
    with pytest.raises(BundleLineageChoiceRequired):
        prepare_restore_bundle(
            destination,
            databases,
            paths.data_dir,
            business_date_dependencies={"meter-reading": lambda: False},
            safety_margin_bytes=0,
            safety_margin_ratio=0,
        )
    with prepare_restore_bundle(
        destination,
        databases,
        paths.data_dir,
        business_date_dependencies={"meter-reading": lambda: False},
        safety_margin_bytes=0,
        safety_margin_ratio=0,
        lineage_choices={"meter-reading": "separate"},
    ) as prepared:
        candidate = next(
            item for item in prepared.preview.databases if item.database_id == "meter-reading"
        )
        assert (candidate.source_schema_version, candidate.candidate_schema_version) == (
            version,
            SCHEMA_VERSION,
        )
        with closing(sqlite3.connect(prepared.candidate_paths["meter-reading"])) as connection:
            assert connection.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)
            assert connection.execute(
                "SELECT source_series_id FROM meter_app_metadata"
            ).fetchone() == (dict(prepared.preview.lineage_assignments)["meter-reading"],)
            assert connection.execute("SELECT COUNT(*) FROM monthly_reading_dates").fetchone() == (
                0,
            )
    assert paths.db_path.read_bytes() == before
