from __future__ import annotations

import os
from typing import Any

from building_manager_mini.ui.host_runner import HostDependencies, run_host
from meter_reading_mini import app
from meter_reading_mini.core.errors import DomainError
from meter_reading_mini.runtime import (
    MeterRuntimeDependencies,
)


def run_meter_host(paths: Any = None, **overrides: Any) -> int:
    overrides.setdefault(
        "application_selector",
        lambda _applications, *, last_application=None: app.METER_READING_APPLICATION_ID,
    )
    startup_error_notifier = overrides.get("startup_error_notifier")
    runtime_dependencies = MeterRuntimeDependencies(
        database_opener=overrides.get("database_opener", app.open_database),
        startup_preparer=overrides.get("startup_preparer"),
        main_window_factory=overrides.get("main_window_factory"),
        startup_error_notifier=startup_error_notifier,
        recovery_handler=app.recover_pending,
        display_settings_loader=app.load_display_settings,
        display_settings_applier=app.apply_display_settings,
        backup_service_factory=app.BackupRestoreService,
        legacy_copy_confirmer=overrides.get("legacy_copy_confirmer", lambda _source: True),
        migration_notifier=overrides.get("migration_notifier", lambda _legacy, _backup: None),
    )
    if "legacy_lock_factory" in overrides:
        runtime_dependencies.legacy_lock_factory = overrides["legacy_lock_factory"]
    dependencies = HostDependencies(
        environment=os.environ,
        path_resolver=app.resolve_startup_paths,
        lock_factory=overrides.get("lock_factory"),
        installation_guard_factory=overrides.get("install_guard_factory"),
        directory_ensurer=app.ensure_dirs,
        logging_configurator=overrides.get("logging_configurator", app.configure_logging),
        recovery_handler=app.recover_pending,
        excepthook_registrar=app.register_excepthook,
        application_factory=overrides.get("application_factory", app._create_qapplication),
        application_initializer=app._initialize_ui,
        application_selector=overrides.get("application_selector"),
        event_loop_runner=overrides.get("event_loop_runner"),
        startup_error_notifier=startup_error_notifier,
        application_error_notifier=startup_error_notifier
        or (
            lambda error: (
                app.show_domain_error(None, error)
                if isinstance(error, DomainError)
                else app.show_unexpected_error(None, error)
            )
        ),
        restart_launcher=overrides.get("restart_launcher"),
        restart_timeout=overrides.get("restart_timeout", 30.0),
        restart_notice_reader=app.take_restart_notice,
        restart_ready_notifier=app._announce_restart_ready,
        restart_runner=app.restart_application,
        startup_error_reporter=app._report_startup_error,
        restore_error_reporter=app._show_restore_failure,
        restart_error_reporter=app._show_restart_failure,
    )
    return run_host(
        (app.register_application(runtime_dependencies),),
        paths,
        dependencies=dependencies,
    )
