from __future__ import annotations

import os
import shutil
import sqlite3
from collections.abc import Callable, Mapping
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from typing import NamedTuple

import pytest

import meter_reading_mini.runtime as meter_runtime
from building_manager_mini.core.application_contracts import LegacyRestoreDatabase
from building_manager_mini.core.backup_bundle import BackupBundleError
from building_manager_mini.core.backup_restore_service import (
    BundleRestoreFailure,
    LegacyRestoreResult,
)
from building_manager_mini.core.legacy_restore import (
    AddNewStaff,
    LegacyRestoreChoices,
    LegacyRestoreContext,
    LegacyRestorePlan,
    LegacyRestoreSource,
    LegacyStaffRecord,
    build_legacy_restore_plan,
)
from building_manager_mini.core.recovery import PendingRecoveryError
from building_manager_mini.core.settings_contracts import Staff
from building_manager_mini.db.backup_bundle_restore import DiskUsage
from building_manager_mini.db.legacy_restore import (
    PreparedLegacyRestore,
    _source_identity,
    _validate_current_plan,
    _validate_plan_source,
    _validate_replacement_plan,
    prepare_legacy_restore,
)
from building_manager_mini.db.migrations import (
    open_database as open_common_database,
)
from building_manager_mini.db.migrations import (
    open_database_readonly as open_common_readonly,
)
from building_manager_mini.db.recovery import RegisteredDatabase, recover_pending
from building_manager_mini.db.settings_repository import SQLiteSettingsRepository, transaction
from building_manager_mini.entrypoint import create_backup_restore_service
from building_manager_mini.paths import AppPaths, ensure_dirs
from building_manager_mini.startup import (
    StartupDatabaseState,
    inspect_startup_databases,
    register_backup_databases,
    register_recovery_databases,
    validate_recovery_databases,
)
from meter_reading_mini import initial_migration
from meter_reading_mini.core.errors import MigrationError
from meter_reading_mini.db import legacy_migration
from meter_reading_mini.db.connection import connect, connect_readonly
from meter_reading_mini.db.migrations import (
    SCHEMA_SPECS,
    SCHEMA_VERSION,
    migrate_schema,
)
from meter_reading_mini.db.migrations import (
    open_database as open_meter_database,
)
from meter_reading_mini.initial_migration import (
    InitialMigrationResult,
    migrate_current_root_database,
    migrate_legacy_root_database,
    prepare_legacy_meter_restore_candidate,
)
from meter_reading_mini.runtime import (
    MeterRuntimeDependencies,
    meter_backup_databases,
    meter_database_requires_migration,
    meter_legacy_restore_database,
    meter_recovery_databases,
    prepare_meter_common_database,
    read_meter_series_id,
    repair_missing_meter_series_id,
    should_skip_automatic_bundle_backup,
    validate_meter_reading_database,
)


class _DiskUsage(NamedTuple):
    free: int


class FakeLock:
    def try_acquire(self, timeout_ms: int = 100) -> bool:
        return True

    def release(self) -> None:
        pass


def _create_v6_database(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, autocommit=True)) as connection:
        spec = SCHEMA_SPECS[6]
        for table in spec.tables:
            connection.execute(table.sql)
        for index in spec.indexes:
            connection.execute(index.sql)
        for trigger in spec.triggers:
            connection.execute(trigger.sql)
        connection.execute("PRAGMA user_version = 6")
        connection.executemany(
            "INSERT INTO staff (id, name, is_active) VALUES (?, ?, ?)",
            [(1, "担当A", 1), (5, "無効担当", 0)],
        )
        connection.execute(
            "INSERT INTO meter_app_settings (setting_key, setting_value, updated_at) "
            "VALUES ('app.timezone.v1', 'America/Los_Angeles', '2026-02-04 03:00:00')"
        )


def test_legacy_restore_registration_reads_v6_version_before_schema_validation(
    tmp_path: Path,
) -> None:
    source = tmp_path / "legacy-v6.db"
    _create_v6_database(source)

    assert meter_legacy_restore_database().read_schema_version(source) == 6


def test_new_database_has_current_series_for_legacy_restore(tmp_path: Path) -> None:
    database_path = tmp_path / "new-meter.db"
    with closing(
        open_meter_database(
            database_path,
            tmp_path / "backups",
            backup_timestamp=lambda: "20261201-000000",
        )
    ):
        pass

    assert read_meter_series_id(database_path) is not None


def _create_legacy_version(path: Path, version: int) -> None:
    with closing(sqlite3.connect(path, autocommit=True)) as connection:
        for definition in (
            *SCHEMA_SPECS[1].tables,
            *SCHEMA_SPECS[1].indexes,
            *SCHEMA_SPECS[1].triggers,
        ):
            connection.execute(definition.sql)
        connection.execute("PRAGMA user_version = 1")
        if version > 1:
            migrate_schema(connection, 1, version)
        connection.executemany(
            "INSERT INTO staff (id, name, is_active) VALUES (?, ?, ?)",
            [(1, "担当A", 1), (2, "無効担当", 0)],
        )
        connection.execute(
            "INSERT INTO meter_app_settings (setting_key, setting_value, updated_at) "
            "VALUES ('app.timezone.v1', 'America/Los_Angeles', '2026-02-04 03:00:00')"
        )


def _paths(tmp_path: Path) -> AppPaths:
    paths = AppPaths.from_root(tmp_path / "data")
    ensure_dirs(paths)
    return paths


def _write_current_database_files(paths: AppPaths) -> tuple[bytes, bytes]:
    paths.common_db_path.parent.mkdir(parents=True, exist_ok=True)
    paths.common_db_path.write_bytes(b"current common database")
    paths.db_path.parent.mkdir(parents=True, exist_ok=True)
    paths.db_path.write_bytes(b"current meter database")
    return paths.common_db_path.read_bytes(), paths.db_path.read_bytes()


def _current_database_files(paths: AppPaths) -> tuple[bytes, bytes]:
    return paths.common_db_path.read_bytes(), paths.db_path.read_bytes()


def _database_dump(path: Path) -> tuple[str, ...]:
    with closing(
        sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, autocommit=True)
    ) as connection:
        connection.execute("PRAGMA query_only = ON")
        return tuple(connection.iterdump())


@pytest.mark.parametrize("version", range(1, 7))
def test_legacy_restore_candidate_migrates_all_supported_versions_without_touching_sources(
    tmp_path: Path, version: int
) -> None:
    paths = _paths(tmp_path)
    current_before = _write_current_database_files(paths)
    source = tmp_path / f"legacy-v{version}.db"
    _create_legacy_version(source, version)
    source_before = (sha256(source.read_bytes()).digest(), source.stat().st_mtime_ns)

    with prepare_legacy_meter_restore_candidate(source, paths) as candidate:
        assert candidate.source_schema_version == version
        assert candidate.candidate_path.is_file()
        with closing(connect_readonly(candidate.candidate_path)) as meter:
            assert meter.execute("PRAGMA user_version").fetchone() == (6,)
        assert candidate.legacy_settings.timezone == "America/Los_Angeles"
        assert [
            (row.staff_id, row.name, row.is_active, row.correction_reference_count)
            for row in candidate.legacy_settings.staff
        ] == [(1, "担当A", True, 0), (2, "無効担当", False, 0)]
        temporary_parent = candidate.candidate_path.parent

    assert not temporary_parent.exists()
    assert not list(paths.data_dir.glob(".legacy-meter-restore-*"))
    assert (sha256(source.read_bytes()).digest(), source.stat().st_mtime_ns) == source_before
    assert (paths.common_db_path.read_bytes(), paths.db_path.read_bytes()) == current_before


