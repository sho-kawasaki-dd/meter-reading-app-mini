from __future__ import annotations

import stat
from collections.abc import Callable, Mapping
from contextlib import closing
from pathlib import Path
from typing import Protocol

from building_manager_mini.db.migrations import open_database_readonly
from building_manager_mini.db.recovery import (
    RegisteredDatabase,
    recover_pending,
)
from building_manager_mini.paths import AppPaths


class RecoveryHandler(Protocol):
    def __call__(
        self,
        pending_path: Path,
        safety_root: Path,
        databases: Mapping[str, RegisteredDatabase],
        *,
        validate_set: Callable[[], None],
    ) -> bool: ...


class DirectoryEnsurer(Protocol):
    def __call__(self, paths: AppPaths) -> None: ...


class LoggingConfigurator(Protocol):
    def __call__(self, *, log_dir: Path) -> None: ...


class InstanceLock(Protocol):
    def try_acquire(self, timeout_ms: int = 100) -> bool: ...

    def release(self) -> None: ...


class InstallationGuard(Protocol):
    def try_acquire(self) -> bool: ...

    def release(self) -> None: ...


type InstanceLockFactory = Callable[[Path], InstanceLock]
type InstallationGuardFactory = Callable[[], InstallationGuard | None]


class StartupLockUnavailable(RuntimeError):
    pass


def acquire_startup_locks(
    lock_path: Path,
    *,
    lock_factory: InstanceLockFactory,
    installation_guard_factory: InstallationGuardFactory,
) -> tuple[InstanceLock, InstallationGuard | None]:
    lock = lock_factory(lock_path)
    if not lock.try_acquire():
        raise StartupLockUnavailable("アプリケーションは既に起動しています。")
    try:
        installation_guard = installation_guard_factory()
        if installation_guard is not None and not installation_guard.try_acquire():
            raise StartupLockUnavailable(
                "アプリケーションの更新または削除が進行中です。完了後に起動してください。"
            )
    except BaseException:
        lock.release()
        raise
    return lock, installation_guard


def register_recovery_databases(
    paths: AppPaths,
    application_databases: Mapping[str, RegisteredDatabase],
) -> dict[str, RegisteredDatabase]:
    if "common" in application_databases:
        raise ValueError("common DB は共通基盤が登録します。")
    return {
        "common": RegisteredDatabase(paths.common_db_path, _validate_common_database),
        **application_databases,
    }


def validate_recovery_databases(databases: Mapping[str, RegisteredDatabase]) -> None:
    for database in databases.values():
        try:
            info = database.path.lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError(f"DB が通常の単独ファイルではありません: {database.path}")
        database.validate(database.path)


def recover_pending_at_startup(
    paths: AppPaths,
    databases: Mapping[str, RegisteredDatabase],
    *,
    recovery_handler: RecoveryHandler = recover_pending,
) -> bool:
    return recovery_handler(
        paths.recovery_pending_path,
        paths.safety_backup_root,
        databases,
        validate_set=lambda: validate_recovery_databases(databases),
    )


def initialize_shared_startup(
    paths: AppPaths,
    *,
    directory_ensurer: DirectoryEnsurer,
    logging_configurator: LoggingConfigurator,
    on_logging_initialized: Callable[[], None],
    recovery: Callable[[], None],
) -> None:
    directory_ensurer(paths)
    logging_configurator(log_dir=paths.log_dir)
    on_logging_initialized()
    recovery()


def _validate_common_database(path: Path) -> None:
    with closing(open_database_readonly(path)):
        pass
