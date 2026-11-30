from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from contextlib import closing
from pathlib import Path

import pytest

from building_manager_mini.core.recovery import PendingRecoveryError
from building_manager_mini.db.migrations import open_database_readonly as open_common_readonly
from building_manager_mini.db.recovery import RegisteredDatabase
from building_manager_mini.db.settings_repository import SQLiteSettingsRepository
from building_manager_mini.paths import AppPaths, ensure_dirs
from building_manager_mini.startup import (
    StartupDatabaseState,
    inspect_startup_databases,
    register_recovery_databases,
)
from meter_reading_mini import initial_migration
from meter_reading_mini.core.errors import MigrationError
from meter_reading_mini.db import legacy_migration
from meter_reading_mini.db.connection import connect, connect_readonly
from meter_reading_mini.db.migrations import SCHEMA_SPECS, SCHEMA_VERSION
from meter_reading_mini.initial_migration import (
    InitialMigrationResult,
    migrate_current_root_database,
    migrate_legacy_root_database,
)
from meter_reading_mini.runtime import (
    MeterRuntimeDependencies,
    meter_database_requires_migration,
    meter_recovery_databases,
    prepare_meter_common_database,
    validate_meter_reading_database,
)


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


def _paths(tmp_path: Path) -> AppPaths:
    paths = AppPaths.from_root(tmp_path / "data")
    ensure_dirs(paths)
    return paths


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
