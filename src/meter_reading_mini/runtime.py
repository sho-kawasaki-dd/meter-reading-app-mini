from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable, Mapping
from contextlib import ExitStack, closing
from dataclasses import dataclass
from importlib.metadata import version
from pathlib import Path
from typing import Protocol
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QMainWindow

from building_manager_mini.core.application_contracts import (
    ApplicationDatabaseMigration,
    ApplicationRegistration,
    ApplicationRuntime,
    BackupDatabase,
    LegacyRestoreDatabase,
    bundled_icon_path,
    confirm_registered_leave,
    open_registered_screen,
    shutdown_registered_application,
)
from building_manager_mini.core.settings_contracts import CommonSettingsError
from building_manager_mini.core.timeutil import utc_now
from building_manager_mini.db.backup_bundle_recovery import (
    copy_database,
    create_verified_automatic_backup,
)
from building_manager_mini.db.migrations import inspect_database_readonly
from building_manager_mini.db.migrations import (
    open_database_readonly as open_common_database_readonly,
)
from building_manager_mini.db.recovery import (
    RegisteredDatabase,
    complete_operation,
    mark_operation_applying,
    prepare_operation,
    recover_pending,
)
from building_manager_mini.db.settings_repository import SQLiteSettingsRepository
from building_manager_mini.paths import AppPaths
from building_manager_mini.startup import (
    RecoveryHandler,
    StartupDatabaseState,
    migrate_common_database_v1,
    prepare_common_database,
    recover_pending_at_startup,
    register_backup_databases,
    register_recovery_databases,
    validate_common_migration_rollback,
    validate_recovery_databases,
)
from meter_reading_mini.app_context import (
    AppContext,
    CommonStaffRepositoryAdapter,
    build_common_timezone_provider,
    create_app_context,
)
from meter_reading_mini.core.errors import (
    DomainError,
)
from meter_reading_mini.core.timeutil import local_timestamp_for_filename
from meter_reading_mini.db.backup import check_sqlite_integrity
from meter_reading_mini.db.connection import connect, connect_readonly
from meter_reading_mini.db.integrity import check_business_integrity
from meter_reading_mini.db.legacy_migration import LEGACY_SCHEMA_VERSION, LockFactory
from meter_reading_mini.db.migrations import (
    MIN_SUPPORTED_SCHEMA_VERSION,
    SCHEMA_VERSION,
    check_migration_path,
    check_migration_prechecks,
    inspect_schema,
    migrate_schema,
    open_database,
)
from meter_reading_mini.db.repositories import SQLiteRepository
from meter_reading_mini.initial_migration import (
    APPLICATION_ID,
    migrate_legacy_meter_restore_candidate,
    prepare_legacy_meter_restore_source,
    require_correction_staff_in_common,
    run_initial_migration,
    validate_meter_common_references,
)
from meter_reading_mini.ui.display_settings import (
    DisplaySettings,
    apply_display_settings,
    load_display_settings,
)
from meter_reading_mini.ui.initial_migration_dialogs import (
    confirm_legacy_copy,
    notify_migration_completed,
)
from meter_reading_mini.ui.main_window import MainWindow
from meter_reading_mini.ui.single_instance import SingleInstanceLock

logger = logging.getLogger(__name__)

_APPLICATION_ID = APPLICATION_ID


class DatabaseOpener(Protocol):
    def __call__(
        self,
        path: Path,
        backup_dir: Path,
        *,
        backup_timestamp: Callable[[], str],
    ) -> sqlite3.Connection: ...


class CommonDatabaseOpener(Protocol):
    def __call__(self, path: Path) -> sqlite3.Connection: ...


class StartupPreparer(Protocol):
    def __call__(self, conn: sqlite3.Connection) -> None: ...


class StartupErrorNotifier(Protocol):
    def __call__(self, error: BaseException) -> None: ...


class MainWindowFactory(Protocol):
    def __call__(self, context: AppContext) -> QMainWindow: ...


def _inspect_meter_schema(connection: sqlite3.Connection) -> int:
    version_row = connection.execute("PRAGMA user_version").fetchone()
    if version_row is None or type(version_row[0]) is not int:
        raise ValueError("検針 DB のスキーマ版を確認できません。")
    version = version_row[0]
    if not MIN_SUPPORTED_SCHEMA_VERSION <= version <= SCHEMA_VERSION:
        raise ValueError(f"検針 DB のスキーマ版が未対応です: {version}")
    schema_reasons = inspect_schema(connection, version)
    if schema_reasons:
        raise ValueError("検針 DB のスキーマが不正です: " + "、".join(schema_reasons))
    return version


