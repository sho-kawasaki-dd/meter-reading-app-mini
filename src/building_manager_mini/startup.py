from __future__ import annotations

import sqlite3
import stat
from collections.abc import Callable, Mapping
from contextlib import closing
from enum import Enum, auto
from pathlib import Path
from typing import Protocol
from uuid import uuid4

from building_manager_mini.core.application_contracts import (
    ApplicationDatabaseMigration,
    ApplicationRegistration,
    BackupDatabase,
    validate_backup_databases,
)
from building_manager_mini.core.backup_bundle import COMMON_DATABASE_ID
from building_manager_mini.core.settings_contracts import CommonSettingsError
from building_manager_mini.core.timeutil import utc_now
from building_manager_mini.db.backup_bundle import common_backup_database
from building_manager_mini.db.backup_bundle_recovery import (
    copy_database,
    create_verified_automatic_backup,
)
from building_manager_mini.db.migrations import (
    SCHEMA_VERSION,
    SQLITE_SIDECARS,
    create_database,
    inspect_database_readonly,
    migrate_schema,
    validate_schema,
    validate_supported_schema,
)
from building_manager_mini.db.recovery import (
    RegisteredDatabase,
    complete_operation,
    mark_operation_applying,
    pending_operation_kind,
    prepare_operation,
    recover_pending,
    validate_registered_database_references,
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
    COMMON_MIGRATION_REQUIRED = auto()
    APPLICATION_MIGRATION_REQUIRED = auto()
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
    application_databases: Mapping[str, RegisteredDatabase] | None = None,
    application_migrations: Mapping[str, ApplicationDatabaseMigration] | None = None,
) -> StartupDatabaseState:
    try:
        common_present = _database_present(paths.common_db_path)
        common_version: int | None = None
        if common_present:
            with inspect_database_readonly(paths.common_db_path) as conn:
                common_version = validate_supported_schema(conn)
            if common_version == 1:
                return StartupDatabaseState.COMMON_MIGRATION_REQUIRED

        migrations = application_migrations or {}
        application_migration_required = False
        for identifier, migration in migrations.items():
            database = (application_databases or {}).get(identifier)
            if database is None or not _database_present(database.path):
                continue
            if not common_present:
                raise StartupDatabaseError(
                    f"共通 DB がありませんが登録アプリの DB が存在します: {database.path}\n"
                    + _RECOVERY_GUIDANCE
                )
            version = migration.read_schema_version(database.path)
            if version == migration.current_version:
                database.validate(database.path)
                continue
            if version in migration.externally_migrated_versions:
                continue
            if version not in migration.supported_legacy_versions:
                raise StartupDatabaseError(
                    f"登録アプリ DB のスキーマ版が未対応です: "
                    f"{identifier} v{version}\n{_RECOVERY_GUIDANCE}"
                )
            migration.validate_schema_version(database.path, version)
            application_migration_required = True
        if application_migration_required:
            return StartupDatabaseState.APPLICATION_MIGRATION_REQUIRED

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


