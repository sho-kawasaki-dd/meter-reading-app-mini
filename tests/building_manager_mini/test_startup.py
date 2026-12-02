from __future__ import annotations

import os
import shutil
import sqlite3
from collections.abc import Callable, Mapping
from contextlib import closing
from pathlib import Path
from uuid import uuid4

import pytest

from building_manager_mini.db import migrations
from building_manager_mini.db.migrations import open_database
from building_manager_mini.db.recovery import RegisteredDatabase
from building_manager_mini.paths import AppPaths
from building_manager_mini.startup import (
    StartupDatabaseError,
    StartupDatabaseState,
    StartupLockUnavailable,
    acquire_startup_locks,
    initialize_shared_startup,
    inspect_startup_databases,
    prepare_common_database,
    recover_pending_at_startup,
    register_recovery_databases,
    validate_recovery_databases,
)


def test_initialize_shared_startup_orders_directories_logging_and_recovery(
    tmp_path: Path,
) -> None:
    expected_paths = AppPaths.from_root(tmp_path / "data")
    events: list[str] = []

    def ensure_directories(paths: AppPaths) -> None:
        assert paths is expected_paths
        events.append("directories")

    def configure_logging(*, log_dir: Path) -> None:
        assert log_dir == expected_paths.log_dir
        events.append("logging")

    def mark_logging_initialized() -> None:
        assert events[-1] == "logging"
        events.append("logging.initialized")

    def recover() -> None:
        assert events[-1] == "logging.initialized"
        events.append("recovery")

    initialize_shared_startup(
        expected_paths,
        directory_ensurer=ensure_directories,
        logging_configurator=configure_logging,
        on_logging_initialized=mark_logging_initialized,
        recovery=recover,
    )

    assert events == ["directories", "logging", "logging.initialized", "recovery"]


def test_initialize_shared_startup_does_not_recover_when_logging_fails(
    tmp_path: Path,
) -> None:
    events: list[str] = []

    def fail_logging(*, log_dir: Path) -> None:
        events.append("logging")
        raise OSError("ログを初期化できません")

    with pytest.raises(OSError, match="ログを初期化できません"):
        initialize_shared_startup(
            AppPaths.from_root(tmp_path / "data"),
            directory_ensurer=lambda paths: events.append("directories"),
            logging_configurator=fail_logging,
            on_logging_initialized=lambda: events.append("logging.initialized"),
            recovery=lambda: events.append("recovery"),
        )

    assert events == ["directories", "logging"]


def test_acquire_startup_locks_acquires_application_lock_before_guard(
    tmp_path: Path,
) -> None:
    events: list[str] = []

    class Lock:
        def try_acquire(self, timeout_ms: int = 100) -> bool:
            events.append(f"lock.acquire:{timeout_ms}")
            return True

        def release(self) -> None:
            events.append("lock.release")

    class Guard:
        def try_acquire(self) -> bool:
            events.append("guard.acquire")
            return True

        def release(self) -> None:
            events.append("guard.release")

    lock = Lock()
    guard = Guard()
    acquired_lock, acquired_guard = acquire_startup_locks(
        tmp_path / "app.lock",
        lock_factory=lambda _path: lock,
        installation_guard_factory=lambda: guard,
    )

    assert acquired_lock is lock
    assert acquired_guard is guard
    assert events == ["lock.acquire:100", "guard.acquire"]


def test_acquire_startup_locks_releases_app_lock_when_guard_is_busy(
    tmp_path: Path,
) -> None:
    events: list[str] = []

    class Lock:
        def try_acquire(self, timeout_ms: int = 100) -> bool:
            events.append("lock.acquire")
            return True

        def release(self) -> None:
            events.append("lock.release")

    class Guard:
        def try_acquire(self) -> bool:
            events.append("guard.acquire")
            return False

        def release(self) -> None:
            pytest.fail("取得できなかったガードを解放しました")

    with pytest.raises(StartupLockUnavailable, match="更新または削除"):
        acquire_startup_locks(
            tmp_path / "app.lock",
            lock_factory=lambda _path: Lock(),
            installation_guard_factory=Guard,
        )

    assert events == ["lock.acquire", "guard.acquire", "lock.release"]


