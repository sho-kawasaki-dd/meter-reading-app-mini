from __future__ import annotations

import sys
from collections.abc import Callable, Mapping, Sequence
from contextlib import closing
from dataclasses import replace
from datetime import datetime
from importlib.metadata import entry_points
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

from building_manager_mini.core.application_contracts import (
    ApplicationRegistration,
    BackupDatabase,
    LegacyRestoreDatabase,
    RegisteredDatabase,
)
from building_manager_mini.core.backup_restore_service import (
    AutomaticBackupSkip,
    BackupRestoreService,
    BackupRestoreSession,
    BundleRestoreResult,
    BusinessDateDependencies,
    LegacyRestoreResult,
    LegacyRestoreSession,
)
from building_manager_mini.core.legacy_restore import (
    LegacyRestoreContext,
    LegacyRestorePlan,
    validate_legacy_restore_startup_state,
)
from building_manager_mini.db.backup_bundle import create_backup_bundle
from building_manager_mini.db.backup_bundle_recovery import (
    apply_prepared_bundle_restore,
    apply_prepared_legacy_restore,
    copy_database,
)
from building_manager_mini.db.backup_bundle_restore import prepare_restore_bundle
from building_manager_mini.db.legacy_restore import (
    prepare_legacy_restore as prepare_legacy_restore_candidate,
)
from building_manager_mini.db.migrations import open_database_readonly, validate_schema
from building_manager_mini.db.settings_repository import SQLiteSettingsRepository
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
    legacy_restore_database: LegacyRestoreDatabase | None = None,
    legacy_database_path: Path | None = None,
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
        source: Path,
        operation_id: str,
        now: Callable[[], datetime],
        lineage_choice: tuple[str, Literal["same", "separate"], str] | None,
    ) -> BackupRestoreSession:
        prepared = prepare_restore_bundle(
            source,
            backup_databases,
            paths.data_dir,
            business_date_dependencies=business_date_dependencies,
            lineage_choices=(
                {lineage_choice[0]: lineage_choice[1]} if lineage_choice is not None else None
            ),
            expected_archive_sha256=(lineage_choice[2] if lineage_choice is not None else None),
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

    def inspect_legacy_restore(source: Path) -> LegacyRestoreContext:
        if legacy_restore_database is None:
            raise ValueError("旧検針 DB の単体復元は登録されていません。")
        with TemporaryDirectory(prefix=".legacy-restore-inspect-", dir=paths.data_dir) as directory:
            candidate_path = Path(directory) / "meter_reading_v6.db"
            legacy_source = legacy_restore_database.prepare_candidate(source, candidate_path)
        meter_exists = paths.db_path.is_file()
        current_series_id = (
            legacy_restore_database.read_series_id(paths.db_path) if meter_exists else None
        )
        with closing(open_database_readonly(paths.common_db_path)) as common:
            validate_schema(common)
            repository = SQLiteSettingsRepository(common)
            current_staff = tuple(repository.list_staff(include_inactive=True))
            current_timezone = repository.get_timezone()
            legacy_staff_id_map = (
                repository.list_legacy_staff_id_map("meter-reading", current_series_id)
                if current_series_id is not None
                else {}
            )
        if legacy_source.legacy_timezone == current_timezone:
            dependencies: bool | None = False
        else:
            dependency_results = [
                checker()
                for database_id, checker in business_date_dependencies.items()
                if database_id != "meter-reading"
            ]
            dependencies = (
                any(dependency_results)
                if all(type(result) is bool for result in dependency_results)
                else None
            )
        return LegacyRestoreContext(
            legacy_source.legacy_staff,
            legacy_source.legacy_timezone,
            meter_exists,
            current_series_id,
            current_staff,
            legacy_staff_id_map,
            current_timezone,
            dependencies,
        )

    def prepare_legacy_restore(
        source: Path,
        plan: LegacyRestorePlan,
        operation_id: str,
        now: Callable[[], datetime],
    ) -> LegacyRestoreSession:
        if legacy_restore_database is None:
            raise ValueError("旧検針 DB の単体復元は登録されていません。")

        def has_any_business_date_dependencies() -> object:
            results = [checker() for checker in business_date_dependencies.values()]
            if any(type(result) is not bool for result in results):
                return None
            return any(results)

        prepared = prepare_legacy_restore_candidate(
            source,
            plan,
            data_root=paths.data_dir,
            common_database_path=paths.common_db_path,
            meter_database_path=paths.db_path,
            meter_restore=legacy_restore_database,
            backup_databases=backup_databases,
            has_business_date_dependencies=has_any_business_date_dependencies,
            skip_automatic_backup=skip_automatic_backup,
        )

        def revalidate() -> tuple[tuple[str, ...], Mapping[str, Path]]:
            prepared.verify(source, plan)
            return plan.replacement_database_ids, prepared.candidate_paths

        def validate_legacy_startup_state(
            common_exists: bool,
            meter_version: int | None,
            legacy_exists: bool,
            restoring_legacy: bool,
        ) -> None:
            validate_legacy_restore_startup_state(
                common_database_exists=common_exists,
                meter_database_schema_version=meter_version,
                legacy_database_exists=legacy_exists,
                restoring_legacy_database=restoring_legacy,
            )

        def restore_legacy() -> LegacyRestoreResult:
            try:
                return apply_prepared_legacy_restore(
                    source,
                    legacy_database_path,
                    plan.replacement_database_ids,
                    prepared.candidate_paths,
                    revalidate,
                    backup_databases,
                    recovery_databases,
                    paths.recovery_pending_path,
                    paths.safety_backup_root,
                    paths.backup_root,
                    paths.data_dir,
                    operation_id=operation_id,
                    app_version=app_version,
                    now=now,
                    skip_automatic_backup=skip_automatic_backup,
                    copy_database=copy_database,
                    validate_startup_state=validate_legacy_startup_state,
                    validate_set=validate_set,
                    series_choice=plan.series_choice,
                    added_staff_count=len(plan.staff_to_add),
                )
            finally:
                prepared.close()

        return LegacyRestoreSession(
            preview=prepared.preview,
            operation_id=operation_id,
            _discard=prepared.close,
            _restore=restore_legacy,
        )

    return BackupRestoreService(
        paths,
        backup_databases,
        skip_automatic_backup=skip_automatic_backup,
        create_backup=create_user_backup,
        prepare_restore=prepare_restore,
        prepare_legacy_restore=(
            prepare_legacy_restore if legacy_restore_database is not None else None
        ),
        inspect_legacy_restore=(
            inspect_legacy_restore if legacy_restore_database is not None else None
        ),
        read_legacy_schema_version=(
            legacy_restore_database.read_schema_version
            if legacy_restore_database is not None
            else None
        ),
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
    application_registrations = (
        tuple(registrations) if registrations is not None else load_registered_applications()
    )
    arguments = sys.argv[1:]
    for registration in application_registrations:
        diagnostic_handler = registration.diagnostic_handler
        if diagnostic_handler is None:
            continue
        result = diagnostic_handler(arguments)
        if result is not None:
            return result

    effective_dependencies = dependencies or HostDependencies()
    if effective_dependencies.backup_restore_service_factory is None:
        effective_dependencies = replace(
            effective_dependencies,
            backup_restore_service_factory=create_backup_restore_service,
        )
    return run_host(
        application_registrations,
        dependencies=effective_dependencies,
    )