@pytest.mark.parametrize(
    ("version", "message"),
    [(0, "サポートされていません"), (7, "より新しい")],
)
def test_legacy_restore_candidate_rejects_versions_outside_v1_to_v6(
    tmp_path: Path, version: int, message: str
) -> None:
    paths = _paths(tmp_path)
    current_before = _write_current_database_files(paths)
    source = tmp_path / "unsupported.db"
    _create_v6_database(source)
    with closing(sqlite3.connect(source, autocommit=True)) as connection:
        connection.execute(f"PRAGMA user_version = {version}")
    before = (sha256(source.read_bytes()).digest(), source.stat().st_mtime_ns)

    with (
        pytest.raises(MigrationError, match=message),
        prepare_legacy_meter_restore_candidate(source, paths),
    ):
        pytest.fail("未対応版の候補を返してはいけません")

    assert not list(paths.data_dir.glob(".legacy-meter-restore-*"))
    assert (sha256(source.read_bytes()).digest(), source.stat().st_mtime_ns) == before
    assert _current_database_files(paths) == current_before


@pytest.mark.parametrize("source_contents", [b"not SQLite", b"SQLite format 3\x00broken"])
def test_legacy_restore_candidate_rejects_non_sqlite_and_corrupt_files(
    tmp_path: Path, source_contents: bytes
) -> None:
    paths = _paths(tmp_path)
    current_before = _write_current_database_files(paths)
    source = tmp_path / "invalid.db"
    source.write_bytes(source_contents)
    before = (sha256(source.read_bytes()).digest(), source.stat().st_mtime_ns)

    with (
        pytest.raises((BackupBundleError, MigrationError)),
        prepare_legacy_meter_restore_candidate(source, paths),
    ):
        pytest.fail("不正な SQLite ファイルの候補を返してはいけません")

    assert not list(paths.data_dir.glob(".legacy-meter-restore-*"))
    assert (sha256(source.read_bytes()).digest(), source.stat().st_mtime_ns) == before
    assert _current_database_files(paths) == current_before


def test_legacy_restore_candidate_rejects_invalid_schema_and_timezone(
    tmp_path: Path,
) -> None:
    paths = _paths(tmp_path)
    current_before = _write_current_database_files(paths)
    schema_invalid = tmp_path / "bad-schema.db"
    with closing(sqlite3.connect(schema_invalid, autocommit=True)) as connection:
        connection.execute("PRAGMA user_version = 6")
    schema_before = (
        sha256(schema_invalid.read_bytes()).digest(),
        schema_invalid.stat().st_mtime_ns,
    )

    with (
        pytest.raises(MigrationError, match="スキーマが不正"),
        prepare_legacy_meter_restore_candidate(schema_invalid, paths),
    ):
        pytest.fail("不正なスキーマ候補を返してはいけません")

    bad_timezone = tmp_path / "bad-timezone.db"
    _create_v6_database(bad_timezone)
    with closing(sqlite3.connect(bad_timezone, autocommit=True)) as connection:
        connection.execute(
            "UPDATE meter_app_settings SET setting_value = 'Invalid/Timezone' "
            "WHERE setting_key = 'app.timezone.v1'"
        )
    timezone_before = (sha256(bad_timezone.read_bytes()).digest(), bad_timezone.stat().st_mtime_ns)
    with (
        pytest.raises(MigrationError, match="業務タイムゾーンが不正"),
        prepare_legacy_meter_restore_candidate(bad_timezone, paths),
    ):
        pytest.fail("不正なタイムゾーン候補を返してはいけません")

    assert not list(paths.data_dir.glob(".legacy-meter-restore-*"))
    assert (
        sha256(schema_invalid.read_bytes()).digest(),
        schema_invalid.stat().st_mtime_ns,
    ) == schema_before
    assert (
        sha256(bad_timezone.read_bytes()).digest(),
        bad_timezone.stat().st_mtime_ns,
    ) == timezone_before
    assert _current_database_files(paths) == current_before


def test_legacy_restore_candidate_defaults_missing_timezone_to_tokyo(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    source = tmp_path / "legacy.db"
    _create_v6_database(source)
    with closing(sqlite3.connect(source, autocommit=True)) as connection:
        connection.execute("DELETE FROM meter_app_settings WHERE setting_key = 'app.timezone.v1'")

    with prepare_legacy_meter_restore_candidate(source, paths) as candidate:
        assert candidate.legacy_settings.timezone == "Asia/Tokyo"


def test_legacy_restore_candidate_accepts_initial_migration_automatic_backup(
    tmp_path: Path,
) -> None:
    paths = _paths(tmp_path)
    _create_v6_database(paths.db_path)
    migration_result = _migrate_current(paths)
    assert migration_result.automatic_backup_path is not None
    source = migration_result.automatic_backup_path
    source_before = (sha256(source.read_bytes()).digest(), source.stat().st_mtime_ns)

    with prepare_legacy_meter_restore_candidate(source, paths) as candidate:
        assert candidate.source_schema_version == 6
        assert candidate.legacy_settings.timezone == "America/Los_Angeles"

    assert (sha256(source.read_bytes()).digest(), source.stat().st_mtime_ns) == source_before
    assert not list(paths.data_dir.glob(".legacy-meter-restore-*"))


def _legacy_restore_plan(paths: AppPaths, source: Path, *, separate: bool) -> LegacyRestorePlan:
    with prepare_legacy_meter_restore_candidate(source, paths) as candidate:
        legacy_staff = tuple(
            LegacyStaffRecord(
                row.staff_id,
                row.name,
                row.is_active,
                row.correction_reference_count,
            )
            for row in candidate.legacy_settings.staff
        )
        legacy_timezone = candidate.legacy_settings.timezone
    with (
        closing(open_common_readonly(paths.common_db_path)) as common,
        closing(connect_readonly(paths.db_path)) as meter,
    ):
        repository = SQLiteSettingsRepository(common)
        current_staff = tuple(repository.list_staff(include_inactive=True))
        series_id = str(
            meter.execute(
                "SELECT source_series_id FROM meter_app_metadata WHERE singleton = 1"
            ).fetchone()[0]
        )
        mapping = repository.list_legacy_staff_id_map("meter-reading", series_id)
        timezone = repository.get_timezone()
    context = LegacyRestoreContext(
        legacy_staff,
        legacy_timezone,
        True,
        series_id,
        current_staff,
        mapping,
        timezone,
        False,
    )
    choices = (
        LegacyRestoreChoices(
            "separate",
            tuple(
                AddNewStaff(item.legacy_staff_id, f"復元担当{item.legacy_staff_id}")
                for item in legacy_staff
            ),
            confirm_timezone_change=legacy_timezone != timezone,
        )
        if separate
        else LegacyRestoreChoices("same")
    )
    return build_legacy_restore_plan(context, choices)


def _prepare_legacy_restore(
    paths: AppPaths,
    source: Path,
    plan: LegacyRestorePlan,
    *,
    meter_restore: LegacyRestoreDatabase | None = None,
    has_business_date_dependencies: Callable[[], object] | None = None,
    skip_automatic_backup: Callable[[Mapping[str, Path]], object] | None = None,
    disk_usage: DiskUsage | None = None,
) -> PreparedLegacyRestore:
    return prepare_legacy_restore(
        source,
        plan,
        data_root=paths.data_dir,
        common_database_path=paths.common_db_path,
        meter_database_path=paths.db_path,
        meter_restore=meter_restore or meter_legacy_restore_database(),
        has_business_date_dependencies=has_business_date_dependencies or (lambda: False),
        skip_automatic_backup=skip_automatic_backup or (lambda _databases: False),
        disk_usage=disk_usage or shutil.disk_usage,
    )


def _legacy_restore_service(paths: AppPaths, legacy_database_path: Path | None = None):
    recovery_databases = _databases(paths)
    app_backup_databases = meter_backup_databases(paths.data_dir)
    backup_databases = register_backup_databases(paths, app_backup_databases)
    return create_backup_restore_service(
        paths,
        backup_databases,
        recovery_databases,
        business_date_dependencies={"meter-reading": lambda: False},
        skip_automatic_backup=lambda snapshots: should_skip_automatic_bundle_backup(
            snapshots, app_backup_databases
        ),
        validate_set=lambda: validate_recovery_databases(recovery_databases),
        app_version="0.3.0",
        legacy_restore_database=meter_legacy_restore_database(),
        legacy_database_path=legacy_database_path,
    )


def test_legacy_restore_prepares_separate_series_candidates_and_keeps_current_databases(
    tmp_path: Path,
) -> None:
    paths = _paths(tmp_path)
    _create_v6_database(paths.db_path)
    _migrate_current(paths)
    source = tmp_path / "legacy-restore.db"
    _create_v6_database(source)
    with closing(sqlite3.connect(source, autocommit=True)) as connection:
        connection.execute(
            "UPDATE meter_app_settings SET setting_value = 'Asia/Tokyo' "
            "WHERE setting_key = 'app.timezone.v1'"
        )
    source_before = (sha256(source.read_bytes()).digest(), source.stat().st_mtime_ns)
    current_before = (
        sha256(paths.common_db_path.read_bytes()).digest(),
        sha256(paths.db_path.read_bytes()).digest(),
    )
    plan = _legacy_restore_plan(paths, source, separate=True)

    with _prepare_legacy_restore(paths, source, plan) as prepared:
        assert prepared.preview.source_schema_version == 6
        assert prepared.preview.source_timezone == "Asia/Tokyo"
        assert prepared.preview.source_record_counts
        assert prepared.preview.will_create_automatic_backup is True
        assert set(prepared.candidate_paths) == {"common", "meter-reading"}
        prepared.verify(source, plan)

        with (
            closing(open_common_readonly(prepared.candidate_paths["common"])) as common,
            closing(connect_readonly(prepared.candidate_paths["meter-reading"])) as meter,
        ):
            repository = SQLiteSettingsRepository(common)
            assert repository.get_timezone() == "Asia/Tokyo"
            assert len(repository.list_staff(include_inactive=True)) == 4
            assert meter.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)
            series_id = meter.execute(
                "SELECT source_series_id FROM meter_app_metadata WHERE singleton = 1"
            ).fetchone()[0]
            assert series_id == plan.source_series_id
            assert repository.list_legacy_staff_id_map("meter-reading", series_id) == dict(
                plan.staff_id_map
            )

    assert (sha256(source.read_bytes()).digest(), source.stat().st_mtime_ns) == source_before
    assert (
        sha256(paths.common_db_path.read_bytes()).digest(),
        sha256(paths.db_path.read_bytes()).digest(),
    ) == current_before
    assert not list(paths.data_dir.glob(".legacy-restore-*"))


