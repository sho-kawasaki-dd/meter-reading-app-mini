from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable, Mapping
from contextlib import ExitStack, closing
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QMainWindow, QMessageBox

from building_manager_mini.core.application_contracts import (
    ApplicationRegistration,
    ApplicationRuntime,
    BackupDatabase,
    confirm_registered_leave,
    open_registered_screen,
    shutdown_registered_application,
)
from building_manager_mini.core.settings_contracts import CommonSettingsError
from building_manager_mini.db.migrations import inspect_database_readonly
from building_manager_mini.db.migrations import (
    open_database_readonly as open_common_database_readonly,
)
from building_manager_mini.db.recovery import (
    RegisteredDatabase,
    recover_pending,
)
from building_manager_mini.db.settings_repository import SQLiteSettingsRepository
from building_manager_mini.paths import AppPaths
from building_manager_mini.startup import (
    RecoveryHandler,
    StartupDatabaseState,
    prepare_common_database,
    recover_pending_at_startup,
    register_recovery_databases,
)
from meter_reading_mini.app_context import (
    AppContext,
    CommonStaffRepositoryAdapter,
    build_common_timezone_provider,
    create_app_context,
)
from meter_reading_mini.core.backup_restore_contracts import RestoreResult
from meter_reading_mini.core.backup_restore_service import BackupRestoreService
from meter_reading_mini.core.errors import (
    DomainError,
    InvalidBackupError,
    RestoreError,
)
from meter_reading_mini.core.timeutil import local_timestamp_for_filename
from meter_reading_mini.db.backup import check_sqlite_integrity
from meter_reading_mini.db.connection import connect_readonly
from meter_reading_mini.db.integrity import check_business_integrity
from meter_reading_mini.db.legacy_migration import LEGACY_SCHEMA_VERSION, LockFactory
from meter_reading_mini.db.migrations import (
    MIN_SUPPORTED_SCHEMA_VERSION,
    SCHEMA_VERSION,
    check_migration_path,
    check_migration_prechecks,
    inspect_schema,
    open_database,
)
from meter_reading_mini.db.repositories import SQLiteRepository
from meter_reading_mini.db.restore import SQLiteBackupRestoreRepository
from meter_reading_mini.initial_migration import (
    APPLICATION_ID,
    require_correction_staff_in_common,
    run_initial_migration,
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
            return _inspect_meter_schema(connection) < SCHEMA_VERSION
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
            if _inspect_meter_schema(connection) != SCHEMA_VERSION:
                raise CommonSettingsError("検針 DB が未移行のためタイムゾーンを変更できません。")
            return SQLiteRepository(connection).has_business_date_dependencies()
    except (OSError, sqlite3.Error, ValueError, DomainError) as error:
        raise CommonSettingsError(
            f"検針の業務日依存データを検査できないため変更できません: {error}"
        ) from error


def validate_meter_reading_database(path: Path) -> None:
    with closing(connect_readonly(path)) as connection:
        version = _inspect_meter_schema(connection)
        integrity_reasons = check_sqlite_integrity(connection)
        if integrity_reasons:
            raise ValueError("検針 DB の整合性が不正です: " + "、".join(integrity_reasons))
        target_version = LEGACY_SCHEMA_VERSION if version < SCHEMA_VERSION else SCHEMA_VERSION
        try:
            # v1〜v6 は共通設定を伴う専用手順で v7 へ移行するため、v6 までの経路だけを確認する。
            check_migration_path(version, target_version)
            check_migration_prechecks(connection, version, target_version)
        except DomainError as error:
            raise ValueError(f"検針 DB の移行前検査に失敗しました: {error}") from error
        if version == SCHEMA_VERSION:
            business_reasons = check_business_integrity(connection)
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
    backup_service_factory: Callable[..., BackupRestoreService] = BackupRestoreService
    startup_error_notifier: StartupErrorNotifier | None = None
    legacy_lock_factory: LockFactory = SingleInstanceLock
    legacy_copy_confirmer: Callable[[Path], bool] = confirm_legacy_copy
    migration_notifier: Callable[[Path | None, Path | None], None] = notify_migration_completed


def meter_recovery_databases(data_root: Path) -> Mapping[str, RegisteredDatabase]:
    paths = AppPaths.from_root(data_root)
    return {_APPLICATION_ID: RegisteredDatabase(paths.db_path, validate_meter_reading_database)}


def _read_meter_schema_version(path: Path) -> int:
    with closing(connect_readonly(path)) as connection:
        return _inspect_meter_schema(connection)


def migrate_meter_backup_candidate(path: Path) -> None:
    version = _read_meter_schema_version(path)
    if version != SCHEMA_VERSION:
        raise ValueError(
            f"ZIP で収録・復元できる検針 DB はスキーマ版 {SCHEMA_VERSION} のみです: {version}"
        )


def validate_meter_backup_candidate(path: Path) -> None:
    migrate_meter_backup_candidate(path)
    validate_meter_reading_database(path)


def validate_meter_backup_against_common(meter_path: Path, common_path: Path) -> None:
    try:
        with (
            inspect_database_readonly(common_path.absolute()) as common,
            inspect_database_readonly(meter_path.absolute()) as meter,
        ):
            require_correction_staff_in_common(meter, common)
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


def meter_backup_databases(data_root: Path) -> Mapping[str, BackupDatabase]:
    paths = AppPaths.from_root(data_root)
    return {
        _APPLICATION_ID: BackupDatabase(
            path=paths.db_path,
            read_schema_version=_read_meter_schema_version,
            migrate_candidate=migrate_meter_backup_candidate,
            validate_candidate=validate_meter_backup_candidate,
            validate_against_common=validate_meter_backup_against_common,
        )
    }


def should_skip_automatic_bundle_backup(
    snapshots: Mapping[str, Path], databases: Mapping[str, BackupDatabase]
) -> bool:
    """復元未対応の既知異常状態では自動 ZIP を作らず、安全保全だけを残す。"""
    meter = snapshots.get(_APPLICATION_ID)
    if meter is None:
        return False
    meter_database = databases.get(_APPLICATION_ID)
    if meter_database is None:
        raise ValueError("検針 DB のバックアップ登録がありません。")
    version = meter_database.read_schema_version(meter)
    if "common" not in snapshots:
        return set(snapshots) == {_APPLICATION_ID} and version == SCHEMA_VERSION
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

    prepare_common_database(
        paths,
        legacy_database_path,
        meter_requires_migration=dependencies.meter_requires_migration,
        initial_migration=migrate,
    )


def _restore_backup_path(error: BaseException) -> Path | None:
    if isinstance(error, RestoreError) and error.backup_path is not None:
        return error.backup_path
    if isinstance(error, BaseExceptionGroup):
        for nested in error.exceptions:
            path = _restore_backup_path(nested)
            if path is not None:
                return path
    return None


def report_restore_failure(error: Exception) -> None:
    if isinstance(error, DomainError):
        detail = error.message
    elif "イベントループが正常終了しなかったため復元を中止しました" in str(error):
        detail = str(error)
    else:
        logger.error(
            "復元処理で予期しないエラーが発生しました",
            exc_info=(type(error), error, error.__traceback__),
        )
        detail = "予期しないエラーが発生しました。詳細はログを確認してください。"
    if (
        isinstance(error, InvalidBackupError)
        or (isinstance(error, RestoreError) and error.recovered)
        or (isinstance(error, RuntimeError) and "イベントループが正常終了" in str(error))
    ):
        state = "復元を中止し、現行 DB の置換は行っていません。"
    else:
        state = "DB の置換状態を確認してください。"
    backup_path = _restore_backup_path(error)
    backup = f"\n保全バックアップ: {backup_path}" if backup_path is not None else ""
    QMessageBox.critical(
        None,
        "復元を完了できません",
        f"{state}\n{detail}{backup}\nアプリを手動で起動し、必要に応じて保全先を確認してください。",
    )


def report_restart_failure(error: Exception, backup_path: Path) -> None:
    logger.error(
        "復元後の再起動を確認できませんでした",
        exc_info=(type(error), error, error.__traceback__),
    )
    QMessageBox.critical(
        None,
        "再起動を確認できません",
        "DB は復元されましたが、アプリの再起動を確認できませんでした。\n"
        f"保全バックアップ: {backup_path}\n"
        "アプリが起動していなければ手動で起動してください。"
        "問題がある場合は保全バックアップを確認してください。",
    )


def register_application(
    runtime_dependencies: MeterRuntimeDependencies | None = None,
    *,
    initialize_ui: bool = True,
) -> ApplicationRegistration:
    dependencies = runtime_dependencies or MeterRuntimeDependencies(
        recovery_handler=recover_pending,
        display_settings_loader=load_display_settings,
        display_settings_applier=apply_display_settings,
        backup_service_factory=BackupRestoreService,
    )

    def create_runtime(
        paths: AppPaths,
        legacy_path: Path | None,
        *,
        open_common_settings: Callable[[], None],
    ) -> MeterReadingRuntime:
        if not isinstance(paths, AppPaths):
            raise TypeError("検針アプリの保存先が不正です。")
        return MeterReadingRuntime(
            paths, legacy_path, dependencies=dependencies, open_common_settings=open_common_settings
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
        restore_failure_reporter=report_restore_failure,
        restart_failure_reporter=report_restart_failure,
        restart_target=True,
        has_business_date_dependencies=has_business_date_dependencies,
        reload_common_settings=reload_settings,
        prepare_common_settings=prepare_settings,
    )


class MeterReadingRuntime(ApplicationRuntime):
    def __init__(
        self,
        paths: AppPaths,
        legacy_database_path: Path | None,
        *,
        dependencies: MeterRuntimeDependencies | None = None,
        open_common_settings: Callable[[], None] | None = None,
    ) -> None:
        self.paths = paths
        self.legacy_database_path = legacy_database_path
        self.dependencies = dependencies or MeterRuntimeDependencies()
        self._open_common_settings = open_common_settings
        self.restore_requested = False
        self._resources: ExitStack | None = None
        self._window: QMainWindow | None = None
        self._backup_service: BackupRestoreService | None = None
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

            backup_service: BackupRestoreService | None = None
            application = QApplication.instance()
            if application is None:
                raise RuntimeError("検針画面を作成できません: QApplication がありません。")

            def request_restore() -> None:
                if self.restore_requested:
                    raise RuntimeError("復元の終了処理は既に開始されています。")
                self.restore_requested = True
                application.quit()

            if self.dependencies.main_window_factory is not None:
                window = self.dependencies.main_window_factory(context)
            else:
                backup_service = self.dependencies.backup_service_factory(
                    SQLiteBackupRestoreRepository(
                        connection,
                        self.paths.db_path,
                        staff_exists=lambda staff_id: (
                            staff_repository.get_staff(staff_id) is not None
                        ),
                    ),
                    self.paths.backup_dir,
                    timezone_provider=context.timezone_provider,
                )
                resources.callback(backup_service.discard_preview)
                window = MainWindow(
                    context,
                    database_path=self.paths.db_path,
                    display_settings_path=self.paths.ui_settings_path,
                    backup_restore_service=backup_service,
                    backup_directory=self.paths.backup_dir,
                    request_restore=request_restore,
                    open_common_settings=self._open_common_settings,
                )

            resources.callback(self._close_window_once)
            self._window = window
            self._backup_service = backup_service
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

    def shutdown(self, *, allow_restart: bool = True) -> Path | None:
        if self._closed:
            return None
        self._closed = True
        resources = self._resources
        self._resources = None
        if not self.restore_requested:
            if resources is not None:
                resources.close()
            return None
        if not allow_restart:
            if resources is not None:
                resources.close()
            return None
        if self._backup_service is None:
            if resources is not None:
                resources.close()
            raise RuntimeError("復元サービスが利用できません。")
        self._close_window_once()
        try:
            result: RestoreResult = self._backup_service.restore_after_shutdown(
                self._close_connection_once
            )
        finally:
            if resources is not None:
                resources.close()
        return result.backup_path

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