def test_register_recovery_databases_includes_common_and_application_databases(
    tmp_path: Path,
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    meter_database = RegisteredDatabase(paths.db_path, lambda _path: None)

    databases = register_recovery_databases(paths, {"meter-reading": meter_database})

    assert set(databases) == {"common", "meter-reading"}
    assert databases["common"].path == paths.common_db_path
    assert databases["meter-reading"] is meter_database


def test_register_recovery_databases_rejects_application_common_database(
    tmp_path: Path,
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    common_database = RegisteredDatabase(paths.common_db_path, lambda _path: None)

    with pytest.raises(ValueError, match="共通基盤"):
        register_recovery_databases(paths, {"common": common_database})


def test_startup_recovery_validates_registered_databases_before_returning(
    tmp_path: Path,
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    paths.common_db_path.parent.mkdir(parents=True)
    with closing(open_database(paths.common_db_path)):
        pass
    paths.db_path.parent.mkdir(parents=True)
    paths.db_path.write_bytes(b"meter database")
    validated: list[Path] = []

    def validate_meter_database(path: Path) -> None:
        assert path.read_bytes() == b"meter database"
        validated.append(path)

    meter_database = RegisteredDatabase(paths.db_path, validate_meter_database)
    databases = register_recovery_databases(paths, {"meter-reading": meter_database})
    received: list[tuple[Path, Path, set[str]]] = []

    def recovery_handler(
        pending_path: Path,
        safety_root: Path,
        databases: Mapping[str, RegisteredDatabase],
        *,
        validate_set: Callable[[], None],
    ) -> bool:
        received.append((pending_path, safety_root, set(databases)))
        validate_set()
        return True

    assert recover_pending_at_startup(
        paths,
        databases,
        recovery_handler=recovery_handler,
    )
    assert received == [
        (paths.recovery_pending_path, paths.safety_backup_root, {"common", "meter-reading"})
    ]
    assert validated == [paths.db_path]


def test_recovery_validation_skips_missing_database(tmp_path: Path) -> None:
    missing_database = RegisteredDatabase(
        tmp_path / "missing.db",
        lambda _path: pytest.fail("存在しない DB を検証しました"),
    )

    validate_recovery_databases({"missing": missing_database})


def _unexpected_meter_inspection(path: Path) -> bool:
    pytest.fail(f"存在しない検針 DB を参照しました: {path}")


def test_prepare_common_database_stops_unmigrated_states_without_initial_migration(
    tmp_path: Path,
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    paths.db_path.parent.mkdir(parents=True)
    paths.db_path.write_bytes(b"old meter")

    with pytest.raises(StartupDatabaseError, match="初回移行が登録されていません"):
        prepare_common_database(paths, None, meter_requires_migration=lambda _path: True)

    assert paths.db_path.read_bytes() == b"old meter"
    assert not paths.common_db_path.exists()


def test_prepare_common_database_requires_ready_state_after_initial_migration(
    tmp_path: Path,
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    paths.db_path.parent.mkdir(parents=True)
    paths.db_path.write_bytes(b"old meter")
    states: list[StartupDatabaseState] = []

    with pytest.raises(StartupDatabaseError, match="通常起動になりませんでした"):
        prepare_common_database(
            paths,
            None,
            meter_requires_migration=lambda _path: True,
            initial_migration=states.append,
        )

    assert states == [StartupDatabaseState.LEGACY_AT_CURRENT_PATH]


def test_prepare_common_database_creates_only_common(tmp_path: Path) -> None:
    paths = AppPaths.from_root(tmp_path)
    prepare_common_database(paths, None, meter_requires_migration=_unexpected_meter_inspection)

    assert (
        inspect_startup_databases(
            paths, None, meter_requires_migration=_unexpected_meter_inspection
        )
        == StartupDatabaseState.COMMON_ONLY
    )
    with closing(migrations.open_database_readonly(paths.common_db_path)) as conn:
        assert conn.execute("SELECT timezone FROM common_settings").fetchall() == [("Asia/Tokyo",)]
    assert not paths.db_path.exists()


def test_prepare_common_database_does_not_publish_incomplete_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = AppPaths.from_root(tmp_path)

    def fail_initialization(_conn: sqlite3.Connection) -> None:
        raise sqlite3.OperationalError("ディスク書込失敗")

    with monkeypatch.context() as patch:
        patch.setattr(migrations, "initialize_schema", fail_initialization)
        with pytest.raises(StartupDatabaseError, match="共通 DB を作成できません"):
            prepare_common_database(
                paths, None, meter_requires_migration=_unexpected_meter_inspection
            )
    assert not list(paths.common_db_path.parent.iterdir())
    assert not paths.db_path.exists()
    prepare_common_database(paths, None, meter_requires_migration=_unexpected_meter_inspection)
    assert paths.common_db_path.is_file()


def test_prepare_common_database_does_not_treat_permission_failure_as_absence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = AppPaths.from_root(tmp_path)
    original_lstat = Path.lstat

    def deny_meter_stat(path: Path) -> os.stat_result:
        if path == paths.db_path:
            raise PermissionError("アクセスを拒否されました")
        return original_lstat(path)

    monkeypatch.setattr(Path, "lstat", deny_meter_stat)
    with pytest.raises(StartupDatabaseError, match="アクセスを拒否されました"):
        prepare_common_database(paths, None, meter_requires_migration=_unexpected_meter_inspection)
    assert list(tmp_path.iterdir()) == []


def test_prepare_common_database_rejects_wal_without_main_file(tmp_path: Path) -> None:
    paths = AppPaths.from_root(tmp_path)
    paths.db_path.parent.mkdir()
    wal = Path(f"{paths.db_path}-wal")
    wal.write_bytes(b"orphan WAL")
    with pytest.raises(StartupDatabaseError, match="関連ファイルだけが残っています"):
        prepare_common_database(paths, None, meter_requires_migration=_unexpected_meter_inspection)
    assert not paths.common_db_path.exists()
    assert list(paths.db_path.parent.iterdir()) == [wal]
    assert wal.read_bytes() == b"orphan WAL"


def test_startup_checks_migration_records_in_wal_without_creating_shm(tmp_path: Path) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    paths.common_db_path.parent.mkdir(parents=True)
    wal = Path(f"{paths.common_db_path}-wal")
    source = tmp_path / "source.db"
    open_database(source).close()
    with closing(open_database(source)) as conn:
        staff_id = str(uuid4())
        conn.execute("INSERT INTO staff VALUES (?, '旧担当者', 1, '')", (staff_id,))
        conn.execute(
            "INSERT INTO staff_legacy_id_map VALUES ('meter-reading', ?, 1, ?)",
            (str(uuid4()), staff_id),
        )
        shutil.copyfile(source, paths.common_db_path)
        shutil.copyfile(Path(f"{source}-wal"), wal)
    before = {path: path.read_bytes() for path in paths.common_db_path.parent.iterdir()}
    assert set(before) == {paths.common_db_path, wal}

    with pytest.raises(StartupDatabaseError, match="担当者移行記録がありますが"):
        prepare_common_database(paths, None, meter_requires_migration=_unexpected_meter_inspection)
    assert {path: path.read_bytes() for path in paths.common_db_path.parent.iterdir()} == before
    assert not paths.db_path.exists()


def test_startup_marks_common_v1_for_migration_and_rejects_future_versions(
    tmp_path: Path,
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    paths.common_db_path.parent.mkdir(parents=True)
    with closing(sqlite3.connect(paths.common_db_path, autocommit=True)) as conn:
        for statement in migrations._statements(migrations._schema_ddl(1)):
            conn.execute(statement)
        conn.execute("INSERT INTO common_settings (singleton, timezone) VALUES (1, 'Asia/Tokyo')")
        conn.execute("PRAGMA user_version = 1")

    assert (
        inspect_startup_databases(
            paths, None, meter_requires_migration=_unexpected_meter_inspection
        )
        == StartupDatabaseState.COMMON_MIGRATION_REQUIRED
    )
    before = paths.common_db_path.read_bytes()
    with closing(sqlite3.connect(paths.common_db_path, autocommit=True)) as conn:
        conn.execute("PRAGMA user_version = 3")

    unsupported = paths.common_db_path.read_bytes()
    with pytest.raises(StartupDatabaseError, match="未対応"):
        inspect_startup_databases(
            paths, None, meter_requires_migration=_unexpected_meter_inspection
        )
    assert paths.common_db_path.read_bytes() == unsupported
    assert before != unsupported
