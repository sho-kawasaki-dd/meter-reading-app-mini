from __future__ import annotations

import logging
import os
import sys
from collections.abc import Callable, Mapping, MutableMapping, Sequence
from contextlib import ExitStack
from dataclasses import dataclass
from importlib.metadata import version
from pathlib import Path
from typing import Any, Protocol

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QMessageBox, QWidget

from building_manager_mini.core.application_contracts import (
    ApplicationDatabaseMigration,
    ApplicationRegistration,
    ApplicationRuntime,
    BackupDatabase,
    RegisteredDatabase,
)
from building_manager_mini.core.backup_restore_service import (
    BackupRestoreService,
    BackupRestoreServiceFactory,
    BundleRestoreFailure,
    LegacyRestoreResult,
    RestoreDatabaseState,
    RestoreSession,
)
from building_manager_mini.core.recovery import PendingRecoveryError
from building_manager_mini.db.migrations import SQLITE_SIDECARS
from building_manager_mini.installation_guard import (
    InstallationGuardError,
    create_installation_guard,
)
from building_manager_mini.logging_config import configure_logging
from building_manager_mini.paths import (
    AppPaths,
    PathConfigurationError,
    StartupPaths,
    ensure_dirs,
    resolve_startup_paths,
)
from building_manager_mini.restart import (
    RestartLauncher,
    RestartNotice,
    restart_application,
    signal_restart_ready,
    take_restart_notice,
)
from building_manager_mini.settings import load_ui_settings, set_last_application
from building_manager_mini.settings_context import notify_settings_saved, open_settings_service
from building_manager_mini.startup import (
    InstallationGuardFactory,
    InstanceLockFactory,
    LoggingConfigurator,
    StartupDatabaseError,
    StartupDatabaseState,
    StartupLockUnavailable,
    acquire_startup_locks,
    initialize_shared_startup,
    migrate_common_database_v1,
    migrate_registered_application_database,
    recover_pending_at_startup,
    register_backup_databases,
    register_recovery_databases,
    validate_application_migration_rollback,
    validate_common_migration_rollback,
    validate_recovery_databases,
    validate_registered_database_state,
)
from building_manager_mini.ui.application_host import (
    ApplicationHostWindow,
    create_qapplication,
    initialize_qapplication,
)
from building_manager_mini.ui.application_selection import ApplicationChoice
from building_manager_mini.ui.backup_restore_dialog import BackupRestoreDialog
from building_manager_mini.ui.common_settings_dialog import CommonSettingsDialog
from building_manager_mini.ui.error_handling import register_excepthook
from building_manager_mini.ui.single_instance import SingleInstanceLock

logger = logging.getLogger(__name__)

STARTUP_SUCCESS = 0
STARTUP_FAILURE = 1
STARTUP_LOCKED = 2


def _database_artifacts_exist(path: Path) -> bool:
    for candidate in (path, *(Path(f"{path}{suffix}") for suffix in SQLITE_SIDECARS)):
        try:
            candidate.lstat()
        except FileNotFoundError:
            continue
        return True
    return False


class DirectoryEnsurer(Protocol):
    def __call__(self, paths: AppPaths) -> None: ...


class RecoveryHandler(Protocol):
    def __call__(
        self,
        pending_path: Path,
        safety_root: Path,
        databases: Mapping[str, RegisteredDatabase],
        *,
        validate_set: Callable[[], None],
    ) -> bool: ...


class ApplicationSelector(Protocol):
    def __call__(
        self,
        applications: Sequence[ApplicationChoice],
        *,
        last_application: str | None = None,
    ) -> str | None: ...


class StartupErrorNotifier(Protocol):
    def __call__(self, error: BaseException) -> None: ...


class ApplicationErrorNotifier(Protocol):
    def __call__(self, error: Exception) -> None: ...