def meter_database_requires_migration(path: Path) -> bool:
    try:
        with inspect_database_readonly(path) as connection:
            version = _inspect_meter_schema(connection)
            return version <= LEGACY_SCHEMA_VERSION
    except (OSError, sqlite3.Error, ValueError) as error:
        raise ValueError(f"検針 DB を検査できません: {path} ({error})") from error


def has_business_date_dependencies(paths: AppPaths) -> bool:
    try:
        try:
            paths.db_path.lstat()
        except FileNotFoundError as error:
            for suffix in ("-wal", "-shm", "-journal"):
                if Path(f"{paths.db_path}{suffix}").exists():
                    raise CommonSettingsError(
                        "検針 DB の関連ファイルだけが残っているため変更できません。"
                    ) from error
            return False
        with inspect_database_readonly(paths.db_path) as connection:
            version = _inspect_meter_schema(connection)
            if version not in (7, 8, SCHEMA_VERSION):
                raise CommonSettingsError("検針 DB が未移行のためタイムゾーンを変更できません。")
            return SQLiteRepository(connection).has_business_date_dependencies()
    except (OSError, sqlite3.Error, ValueError, DomainError) as error:
        raise CommonSettingsError(
            f"検針の業務日依存データを検査できないため変更できません: {error}"
        ) from error


def validate_meter_reading_database(
    path: Path, *, defer_link_assignment_check: bool = False
) -> None:
    with inspect_database_readonly(path.absolute()) as connection:
        version = _inspect_meter_schema(connection)
        integrity_reasons = check_sqlite_integrity(connection)
        if integrity_reasons:
            raise ValueError("検針 DB の整合性が不正です: " + "、".join(integrity_reasons))
        target_version = (
            LEGACY_SCHEMA_VERSION if version <= LEGACY_SCHEMA_VERSION else SCHEMA_VERSION
        )
        try:
            # v1〜v6 は共通設定を伴う専用手順で v7 へ移行するため、v6 までの経路だけを確認する。
            check_migration_path(version, target_version)
            check_migration_prechecks(connection, version, target_version)
        except DomainError as error:
            raise ValueError(f"検針 DB の移行前検査に失敗しました: {error}") from error
        if version > LEGACY_SCHEMA_VERSION:
            business_reasons = check_business_integrity(
                connection, defer_link_assignment_check=defer_link_assignment_check
            )
            if business_reasons:
                raise ValueError("検針 DB の業務整合性が不正です: " + "、".join(business_reasons))


@dataclass(slots=True)
class MeterRuntimeDependencies:
    database_opener: DatabaseOpener = open_database
    common_database_opener: CommonDatabaseOpener = open_common_database_readonly
    meter_requires_migration: Callable[[Path], bool] = meter_database_requires_migration
    startup_preparer: StartupPreparer | None = None
    main_window_factory: MainWindowFactory | None = None
    recovery_handler: RecoveryHandler = recover_pending
    display_settings_loader: Callable[[Path], DisplaySettings] = load_display_settings
    display_settings_applier: Callable[[DisplaySettings], None] = apply_display_settings
    startup_error_notifier: StartupErrorNotifier | None = None
    legacy_lock_factory: LockFactory = SingleInstanceLock
    legacy_copy_confirmer: Callable[[Path], bool] = confirm_legacy_copy
    migration_notifier: Callable[[Path | None, Path | None], None] = notify_migration_completed


def meter_recovery_databases(data_root: Path) -> Mapping[str, RegisteredDatabase]:
    paths = AppPaths.from_root(data_root)
    return {
        _APPLICATION_ID: RegisteredDatabase(
            paths.db_path,
            _validate_meter_database_for_pair,
            _validate_meter_recovery_against_common,
        )
    }


def _validate_meter_database_for_pair(path: Path) -> None:
    validate_meter_reading_database(path, defer_link_assignment_check=True)


