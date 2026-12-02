from __future__ import annotations

import sqlite3
import stat
from collections.abc import Callable, Mapping
from enum import Enum, auto
from pathlib import Path
from typing import Protocol

from building_manager_mini.core.application_contracts import (
    BackupDatabase,
    validate_backup_databases,
)
from building_manager_mini.core.settings_contracts import CommonSettingsError
from building_manager_mini.db.backup_bundle import common_backup_database
from building_manager_mini.db.migrations import (
    SQLITE_SIDECARS,
    create_database,
    inspect_database_readonly,
    validate_schema,
    validate_supported_schema,
)
from building_manager_mini.db.recovery import (
    RegisteredDatabase,
    recover_pending,
)
from building_manager_mini.db.settings_repository import SQLiteSettingsRepository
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


class StartupDatabaseError(CommonSettingsError):
    pass


class StartupDatabaseState(Enum):
    NEW = auto()
    COMMON_ONLY = auto()
    READY = auto()
    LEGACY_AT_CURRENT_PATH = auto()
    LEGACY_AT_OLD_PATH = auto()


_RECOVERY_GUIDANCE = (
    "DB を削除・上書きせず、共通 DB と検針 DB の保管場所を確認してください。"
    "復元が必要な場合は、対応版の復元手順で同じ時点の DB を復元してください。"
)


def _database_present(path: Path) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        pass
    else:
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise OSError(f"DB が通常の単独ファイルではありません: {path}")
        return True
    for suffix in SQLITE_SIDECARS:
        sidecar = Path(f"{path}{suffix}")
        try:
            sidecar.lstat()
        except FileNotFoundError:
            continue
        raise OSError(f"本体 DB がなく関連ファイルだけが残っています: {sidecar}")
    return False


def inspect_startup_databases(
    paths: AppPaths,
    legacy_database_path: Path | None,
    *,
    meter_requires_migration: Callable[[Path], bool],
) -> StartupDatabaseState:
    try:
        common_present = _database_present(paths.common_db_path)
        if _database_present(paths.db_path):
            if meter_requires_migration(paths.db_path):
                if not common_present:
                    return StartupDatabaseState.LEGACY_AT_CURRENT_PATH
                raise StartupDatabaseError(
                    f"共通 DB があるのに新しい保存先の検針 DB が未移行です: {paths.db_path}\n"
                    + _RECOVERY_GUIDANCE
                )
            if not common_present:
                raise StartupDatabaseError(
                    "移行済みの検針 DB がありますが、共通 DB がありません: "
                    f"{paths.common_db_path}\n" + _RECOVERY_GUIDANCE
                )
            with inspect_database_readonly(paths.common_db_path) as conn:
                validate_schema(conn)
            return StartupDatabaseState.READY

        if legacy_database_path is not None and _database_present(legacy_database_path):
            if common_present:
                raise StartupDatabaseError(
                    "共通 DB はありますが検針 DB が旧保存先にのみ存在します: "
                    f"{legacy_database_path}\n"
                    "自動複製は行いません。対応版での旧単体復元、または保存先の確認を行ってください。"
                )
            if meter_requires_migration(legacy_database_path):
                return StartupDatabaseState.LEGACY_AT_OLD_PATH
            raise StartupDatabaseError(
                f"旧保存先に移行済みの検針 DB があります: {legacy_database_path}\n"
                + _RECOVERY_GUIDANCE
            )

        if not common_present:
            return StartupDatabaseState.NEW
        with inspect_database_readonly(paths.common_db_path) as conn:
            validate_schema(conn)
            if SQLiteSettingsRepository(conn).has_staff_migration("meter-reading"):
                raise StartupDatabaseError(
                    f"検針の担当者移行記録がありますが、検針 DB がありません: {paths.db_path}\n"
                    + _RECOVERY_GUIDANCE
                )
        return StartupDatabaseState.COMMON_ONLY
    except StartupDatabaseError:
        raise
    except (OSError, sqlite3.Error, CommonSettingsError, ValueError) as error:
        raise StartupDatabaseError(
            f"起動に必要な DB の状態を確認できません: {error}\n" + _RECOVERY_GUIDANCE
        ) from error


class InitialMigrationHandler(Protocol):
    """未移行の検針 DB に対する初回移行をアプリ側で実行する。移行行の状態だけで呼び出される。"""

    def __call__(self, state: StartupDatabaseState, /) -> None: ...


def prepare_common_database(
    paths: AppPaths,
    legacy_database_path: Path | None,
    *,
    meter_requires_migration: Callable[[Path], bool],
    initial_migration: InitialMigrationHandler | None = None,
) -> None:
    """全体ロック取得・中断復旧後に、状態に応じて共通 DB の準備と初回移行を行う。"""
    state = inspect_startup_databases(
        paths, legacy_database_path, meter_requires_migration=meter_requires_migration
    )
    if state in (
        StartupDatabaseState.LEGACY_AT_CURRENT_PATH,
        StartupDatabaseState.LEGACY_AT_OLD_PATH,
    ):
        source = (
            paths.db_path
            if state == StartupDatabaseState.LEGACY_AT_CURRENT_PATH
            else legacy_database_path
        )
        if initial_migration is None:
            raise StartupDatabaseError(
                f"未移行の検針 DB が見つかりましたが、初回移行が登録されていません: {source}\n"
                "DB は変更・複製していません。"
            )
        initial_migration(state)
        if (
            inspect_startup_databases(
                paths, legacy_database_path, meter_requires_migration=meter_requires_migration
            )
            != StartupDatabaseState.READY
        ):
            raise StartupDatabaseError(
                f"初回移行後の DB の状態が通常起動になりませんでした: {source}\n"
                + _RECOVERY_GUIDANCE
            )
        return
    if state == StartupDatabaseState.NEW:
        try:
            create_database(paths.common_db_path)
        except (OSError, sqlite3.Error, CommonSettingsError) as error:
            raise StartupDatabaseError(
                f"共通 DB を作成できません: {paths.common_db_path} ({error})\n"
                "保存先の空き容量と権限を確認してから再試行してください。"
            ) from error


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


def register_backup_databases(
    paths: AppPaths,
    application_databases: Mapping[str, BackupDatabase],
) -> dict[str, BackupDatabase]:
    if "common" in application_databases:
        raise ValueError("common DB は共通基盤が登録します。")
    validate_backup_databases(application_databases)
    return {
        "common": common_backup_database(paths.common_db_path),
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
    common = databases.get("common")
    if common is not None and _database_present(common.path):
        with inspect_database_readonly(common.path) as conn:
            validate_schema(conn)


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
    with inspect_database_readonly(path) as conn:
        validate_supported_schema(conn)