class ApplicationWindowFactory(Protocol):
    def __call__(
        self,
        applications: Sequence[ApplicationChoice],
        *,
        opener: Callable[[str], QWidget],
        on_selected: Callable[[str], None],
        on_error: Callable[[Exception], None],
        can_leave: Callable[[str, QWidget], bool],
        last_application: str | None = None,
    ) -> ApplicationHostWindow: ...


class ApplicationInitializer(Protocol):
    def __call__(
        self,
        resources: ExitStack,
        application_factory: Callable[[], object],
        paths: AppPaths,
    ) -> QApplication: ...


def _initialize_common_application(
    resources: ExitStack,
    application_factory: Callable[[], object],
    paths: AppPaths,
) -> QApplication:
    del paths
    return initialize_qapplication(resources, application_factory)


@dataclass(slots=True)
class HostDependencies:
    environment: MutableMapping[str, str] | None = None
    path_resolver: Callable[[Mapping[str, str]], StartupPaths] = resolve_startup_paths
    lock_factory: InstanceLockFactory | None = None
    installation_guard_factory: InstallationGuardFactory | None = None
    directory_ensurer: DirectoryEnsurer = ensure_dirs
    logging_configurator: LoggingConfigurator = configure_logging
    recovery_handler: RecoveryHandler | None = None
    excepthook_registrar: Callable[[ExitStack, Path], None] = register_excepthook
    application_factory: Callable[[], object] = create_qapplication
    application_initializer: ApplicationInitializer = _initialize_common_application
    application_selector: ApplicationSelector | None = None
    event_loop_runner: Callable[[QApplication], int] | None = None
    startup_error_notifier: StartupErrorNotifier | None = None
    application_error_notifier: ApplicationErrorNotifier | None = None
    restart_launcher: RestartLauncher | None = None
    restart_timeout: float = 30.0
    restart_notice_reader: Callable[[MutableMapping[str, str], Path], RestartNotice | None] = (
        take_restart_notice
    )
    restart_ready_notifier: Callable[[RestartNotice], None] | None = None
    restart_runner: Callable[..., None] = restart_application
    application_window_factory: ApplicationWindowFactory | None = None
    startup_error_reporter: Callable[..., None] | None = None
    restore_error_reporter: (
        Callable[[Exception, RestoreDatabaseState, Path | None], None] | None
    ) = None
    restart_error_reporter: Callable[[Exception, Path | None], None] | None = None
    backup_restore_service_factory: BackupRestoreServiceFactory | None = None
    app_version: str | None = None


def _report_startup_error(message: str, *, gui_message: str | None = None) -> None:
    if sys.stderr is not None:
        print(message, file=sys.stderr)
        return
    application = QApplication.instance()
    if application is None:
        application = create_qapplication()
    if not isinstance(application, QApplication):
        raise RuntimeError("起動エラーを表示できません: QApplication が利用できません。")
    QMessageBox.critical(
        None,
        "アプリケーションを起動できません",
        gui_message if gui_message is not None else message,
    )


def announce_restart_ready(notice: RestartNotice) -> None:
    restore_details = ""
    if notice.series_choice is not None and notice.added_staff_count is not None:
        series_text = "同じ系統" if notice.series_choice == "same" else "別系統"
        restore_details = (
            f"\n系統の扱い: {series_text}\n追加した担当者: {notice.added_staff_count} 名"
        )
    try:
        signal_restart_ready(notice)
    except OSError as error:
        logger.error(
            "再起動の確認を送信できませんでした",
            exc_info=(type(error), error, error.__traceback__),
        )
        QMessageBox.warning(
            None,
            "再起動の確認",
            "アプリは起動しましたが、元のプロセスへ起動完了を通知できませんでした。\n"
            + (
                f"保全バックアップ: {notice.backup_path}"
                if notice.backup_path is not None
                else "自動保全バックアップは作成されていません。"
            )
            + restore_details,
        )
        return
    if notice.backup_path is None:
        backup_message = "自動保全バックアップは作成されていません。"
    elif notice.backup_path.suffix.lower() == ".zip":
        backup_message = f"自動保全 ZIP: {notice.backup_path}"
    else:
        backup_message = (
            "自動保全 ZIP は作成されず、操作前の DB を安全保全先に保持しました。\n"
            f"安全保全先: {notice.backup_path}"
        )
    QMessageBox.information(
        None,
        "復元が完了しました",
        f"DB を復元し、アプリ選択画面を起動しました。\n{backup_message}{restore_details}",
    )


