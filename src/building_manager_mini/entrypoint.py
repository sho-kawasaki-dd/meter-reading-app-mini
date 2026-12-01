from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import datetime
from importlib.metadata import entry_points
from pathlib import Path

from building_manager_mini.core.application_contracts import (
    ApplicationRegistration,
    BackupDatabase,
    RegisteredDatabase,
)
from building_manager_mini.core.backup_restore_service import (
    AutomaticBackupSkip,
    BackupRestoreService,
    BackupRestoreSession,
    BundleRestoreResult,
    BusinessDateDependencies,
)
from building_manager_mini.db.backup_bundle import create_backup_bundle
from building_manager_mini.db.backup_bundle_recovery import (
    apply_prepared_bundle_restore,
    copy_database,
)
from building_manager_mini.db.backup_bundle_restore import prepare_restore_bundle
from building_manager_mini.paths import AppPaths
from building_manager_mini.ui.host_runner import HostDependencies, run_host

_APPLICATION_ENTRY_POINT_GROUP = "building_manager_mini.application"


def create_backup_restore_service(
    paths: AppPaths,
    backup_databases: Mapping[str, BackupDatabase],
    recovery_databases: Mapping[str, RegisteredDatabase],
    *,
    business_date_dependencies: BusinessDateDependencies,
    skip_automatic_backup: AutomaticBackupSkip,
    validate_set: Callable[[], None],
    app_version: str,
) -> BackupRestoreService:
    def create_user_backup(destination: Path, version: str, now: Callable[[], datetime]) -> None:
        create_backup_bundle(
            destination,
            backup_databases,
            kind="user",
            app_version=version,
            now=now,
        )

    def prepare_restore(
        source: Path, operation_id: str, now: Callable[[], datetime]
    ) -> BackupRestoreSession:
        prepared = prepare_restore_bundle(
            source,
            backup_databases,
            paths.data_dir,
            business_date_dependencies=business_date_dependencies,
        )

        def restore() -> BundleRestoreResult:
            return apply_prepared_bundle_restore(
                prepared,
                backup_databases,
                recovery_databases,
                paths.recovery_pending_path,
                paths.safety_backup_root,
                paths.backup_root,
                paths.data_dir,
                operation_id=operation_id,
                app_version=app_version,
                now=now,
                business_date_dependencies=business_date_dependencies,
                skip_automatic_backup=skip_automatic_backup,
                copy_database=copy_database,
                validate_set=validate_set,
            )

        return BackupRestoreSession(
            preview=prepared.preview,
            operation_id=operation_id,
            _discard=prepared.close,
            _restore=restore,
        )

    return BackupRestoreService(
        paths,
        backup_databases,
        skip_automatic_backup=skip_automatic_backup,
        create_backup=create_user_backup,
        prepare_restore=prepare_restore,
        app_version=app_version,
    )


def load_registered_applications() -> tuple[ApplicationRegistration, ...]:
    registrations: list[ApplicationRegistration] = []
    seen_ids: set[str] = set()
    seen_names: set[str] = set()
    for application_entry in entry_points(group=_APPLICATION_ENTRY_POINT_GROUP):
        registration_factory = application_entry.load()
        if not callable(registration_factory):
            raise TypeError(f"アプリ登録関数が呼び出し可能ではありません: {application_entry.name}")
        registration = registration_factory()
        if not isinstance(registration, ApplicationRegistration):
            raise TypeError(f"アプリ登録の型が不正です: {application_entry.name}")
        if registration.application_id in seen_ids:
            raise ValueError(f"アプリ識別子が重複しています: {registration.application_id}")
        if registration.display_name in seen_names:
            raise ValueError(f"アプリ表示名が重複しています: {registration.display_name}")
        seen_ids.add(registration.application_id)
        seen_names.add(registration.display_name)
        registrations.append(registration)
    if not registrations:
        raise RuntimeError("起動するアプリの登録がありません。")
    return tuple(registrations)


def main(
    registrations: Sequence[ApplicationRegistration] | None = None,
    *,
    dependencies: HostDependencies | None = None,
) -> int:
    effective_dependencies = dependencies or HostDependencies()
    if effective_dependencies.backup_restore_service_factory is None:
        effective_dependencies = replace(
            effective_dependencies,
            backup_restore_service_factory=create_backup_restore_service,
        )
    return run_host(
        tuple(registrations) if registrations is not None else load_registered_applications(),
        dependencies=effective_dependencies,
    )