def test_legacy_restore_reuses_same_series_without_common_candidate(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    _create_v6_database(paths.db_path)
    _migrate_current(paths)
    source = tmp_path / "legacy-same-series.db"
    _create_v6_database(source)
    plan = _legacy_restore_plan(paths, source, separate=False)
    common_before = sha256(paths.common_db_path.read_bytes()).digest()

    with _prepare_legacy_restore(paths, source, plan) as prepared:
        assert prepared.preview.plan.series_choice == "same"
        assert set(prepared.candidate_paths) == {"meter-reading"}
        prepared.verify(source, plan)
        with closing(connect_readonly(prepared.candidate_paths["meter-reading"])) as meter:
            assert meter.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)

    assert sha256(paths.common_db_path.read_bytes()).digest() == common_before


def test_legacy_restore_revalidation_ignores_empty_sqlite_sidecars(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    _create_v6_database(paths.db_path)
    _migrate_current(paths)
    source = tmp_path / "legacy-empty-sidecars.db"
    _create_v6_database(source)
    plan = _legacy_restore_plan(paths, source, separate=False)

    with _prepare_legacy_restore(paths, source, plan) as prepared:
        Path(f"{paths.db_path}-wal").write_bytes(b"")
        Path(f"{paths.db_path}-journal").write_bytes(b"")
        prepared.verify(source, plan)


def test_legacy_restore_same_series_accepts_an_older_staff_snapshot(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    _create_v6_database(paths.db_path)
    _migrate_current(paths)
    source = tmp_path / "legacy-older-staff.db"
    _create_v6_database(source)
    with closing(sqlite3.connect(source, autocommit=True)) as connection:
        connection.execute("DELETE FROM staff WHERE id = 5")
    plan = _legacy_restore_plan(paths, source, separate=False)

    with _prepare_legacy_restore(paths, source, plan) as prepared:
        assert len(prepared.preview.plan.staff_matches) == 1
        with closing(connect_readonly(prepared.candidate_paths["meter-reading"])) as meter:
            assert meter.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)
        with closing(open_common_readonly(paths.common_db_path)) as common:
            assert (
                len(
                    SQLiteSettingsRepository(common).list_legacy_staff_id_map(
                        "meter-reading", plan.source_series_id
                    )
                )
                == 2
            )


def test_legacy_restore_plan_change_invalidates_and_discards_candidate(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    _create_v6_database(paths.db_path)
    _migrate_current(paths)
    source = tmp_path / "legacy-plan-change.db"
    _create_v6_database(source)
    plan = _legacy_restore_plan(paths, source, separate=False)
    prepared = _prepare_legacy_restore(paths, source, plan)
    candidate = prepared.candidate_paths["meter-reading"]

    with pytest.raises(BackupBundleError, match="照合計画が変わりました"):
        prepared.verify(source, replace(plan, series_choice="separate"))

    assert not candidate.exists()
    assert not list(paths.data_dir.glob(".legacy-restore-*"))


def test_legacy_restore_source_path_change_invalidates_candidate(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    _create_v6_database(paths.db_path)
    _migrate_current(paths)
    source = tmp_path / "legacy-path-change.db"
    _create_v6_database(source)
    plan = _legacy_restore_plan(paths, source, separate=False)
    prepared = _prepare_legacy_restore(paths, source, plan)
    candidate = prepared.candidate_paths["meter-reading"]

    with pytest.raises(BackupBundleError, match="復元元が変わりました"):
        prepared.verify(source.with_name("another.db"), plan)

    assert not candidate.exists()


def test_legacy_restore_source_change_invalidates_and_discards_candidate(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    _create_v6_database(paths.db_path)
    _migrate_current(paths)
    source = tmp_path / "legacy-source-change.db"
    _create_v6_database(source)
    plan = _legacy_restore_plan(paths, source, separate=False)
    prepared = _prepare_legacy_restore(paths, source, plan)
    candidate = prepared.candidate_paths["meter-reading"]
    source.write_bytes(source.read_bytes() + b"changed")

    with pytest.raises(BackupBundleError, match="復元元ファイル"):
        prepared.verify(source, plan)

    assert not candidate.exists()
    assert not list(paths.data_dir.glob(".legacy-restore-*"))


def test_legacy_restore_current_database_change_invalidates_candidate(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    _create_v6_database(paths.db_path)
    _migrate_current(paths)
    source = tmp_path / "legacy-current-change.db"
    _create_v6_database(source)
    plan = _legacy_restore_plan(paths, source, separate=False)
    prepared = _prepare_legacy_restore(paths, source, plan)
    candidate = prepared.candidate_paths["meter-reading"]
    with paths.db_path.open("ab") as stream:
        stream.write(b"changed")

    with pytest.raises(BackupBundleError, match="現行 meter-reading DB が変更"):
        prepared.verify(source, plan)

    assert not candidate.exists()


def test_legacy_restore_rejects_timezone_change_when_dependencies_are_present_or_unknown(
    tmp_path: Path,
) -> None:
    paths = _paths(tmp_path)
    _create_v6_database(paths.db_path)
    _migrate_current(paths)
    source = tmp_path / "legacy-timezone-guard.db"
    _create_v6_database(source)
    with closing(sqlite3.connect(source, autocommit=True)) as connection:
        connection.execute(
            "UPDATE meter_app_settings SET setting_value = 'Asia/Tokyo' "
            "WHERE setting_key = 'app.timezone.v1'"
        )
    plan = _legacy_restore_plan(paths, source, separate=True)

    for dependency_result in (True, None):
        with pytest.raises(BackupBundleError, match="業務日依存データ"):
            _prepare_legacy_restore(
                paths,
                source,
                plan,
                has_business_date_dependencies=lambda result=dependency_result: result,
            )

    assert not list(paths.data_dir.glob(".legacy-restore-*"))


def test_legacy_restore_checks_space_before_creating_candidates(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    _create_v6_database(paths.db_path)
    _migrate_current(paths)
    source = tmp_path / "legacy-space-check.db"
    _create_v6_database(source)
    plan = _legacy_restore_plan(paths, source, separate=False)

    with pytest.raises(BackupBundleError, match="空き容量がありません"):
        _prepare_legacy_restore(
            paths,
            source,
            plan,
            disk_usage=lambda _path: _DiskUsage(0),
        )

    assert not list(paths.data_dir.glob(".legacy-restore-*"))


def test_legacy_restore_rejects_missing_common_database_before_candidate_creation(
    tmp_path: Path,
) -> None:
    paths = _paths(tmp_path)
    _create_v6_database(paths.db_path)
    _migrate_current(paths)
    source = tmp_path / "legacy-no-common.db"
    _create_v6_database(source)
    plan = _legacy_restore_plan(paths, source, separate=False)
    paths.common_db_path.unlink()

    with pytest.raises(BackupBundleError, match="共通 DB がない"):
        _prepare_legacy_restore(paths, source, plan)

    assert not list(paths.data_dir.glob(".legacy-restore-*"))


def test_legacy_restore_candidate_rejects_missing_workspace(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    _create_v6_database(paths.db_path)
    _migrate_current(paths)
    source = tmp_path / "legacy-no-workspace.db"
    _create_v6_database(source)
    plan = _legacy_restore_plan(paths, source, separate=False)

    with pytest.raises(BackupBundleError, match="一時候補の保存先がありません"):
        prepare_legacy_restore(
            source,
            plan,
            data_root=tmp_path / "missing-workspace",
            common_database_path=paths.common_db_path,
            meter_database_path=paths.db_path,
            meter_restore=meter_legacy_restore_database(),
            has_business_date_dependencies=lambda: False,
            skip_automatic_backup=lambda _items: False,
        )


def test_legacy_restore_preview_can_skip_automatic_bundle_backup(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    _create_v6_database(paths.db_path)
    _migrate_current(paths)
    source = tmp_path / "legacy-skip-backup.db"
    _create_v6_database(source)
    plan = _legacy_restore_plan(paths, source, separate=False)

    with _prepare_legacy_restore(
        paths,
        source,
        plan,
        skip_automatic_backup=lambda _databases: True,
    ) as prepared:
        assert prepared.preview.will_create_automatic_backup is False


def test_legacy_restore_rejects_non_boolean_backup_decision_and_cleans_candidates(
    tmp_path: Path,
) -> None:
    paths = _paths(tmp_path)
    _create_v6_database(paths.db_path)
    _migrate_current(paths)
    source = tmp_path / "legacy-invalid-backup-decision.db"
    _create_v6_database(source)
    plan = _legacy_restore_plan(paths, source, separate=False)

    with pytest.raises(BackupBundleError, match="判定結果が不正"):
        _prepare_legacy_restore(paths, source, plan, skip_automatic_backup=lambda _items: None)

    assert not list(paths.data_dir.glob(".legacy-restore-*"))


def test_legacy_restore_candidate_rejects_wrong_meter_candidate_path(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    _create_v6_database(paths.db_path)
    _migrate_current(paths)
    source_path = tmp_path / "legacy-wrong-candidate.db"
    _create_v6_database(source_path)
    plan = _legacy_restore_plan(paths, source_path, separate=False)
    restore_database = meter_legacy_restore_database()
    prepare_candidate = restore_database.prepare_candidate

    def prepare_wrong_path(source: Path, candidate: Path):
        source_info = prepare_candidate(source, candidate)
        return replace(source_info, candidate_path=candidate.parent / "other.db")

    restore_database = replace(restore_database, prepare_candidate=prepare_wrong_path)
    with pytest.raises(BackupBundleError, match="候補の保存先が不正"):
        _prepare_legacy_restore(paths, source_path, plan, meter_restore=restore_database)

    assert not list(paths.data_dir.glob(".legacy-restore-*"))


def test_legacy_restore_rejects_invalid_plan_shapes(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    _create_v6_database(paths.db_path)
    _migrate_current(paths)
    source = tmp_path / "legacy-invalid-plan.db"
    _create_v6_database(source)
    plan = _legacy_restore_plan(paths, source, separate=True)
    invalid_plans = (
        replace(plan, replacement_database_ids=("meter-reading",)),
        replace(plan, staff_id_map=plan.staff_id_map + plan.staff_id_map[:1]),
        replace(plan, mapping_additions=()),
        replace(plan, mapping_additions=plan.mapping_additions + plan.mapping_additions[:1]),
        replace(plan, staff_to_add=()),
    )

    for invalid_plan in invalid_plans:
        with pytest.raises(BackupBundleError):
            _validate_replacement_plan(invalid_plan)


def test_legacy_restore_plan_validation_matches_source_and_current_state(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    _create_v6_database(paths.db_path)
    _migrate_current(paths)
    source_path = tmp_path / "legacy-plan-validation.db"
    _create_v6_database(source_path)
    same_series_plan = _legacy_restore_plan(paths, source_path, separate=False)
    separate_plan = _legacy_restore_plan(paths, source_path, separate=True)
    legacy_source = LegacyRestoreSource(
        6,
        tmp_path / "unused-candidate.db",
        (
            LegacyStaffRecord(1, "担当A", True, 0),
            LegacyStaffRecord(5, "無効担当", False, 0),
        ),
        "America/Los_Angeles",
    )
    with pytest.raises(BackupBundleError, match="全件"):
        _validate_plan_source(
            replace(same_series_plan, staff_id_map=same_series_plan.staff_id_map[:1]),
            legacy_source,
        )
    with pytest.raises(BackupBundleError, match="業務タイムゾーン"):
        _validate_plan_source(replace(same_series_plan, timezone="Asia/Tokyo"), legacy_source)
    with pytest.raises(BackupBundleError, match="担当者情報"):
        _validate_plan_source(
            replace(
                separate_plan,
                staff_to_add=(
                    replace(separate_plan.staff_to_add[0], display_name=""),
                    *separate_plan.staff_to_add[1:],
                ),
            ),
            legacy_source,
        )

    same_map = dict(same_series_plan.staff_id_map)
    existing_ids = set(same_map.values())
    with pytest.raises(BackupBundleError, match="系統 UUID"):
        _validate_current_plan(
            same_series_plan,
            "00000000-0000-0000-0000-000000000000",
            existing_ids,
            same_map,
        )
    with pytest.raises(BackupBundleError, match="共通 DB にありません"):
        _validate_current_plan(
            same_series_plan,
            same_series_plan.source_series_id,
            set(),
            same_map,
        )
    with pytest.raises(BackupBundleError):
        _validate_current_plan(
            same_series_plan,
            same_series_plan.source_series_id,
            existing_ids,
            {},
        )

    with pytest.raises(BackupBundleError, match="衝突"):
        _validate_current_plan(
            separate_plan,
            same_series_plan.source_series_id,
            existing_ids,
            {99: "00000000-0000-0000-0000-000000000099"},
        )


def test_legacy_restore_source_identity_requires_a_stable_single_file(tmp_path: Path) -> None:
    missing = tmp_path / "missing.db"
    with pytest.raises(BackupBundleError, match="ありません"):
        _source_identity(missing)
    source = tmp_path / "identity.db"
    source.write_bytes(b"SQLite file")
    linked_source = tmp_path / "identity-linked.db"
    os.link(source, linked_source)
    with pytest.raises(BackupBundleError, match="通常の単独ファイル"):
        _source_identity(source)


def test_legacy_restore_candidate_failure_cleans_workspace_without_touching_databases(
    tmp_path: Path,
) -> None:
    paths = _paths(tmp_path)
    _create_v6_database(paths.db_path)
    _migrate_current(paths)
    source = tmp_path / "legacy-failure.db"
    _create_v6_database(source)
    plan = _legacy_restore_plan(paths, source, separate=True)
    current_before = (
        sha256(paths.common_db_path.read_bytes()).digest(),
        sha256(paths.db_path.read_bytes()).digest(),
    )
    meter_restore = replace(
        meter_legacy_restore_database(),
        validate_set=lambda *_args: (_ for _ in ()).throw(ValueError("候補検査失敗")),
    )

    with pytest.raises(BackupBundleError, match="候補を作成・検査"):
        _prepare_legacy_restore(paths, source, plan, meter_restore=meter_restore)

    assert (
        sha256(paths.common_db_path.read_bytes()).digest(),
        sha256(paths.db_path.read_bytes()).digest(),
    ) == current_before
    assert not list(paths.data_dir.glob(".legacy-restore-*"))


def test_legacy_restore_candidate_refuses_insufficient_space_before_creating_temp_files(
    tmp_path: Path,
) -> None:
    paths = _paths(tmp_path)
    current_before = _write_current_database_files(paths)
    source = tmp_path / "legacy.db"
    _create_v6_database(source)
    source_before = (sha256(source.read_bytes()).digest(), source.stat().st_mtime_ns)

    with (
        pytest.raises(BackupBundleError, match="空き容量がありません"),
        prepare_legacy_meter_restore_candidate(
            source, paths, disk_usage=lambda _path: _DiskUsage(0)
        ),
    ):
        pytest.fail("空き容量不足時に候補を作ってはいけません")

    assert not list(paths.data_dir.glob(".legacy-meter-restore-*"))
    assert (sha256(source.read_bytes()).digest(), source.stat().st_mtime_ns) == source_before
    assert _current_database_files(paths) == current_before


def _databases(paths: AppPaths) -> Mapping[str, RegisteredDatabase]:
    return register_recovery_databases(paths, meter_recovery_databases(paths.data_dir))


def _migrate_current(paths: AppPaths) -> InitialMigrationResult:
    return migrate_current_root_database(
        paths, _databases(paths), validate_meter_database=validate_meter_reading_database
    )


def _migrate_legacy(paths: AppPaths, legacy: Path) -> bool:
    return migrate_legacy_root_database(
        paths, legacy, _databases(paths), lock_factory=lambda _path: FakeLock()
    )


def _staff_rows(path: Path) -> list[tuple[object, ...]]:
    with closing(connect_readonly(path)) as connection:
        return connection.execute("SELECT id, name, is_active FROM staff ORDER BY id").fetchall()


def _assert_original_v6(paths: AppPaths) -> None:
    assert not paths.common_db_path.exists()
    assert not paths.recovery_pending_path.exists()
    with closing(connect_readonly(paths.db_path)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (6,)
    assert _staff_rows(paths.db_path) == [(1, "担当A", 1), (5, "無効担当", 0)]
    for suffix in ("-wal", "-shm", "-journal"):
        assert not Path(f"{paths.db_path}{suffix}").exists()
    assert not list(paths.meter_reading_dir.glob(".*"))


def _assert_pair_published(paths: AppPaths) -> None:
    assert not paths.recovery_pending_path.exists()
    assert not list(paths.safety_backup_root.glob("*"))
    assert paths.db_path.stat().st_nlink == 1
    assert paths.common_db_path.stat().st_nlink == 1
    with (
        closing(connect_readonly(paths.db_path)) as meter,
        closing(open_common_readonly(paths.common_db_path)) as common,
    ):
        assert meter.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)
        series_id = meter.execute("SELECT source_series_id FROM meter_app_metadata").fetchone()[0]
        repository = SQLiteSettingsRepository(common)
        mapping = repository.list_legacy_staff_id_map("meter-reading", series_id)
        assert sorted(mapping) == [1, 5]
        assert repository.get_timezone() == "America/Los_Angeles"
    assert not list(paths.meter_reading_dir.glob(".*"))


def test_current_root_migration_publishes_pair_and_keeps_standalone_backup(
    tmp_path: Path,
) -> None:
    paths = _paths(tmp_path)
    _create_v6_database(paths.db_path)

    result = _migrate_current(paths)

    _assert_pair_published(paths)
    assert result.automatic_backup_path is not None
    assert result.automatic_backup_path.parent == paths.backup_root
    assert result.automatic_backup_path.suffix == ".db"
    assert _staff_rows(result.automatic_backup_path) == [(1, "担当A", 1), (5, "無効担当", 0)]
    with closing(connect_readonly(result.automatic_backup_path)) as backup:
        assert backup.execute("PRAGMA user_version").fetchone() == (6,)
    assert not list(paths.backup_root.glob("*.partial"))
    assert (
        inspect_startup_databases(
            paths, None, meter_requires_migration=meter_database_requires_migration
        )
        is StartupDatabaseState.READY
    )


def test_initial_migration_backup_restores_same_series_without_adding_staff(
    tmp_path: Path,
) -> None:
    paths = _paths(tmp_path)
    _create_v6_database(paths.db_path)
    migration = _migrate_current(paths)
    assert migration.automatic_backup_path is not None
    staff_added_after_migration = Staff(
        "00000000-0000-4000-8000-000000000099", "移行後の担当", True, ""
    )
    with closing(open_common_database(paths.common_db_path)) as common, transaction(common):
        SQLiteSettingsRepository(common).insert_staff(staff_added_after_migration)

    plan = _legacy_restore_plan(paths, migration.automatic_backup_path, separate=False)
    assert plan.mapping_additions == ()
    assert plan.staff_to_add == ()
    service = _legacy_restore_service(paths)
    session = service.prepare_legacy_restore(migration.automatic_backup_path, plan)

    result = service.restore(session)

    assert isinstance(result, LegacyRestoreResult)
    assert result.series_choice == "same"
    assert result.added_staff_count == 0
    assert result.automatic_backup_path is not None
    assert result.automatic_backup_path.suffix == ".zip"
    with closing(open_common_readonly(paths.common_db_path)) as common:
        repository = SQLiteSettingsRepository(common)
        staff = repository.list_staff(include_inactive=True)
        assert staff_added_after_migration in staff
        assert len(staff) == 3
        assert repository.list_legacy_staff_id_map("meter-reading", plan.source_series_id) == dict(
            plan.staff_id_map
        )
    assert migration.automatic_backup_path.is_file()
    assert not paths.recovery_pending_path.exists()


@pytest.mark.parametrize("fail_recovery", [False, True])
def test_legacy_restore_failure_rolls_back_staff_mapping_and_timezone(
    tmp_path: Path, fail_recovery: bool
) -> None:
    paths = _paths(tmp_path)
    _create_v6_database(paths.db_path)
    _migrate_current(paths)
    source = tmp_path / "legacy-separate-series.db"
    _create_v6_database(source)
    with closing(sqlite3.connect(source, autocommit=True)) as connection:
        connection.execute(
            "UPDATE meter_app_settings SET setting_value = 'Asia/Tokyo' "
            "WHERE setting_key = 'app.timezone.v1'"
        )
    plan = _legacy_restore_plan(paths, source, separate=True)
    common_before = _database_dump(paths.common_db_path)
    meter_before = _database_dump(paths.db_path)
    validation_calls = 0

    def fail_final_validation_once() -> None:
        nonlocal validation_calls
        validation_calls += 1
        if validation_calls == 1:
            with closing(open_common_readonly(paths.common_db_path)) as common:
                repository = SQLiteSettingsRepository(common)
                assert repository.get_timezone() == "Asia/Tokyo"
                assert len(repository.list_staff(include_inactive=True)) == 4
                assert repository.list_legacy_staff_id_map(
                    "meter-reading", plan.source_series_id
                ) == dict(plan.mapping_additions)
            raise ValueError("最終整合性検査失敗")
        if fail_recovery:
            raise ValueError("復旧時の整合性検査失敗")
        validate_recovery_databases(_databases(paths))

    recovery_databases = _databases(paths)
    app_backup_databases = meter_backup_databases(paths.data_dir)
    backup_databases = register_backup_databases(paths, app_backup_databases)
    service = create_backup_restore_service(
        paths,
        backup_databases,
        recovery_databases,
        business_date_dependencies={"meter-reading": lambda: False},
        skip_automatic_backup=lambda snapshots: should_skip_automatic_bundle_backup(
            snapshots, app_backup_databases
        ),
        validate_set=fail_final_validation_once,
        app_version="0.3.0",
        legacy_restore_database=meter_legacy_restore_database(),
    )
    session = service.prepare_legacy_restore(source, plan)

    with pytest.raises(BundleRestoreFailure) as failure:
        service.restore(session)

    assert failure.value.state == ("recovery_pending" if fail_recovery else "rolled_back")
    failure_backup_path = failure.value.backup_path
    assert failure_backup_path is not None
    if fail_recovery:
        assert paths.recovery_pending_path.is_file()
        assert failure_backup_path == paths.safety_backup_root / session.operation_id
        assert (failure_backup_path / "common.db").is_file()
        assert (failure_backup_path / "meter-reading.db").is_file()
        assert recover_pending(
            paths.recovery_pending_path,
            paths.safety_backup_root,
            recovery_databases,
            validate_set=lambda: validate_recovery_databases(recovery_databases),
        )
        assert not failure_backup_path.exists()
    else:
        assert not paths.recovery_pending_path.exists()
        assert failure_backup_path.is_file()
    assert _database_dump(paths.common_db_path) == common_before
    assert _database_dump(paths.db_path) == meter_before


def test_current_root_migration_checkpoints_wal_before_replacement(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    _create_v6_database(paths.db_path)
    with closing(connect(paths.db_path)) as writer:
        writer.execute("PRAGMA wal_autocheckpoint = 0")
        writer.execute("INSERT INTO staff (id, name, is_active) VALUES (9, 'WAL 担当', 1)")
        assert Path(f"{paths.db_path}-wal").stat().st_size > 0
    # 最後の接続を閉じると WAL は確定されるため、確定済みの旧 WAL 内容も移行対象に含まれる。
    _migrate_current(paths)

    with closing(open_common_readonly(paths.common_db_path)) as common:
        names = {
            staff.display_name
            for staff in SQLiteSettingsRepository(common).list_staff(include_inactive=True)
        }
    assert names == {"担当A", "無効担当", "WAL 担当"}
    # 読取専用の検査が残す空の関連ファイルは許容し、旧 WAL の内容が持ち込まれないことを確認する。
    wal_path = Path(f"{paths.db_path}-wal")
    assert not wal_path.exists() or wal_path.stat().st_size == 0
    assert not Path(f"{paths.db_path}-journal").exists()


@pytest.mark.parametrize(
    "failure",
    ["mark-applying", "checkpoint", "common-publication", "meter-replacement", "completion"],
)
def test_current_root_failure_restores_every_target_to_the_original_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    paths = _paths(tmp_path)
    _create_v6_database(paths.db_path)

    if failure == "mark-applying":

        def fail_mark(*_args: object, **_kwargs: object) -> object:
            raise PendingRecoveryError("mark failed")

        monkeypatch.setattr(initial_migration, "mark_operation_applying", fail_mark)
    elif failure == "checkpoint":

        def fail_checkpoint(_path: Path) -> None:
            raise MigrationError("checkpoint failed")

        monkeypatch.setattr(initial_migration, "_require_standalone_database", fail_checkpoint)
    elif failure == "common-publication":

        def fail_publication(_candidate: Path, _destination: Path) -> None:
            raise OSError("publish failed")

        monkeypatch.setattr(initial_migration, "publish_database_exclusively", fail_publication)
    elif failure == "meter-replacement":
        original_replace = initial_migration.os.replace
        calls = 0

        def fail_replace(source: Path, destination: Path) -> None:
            nonlocal calls
            if Path(destination) == paths.db_path:
                calls += 1
                if calls == 1:
                    raise PermissionError("replace failed")
            original_replace(source, destination)

        monkeypatch.setattr(initial_migration.os, "replace", fail_replace)
    else:
        original_complete = initial_migration.complete_operation

        def fail_validation(*args: object, **kwargs: object) -> bool:
            def reject() -> None:
                raise ValueError("final validation failed")

            kwargs["validate_set"] = reject
            return original_complete(*args, **kwargs)  # type: ignore[arg-type]

        monkeypatch.setattr(initial_migration, "complete_operation", fail_validation)

    with pytest.raises(MigrationError, match="移行前の状態へ戻しました"):
        _migrate_current(paths)

    _assert_original_v6(paths)
    assert not list(paths.safety_backup_root.glob("*"))


def test_current_root_migration_reports_unrecoverable_rollback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = _paths(tmp_path)
    _create_v6_database(paths.db_path)

    def fail_publication(_candidate: Path, _destination: Path) -> None:
        raise OSError("publish failed")

    def fail_recovery(*_args: object, **_kwargs: object) -> bool:
        raise PendingRecoveryError("rollback failed")

    monkeypatch.setattr(initial_migration, "publish_database_exclusively", fail_publication)
    monkeypatch.setattr(initial_migration, "recover_pending", fail_recovery)

    with pytest.raises(PendingRecoveryError, match="rollback failed"):
        _migrate_current(paths)

    assert paths.recovery_pending_path.exists()
    assert list(paths.safety_backup_root.glob("*/meter-reading.db"))


def test_current_root_preparation_failure_leaves_originals_and_no_record(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    _create_v6_database(paths.db_path)

    def reject_backup(_path: Path) -> None:
        raise ValueError("backup validation failed")

    with pytest.raises(PendingRecoveryError, match="保全を準備できません"):
        migrate_current_root_database(
            paths, _databases(paths), validate_meter_database=reject_backup
        )

    _assert_original_v6(paths)
    assert not list(paths.backup_root.glob("initial-migration-*"))


def test_current_root_migration_refuses_existing_common_or_missing_meter(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    with pytest.raises(MigrationError, match="検針 DB がありません"):
        _migrate_current(paths)

    _create_v6_database(paths.db_path)
    paths.common_db_path.parent.mkdir(parents=True)
    paths.common_db_path.write_bytes(b"existing common")
    with pytest.raises(MigrationError, match="共通 DB が存在"):
        _migrate_current(paths)
    assert paths.common_db_path.read_bytes() == b"existing common"
    assert not paths.recovery_pending_path.exists()


def test_current_root_migration_requires_registered_databases(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    _create_v6_database(paths.db_path)
    with pytest.raises(ValueError, match="登録が必要"):
        migrate_current_root_database(
            paths,
            meter_recovery_databases(paths.data_dir),
            validate_meter_database=validate_meter_reading_database,
        )


def _legacy_database(tmp_path: Path) -> Path:
    legacy = tmp_path / "legacy" / "meter_reading.db"
    _create_v6_database(legacy)
    return legacy


def test_legacy_copy_publishes_pair_without_automatic_backup(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    legacy = _legacy_database(tmp_path)
    legacy_bytes = legacy.read_bytes()

    assert _migrate_legacy(paths, legacy)

    _assert_pair_published(paths)
    assert legacy.read_bytes() == legacy_bytes
    assert not list(paths.backup_root.glob("initial-migration-*"))
    assert _staff_rows(legacy) == [(1, "担当A", 1), (5, "無効担当", 0)]


def test_legacy_copy_publication_conflict_cancels_record_and_keeps_competitor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = _paths(tmp_path)
    legacy = _legacy_database(tmp_path)
    real_link = legacy_migration.os.link

    def racing_link(source: Path, destination: Path) -> None:
        if Path(destination) == paths.db_path:
            Path(destination).write_bytes(b"competitor")
            raise FileExistsError(destination)
        real_link(source, destination)

    monkeypatch.setattr(legacy_migration.os, "link", racing_link)

    assert not _migrate_legacy(paths, legacy)

    assert paths.db_path.read_bytes() == b"competitor"
    assert not paths.common_db_path.exists()
    assert not paths.recovery_pending_path.exists()
    assert not list(paths.safety_backup_root.glob("*"))


@pytest.mark.parametrize("failure", ["mark-applying", "publication", "completion"])
def test_legacy_copy_failure_after_record_restores_both_databases_to_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    paths = _paths(tmp_path)
    legacy = _legacy_database(tmp_path)
    legacy_bytes = legacy.read_bytes()

    if failure == "mark-applying":

        def fail_mark(*_args: object, **_kwargs: object) -> object:
            raise PendingRecoveryError("mark failed")

        monkeypatch.setattr(initial_migration, "mark_operation_applying", fail_mark)
    elif failure == "publication":
        real_link = legacy_migration.os.link

        def fail_meter_link(source: Path, destination: Path) -> None:
            if Path(destination) == paths.db_path:
                raise PermissionError("meter publish denied")
            real_link(source, destination)

        monkeypatch.setattr(legacy_migration.os, "link", fail_meter_link)
    else:
        original_complete = initial_migration.complete_operation

        def fail_validation(*args: object, **kwargs: object) -> bool:
            def reject() -> None:
                raise ValueError("final validation failed")

            kwargs["validate_set"] = reject
            return original_complete(*args, **kwargs)  # type: ignore[arg-type]

        monkeypatch.setattr(initial_migration, "complete_operation", fail_validation)

    with pytest.raises((MigrationError, PendingRecoveryError)):
        _migrate_legacy(paths, legacy)

    assert not paths.db_path.exists()
    assert not paths.common_db_path.exists()
    assert not paths.recovery_pending_path.exists()
    assert not list(paths.safety_backup_root.glob("*"))
    assert legacy.read_bytes() == legacy_bytes


def test_legacy_copy_rejects_v7_source_without_record_or_databases(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    legacy = _legacy_database(tmp_path)
    with closing(connect(legacy)) as connection:
        connection.execute("PRAGMA user_version = 7")

    with pytest.raises(MigrationError, match="新しい"):
        _migrate_legacy(paths, legacy)

    assert not paths.db_path.exists()
    assert not paths.common_db_path.exists()
    assert not paths.recovery_pending_path.exists()


def _fail_schema_upgrade(
    monkeypatch: pytest.MonkeyPatch, failed_version: int
) -> list[tuple[int, int]]:
    steps: list[tuple[int, int]] = []

    def fail_at_version(connection: sqlite3.Connection, from_version: int, to_version: int) -> None:
        steps.append((from_version, to_version))
        migrate_schema(connection, from_version, failed_version - 1)
        raise MigrationError(f"v{failed_version} への移行に失敗しました")

    monkeypatch.setattr(initial_migration, "migrate_schema", fail_at_version)
    return steps


@pytest.mark.parametrize("failed_version", [8, 9])
def test_current_root_migration_stops_without_changes_when_upgrade_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failed_version: int
) -> None:
    paths = _paths(tmp_path)
    _create_v6_database(paths.db_path)
    steps = _fail_schema_upgrade(monkeypatch, failed_version)

    with pytest.raises(MigrationError, match=f"v{failed_version}"):
        _migrate_current(paths)

    assert steps == [(7, SCHEMA_VERSION)]
    _assert_original_v6(paths)
    assert not list(paths.backup_root.glob("initial-migration-*"))


@pytest.mark.parametrize("failed_version", [8, 9])
def test_legacy_copy_stops_without_publishing_when_upgrade_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failed_version: int
) -> None:
    paths = _paths(tmp_path)
    legacy = _legacy_database(tmp_path)
    legacy_bytes = legacy.read_bytes()
    _fail_schema_upgrade(monkeypatch, failed_version)

    with pytest.raises(MigrationError, match=f"v{failed_version}"):
        _migrate_legacy(paths, legacy)

    assert not paths.db_path.exists()
    assert not paths.common_db_path.exists()
    assert not paths.recovery_pending_path.exists()
    assert legacy.read_bytes() == legacy_bytes


@pytest.mark.parametrize("failed_version", [8, 9])
def test_legacy_restore_candidate_upgrade_failure_keeps_current_databases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failed_version: int
) -> None:
    paths = _paths(tmp_path)
    _create_v6_database(paths.db_path)
    _migrate_current(paths)
    source = tmp_path / "legacy-v8-failure.db"
    _create_v6_database(source)
    plan = _legacy_restore_plan(paths, source, separate=True)
    current_before = (paths.common_db_path.read_bytes(), paths.db_path.read_bytes())
    _fail_schema_upgrade(monkeypatch, failed_version)

    with pytest.raises(MigrationError, match=f"v{failed_version}"):
        _prepare_legacy_restore(paths, source, plan)

    assert (paths.common_db_path.read_bytes(), paths.db_path.read_bytes()) == current_before
    assert not list(paths.data_dir.glob(".legacy-restore-*"))


def test_legacy_copy_reports_unrecoverable_rollback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = _paths(tmp_path)
    legacy = _legacy_database(tmp_path)

    def fail_complete(*_args: object, **_kwargs: object) -> bool:
        raise PendingRecoveryError("completion failed")

    def fail_recovery(*_args: object, **_kwargs: object) -> bool:
        raise PendingRecoveryError("rollback failed")

    monkeypatch.setattr(initial_migration, "complete_operation", fail_complete)
    monkeypatch.setattr(initial_migration, "recover_pending", fail_recovery)

    with pytest.raises(PendingRecoveryError, match="rollback failed"):
        _migrate_legacy(paths, legacy)

    assert paths.recovery_pending_path.exists()


class _Notices:
    def __init__(self, *, confirm: bool = True) -> None:
        self.confirm = confirm
        self.confirmed: list[Path] = []
        self.completed: list[tuple[Path | None, Path | None]] = []

    def dependencies(self) -> MeterRuntimeDependencies:
        def confirm(source: Path) -> bool:
            self.confirmed.append(source)
            return self.confirm

        return MeterRuntimeDependencies(
            legacy_lock_factory=lambda _path: FakeLock(),
            legacy_copy_confirmer=confirm,
            migration_notifier=lambda legacy, backup: self.completed.append((legacy, backup)),
        )


def _snapshot(root: Path) -> dict[Path, bytes]:
    return {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}


def test_prepare_migrates_current_root_and_notifies_automatic_backup(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    _create_v6_database(paths.db_path)
    notices = _Notices()

    prepare_meter_common_database(paths, None, notices.dependencies())

    _assert_pair_published(paths)
    assert notices.confirmed == []
    [(legacy_source, backup)] = notices.completed
    assert legacy_source is None
    assert backup is not None and backup.parent == paths.backup_root

    common_before = paths.common_db_path.read_bytes()
    meter_before = paths.db_path.read_bytes()
    prepare_meter_common_database(paths, None, notices.dependencies())
    assert len(notices.completed) == 1
    assert paths.common_db_path.read_bytes() == common_before
    assert paths.db_path.read_bytes() == meter_before


def test_prepare_confirms_then_copies_legacy_database_without_changing_it(
    tmp_path: Path,
) -> None:
    paths = _paths(tmp_path)
    legacy = _legacy_database(tmp_path)
    legacy_before = _snapshot(legacy.parent)
    notices = _Notices()

    prepare_meter_common_database(paths, legacy, notices.dependencies())

    _assert_pair_published(paths)
    assert notices.confirmed == [legacy]
    assert notices.completed == [(legacy, None)]
    assert _snapshot(legacy.parent) == legacy_before


def test_prepare_repairs_uuidless_existing_database_and_keeps_backup_and_data(
    tmp_path: Path,
) -> None:
    paths = _paths(tmp_path)
    paths.common_db_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(open_common_database(paths.common_db_path)):
        pass
    with closing(
        open_meter_database(paths.db_path, paths.backup_dir, backup_timestamp=lambda: "test")
    ) as connection:
        connection.execute(
            "INSERT INTO physical_meters "
            "(meter_id, location_id, location_name, meter_name, category) "
            "VALUES ('meter-1', 'location-1', '場所', '計器', 'water')"
        )
    with closing(connect(paths.db_path)) as connection:
        connection.execute("DELETE FROM meter_app_metadata")
    with closing(connect_readonly(paths.db_path)) as connection:
        meters_before = connection.execute(
            "SELECT meter_id, location_name, meter_name FROM physical_meters"
        ).fetchall()
    notices = _Notices()

    prepare_meter_common_database(paths, None, notices.dependencies())

    assigned_id = read_meter_series_id(paths.db_path)
    assert assigned_id is not None
    with closing(connect_readonly(paths.db_path)) as connection:
        assert (
            connection.execute(
                "SELECT meter_id, location_name, meter_name FROM physical_meters"
            ).fetchall()
            == meters_before
        )
    assert len(list(paths.backup_root.glob("automatic-*.zip"))) == 1
    assert not paths.recovery_pending_path.exists()
    assert not list(paths.safety_backup_root.glob("*"))

    meter_before = paths.db_path.read_bytes()
    prepare_meter_common_database(paths, None, notices.dependencies())
    assert read_meter_series_id(paths.db_path) == assigned_id
    assert paths.db_path.read_bytes() == meter_before


def test_uuid_assignment_failure_restores_uuidless_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = _paths(tmp_path)
    paths.common_db_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(open_common_database(paths.common_db_path)):
        pass
    with closing(
        open_meter_database(paths.db_path, paths.backup_dir, backup_timestamp=lambda: "test")
    ) as connection:
        connection.execute(
            "INSERT INTO physical_meters "
            "(meter_id, location_id, location_name, meter_name, category) "
            "VALUES ('meter-1', 'location-1', '場所', '計器', 'water')"
        )
    with closing(connect(paths.db_path)) as connection:
        connection.execute("DELETE FROM meter_app_metadata")
    with closing(connect_readonly(paths.db_path)) as connection:
        meters_before = connection.execute(
            "SELECT meter_id, location_name, meter_name FROM physical_meters"
        ).fetchall()
    original_complete = meter_runtime.complete_operation

    def fail_completion(*_args: object, **_kwargs: object) -> bool:
        raise sqlite3.OperationalError("完了検査の故障")

    monkeypatch.setattr(meter_runtime, "complete_operation", fail_completion)

    with pytest.raises(RuntimeError, match="元の DB 状態へ戻しました"):
        repair_missing_meter_series_id(paths)

    monkeypatch.setattr(meter_runtime, "complete_operation", original_complete)
    assert read_meter_series_id(paths.db_path) is None
    with closing(connect_readonly(paths.db_path)) as connection:
        assert (
            connection.execute(
                "SELECT meter_id, location_name, meter_name FROM physical_meters"
            ).fetchall()
            == meters_before
        )
    assert not paths.recovery_pending_path.exists()
    assert not list(paths.safety_backup_root.glob("*"))


def test_uuid_assignment_interruption_is_recovered_on_next_startup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = _paths(tmp_path)
    paths.common_db_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(open_common_database(paths.common_db_path)):
        pass
    with closing(
        open_meter_database(paths.db_path, paths.backup_dir, backup_timestamp=lambda: "test")
    ) as connection:
        connection.execute(
            "INSERT INTO physical_meters "
            "(meter_id, location_id, location_name, meter_name, category) "
            "VALUES ('meter-1', 'location-1', '場所', '計器', 'water')"
        )
    with closing(connect(paths.db_path)) as connection:
        connection.execute("DELETE FROM meter_app_metadata")

    original_assign = meter_runtime.assign_meter_series_id

    def assign_then_interrupt(path: Path, series_id: str) -> None:
        original_assign(path, series_id)
        raise OSError("模擬した処理中断")

    def leave_pending(*_args: object, **_kwargs: object) -> bool:
        raise OSError("模擬したプロセス終了")

    monkeypatch.setattr(meter_runtime, "assign_meter_series_id", assign_then_interrupt)
    monkeypatch.setattr(meter_runtime, "recover_pending", leave_pending)
    with pytest.raises(RuntimeError, match="復旧できませんでした"):
        repair_missing_meter_series_id(paths)
    assert paths.recovery_pending_path.is_file()
    assert read_meter_series_id(paths.db_path) is not None

    monkeypatch.undo()
    databases = _databases(paths)
    assert recover_pending(
        paths.recovery_pending_path,
        paths.safety_backup_root,
        databases,
        validate_set=lambda: validate_recovery_databases(databases),
    )
    assert read_meter_series_id(paths.db_path) is None
    assert not paths.recovery_pending_path.exists()


def test_prepare_stops_without_creating_databases_when_legacy_copy_is_declined(
    tmp_path: Path,
) -> None:
    paths = _paths(tmp_path)
    legacy = _legacy_database(tmp_path)
    legacy_before = _snapshot(legacy.parent)
    notices = _Notices(confirm=False)

    with pytest.raises(MigrationError, match="取り消しました"):
        prepare_meter_common_database(paths, legacy, notices.dependencies())

    assert not paths.db_path.exists()
    assert not paths.common_db_path.exists()
    assert not paths.recovery_pending_path.exists()
    assert notices.completed == []
    assert _snapshot(legacy.parent) == legacy_before


@pytest.mark.parametrize("from_legacy", [False, True])
def test_prepare_failure_explains_unchanged_originals_and_retry(
    tmp_path: Path, from_legacy: bool
) -> None:
    paths = _paths(tmp_path)
    source = _legacy_database(tmp_path) if from_legacy else paths.db_path
    if not from_legacy:
        _create_v6_database(paths.db_path)
    with closing(connect(source)) as connection:
        connection.execute("UPDATE staff SET name = '担当A ' WHERE id = 5")
    source_before = _snapshot(source.parent)
    notices = _Notices()

    with pytest.raises(MigrationError, match="重複") as raised:
        prepare_meter_common_database(
            paths, source if from_legacy else None, notices.dependencies()
        )

    expected = "旧 DB と旧バックアップは変更していません。" if from_legacy else "元の状態です。"
    assert expected in raised.value.message
    assert "もう一度開いてください" in raised.value.message
    assert not paths.common_db_path.exists()
    assert not paths.recovery_pending_path.exists()
    assert notices.completed == []
    assert _snapshot(source.parent) == source_before
    if not from_legacy:
        assert not list(paths.backup_root.glob("initial-migration-*"))