def _has_link_data(meter: sqlite3.Connection) -> bool:
    return (
        meter.execute(
            "SELECT 1 FROM measurement_definition_links "
            "UNION ALL SELECT 1 FROM reading_transactions "
            "WHERE linked_source_planned_reading_id IS NOT NULL LIMIT 1"
        ).fetchone()
        is not None
    )


def _validate_meter_recovery_against_common(meter_path: Path, common_path: Path | None) -> None:
    with inspect_database_readonly(meter_path.absolute()) as meter:
        if _inspect_meter_schema(meter) < 9:
            return
        has_links = _has_link_data(meter)
    if not has_links:
        return
    if common_path is None:
        raise ValueError("連動データの検査に必要な共通 DB がありません。")
    validate_meter_backup_against_common(meter_path, common_path)


def _read_meter_schema_version(path: Path) -> int:
    with closing(connect_readonly(path)) as connection:
        return _inspect_meter_schema(connection)


def _read_legacy_meter_schema_version(path: Path) -> int:
    with closing(connect_readonly(path)) as connection:
        version_row = connection.execute("PRAGMA user_version").fetchone()
    if version_row is None or type(version_row[0]) is not int:
        raise ValueError("旧検針 DB のスキーマ版を確認できません。")
    return version_row[0]


def _require_backup_candidate_version(path: Path) -> int:
    version = _read_meter_schema_version(path)
    if version not in (7, 8, SCHEMA_VERSION):
        raise ValueError(
            "ZIP で収録・復元できる検針 DB はスキーマ版 7、8 または "
            f"{SCHEMA_VERSION} のみです: {version}"
        )
    return version


def migrate_meter_backup_candidate(path: Path) -> None:
    version = _require_backup_candidate_version(path)
    if version < SCHEMA_VERSION:
        with closing(connect(path)) as connection:
            migrate_schema(connection, version, SCHEMA_VERSION)


def read_meter_application_schema_version(path: Path) -> int:
    with inspect_database_readonly(path.absolute()) as connection:
        version_row = connection.execute("PRAGMA user_version").fetchone()
    if version_row is None or type(version_row[0]) is not int:
        raise ValueError("検針 DB のスキーマ版を確認できません。")
    return int(version_row[0])


def validate_meter_application_schema_version(path: Path, version: int) -> None:
    with inspect_database_readonly(path.absolute()) as connection:
        reasons = inspect_schema(connection, version)
    if reasons:
        raise ValueError("検針 DB のスキーマが不正です: " + "、".join(reasons))


def migrate_meter_application_database(path: Path) -> None:
    version = read_meter_application_schema_version(path)
    if version not in (7, 8):
        raise ValueError(f"登録アプリ DB の汎用移行対象は v7・v8 のみです: v{version}")
    with closing(connect(path)) as connection:
        migrate_schema(connection, version, SCHEMA_VERSION)
    if read_meter_series_id(path) is None:
        assign_meter_series_id(path, str(uuid4()))


def validate_meter_application_against_common(
    meter_path: Path, common_path: Path, version: int
) -> None:
    del version
    validate_meter_backup_against_common(meter_path, common_path)


def validate_meter_backup_candidate(path: Path) -> None:
    # 連動割当は、続く共通 DB との組検査でタイムゾーンを指定して検査する。
    _require_backup_candidate_version(path)
    validate_meter_reading_database(path, defer_link_assignment_check=True)


