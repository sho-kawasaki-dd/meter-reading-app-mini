"""シフト管理アプリの登録入口。"""

from collections.abc import Mapping
from pathlib import Path

from building_manager_mini.core.application_contracts import (
    ApplicationRegistration,
    BackupDatabase,
    RegisteredDatabase,
    confirm_registered_leave,
    shutdown_registered_application,
)
from building_manager_mini.paths import AppPaths
from shift_mini.runtime import ShiftRuntime, create_runtime


def _recovery_databases(_data_root: Path) -> Mapping[str, RegisteredDatabase]:
    return {}


def _backup_databases(_data_root: Path) -> Mapping[str, BackupDatabase]:
    return {}


def _initialize_application(_paths: AppPaths, _runtime: object) -> None:
    return None


def _screen_opener(runtime: object) -> object:
    if not isinstance(runtime, ShiftRuntime):
        raise TypeError("シフト管理の実行時オブジェクトが不正です。")
    return runtime.open_screen()


def _leave_confirmation(runtime: object, page: object) -> bool:
    if not isinstance(runtime, ShiftRuntime):
        raise TypeError("シフト管理の実行時オブジェクトが不正です。")
    return confirm_registered_leave(runtime, page)


def _shutdown(runtime: object) -> None:
    if not isinstance(runtime, ShiftRuntime):
        raise TypeError("シフト管理の実行時オブジェクトが不正です。")
    shutdown_registered_application(runtime)


def _has_business_date_dependencies(_paths: AppPaths) -> bool:
    return False


def _reload_common_settings(_runtime: object) -> None:
    return None


def _prepare_common_settings(_paths: AppPaths, _legacy_path: Path | None) -> None:
    return None


def _skip_automatic_backup(_paths: AppPaths, _database_paths: Mapping[str, Path]) -> bool:
    return False


def register_application() -> ApplicationRegistration:
    return ApplicationRegistration(
        application_id="shift",
        display_name="シフト管理",
        recovery_databases=_recovery_databases,
        backup_databases=_backup_databases,
        create_runtime=create_runtime,
        initialize_application=_initialize_application,
        screen_opener=_screen_opener,
        leave_confirmation=_leave_confirmation,
        shutdown=_shutdown,
        has_business_date_dependencies=_has_business_date_dependencies,
        reload_common_settings=_reload_common_settings,
        prepare_common_settings=_prepare_common_settings,
        skip_automatic_backup=_skip_automatic_backup,
    )