def migrate_common_database_v1(
    paths: AppPaths,
    recovery_databases: Mapping[str, RegisteredDatabase],
    backup_databases: Mapping[str, BackupDatabase],
    *,
    app_version: str,
    validate_set: Callable[[], None],
    validate_rollback_set: Callable[[], None],
    application_migrations: Mapping[str, ApplicationDatabaseMigration] | None = None,
) -> bool:
    """共通 DB v1 を全登録 DB の保全・自動 ZIP 確定後に v2 へ移行する。"""
    operation_prepared = False
    try:
        if not _database_present(paths.common_db_path):
            return False
        with inspect_database_readonly(paths.common_db_path) as conn:
            if validate_supported_schema(conn) != 1:
                return False

        operation_id = uuid4().hex

        def create_backup(snapshots: Mapping[str, Path]) -> Path | None:
            return create_verified_automatic_backup(
                snapshots,
                backup_databases,
                paths.backup_root,
                paths.data_dir,
                operation_id=operation_id,
                app_version=app_version,
                now=utc_now,
                skip=lambda _snapshots: False,
            )

        prepare_operation(
            paths.recovery_pending_path,
            paths.safety_backup_root,
            recovery_databases,
            [COMMON_DATABASE_ID],
            operation_id=operation_id,
            operation_kind="common_migration",
            copy_database=copy_database,
            create_and_verify_backup=create_backup,
        )
        operation_prepared = True
        mark_operation_applying(
            paths.recovery_pending_path, paths.safety_backup_root, recovery_databases
        )
        with closing(sqlite3.connect(paths.common_db_path, autocommit=True)) as conn:
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA busy_timeout = 5000")
            migrate_schema(conn)

        def validate_completed_set() -> None:
            validate_common_migration_complete(
                paths,
                recovery_databases,
                backup_databases,
                application_migrations,
            )
            validate_set()

        if not complete_operation(
            paths.recovery_pending_path,
            paths.safety_backup_root,
            recovery_databases,
            validate_set=validate_completed_set,
        ):
            raise StartupDatabaseError("共通 DB v1 移行の中断記録が完了前に失われました。")
        return True
    except Exception as error:
        try:
            if operation_prepared and Path(paths.recovery_pending_path).exists():
                recover_pending(
                    paths.recovery_pending_path,
                    paths.safety_backup_root,
                    recovery_databases,
                    validate_set=validate_rollback_set,
                )
        except Exception as recovery_error:
            raise StartupDatabaseError(
                "共通 DB の移行に失敗し、移行前の状態へ復旧できませんでした。"
                f"\n中断記録: {paths.recovery_pending_path}\n"
                f"安全保全先: {paths.safety_backup_root}\n{recovery_error}"
            ) from error
        raise StartupDatabaseError(
            "共通 DB v1 から v2 への移行を完了できませんでした。"
            "移行前の DB 状態へ戻しました。"
            f"\n自動保全 ZIP: {paths.backup_root}\n{error}"
        ) from error


def migrate_registered_application_database(
    paths: AppPaths,
    database_id: str,
    migration: ApplicationDatabaseMigration,
    recovery_databases: Mapping[str, RegisteredDatabase],
    backup_databases: Mapping[str, BackupDatabase],
    *,
    app_version: str,
    validate_set: Callable[[], None],
    validate_rollback_set: Callable[[], None],
) -> bool:
    """登録アプリ DB を保全し、中断復旧記録のもとで現行版へ移行する。"""
    database = recovery_databases.get(database_id)
    backup = backup_databases.get(database_id)
    if database is None or backup is None or database.path != backup.path:
        raise StartupDatabaseError(f"アプリ DB の移行登録が一致しません: {database_id}")
    if not _database_present(database.path):
        return False
    version = migration.read_schema_version(database.path)
    if version == migration.current_version:
        return False
    if version in migration.externally_migrated_versions:
        return False
    if version not in migration.supported_legacy_versions:
        raise StartupDatabaseError(
            f"登録アプリ DB のスキーマ版が未対応です: {database_id} v{version}\n"
            "DB は変更していません。\n" + _RECOVERY_GUIDANCE
        )
    migration.validate_schema_version(database.path, version)
    with inspect_database_readonly(paths.common_db_path) as connection:
        if validate_supported_schema(connection) != SCHEMA_VERSION:
            raise StartupDatabaseError(
                "アプリ DB の移行前に共通 DB の移行を完了してください。\nDB は変更していません。"
            )
    migration.validate_against_common(database.path, paths.common_db_path, version)

    operation_prepared = False
    try:
        operation_id = uuid4().hex

        def create_backup(snapshots: Mapping[str, Path]) -> Path | None:
            return create_verified_automatic_backup(
                snapshots,
                backup_databases,
                paths.backup_root,
                paths.data_dir,
                operation_id=operation_id,
                app_version=app_version,
                now=utc_now,
                skip=lambda _snapshots: False,
            )

        prepare_operation(
            paths.recovery_pending_path,
            paths.safety_backup_root,
            recovery_databases,
            [database_id],
            operation_id=operation_id,
            operation_kind="application_migration",
            copy_database=copy_database,
            create_and_verify_backup=create_backup,
        )
        operation_prepared = True
        mark_operation_applying(
            paths.recovery_pending_path, paths.safety_backup_root, recovery_databases
        )
        migration.migrate(database.path)
        migrated_version = migration.read_schema_version(database.path)
        if migrated_version != migration.current_version:
            raise StartupDatabaseError(
                f"アプリ DB の移行後の版が一致しません: {database_id} v{migrated_version}"
            )
        database.validate(database.path)
        if not complete_operation(
            paths.recovery_pending_path,
            paths.safety_backup_root,
            recovery_databases,
            validate_set=validate_set,
        ):
            raise StartupDatabaseError("アプリ DB 移行の中断記録が完了前に失われました。")
        return True
    except Exception as error:
        try:
            if operation_prepared and Path(paths.recovery_pending_path).exists():
                recover_pending(
                    paths.recovery_pending_path,
                    paths.safety_backup_root,
                    recovery_databases,
                    validate_set=validate_rollback_set,
                )
        except Exception as recovery_error:
            raise StartupDatabaseError(
                f"登録アプリ DB の移行に失敗し、移行前の状態へ復旧できませんでした: "
                f"{database_id}\n中断記録: {paths.recovery_pending_path}\n"
                f"安全保全先: {paths.safety_backup_root}\n{recovery_error}"
            ) from error
        raise StartupDatabaseError(
            f"登録アプリ DB の移行を完了できませんでした: {database_id}。"
            "移行前の DB 状態へ戻しました。"
            f"\n自動保全 ZIP: {paths.backup_root}\n{error}"
        ) from error