def _show_restore_failure(
    error: Exception,
    state: RestoreDatabaseState,
    backup_path: Path | None,
) -> None:
    logger.error(
        "復元処理に失敗しました",
        exc_info=(type(error), error, error.__traceback__),
    )
    state_text = {
        "unchanged": "現行 DB は変更されていません。",
        "rolled_back": "復元に失敗したため、現行 DB を操作前の状態へ戻しました。",
        "recovery_pending": (
            "復旧が完了していません。通常の業務画面は開かず、手動で対応してください。"
        ),
    }[state]
    detail = (
        str(error)
        if isinstance(error, (BundleRestoreFailure, RuntimeError))
        else str(getattr(error, "message", "予期しないエラーが発生しました。"))
    )
    backup = (
        f"\n保全先: {backup_path}"
        if backup_path is not None
        else "\n保全先: 利用可能なバックアップはありません。"
    )
    QMessageBox.critical(
        None,
        "復元を完了できません",
        f"{state_text}\n{detail}{backup}",
    )


def _show_restart_failure(error: Exception, backup_path: Path | None) -> None:
    logger.error(
        "復元後の再起動を確認できませんでした",
        exc_info=(type(error), error, error.__traceback__),
    )
    QMessageBox.critical(
        None,
        "再起動を確認できません",
        "DB は復元されましたが、共通入口の再起動を確認できませんでした。\n"
        + (
            f"保全先: {backup_path}\n"
            if backup_path is not None
            else "自動保全バックアップは作成されていません。\n"
        )
        + "アプリが起動していなければ手動で起動してください。"
        + "問題がある場合は保全バックアップを確認してください。",
    )


def _report_application_error(
    host: ApplicationHostWindow,
    error: Exception,
    notifier: ApplicationErrorNotifier | None,
) -> None:
    message = getattr(error, "message", None)
    if isinstance(message, str):
        logger.warning("アプリケーションを開けませんでした: %s", error)
        if notifier is not None:
            notifier(error)
        else:
            QMessageBox.warning(host, "入力内容を確認してください", message)
    elif notifier is not None:
        logger.error(
            "アプリケーションを開けませんでした",
            exc_info=(type(error), error, error.__traceback__),
        )
        notifier(error)
    else:
        logger.error(
            "アプリケーションを開けませんでした",
            exc_info=(type(error), error, error.__traceback__),
        )
        QMessageBox.critical(
            host, "エラー", "予期しないエラーが発生しました。詳細はログを確認してください。"
        )