def validate_meter_backup_against_common(meter_path: Path, common_path: Path) -> None:
    try:
        with (
            inspect_database_readonly(common_path.absolute()) as common,
            inspect_database_readonly(meter_path.absolute()) as meter,
        ):
            if _inspect_meter_schema(meter) <= LEGACY_SCHEMA_VERSION:
                return
            require_correction_staff_in_common(meter, common)
            if _inspect_meter_schema(meter) >= 9 and _has_link_data(meter):
                try:
                    timezone = ZoneInfo(SQLiteSettingsRepository(common).get_timezone())
                except (ValueError, ZoneInfoNotFoundError) as error:
                    raise ValueError("共通 DB の業務タイムゾーンが不正です。") from error
                reasons = check_business_integrity(meter, business_timezone=timezone)
                if reasons:
                    raise ValueError("検針 DB の業務整合性が不正です: " + "、".join(reasons))
            series_row = meter.execute(
                "SELECT source_series_id FROM meter_app_metadata WHERE singleton = 1"
            ).fetchone()
            series_ids = {
                str(row[0])
                for row in common.execute(
                    "SELECT DISTINCT source_database_id FROM staff_legacy_id_map "
                    "WHERE source_application = ?",
                    (_APPLICATION_ID,),
                )
            }
            if series_row is None:
                if series_ids:
                    raise ValueError(
                        "検針 DB に系統 UUID がないため、共通 DB の担当者対応表と一致しません。"
                    )
            else:
                series_id = series_row[0]
                matching_staff_ids = [
                    str(row[0])
                    for row in common.execute(
                        "SELECT staff_id FROM staff_legacy_id_map "
                        "WHERE source_application = ? AND source_database_id = ?",
                        (_APPLICATION_ID, series_id),
                    )
                ]
                if series_ids and series_id not in series_ids:
                    raise ValueError("検針 DB の系統 UUID が共通 DB の担当者対応表と一致しません。")
                if len(set(matching_staff_ids)) != len(matching_staff_ids):
                    raise ValueError("共通 DB の担当者対応表で同じ担当者 UUID が重複しています。")
    except DomainError as error:
        raise ValueError(error.message) from error


def validate_legacy_meter_restore_set(
    meter_path: Path,
    common_path: Path,
    source_series_id: str,
    staff_id_map: Mapping[int, str],
    legacy_staff_ids: tuple[int, ...],
) -> None:
    """旧単体復元候補の業務状態・系統・全担当者対応表を検査する。"""
    validate_meter_reading_database(meter_path)
    with (
        inspect_database_readonly(common_path.absolute()) as common,
        inspect_database_readonly(meter_path.absolute()) as meter,
    ):
        try:
            validate_meter_common_references(
                common,
                meter,
                source_series_id=source_series_id,
                staff_id_map=staff_id_map,
                legacy_staff_ids=legacy_staff_ids,
            )
        except DomainError as error:
            raise ValueError(error.message) from error


def read_meter_series_id(path: Path) -> str | None:
    if not path.is_file():
        return None
    with inspect_database_readonly(path.absolute()) as meter:
        row = meter.execute(
            "SELECT source_series_id FROM meter_app_metadata WHERE singleton = 1"
        ).fetchone()
    if row is None:
        return None
    value = row[0]
    if not isinstance(value, str) or str(UUID(value)) != value:
        raise ValueError("検針 DB の系統 UUID が不正です。")
    return value


def assign_meter_series_id(path: Path, series_id: str) -> None:
    if str(UUID(series_id)) != series_id:
        raise ValueError("検針 DB の系統 UUID が不正です。")
    with closing(sqlite3.connect(path, autocommit=True)) as connection:
        connection.execute("PRAGMA busy_timeout = 5000")
        connection.execute("BEGIN IMMEDIATE")
        try:
            row = connection.execute(
                "SELECT source_series_id FROM meter_app_metadata WHERE singleton = 1"
            ).fetchone()
            if row is not None:
                raise ValueError("検針 DB に系統 UUID が既にあります。")
            connection.execute(
                "INSERT INTO meter_app_metadata (singleton, source_series_id) VALUES (1, ?)",
                (series_id,),
            )
            connection.execute("COMMIT")
        except BaseException:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise


def meter_legacy_restore_database() -> LegacyRestoreDatabase:
    return LegacyRestoreDatabase(
        read_schema_version=_read_legacy_meter_schema_version,
        prepare_candidate=prepare_legacy_meter_restore_source,
        migrate_candidate=migrate_legacy_meter_restore_candidate,
        validate_set=validate_legacy_meter_restore_set,
        read_series_id=read_meter_series_id,
    )


def meter_backup_databases(data_root: Path) -> Mapping[str, BackupDatabase]:
    paths = AppPaths.from_root(data_root)
    return {
        _APPLICATION_ID: BackupDatabase(
            path=paths.db_path,
            read_schema_version=_read_meter_schema_version,
            migrate_candidate=migrate_meter_backup_candidate,
            validate_candidate=validate_meter_backup_candidate,
            validate_against_common=validate_meter_backup_against_common,
            read_lineage_id=read_meter_series_id,
            assign_lineage_id=assign_meter_series_id,
        )
    }


