from __future__ import annotations

import sys
from collections.abc import Callable
from contextlib import ExitStack

from PySide6.QtWidgets import QApplication, QMessageBox

from building_manager_mini.core.application_contracts import ApplicationRegistration
from building_manager_mini.db.recovery import RegisteredDatabase, recover_pending
from building_manager_mini.entrypoint import create_backup_restore_service
from building_manager_mini.installation_guard import InstallationGuardError
from building_manager_mini.logging_config import configure_logging
from building_manager_mini.paths import (
    AppPaths,
    StartupPaths,
    ensure_dirs,
    resolve_startup_paths,
)
from building_manager_mini.restart import RestartNotice, restart_application, take_restart_notice
from building_manager_mini.ui.application_host import (
    create_qapplication,
    initialize_qapplication,
)
from building_manager_mini.ui.error_handling import register_excepthook
from building_manager_mini.ui.host_runner import (
    STARTUP_FAILURE,
    STARTUP_LOCKED,
    STARTUP_SUCCESS,
    HostDependencies,
    announce_restart_ready,
    run_host,
)
from meter_reading_mini.app_context import AppContext, create_app_context
from meter_reading_mini.db.legacy_migration import migrate_legacy_database
from meter_reading_mini.runtime import (
    MeterReadingRuntime,
    MeterRuntimeDependencies,
    apply_display_settings,
    load_display_settings,
    open_database,
    register_application,
)
from meter_reading_mini.runtime import (
    report_restart_failure as _show_restart_failure,
)
from meter_reading_mini.runtime import (
    report_restore_failure as _show_restore_failure,
)
from meter_reading_mini.runtime import (
    validate_meter_reading_database as _validate_meter_reading_database,
)
from meter_reading_mini.ui.error_handling import show_domain_error, show_unexpected_error
from meter_reading_mini.ui.single_instance import SingleInstanceLock

METER_READING_APPLICATION_ID = "meter-reading"
validate_meter_reading_database = _validate_meter_reading_database


def _create_qapplication() -> QApplication:
    return create_qapplication()


def _initialize_ui(
    resources: ExitStack,
    application_factory: Callable[[], object] | None,
    paths: AppPaths,
) -> QApplication:
    del paths
    return initialize_qapplication(resources, application_factory or _create_qapplication)


def _report_startup_error(message: str, *, gui_message: str | None = None) -> None:
    if sys.stderr is not None:
        print(message, file=sys.stderr)
        return
    application = QApplication.instance()
    if application is None:
        application = _create_qapplication()
    if not isinstance(application, QApplication):
        raise RuntimeError("起動エラーを表示できません: QApplication が利用できません。")
    QMessageBox.critical(
        None,
        "アプリケーションを起動できません",
        gui_message if gui_message is not None else message,
    )


def _announce_restart_ready(notice: RestartNotice) -> None:
    announce_restart_ready(notice)


def run_app(paths: AppPaths | None = None) -> int:
    """旧呼出し元向けの薄い互換ラッパー。"""
    return run_host(
        (register_application(),),
        paths,
        dependencies=HostDependencies(backup_restore_service_factory=create_backup_restore_service),
    )


__all__ = [
    "STARTUP_FAILURE",
    "STARTUP_LOCKED",
    "STARTUP_SUCCESS",
    "METER_READING_APPLICATION_ID",
    "AppContext",
    "ApplicationRegistration",
    "InstallationGuardError",
    "MeterReadingRuntime",
    "MeterRuntimeDependencies",
    "RegisteredDatabase",
    "SingleInstanceLock",
    "StartupPaths",
    "apply_display_settings",
    "configure_logging",
    "create_app_context",
    "ensure_dirs",
    "load_display_settings",
    "migrate_legacy_database",
    "open_database",
    "register_application",
    "register_excepthook",
    "recover_pending",
    "resolve_startup_paths",
    "restart_application",
    "run_app",
    "show_domain_error",
    "show_unexpected_error",
    "take_restart_notice",
    "_announce_restart_ready",
    "_initialize_ui",
    "_report_startup_error",
    "_show_restart_failure",
    "_show_restore_failure",
    "_validate_meter_reading_database",
    "validate_meter_reading_database",
]