def run_host(
    registrations: Sequence[ApplicationRegistration],
    paths: AppPaths | None = None,
    *,
    dependencies: HostDependencies | None = None,
) -> int:
    deps = dependencies or HostDependencies()
    environment = deps.environment if deps.environment is not None else os.environ
    logging_initialized = False
    restore_backup: Path | None = None
    restore_failure: Exception | None = None
    restore_state: RestoreDatabaseState = "unchanged"
    restore_completed = False
    restore_summary: LegacyRestoreResult | None = None
    try:
        if not registrations:
            raise RuntimeError("起動するアプリの登録がありません。")
        choices = tuple(
            (item.application_id, item.display_name, item.icon_path) for item in registrations
        )
        registrations_by_id = {item.application_id: item for item in registrations}
        if len(registrations_by_id) != len(registrations):
            raise ValueError("アプリ識別子が重複しています。")
        names = [item.display_name for item in registrations]
        if len(set(names)) != len(names):
            raise ValueError("アプリ表示名が重複しています。")
        startup_paths = deps.path_resolver(environment)
        resolved_paths = paths if paths is not None else startup_paths.paths
        legacy_database_path = startup_paths.legacy_meter_reading_db_path if paths is None else None
        restart_notice = deps.restart_notice_reader(environment, resolved_paths.data_dir)
        if (
            restart_notice is not None
            and restart_notice.log_dir.resolve() != resolved_paths.log_dir
        ):
            raise RuntimeError("復元後の再起動情報に含まれるログ保存先が不正です。")
        resolved_paths.data_dir.mkdir(parents=True, exist_ok=True)

        try:
            lock, install_guard = acquire_startup_locks(
                resolved_paths.lock_path,
                lock_factory=deps.lock_factory or SingleInstanceLock,
                installation_guard_factory=(
                    deps.installation_guard_factory or create_installation_guard
                ),
            )
        except StartupLockUnavailable as error:
            (deps.startup_error_reporter or _report_startup_error)(str(error))
            return STARTUP_LOCKED

        with ExitStack() as ui_resources:
            if install_guard is not None:
                ui_resources.callback(install_guard.release)
            try:
                with ExitStack() as resources:
                    resources.callback(lock.release)
                    application_databases: dict[str, Any] = {}
                    application_migrations: dict[str, ApplicationDatabaseMigration] = {}
                    for registration in registrations:
                        for database_id, database in registration.recovery_databases(
                            resolved_paths.data_dir
                        ).items():
                            if database_id in application_databases:
                                raise ValueError(
                                    f"復旧対象 DB の識別名が重複しています: {database_id}"
                                )
                            application_databases[database_id] = database
                        migration_overlap = set(application_migrations) & set(
                            registration.database_migrations
                        )
                        if migration_overlap:
                            raise ValueError(
                                f"アプリ DB 移行の識別名が重複しています: "
                                f"{sorted(migration_overlap)[0]}"
                            )
                        application_migrations.update(registration.database_migrations)
                    recovery_databases = register_recovery_databases(
                        resolved_paths, application_databases, application_migrations
                    )

                    def collect_registered_backup_databases() -> dict[str, BackupDatabase]:
                        application_backup_databases: dict[str, BackupDatabase] = {}
                        for item in registrations:
                            registered = item.backup_databases(resolved_paths.data_dir)
                            overlap = set(application_backup_databases) & set(registered)
                            if overlap:
                                raise ValueError(
                                    f"バックアップ対象 DB の識別名が重複しています: "
                                    f"{sorted(overlap)[0]}"
                                )
                            application_backup_databases.update(registered)
                        return register_backup_databases(
                            resolved_paths, application_backup_databases
                        )

                    def inspect_registered_database_state() -> StartupDatabaseState:
                        try:
                            return validate_registered_database_state(
                                resolved_paths,
                                tuple(registrations),
                                recovery_databases,
                                collect_registered_backup_databases(),
                                application_migrations,
                            )
                        except OSError as error:
                            raise StartupDatabaseError(
                                f"登録 DB または関連ファイルの状態を検査できません: {error}"
                            ) from error

                    def validate_registered_database_set() -> None:
                        inspect_registered_database_state()

                    def recover_interrupted_operation() -> None:
                        def validate_common_migration() -> None:
                            validate_common_migration_rollback(
                                resolved_paths,
                                recovery_databases,
                                collect_registered_backup_databases(),
                                application_migrations,
                            )

                        def validate_application_migration() -> None:
                            validate_application_migration_rollback(
                                resolved_paths,
                                recovery_databases,
                                collect_registered_backup_databases(),
                                application_migrations,
                            )

                        if deps.recovery_handler is None:
                            recover_pending_at_startup(
                                resolved_paths,
                                recovery_databases,
                                validate_common_migration=validate_common_migration,
                                validate_application_migration=validate_application_migration,
                            )
                        else:
                            recover_pending_at_startup(
                                resolved_paths,
                                recovery_databases,
                                validate_common_migration=validate_common_migration,
                                validate_application_migration=validate_application_migration,
                                recovery_handler=deps.recovery_handler,
                            )

                    def mark_logging_initialized() -> None:
                        nonlocal logging_initialized
                        logging_initialized = True

                    initialize_shared_startup(
                        resolved_paths,
                        directory_ensurer=deps.directory_ensurer,
                        logging_configurator=deps.logging_configurator,
                        on_logging_initialized=mark_logging_initialized,
                        recovery=recover_interrupted_operation,
                    )
                    deps.excepthook_registrar(resources, resolved_paths.log_path)
                    application = deps.application_initializer(
                        ui_resources,
                        deps.application_factory,
                        resolved_paths,
                    )
                    for registration in registrations:
                        registration.initialize_application(resolved_paths, application)
                    settings = load_ui_settings(resolved_paths.ui_settings_path)

                    runtimes: dict[str, ApplicationRuntime] = {}
                    runtime_pages: dict[str, QWidget] = {}
                    runtime_shutdown_callbacks: dict[str, Callable[[], None]] = {}

                    def on_selected(application_id: str) -> None:
                        if application_id not in registrations_by_id:
                            raise LookupError(f"未登録のアプリです: {application_id}")
                        set_last_application(resolved_paths.ui_settings_path, application_id)

                    host_ref: list[ApplicationHostWindow] = []
                    pending_bundle_restore: tuple[BackupRestoreService, RestoreSession] | None = (
                        None
                    )

                    def report_error(error: Exception) -> None:
                        if host_ref:
                            _report_application_error(
                                host_ref[0], error, deps.application_error_notifier
                            )
                        elif deps.application_error_notifier is not None:
                            deps.application_error_notifier(error)
                        else:
                            raise error

                    def settings_saved() -> None:
                        notify_settings_saved(
                            [
                                lambda item=item, runtime=runtime: item.reload_common_settings(
                                    runtime
                                )
                                for app_id, runtime in runtimes.items()
                                for item in (registrations_by_id[app_id],)
                            ]
                        )

                    def migrate_common_database_if_needed() -> None:
                        backup_databases = collect_registered_backup_databases()

                        migrate_common_database_v1(
                            resolved_paths,
                            recovery_databases,
                            backup_databases,
                            app_version=deps.app_version or version("building-manager-mini"),
                            validate_set=validate_registered_database_set,
                            validate_rollback_set=lambda: validate_common_migration_rollback(
                                resolved_paths,
                                recovery_databases,
                                backup_databases,
                                application_migrations,
                            ),
                            application_migrations=application_migrations,
                        )

                    def migrate_application_databases_if_needed() -> None:
                        backup_databases = collect_registered_backup_databases()
                        for database_id, migration in application_migrations.items():
                            migrate_registered_application_database(
                                resolved_paths,
                                database_id,
                                migration,
                                recovery_databases,
                                backup_databases,
                                app_version=deps.app_version or version("building-manager-mini"),
                                validate_set=validate_registered_database_set,
                                validate_rollback_set=lambda: (
                                    validate_application_migration_rollback(
                                        resolved_paths,
                                        recovery_databases,
                                        backup_databases,
                                        application_migrations,
                                    )
                                ),
                            )

                    def prepare_registered_databases() -> None:
                        inspect_registered_database_state()
                        migrate_common_database_if_needed()
                        inspect_registered_database_state()
                        migrate_application_databases_if_needed()
                        state = inspect_registered_database_state()
                        if state != StartupDatabaseState.READY:
                            raise StartupDatabaseError(
                                "登録アプリ DB の移行後も通常起動できる状態ではありません。"
                            )
                        for registration in registrations:
                            registration.prepare_common_settings(
                                resolved_paths, legacy_database_path
                            )

                    def open_common_settings() -> None:
                        try:
                            prepare_registered_databases()
                            with open_settings_service(
                                resolved_paths, legacy_database_path, registrations
                            ) as service:
                                parent = QApplication.activeModalWidget() or host_ref[0]
                                dialog = CommonSettingsDialog(
                                    service, on_saved=settings_saved, parent=parent
                                )
                                try:
                                    dialog.exec()
                                finally:
                                    dialog.deleteLater()
                        except Exception as error:
                            report_error(error)

                    def show_backup_restore(
                        *,
                        parent: QWidget | None,
                        prepare_databases: bool,
                    ) -> None:
                        restore_only_reason: str | None = None
                        try:
                            inspect_registered_database_state()
                            if prepare_databases:
                                prepare_registered_databases()
                        except StartupDatabaseError as error:
                            restore_only_reason = str(error)
                        except Exception as error:
                            report_error(error)
                            return

                        app_backup_databases: dict[str, BackupDatabase] = {}
                        business_date_dependencies: dict[str, Callable[[], bool]] = {}
                        for registration in registrations:
                            registered = registration.backup_databases(resolved_paths.data_dir)
                            overlap = set(app_backup_databases) & set(registered)
                            if overlap:
                                raise ValueError(
                                    f"バックアップ対象 DB の識別名が重複しています: "
                                    f"{sorted(overlap)[0]}"
                                )
                            app_backup_databases.update(registered)
                            for identifier in registered:
                                business_date_dependencies[identifier] = (
                                    lambda registration=registration: (
                                        registration.has_business_date_dependencies(resolved_paths)
                                    )
                                )
                        backup_databases = register_backup_databases(
                            resolved_paths, app_backup_databases
                        )

                        def skip_automatic_backup(snapshots: Mapping[str, Path]) -> bool:
                            return any(
                                registration.skip_automatic_backup(resolved_paths, snapshots)
                                for registration in registrations
                            )

                        service_factory = deps.backup_restore_service_factory
                        if service_factory is None:
                            raise RuntimeError("バックアップ・復元サービスが登録されていません。")
                        legacy_restore_registrations = tuple(
                            registration.legacy_restore_database
                            for registration in registrations
                            if registration.legacy_restore_database is not None
                        )
                        if len(legacy_restore_registrations) > 1:
                            raise ValueError("旧単体復元の登録は 1 アプリに限られます。")
                        service = service_factory(
                            resolved_paths,
                            backup_databases,
                            recovery_databases,
                            business_date_dependencies=business_date_dependencies,
                            skip_automatic_backup=skip_automatic_backup,
                            validate_set=lambda: validate_recovery_databases(recovery_databases),
                            app_version=deps.app_version or version("building-manager-mini"),
                            legacy_restore_database=(
                                legacy_restore_registrations[0]
                                if legacy_restore_registrations
                                else None
                            ),
                            legacy_database_path=legacy_database_path,
                        )
                        restore_only_required_database_ids: frozenset[str] | None = None
                        if restore_only_reason is not None:
                            required_ids = {"common"}
                            required_ids.update(
                                identifier
                                for identifier, database in recovery_databases.items()
                                if identifier != "common"
                                and _database_artifacts_exist(database.path)
                            )
                            restore_only_required_database_ids = frozenset(required_ids)

                        def request_restore(session: RestoreSession) -> None:
                            nonlocal pending_bundle_restore
                            if pending_bundle_restore is not None:
                                service.discard_preview(session)
                                raise RuntimeError("復元が既に要求されています。")
                            pending_bundle_restore = (service, session)
                            application.quit()

                        dialog_parent = parent or host_ref[0]
                        dialog = BackupRestoreDialog(
                            service,
                            request_restore=request_restore,
                            restore_only_reason=restore_only_reason,
                            restore_only_required_database_ids=restore_only_required_database_ids,
                            parent=dialog_parent,
                        )
                        try:
                            dialog.exec()
                        finally:
                            dialog.deleteLater()

                    def open_selection_backup_restore() -> None:
                        try:
                            show_backup_restore(parent=None, prepare_databases=True)
                        except Exception as error:
                            report_error(error)

                    def open_application_backup_restore(application_id: str) -> None:
                        runtime = runtimes.get(application_id)
                        page = runtime_pages.get(application_id)
                        if runtime is None or page is None:
                            raise RuntimeError("バックアップ・復元を開くアプリ情報がありません。")
                        if not registrations_by_id[application_id].leave_confirmation(
                            runtime, page
                        ):
                            return
                        show_backup_restore(parent=page, prepare_databases=False)

                    def open_application(application_id: str) -> QWidget:
                        try:
                            registration = registrations_by_id[application_id]
                        except KeyError as error:
                            raise LookupError(f"未登録のアプリです: {application_id}") from error
                        prepare_registered_databases()
                        runtime = runtimes.get(application_id)
                        shutdown_runtime_callback: Callable[[], None] | None = None
                        if runtime is None:
                            runtime = registration.create_runtime(
                                resolved_paths,
                                legacy_database_path,
                                open_common_settings=open_common_settings,
                                open_backup_restore=lambda: open_application_backup_restore(
                                    application_id
                                ),
                            )
                            runtimes[application_id] = runtime
                            runtime_shutdown = False

                            def shutdown_runtime(
                                selected_registration: ApplicationRegistration = registration,
                                selected_runtime: ApplicationRuntime = runtime,
                            ) -> None:
                                nonlocal runtime_shutdown
                                if runtime_shutdown:
                                    return
                                runtime_shutdown = True
                                selected_registration.shutdown(selected_runtime)

                            resources.callback(shutdown_runtime)
                            shutdown_runtime_callback = shutdown_runtime
                            runtime_shutdown_callbacks[application_id] = shutdown_runtime
                        try:
                            page = registration.screen_opener(runtime)
                            if not isinstance(page, QWidget):
                                raise TypeError(
                                    f"アプリ画面が QWidget ではありません: {application_id}"
                                )
                            current_page = runtime_pages.get(application_id)
                            if current_page is not None and current_page is not page:
                                raise RuntimeError(
                                    f"アプリ画面が再利用されませんでした: {application_id}"
                                )
                        except Exception:
                            if application_id not in runtime_pages:
                                if shutdown_runtime_callback is not None:
                                    shutdown_runtime_callback()
                                runtimes.pop(application_id, None)
                            raise
                        runtime_pages[application_id] = page
                        return page

                    def can_leave(application_id: str, page: QWidget) -> bool:
                        runtime = runtimes.get(application_id)
                        if runtime is None:
                            raise RuntimeError(f"アプリの実行時情報がありません: {application_id}")
                        return registrations_by_id[application_id].leave_confirmation(runtime, page)

                    host_factory = deps.application_window_factory or ApplicationHostWindow
                    host = host_factory(
                        choices,
                        opener=open_application,
                        on_selected=on_selected,
                        on_error=report_error,
                        can_leave=can_leave,
                        last_application=settings.last_application,
                    )
                    host_ref.append(host)
                    host.common_settings_requested.connect(open_common_settings)
                    host.selection.backup_restore_requested.connect(open_selection_backup_restore)
                    host_closed = False

                    def close_host_once() -> None:
                        nonlocal host_closed
                        if not host_closed:
                            host_closed = True
                            if not host.close():
                                raise RuntimeError("アプリ選択画面を終了できませんでした。")

                    resources.callback(close_host_once)

                    if restart_notice is None and deps.application_selector is not None:
                        selected_application = deps.application_selector(
                            choices,
                            last_application=settings.last_application,
                        )
                        if selected_application is None:
                            return STARTUP_SUCCESS
                        if selected_application not in registrations_by_id:
                            raise LookupError(f"未登録のアプリです: {selected_application}")
                        if not host.open_application(selected_application):
                            return STARTUP_FAILURE

                    host.show()
                    if restart_notice is not None:
                        QTimer.singleShot(
                            0,
                            lambda: (deps.restart_ready_notifier or announce_restart_ready)(
                                restart_notice
                            ),
                        )
                    event_loop_error: Exception | None = None
                    try:
                        if deps.event_loop_runner is None:
                            loop_result = application.exec()
                        else:
                            loop_result = deps.event_loop_runner(application)
                    except Exception as error:
                        if pending_bundle_restore is None:
                            logger.exception("アプリケーションの実行に失敗しました")
                            if deps.application_error_notifier is not None:
                                deps.application_error_notifier(error)
                            elif isinstance(QApplication.instance(), QApplication):
                                _report_application_error(host, error, None)
                            else:
                                (deps.startup_error_reporter or _report_startup_error)(
                                    f"アプリケーションの起動に失敗しました: {error}",
                                    gui_message=(
                                        "予期しないエラーが発生しました。詳細はログを確認してください。"
                                    ),
                                )
                            return STARTUP_FAILURE
                        logger.exception("復元確認中にイベントループが異常終了しました")
                        event_loop_error = error
                        loop_result = STARTUP_FAILURE
                    if pending_bundle_restore is None:
                        return loop_result
                    if loop_result != STARTUP_SUCCESS:
                        service, session = pending_bundle_restore
                        try:
                            service.discard_preview(session)
                        except Exception:
                            logger.exception("イベントループ異常後に復元候補を破棄できません")
                        restore_failure = event_loop_error or RuntimeError(
                            "イベントループが正常終了しなかったため復元を中止しました。"
                        )
                    else:
                        try:
                            for shutdown_runtime in runtime_shutdown_callbacks.values():
                                shutdown_runtime()
                            service, session = pending_bundle_restore
                            restore_backup = service.automatic_backup_destination(session)
                            result = service.restore(session)
                            restore_backup = (
                                result.automatic_backup_path or result.retained_safety_path
                            )
                            restore_summary = (
                                result if isinstance(result, LegacyRestoreResult) else None
                            )
                            restore_completed = True
                        except Exception as error:
                            restore_failure = error
                            if isinstance(error, BundleRestoreFailure):
                                restore_state = error.state
                                restore_backup = error.backup_path
                            elif restore_backup is not None and not restore_backup.exists():
                                restore_backup = None
                            service, session = pending_bundle_restore
                            try:
                                service.discard_preview(session)
                            except Exception as cleanup_error:
                                restore_failure = ExceptionGroup(
                                    "復元失敗後に候補を破棄できません", [error, cleanup_error]
                                )
            except Exception:
                raise

            if restore_failure is not None:
                (deps.restore_error_reporter or _show_restore_failure)(
                    restore_failure,
                    restore_state,
                    restore_backup,
                )
                return STARTUP_FAILURE
            if not restore_completed:
                return STARTUP_SUCCESS
            try:
                restart_kwargs: dict[str, object] = {
                    "launcher": deps.restart_launcher,
                    "timeout": deps.restart_timeout,
                }
                if restore_summary is not None:
                    restart_kwargs.update(
                        series_choice=restore_summary.series_choice,
                        added_staff_count=restore_summary.added_staff_count,
                    )
                deps.restart_runner(resolved_paths, restore_backup, **restart_kwargs)
            except Exception as error:
                (deps.restart_error_reporter or _show_restart_failure)(error, restore_backup)
                return STARTUP_FAILURE
            return STARTUP_SUCCESS
    except Exception as error:
        if logging_initialized:
            logger.exception("アプリケーションの起動に失敗しました")
        message = getattr(error, "message", None)
        if isinstance(message, str):
            gui_message = f"アプリケーションの起動に失敗しました: {message}"
        elif isinstance(
            error, (InstallationGuardError, PathConfigurationError, PendingRecoveryError)
        ):
            gui_message = str(error)
        elif logging_initialized:
            gui_message = "予期しないエラーが発生しました。詳細はログを確認してください。"
        else:
            gui_message = (
                "アプリケーションの起動に失敗しました。保存先と実行環境を確認してください。"
            )
        (deps.startup_error_reporter or _report_startup_error)(
            f"アプリケーションの起動に失敗しました: {error}",
            gui_message=gui_message,
        )
        return STARTUP_FAILURE