def prepare_common_database(
    paths: AppPaths,
    legacy_database_path: Path | None,
    *,
    meter_requires_migration: Callable[[Path], bool],
    initial_migration: InitialMigrationHandler | None = None,
    common_migration: Callable[[], None] | None = None,
) -> None:
    """全体ロック取得・中断復旧後に、状態に応じて共通 DB の準備と初回移行を行う。"""
    state = inspect_startup_databases(
        paths, legacy_database_path, meter_requires_migration=meter_requires_migration
    )
    if state == StartupDatabaseState.COMMON_MIGRATION_REQUIRED:
        if common_migration is None:
            raise StartupDatabaseError(
                "共通 DB v1 の移行が必要ですが、全登録 DB を保全する移行処理がありません。"
                "\nDB は変更していません。"
            )
        common_migration()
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
    application_migrations: Mapping[str, ApplicationDatabaseMigration] | None = None,
) -> dict[str, RegisteredDatabase]:
    if "common" in application_databases:
        raise ValueError("common DB は共通基盤が登録します。")
    migrations = application_migrations or {}
    unknown_migrations = set(migrations) - set(application_databases)
    if unknown_migrations:
        raise ValueError(f"移行対象 DB が復旧登録にありません: {sorted(unknown_migrations)[0]}")
    wrapped_databases = dict(application_databases)
    for identifier, migration in migrations.items():
        database = application_databases[identifier]

        def validate_version_aware(
            path: Path,
            *,
            registered: RegisteredDatabase = database,
            specification: ApplicationDatabaseMigration = migration,
        ) -> None:
            version = specification.read_schema_version(path)
            if (
                version == specification.current_version
                or version in specification.externally_migrated_versions
            ):
                registered.validate(path)
                return
            if version not in specification.supported_legacy_versions:
                raise StartupDatabaseError(
                    f"登録アプリ DB のスキーマ版が未対応です: {version}\n" + _RECOVERY_GUIDANCE
                )
            specification.validate_schema_version(path, version)

        wrapped_databases[identifier] = RegisteredDatabase(
            database.path, validate_version_aware, database.validate_against_common
        )
    return {
        "common": RegisteredDatabase(paths.common_db_path, _validate_common_database),
        **wrapped_databases,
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


def validate_registered_database_state(
    paths: AppPaths,
    registrations: tuple[ApplicationRegistration, ...],
    recovery_databases: Mapping[str, RegisteredDatabase],
    backup_databases: Mapping[str, BackupDatabase],
    application_migrations: Mapping[str, ApplicationDatabaseMigration] | None = None,
) -> StartupDatabaseState:
    """登録済み全 DB を読取専用で検査し、共通 DB との整合を確認する。"""
    migrations = application_migrations or {}
    common_present = _database_present(paths.common_db_path)
    common_version: int | None = None
    if common_present:
        with inspect_database_readonly(paths.common_db_path) as connection:
            common_version = validate_supported_schema(connection)

    legacy_paths = {
        database.path.absolute()
        for registration in registrations
        if registration.legacy_restore_database is not None
        for database in registration.recovery_databases(paths.data_dir).values()
    }
    if common_version != SCHEMA_VERSION:
        for identifier, database in recovery_databases.items():
            if identifier == COMMON_DATABASE_ID or not _database_present(database.path):
                continue
            if not common_present and database.path.absolute() not in legacy_paths:
                raise StartupDatabaseError(
                    f"共通 DB がありませんが登録アプリの DB が存在します: {database.path}\n"
                    + _RECOVERY_GUIDANCE
                )
            database.validate(database.path)
            migration = migrations.get(identifier)
            version = migration.read_schema_version(database.path) if migration else None
            if (
                common_version == 1
                and database.path.absolute() not in legacy_paths
                and (migration is None or version not in migration.supported_legacy_versions)
            ):
                raise StartupDatabaseError(
                    f"共通 DB v1 と同時に復元できない登録アプリ DB が存在します: "
                    f"{database.path}\n{_RECOVERY_GUIDANCE}"
                )
            if migration is not None:
                if version in migration.supported_legacy_versions:
                    if common_version is None:
                        raise StartupDatabaseError(
                            f"共通 DB がありませんが登録アプリの DB が存在します: {database.path}\n"
                            + _RECOVERY_GUIDANCE
                        )
                    migration.validate_against_common(database.path, paths.common_db_path, version)
                elif version == migration.current_version and common_version is None:
                    continue
                elif version == migration.current_version:
                    backup = backup_databases.get(identifier)
                    if backup is not None:
                        backup.validate_against_common(database.path, paths.common_db_path)
        if common_version == 1:
            return StartupDatabaseState.COMMON_MIGRATION_REQUIRED
        return (
            StartupDatabaseState.APPLICATION_MIGRATION_REQUIRED
            if _has_application_migration_required(recovery_databases, migrations)
            else StartupDatabaseState.READY
        )

    validate_recovery_databases(recovery_databases)
    for identifier, database in backup_databases.items():
        if identifier == COMMON_DATABASE_ID or not _database_present(database.path):
            continue
        migration = migrations.get(identifier)
        version = migration.read_schema_version(database.path) if migration else None
        if migration is not None and version in migration.supported_legacy_versions:
            migration.validate_against_common(database.path, paths.common_db_path, version)
        else:
            database.validate_against_common(database.path, paths.common_db_path)
    return (
        StartupDatabaseState.APPLICATION_MIGRATION_REQUIRED
        if _has_application_migration_required(recovery_databases, migrations)
        else StartupDatabaseState.READY
    )


def _has_application_migration_required(
    recovery_databases: Mapping[str, RegisteredDatabase],
    application_migrations: Mapping[str, ApplicationDatabaseMigration],
) -> bool:
    required = False
    for identifier, migration in application_migrations.items():
        database = recovery_databases.get(identifier)
        if database is None or not _database_present(database.path):
            continue
        version = migration.read_schema_version(database.path)
        if version == migration.current_version:
            continue
        if version in migration.externally_migrated_versions:
            continue
        if version not in migration.supported_legacy_versions:
            raise StartupDatabaseError(
                f"登録アプリ DB のスキーマ版が未対応です: {identifier} v{version}\n"
                + _RECOVERY_GUIDANCE
            )
        migration.validate_schema_version(database.path, version)
        required = True
    return required


def validate_common_migration_rollback(
    paths: AppPaths,
    recovery_databases: Mapping[str, RegisteredDatabase],
    backup_databases: Mapping[str, BackupDatabase],
    application_migrations: Mapping[str, ApplicationDatabaseMigration] | None = None,
) -> None:
    """共通 DB v1 への巻き戻し時に旧版と全登録 DB 組を検査する。"""
    common = recovery_databases.get(COMMON_DATABASE_ID)
    if common is None or common.path != paths.common_db_path:
        raise ValueError("共通 DB の復旧登録が不正です。")
    for database in recovery_databases.values():
        if _database_present(database.path):
            database.validate(database.path)
    with inspect_database_readonly(paths.common_db_path) as conn:
        if validate_supported_schema(conn) != 1:
            raise ValueError("共通 DB の巻き戻し結果が v1 ではありません。")

    migrations = application_migrations or {}
    for identifier, database in backup_databases.items():
        if identifier == COMMON_DATABASE_ID or not _database_present(database.path):
            continue
        migration = migrations.get(identifier)
        version = migration.read_schema_version(database.path) if migration else None
        if migration is not None and version in migration.supported_legacy_versions:
            migration.validate_schema_version(database.path, version)
            migration.validate_against_common(database.path, paths.common_db_path, version)
        else:
            database.validate_candidate(database.path)
            database.validate_against_common(database.path, paths.common_db_path)


def validate_common_migration_complete(
    paths: AppPaths,
    recovery_databases: Mapping[str, RegisteredDatabase],
    backup_databases: Mapping[str, BackupDatabase],
    application_migrations: Mapping[str, ApplicationDatabaseMigration] | None = None,
) -> None:
    """共通 DB と各登録アプリ DB のスキーマ・DB 間参照を検査する。"""
    validate_recovery_databases(recovery_databases)
    with inspect_database_readonly(paths.common_db_path) as conn:
        validate_schema(conn)
    migrations = application_migrations or {}
    for identifier, database in backup_databases.items():
        if identifier == COMMON_DATABASE_ID or not _database_present(database.path):
            continue
        migration = migrations.get(identifier)
        version = migration.read_schema_version(database.path) if migration else None
        if migration is not None and version in migration.supported_legacy_versions:
            migration.validate_schema_version(database.path, version)
            migration.validate_against_common(database.path, paths.common_db_path, version)
        else:
            database.validate_candidate(database.path)
            database.validate_against_common(database.path, paths.common_db_path)


def validate_application_migration_rollback(
    paths: AppPaths,
    recovery_databases: Mapping[str, RegisteredDatabase],
    backup_databases: Mapping[str, BackupDatabase],
    application_migrations: Mapping[str, ApplicationDatabaseMigration],
) -> None:
    """アプリ DB 移行の巻き戻し後、旧版の版別検査と DB 間整合を検査する。"""
    common = recovery_databases.get(COMMON_DATABASE_ID)
    if common is None or common.path != paths.common_db_path:
        raise ValueError("共通 DB の復旧登録が不正です。")
    validate_recovery_databases(recovery_databases)
    with inspect_database_readonly(paths.common_db_path) as connection:
        if validate_supported_schema(connection) != SCHEMA_VERSION:
            raise ValueError("アプリ DB 移行の復旧には現行版の共通 DB が必要です。")
    for identifier, database in backup_databases.items():
        if identifier == COMMON_DATABASE_ID or not _database_present(database.path):
            continue
        migration = application_migrations.get(identifier)
        version = migration.read_schema_version(database.path) if migration else None
        if migration is not None and version in migration.supported_legacy_versions:
            migration.validate_schema_version(database.path, version)
            migration.validate_against_common(database.path, paths.common_db_path, version)
        else:
            database.validate_candidate(database.path)
            database.validate_against_common(database.path, paths.common_db_path)


def validate_recovery_databases(databases: Mapping[str, RegisteredDatabase]) -> None:
    present: dict[str, Path] = {}
    for identifier, database in databases.items():
        try:
            info = database.path.lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError(f"DB が通常の単独ファイルではありません: {database.path}")
        database.validate(database.path)
        present[identifier] = database.path
    common = databases.get("common")
    if common is not None and _database_present(common.path):
        with inspect_database_readonly(common.path) as conn:
            validate_schema(conn)
    validate_registered_database_references(databases, present)


def recover_pending_at_startup(
    paths: AppPaths,
    databases: Mapping[str, RegisteredDatabase],
    *,
    validate_common_migration: Callable[[], None] | None = None,
    validate_application_migration: Callable[[], None] | None = None,
    recovery_handler: RecoveryHandler = recover_pending,
) -> bool:
    def validate_set() -> None:
        try:
            operation_kind = pending_operation_kind(paths.recovery_pending_path)
        except FileNotFoundError:
            validate_recovery_databases(databases)
            return
        if operation_kind == "common_migration":
            if validate_common_migration is None:
                raise ValueError("共通 DB v1 移行の復旧検査が登録されていません。")
            validate_common_migration()
            return
        if operation_kind == "application_migration":
            if validate_application_migration is None:
                raise ValueError("登録アプリ DB 移行の復旧検査が登録されていません。")
            validate_application_migration()
            return
        validate_recovery_databases(databases)

    return recovery_handler(
        paths.recovery_pending_path,
        paths.safety_backup_root,
        databases,
        validate_set=validate_set,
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