def repair_missing_meter_series_id(paths: AppPaths) -> str | None:
    """既存検針 DB を保全し、中断復旧付きで不足する系統 UUID を付与する。"""
    if not paths.db_path.is_file():
        return None
    existing_id = read_meter_series_id(paths.db_path)
    if existing_id is not None:
        return existing_id

    recovery_databases = register_recovery_databases(
        paths, meter_recovery_databases(paths.data_dir)
    )
    backup_databases = register_backup_databases(paths, meter_backup_databases(paths.data_dir))
    operation_id = uuid4().hex
    series_id = str(uuid4())
    operation_prepared = False

    def create_backup(snapshots: Mapping[str, Path]) -> Path | None:
        return create_verified_automatic_backup(
            snapshots,
            backup_databases,
            paths.backup_root,
            paths.data_dir,
            operation_id=operation_id,
            app_version=version("building-manager-mini"),
            now=utc_now,
            skip=lambda _snapshots: False,
        )

    def validate_set() -> None:
        validate_recovery_databases(recovery_databases)
        if read_meter_series_id(paths.db_path) != series_id:
            raise ValueError("検針 DB の系統 UUID が付与結果と一致しません。")
        backup_databases[_APPLICATION_ID].validate_against_common(
            paths.db_path, paths.common_db_path
        )

    try:
        prepare_operation(
            paths.recovery_pending_path,
            paths.safety_backup_root,
            recovery_databases,
            [_APPLICATION_ID],
            operation_id=operation_id,
            operation_kind="metadata_repair",
            copy_database=copy_database,
            create_and_verify_backup=create_backup,
        )
        operation_prepared = True
        mark_operation_applying(
            paths.recovery_pending_path, paths.safety_backup_root, recovery_databases
        )
        assign_meter_series_id(paths.db_path, series_id)
        if not complete_operation(
            paths.recovery_pending_path,
            paths.safety_backup_root,
            recovery_databases,
            validate_set=validate_set,
        ):
            raise RuntimeError("検針 DB の系統 UUID 付与の中断記録が完了前に失われました。")
        return series_id
    except Exception as error:
        try:
            if (
                operation_prepared
                and paths.recovery_pending_path.exists()
                and not recover_pending(
                    paths.recovery_pending_path,
                    paths.safety_backup_root,
                    recovery_databases,
                    validate_set=lambda: validate_recovery_databases(recovery_databases),
                )
            ):
                raise RuntimeError("中断した系統 UUID 付与の復旧が完了しませんでした。")
        except Exception as recovery_error:
            raise RuntimeError(
                "検針 DB の系統 UUID を付与できず、元の DB に復旧できませんでした。"
                f"\n中断記録: {paths.recovery_pending_path}\n"
                f"安全保全先: {paths.safety_backup_root / operation_id}\n{recovery_error}"
            ) from error
        raise RuntimeError(
            "検針 DB の系統 UUID を付与できませんでした。元の DB 状態へ戻しました。"
            f"\n自動保全 ZIP: {paths.backup_root}\n{error}"
        ) from error


def should_skip_automatic_bundle_backup(
    snapshots: Mapping[str, Path], databases: Mapping[str, BackupDatabase]
) -> bool:
    """復元未対応の既知異常状態では自動 ZIP を作らず、安全保全だけを残す。"""
    if "common" not in snapshots:
        return True
    meter = snapshots.get(_APPLICATION_ID)
    if meter is None:
        return False
    meter_database = databases.get(_APPLICATION_ID)
    if meter_database is None:
        raise ValueError("検針 DB のバックアップ登録がありません。")
    version = meter_database.read_schema_version(meter)
    return 1 <= version <= LEGACY_SCHEMA_VERSION


