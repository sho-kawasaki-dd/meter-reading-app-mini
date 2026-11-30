from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable, Generator, Mapping
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Protocol
from uuid import uuid4

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QMainWindow, QMessageBox

from building_manager_mini.core.application_contracts import (
    ApplicationRegistration,
    ApplicationRuntime,
    confirm_registered_leave,
    open_registered_screen,
    shutdown_registered_application,
)
from building_manager_mini.core.settings_contracts import CommonSettingsError, Staff
from building_manager_mini.core.settings_service import SettingsService
from building_manager_mini.db.migrations import inspect_database_readonly
from building_manager_mini.db.migrations import (
    open_database as open_common_database,
)
from building_manager_mini.db.migrations import (
    open_database_readonly as open_common_database_readonly,
)
from building_manager_mini.db.migrations import (
    validate_schema as validate_common_schema,
)
from building_manager_mini.db.recovery import (
    RegisteredDatabase,
    recover_pending,
)
from building_manager_mini.db.settings_repository import SQLiteSettingsRepository
from building_manager_mini.db.settings_repository import transaction as common_transaction
from building_manager_mini.paths import AppPaths
from building_manager_mini.startup import (
    RecoveryHandler,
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
    MigrationError,
    RestoreError,
)
from meter_reading_mini.core.timeutil import local_timestamp_for_filename
from meter_reading_mini.db.backup import check_sqlite_integrity
from meter_reading_mini.db.connection import connect, connect_readonly
from meter_reading_mini.db.integrity import check_business_integrity, list_correction_staff_ids
from meter_reading_mini.db.legacy_migration import (
    ensure_standalone_database,
    prepare_v6_candidate,
    read_legacy_settings,
)
from meter_reading_mini.db.migrations import (
    MIN_SUPPORTED_SCHEMA_VERSION,
    SCHEMA_VERSION,
    check_migration_path,
    check_migration_prechecks,
    inspect_schema,
    migrate_v6_to_v7,
    open_database,
)
from meter_reading_mini.db.repositories import SQLiteRepository
from meter_reading_mini.db.restore import SQLiteBackupRestoreRepository
from meter_reading_mini.ui.display_settings import (
    DisplaySettings,
    apply_display_settings,
    load_display_settings,
)
from meter_reading_mini.ui.main_window import MainWindow

logger = logging.getLogger(__name__)

_APPLICATION_ID = "meter-reading"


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
        try:
            check_migration_path(version, SCHEMA_VERSION)
            check_migration_prechecks(connection, version, SCHEMA_VERSION)
        except DomainError as error:
            raise ValueError(f"検針 DB の移行前検査に失敗しました: {error}") from error
        if version == SCHEMA_VERSION:
            business_reasons = check_business_integrity(connection)
            if business_reasons:
                raise ValueError("検針 DB の業務整合性が不正です: " + "、".join(business_reasons))


@dataclass(frozen=True, slots=True)
class InitialMigrationCandidates:
    common_path: Path
    meter_path: Path
    source_series_id: str
    staff_id_map: Mapping[int, str]
    timezone: str

    def validate_set(self, common_path: Path, meter_path: Path) -> None:
        """候補と反映後の DB に同じ整合性検査を適用する。"""
        with (
            inspect_database_readonly(common_path.absolute()) as common,
            inspect_database_readonly(meter_path.absolute()) as meter,
        ):
            validate_common_schema(common)
            reasons = check_business_integrity(meter)
            if reasons:
                raise MigrationError("検針 DB の業務整合性が不正です: " + "、".join(reasons))
            repo = SQLiteSettingsRepository(common)
            for staff_id in list_correction_staff_ids(meter):
                if repo.get_staff(staff_id) is None:
                    raise MigrationError(f"訂正記録の担当者 ID が共通 DB にありません: {staff_id}")
            series_row = meter.execute(
                "SELECT source_series_id FROM meter_app_metadata WHERE singleton = 1"
            ).fetchone()
            if series_row != (self.source_series_id,):
                raise MigrationError("検針 DB の移行元系統 UUID が一致しません。")
            actual_map = repo.list_legacy_staff_id_map(_APPLICATION_ID, self.source_series_id)
            if actual_map != self.staff_id_map or len(set(actual_map.values())) != len(actual_map):
                raise MigrationError(
                    "共通 DB の担当者対応表が旧担当者全件と 1 対 1 で一致しません。"
                )
            if repo.get_timezone() != self.timezone:
                raise MigrationError("共通 DB の業務タイムゾーンが旧設定と一致しません。")


@contextmanager
def prepare_initial_migration_candidates(
    source_path: Path, workspace_parent: Path
) -> Generator[InitialMigrationCandidates]:
    """正式パスを変更せず、検査済みの候補を一時領域の寿命内だけ貸し出す。"""
    with TemporaryDirectory(
        prefix=".meter-reading-initial-migration-", dir=workspace_parent
    ) as directory:
        workspace = Path(directory)
        meter_path = workspace / "meter_reading.db"
        common_path = workspace / "common.db"
        try:
            prepare_v6_candidate(
                source_path.absolute(),
                meter_path,
                inspect_source=lambda path: inspect_database_readonly(
                    path, workspace_parent=workspace
                ),
            )
            with closing(connect_readonly(meter_path, immutable=True)) as meter:
                legacy = read_legacy_settings(meter)
            source_series_id = str(uuid4())
            staff = {
                row.staff_id: Staff(str(uuid4()), row.name, row.is_active, "")
                for row in legacy.staff
            }
            with closing(open_common_database(common_path)) as common:
                SettingsService(
                    SQLiteSettingsRepository(common),
                    transaction_factory=lambda: common_transaction(common),
                    has_business_date_dependencies=lambda: False,
                ).register_legacy_settings(
                    source_application=_APPLICATION_ID,
                    source_database_id=source_series_id,
                    staff_by_legacy_id=staff,
                    timezone=legacy.timezone,
                )
            staff_id_map = {old_id: row.staff_id for old_id, row in staff.items()}
            with closing(connect(meter_path)) as meter:
                migrate_v6_to_v7(
                    meter, source_series_id=source_series_id, staff_id_map=staff_id_map
                )
            for path in (common_path, meter_path):
                ensure_standalone_database(path)
            candidates = InitialMigrationCandidates(
                common_path, meter_path, source_series_id, staff_id_map, legacy.timezone
            )
            candidates.validate_set(common_path, meter_path)
        except (CommonSettingsError, OSError, sqlite3.Error) as error:
            raise MigrationError(f"初回移行の候補を作成・検査できません: {error}") from error
        yield candidates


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


def meter_recovery_databases(data_root: Path) -> Mapping[str, RegisteredDatabase]:
    paths = AppPaths.from_root(data_root)
    return {_APPLICATION_ID: RegisteredDatabase(paths.db_path, validate_meter_reading_database)}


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
        prepare_common_database(
            paths, legacy_path, meter_requires_migration=dependencies.meter_requires_migration
        )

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
        prepare_common_database(
            self.paths,
            self.legacy_database_path,
            meter_requires_migration=self.dependencies.meter_requires_migration,
        )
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