def prepare_meter_common_database(
    paths: AppPaths,
    legacy_database_path: Path | None,
    dependencies: MeterRuntimeDependencies,
) -> None:
    """共通 DB の準備を行い、未移行の検針 DB があれば初回移行を完了してから戻る。"""

    def migrate(state: StartupDatabaseState) -> None:
        run_initial_migration(
            state,
            paths,
            legacy_database_path,
            register_recovery_databases(paths, meter_recovery_databases(paths.data_dir)),
            validate_meter_database=validate_meter_reading_database,
            lock_factory=dependencies.legacy_lock_factory,
            confirm_legacy_copy=dependencies.legacy_copy_confirmer,
            notify_completed=dependencies.migration_notifier,
        )

    def migrate_common() -> None:
        recovery_databases = register_recovery_databases(
            paths, meter_recovery_databases(paths.data_dir)
        )
        backup_databases = register_backup_databases(paths, meter_backup_databases(paths.data_dir))
        migrate_common_database_v1(
            paths,
            recovery_databases,
            backup_databases,
            app_version=version("building-manager-mini"),
            validate_set=lambda: validate_recovery_databases(recovery_databases),
            validate_rollback_set=lambda: validate_common_migration_rollback(
                paths, recovery_databases, backup_databases
            ),
        )

    prepare_common_database(
        paths,
        legacy_database_path,
        meter_requires_migration=dependencies.meter_requires_migration,
        initial_migration=migrate,
        common_migration=migrate_common,
    )
    repair_missing_meter_series_id(paths)


def register_application(
    runtime_dependencies: MeterRuntimeDependencies | None = None,
    *,
    initialize_ui: bool = True,
) -> ApplicationRegistration:
    dependencies = runtime_dependencies or MeterRuntimeDependencies(
        recovery_handler=recover_pending,
        display_settings_loader=load_display_settings,
        display_settings_applier=apply_display_settings,
    )

    def create_runtime(
        paths: AppPaths,
        legacy_path: Path | None,
        *,
        open_common_settings: Callable[[], None],
        open_backup_restore: Callable[[], None],
    ) -> MeterReadingRuntime:
        if not isinstance(paths, AppPaths):
            raise TypeError("検針アプリの保存先が不正です。")
        return MeterReadingRuntime(
            paths,
            legacy_path,
            dependencies=dependencies,
            open_common_settings=open_common_settings,
            open_backup_restore=open_backup_restore,
        )

    def prepare_settings(paths: AppPaths, legacy_path: Path | None) -> None:
        prepare_meter_common_database(paths, legacy_path, dependencies)

    def reload_settings(runtime: ApplicationRuntime) -> None:
        if not isinstance(runtime, MeterReadingRuntime):
            raise TypeError("検針アプリの実行時情報が不正です。")
        runtime.reload_common_settings()

    def initialize_application(paths: AppPaths, application: object) -> None:
        if not initialize_ui:
            return
        if not isinstance(paths, AppPaths):
            raise TypeError("検針アプリの保存先が不正です。")
        if not isinstance(application, QApplication):
            raise RuntimeError("検針アプリを初期化できません: QApplication がありません。")
        icon_path = Path(__file__).parent / "assets" / "meter-reading-mini.ico"
        icon = QIcon(str(icon_path))
        if icon.isNull():
            raise RuntimeError(f"アプリケーションアイコンを読み込めません: {icon_path}")
        application.setWindowIcon(icon)
        settings = dependencies.display_settings_loader(paths.ui_settings_path)
        dependencies.display_settings_applier(settings)

    return ApplicationRegistration(
        application_id=_APPLICATION_ID,
        display_name="検針",
        recovery_databases=meter_recovery_databases,
        backup_databases=meter_backup_databases,
        create_runtime=create_runtime,
        initialize_application=initialize_application,
        screen_opener=open_registered_screen,
        leave_confirmation=confirm_registered_leave,
        shutdown=shutdown_registered_application,
        has_business_date_dependencies=has_business_date_dependencies,
        reload_common_settings=reload_settings,
        prepare_common_settings=prepare_settings,
        skip_automatic_backup=lambda paths, snapshots: should_skip_automatic_bundle_backup(
            snapshots, meter_backup_databases(paths.data_dir)
        ),
        legacy_restore_database=meter_legacy_restore_database(),
        icon_path=bundled_icon_path("meter-reading.png"),
        database_migrations={
            _APPLICATION_ID: ApplicationDatabaseMigration(
                current_version=SCHEMA_VERSION,
                supported_legacy_versions=frozenset({7, 8}),
                externally_migrated_versions=frozenset({1, 2, 3, 4, 5, 6}),
                read_schema_version=read_meter_application_schema_version,
                validate_schema_version=validate_meter_application_schema_version,
                validate_against_common=validate_meter_application_against_common,
                migrate=migrate_meter_application_database,
            )
        },
    )


class MeterReadingRuntime(ApplicationRuntime):
    def __init__(
        self,
        paths: AppPaths,
        legacy_database_path: Path | None,
        *,
        dependencies: MeterRuntimeDependencies | None = None,
        open_common_settings: Callable[[], None] | None = None,
        open_backup_restore: Callable[[], None] | None = None,
    ) -> None:
        self.paths = paths
        self.legacy_database_path = legacy_database_path
        self.dependencies = dependencies or MeterRuntimeDependencies()
        self._open_common_settings = open_common_settings
        self._open_backup_restore = open_backup_restore
        self._resources: ExitStack | None = None
        self._window: QMainWindow | None = None
        self._connection: sqlite3.Connection | None = None
        self._connection_closed = False
        self._common_connection: sqlite3.Connection | None = None
        self._common_connection_closed = False
        self._window_closed = False
        self._closed = False

    def open_screen(self) -> QMainWindow:
        if self._closed:
            raise RuntimeError("終了済みの検針アプリは再利用できません。")
        if self._window is not None:
            if not isinstance(self._window, MainWindow):
                raise RuntimeError("検針画面の型が不正です。")
            self._window.reload_for_activation()
            return self._window

        databases = register_recovery_databases(
            self.paths,
            meter_recovery_databases(self.paths.data_dir),
        )
        recover_pending_at_startup(
            self.paths,
            databases,
            validate_common_migration=lambda: validate_common_migration_rollback(
                self.paths,
                databases,
                register_backup_databases(self.paths, meter_backup_databases(self.paths.data_dir)),
            ),
            recovery_handler=self.dependencies.recovery_handler,
        )
        prepare_meter_common_database(self.paths, self.legacy_database_path, self.dependencies)
        resources = ExitStack()
        try:
            common_connection = self.dependencies.common_database_opener(self.paths.common_db_path)
            self._common_connection = common_connection
            resources.callback(self._close_common_connection_once)
            query_only = common_connection.execute("PRAGMA query_only").fetchone()
            if query_only != (1,):
                raise RuntimeError("共通 DB の接続が読取専用ではありません。")
            common_settings_repository = SQLiteSettingsRepository(common_connection)
            staff_repository = CommonStaffRepositoryAdapter(common_settings_repository)
            timezone_provider = build_common_timezone_provider(common_settings_repository)

            connection = self.dependencies.database_opener(
                self.paths.db_path,
                self.paths.backup_dir,
                backup_timestamp=local_timestamp_for_filename,
            )
            self._connection = connection
            resources.callback(self._close_connection_once)

            context = create_app_context(
                connection,
                staff_repository=staff_repository,
                timezone_provider=timezone_provider,
            )
            if self.dependencies.startup_preparer is not None:
                self.dependencies.startup_preparer(connection)
            else:
                context.startup_preparation.prepare()

            application = QApplication.instance()
            if application is None:
                raise RuntimeError("検針画面を作成できません: QApplication がありません。")

            if self.dependencies.main_window_factory is not None:
                window = self.dependencies.main_window_factory(context)
            else:
                window = MainWindow(
                    context,
                    database_path=self.paths.db_path,
                    display_settings_path=self.paths.ui_settings_path,
                    open_backup_restore=self._open_backup_restore,
                    open_common_settings=self._open_common_settings,
                )

            resources.callback(self._close_window_once)
            self._window = window
            self._resources = resources
            return window
        except BaseException:
            resources.close()
            self._connection = None
            self._common_connection = None
            raise

    def can_leave(self, page: object) -> bool:
        del page
        return True

    def reload_common_settings(self) -> None:
        if isinstance(self._window, MainWindow):
            self._window.reload_common_settings()

    def shutdown(self) -> None:
        if self._closed:
            return
        self._closed = True
        resources = self._resources
        self._resources = None
        if resources is not None:
            resources.close()

    def _close_window_once(self) -> None:
        if self._window_closed or self._window is None:
            return
        self._window_closed = True
        if not self._window.close():
            raise RuntimeError("メイン画面を終了できませんでした。")

    def _close_connection_once(self) -> None:
        if self._connection_closed or self._connection is None:
            return
        self._connection_closed = True
        self._connection.close()

    def _close_common_connection_once(self) -> None:
        if self._common_connection_closed or self._common_connection is None:
            return
        self._common_connection_closed = True
        self._common_connection.close()
