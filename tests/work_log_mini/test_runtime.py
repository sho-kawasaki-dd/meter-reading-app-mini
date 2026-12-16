from __future__ import annotations

import sqlite3
from collections.abc import Callable
from contextlib import closing
from dataclasses import replace
from datetime import datetime
from importlib.resources import files
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from PySide6.QtWidgets import QApplication, QDialog, QWidget

from building_manager_mini.core.backup_bundle import inspect_bundle_archive
from building_manager_mini.core.settings_contracts import Client, CommonSettingsError, Staff
from building_manager_mini.db.migrations import (
    _schema_ddl,
    _statements,
)
from building_manager_mini.db.migrations import (
    open_database as open_common_writable_database,
)
from building_manager_mini.db.migrations import (
    open_database_readonly as open_common_readonly_database,
)
from building_manager_mini.db.settings_repository import SQLiteSettingsRepository, transaction
from building_manager_mini.entrypoint import load_registered_applications
from building_manager_mini.paths import AppPaths
from building_manager_mini.settings import load_ui_settings, set_application_settings
from building_manager_mini.settings_context import open_settings_service
from building_manager_mini.startup import (
    StartupDatabaseError,
    StartupDatabaseState,
    migrate_registered_application_database,
    register_backup_databases,
    register_recovery_databases,
    validate_application_migration_rollback,
    validate_registered_database_state,
)
from meter_reading_mini.public_api.contracts import (
    MeterPublicApiDescription,
    MeterPublicCatalog,
    MeterPublicReadRequest,
    MeterPublicReadResponse,
)
from work_log_mini import runtime as runtime_module
from work_log_mini.core.content_hash import calculate_content_hash
from work_log_mini.core.service import WorkLogService
from work_log_mini.db.connection import connect
from work_log_mini.db.connection import transaction as work_log_transaction
from work_log_mini.db.migrations import SCHEMA_VERSION, create_database
from work_log_mini.db.migrations import _statements as _work_log_statements
from work_log_mini.mail_compose import thunderbird
from work_log_mini.runtime import (
    WorkLogRuntime,
    WorkLogRuntimeDependencies,
    has_business_date_dependencies,
    register_application,
)
from work_log_mini.ui.settings_dialog import WorkLogSettingsDialog
from work_log_mini.ui.work_log_page import WorkLogPage

CLIENT_ID = "00000000-0000-4000-8000-000000000001"
STAFF_ID = "00000000-0000-4000-8000-000000000002"


def _create_common(paths: AppPaths) -> None:
    paths.common_db_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(open_common_writable_database(paths.common_db_path)) as connection:
        repository = SQLiteSettingsRepository(connection)
        with transaction(connection):
            repository.insert_client(Client(CLIENT_ID, "建物", 0, True))
            repository.insert_staff(Staff(STAFF_ID, "担当", True, "staff@example.com"))


def _validate_startup(paths: AppPaths) -> None:
    registration = register_application()
    recovery = register_recovery_databases(paths, registration.recovery_databases(paths.data_dir))
    backups = register_backup_databases(paths, registration.backup_databases(paths.data_dir))
    validate_registered_database_state(paths, (registration,), recovery, backups)


def test_registration_is_lazy_and_exposes_work_log_backup_and_recovery() -> None:
    opened: list[Path] = []
    dependencies = WorkLogRuntimeDependencies(
        common_database_opener=lambda path: opened.append(path) or _connection_error(),
        work_log_database_opener=lambda path: opened.append(path) or _connection_error(),
    )

    registration = register_application(dependencies)

    assert registration.application_id == "work-log"
    assert registration.display_name == "業務日誌"
    assert registration.legacy_restore_database is None
    assert set(registration.recovery_databases(Path("data"))) == {"work-log"}
    assert set(registration.backup_databases(Path("data"))) == {"work-log"}
    backup_database = registration.backup_databases(Path("data"))["work-log"]
    expected_paths = AppPaths.from_root(Path("data"))
    assert backup_database.path == expected_paths.work_log_db_path
    assert backup_database.path != expected_paths.work_log_outbox_dir
    assert opened == []


def test_work_log_is_an_installed_application_entrypoint() -> None:
    registrations = load_registered_applications()
    assert {registration.application_id for registration in registrations} == {
        "meter-reading",
        "shift",
        "work-log",
    }


def test_runtime_factory_ignores_meter_legacy_path(tmp_path: Path) -> None:
    paths = AppPaths.from_root(tmp_path)
    runtime = register_application().create_runtime(
        paths,
        tmp_path / "legacy-meter.db",
        open_common_settings=lambda: None,
        open_backup_restore=lambda: None,
    )
    assert isinstance(runtime, WorkLogRuntime)
    runtime.shutdown()


def test_runtime_can_leave_without_journal_page_confirmation(tmp_path: Path) -> None:
    runtime = WorkLogRuntime(
        AppPaths.from_root(tmp_path),
        dependencies=WorkLogRuntimeDependencies(),
        open_common_settings=lambda: None,
        open_backup_restore=lambda: None,
    )

    assert runtime.can_leave(object())

    runtime.shutdown()


def test_thunderbird_settings_persist_and_update_runtime(
    tmp_path: Path, qapp: QApplication, monkeypatch
) -> None:
    monkeypatch.setattr(runtime_module, "MAIL_FEATURE_ENABLED", True)
    paths = AppPaths.from_root(tmp_path)
    _create_common(paths)
    set_application_settings(paths.ui_settings_path, "work-log", {"last_saved_staff_id": STAFF_ID})
    exe = tmp_path / "thunderbird.exe"
    exe.touch()
    profile = tmp_path / "profile"
    profile.mkdir()
    runtime = WorkLogRuntime(
        paths,
        dependencies=WorkLogRuntimeDependencies(),
        open_common_settings=lambda: None,
        open_backup_restore=lambda: None,
    )
    page = runtime.open_screen()
    assert isinstance(page, WorkLogPage)
    assert page._save_thunderbird_settings is not None
    assert page._read_thunderbird_settings is not None
    page._save_thunderbird_settings(exe, profile)
    assert page._read_thunderbird_settings() == (exe, profile)
    assert page._thunderbird_composer is not None
    assert page._thunderbird_composer.profile_path() == profile
    values = load_ui_settings(paths.ui_settings_path).applications["work-log"]
    assert values["last_saved_staff_id"] == STAFF_ID
    assert values["thunderbird_executable"] == str(exe)
    assert values["thunderbird_profile"] == str(profile)
    runtime.shutdown()

    restarted = WorkLogRuntime(
        paths,
        dependencies=WorkLogRuntimeDependencies(),
        open_common_settings=lambda: None,
        open_backup_restore=lambda: None,
    )
    page = restarted.open_screen()
    assert isinstance(page, WorkLogPage)
    assert page._read_thunderbird_settings is not None
    assert page._save_thunderbird_settings is not None
    assert page._read_thunderbird_settings() == (exe, profile)
    page._save_thunderbird_settings(None, None)
    values = load_ui_settings(paths.ui_settings_path).applications["work-log"]
    assert "thunderbird_executable" not in values and "thunderbird_profile" not in values
    assert values["last_saved_staff_id"] == STAFF_ID
    restarted.shutdown()


def test_runtime_injects_read_only_meter_reader_for_configured_database(
    tmp_path: Path, qapp: QApplication
) -> None:
    paths = AppPaths.from_root(tmp_path)
    _create_common(paths)
    captured: list[tuple[Path, ZoneInfo, Callable[[], datetime]]] = []
    services: list[WorkLogService] = []

    class Reader:
        def describe(self) -> MeterPublicApiDescription:
            return MeterPublicApiDescription(CLIENT_ID, 9)

        def list_catalog(self) -> MeterPublicCatalog:
            return MeterPublicCatalog((), ())

        def read_values(self, request: MeterPublicReadRequest) -> MeterPublicReadResponse:
            raise NotImplementedError

    def create_meter_reader(
        path: Path, timezone: ZoneInfo, clock: Callable[[], datetime]
    ) -> Reader:
        captured.append((path, timezone, clock))
        return Reader()

    runtime = WorkLogRuntime(
        paths,
        dependencies=WorkLogRuntimeDependencies(
            meter_reader_factory=create_meter_reader,
            page_factory=lambda service: services.append(service) or QWidget(),
        ),
        open_common_settings=lambda: None,
        open_backup_restore=lambda: None,
    )
    runtime.open_screen()

    settings = services[0].get_client_meter_settings(CLIENT_ID)
    assert settings.description == MeterPublicApiDescription(CLIENT_ID, 9)
    assert captured[0][0] == paths.db_path
    assert captured[0][1].key == "Asia/Tokyo"
    assert callable(captured[0][2])
    runtime.shutdown()


def test_runtime_hides_shift_settings_when_public_api_is_unavailable(
    tmp_path: Path, qapp: QApplication, monkeypatch
) -> None:
    paths = AppPaths.from_root(tmp_path)
    _create_common(paths)
    monkeypatch.setattr(runtime_module, "find_spec", lambda _name: None)

    def unexpected_shift_reader(_path: Path):
        raise AssertionError("連携無効時は読取器を作成しません。")

    runtime = WorkLogRuntime(
        paths,
        dependencies=WorkLogRuntimeDependencies(shift_reader_factory=unexpected_shift_reader),
        open_common_settings=lambda: None,
        open_backup_restore=lambda: None,
    )

    page = runtime.open_screen()

    assert isinstance(page, WorkLogPage)
    assert not page._service.shift_integration_enabled
    assert page.shift_settings_button.isHidden()
    runtime.shutdown()


def _connection_error() -> sqlite3.Connection:
    raise AssertionError("登録時に DB を開いてはいけません。")


def test_runtime_opens_common_database_readonly_and_releases_resources(
    tmp_path: Path, qapp: QApplication, monkeypatch
) -> None:
    monkeypatch.setattr(runtime_module, "MAIL_FEATURE_ENABLED", True)
    paths = AppPaths.from_root(tmp_path)
    _create_common(paths)
    common_connections: list[sqlite3.Connection] = []
    work_log_connections: list[sqlite3.Connection] = []

    def open_common(path: Path) -> sqlite3.Connection:
        connection = open_common_readonly_database(path)
        common_connections.append(connection)
        return connection

    def open_work_log(path: Path) -> sqlite3.Connection:
        from work_log_mini.db.migrations import open_database

        connection = open_database(path)
        work_log_connections.append(connection)
        return connection

    runtime = WorkLogRuntime(
        paths,
        dependencies=WorkLogRuntimeDependencies(
            common_database_opener=open_common,
            work_log_database_opener=open_work_log,
        ),
        open_common_settings=lambda: None,
        open_backup_restore=lambda: None,
    )

    page = runtime.open_screen()

    assert isinstance(page, QWidget)
    assert isinstance(page, WorkLogPage)
    assert runtime.output_service is not None
    assert runtime.mail_service is not None
    assert page._mail_service is runtime.mail_service
    assert page._thunderbird_composer is not None
    assert common_connections[0].execute("PRAGMA query_only").fetchone() == (1,)
    assert paths.work_log_db_path.is_file()
    assert runtime.open_screen() is page
    runtime.shutdown()
    assert runtime.mail_service is None
    assert runtime.output_service is None
    with pytest.raises(sqlite3.ProgrammingError):
        common_connections[0].execute("SELECT 1")
    with pytest.raises(sqlite3.ProgrammingError):
        work_log_connections[0].execute("SELECT 1")
    with pytest.raises(RuntimeError, match="終了済み"):
        runtime.open_screen()


def test_runtime_disables_mail_dependencies_and_ui_by_default(
    tmp_path: Path, qapp: QApplication, monkeypatch
) -> None:
    paths = AppPaths.from_root(tmp_path)
    _create_common(paths)
    unexpected_calls: list[str] = []

    def unexpected(name: str):
        def fail(*_args, **_kwargs):
            unexpected_calls.append(name)
            raise AssertionError(f"無効なメール機能が呼び出されました: {name}")

        return fail

    monkeypatch.setattr(runtime_module, "MailService", unexpected("MailService"))
    monkeypatch.setattr(runtime_module, "ThunderbirdComposer", unexpected("ThunderbirdComposer"))
    for function_name in (
        "detect_executable",
        "_registry_candidates",
        "resolve_profile",
        "read_identity_addresses",
    ):
        monkeypatch.setattr(thunderbird, function_name, unexpected(f"Thunderbird.{function_name}"))
    monkeypatch.setattr(thunderbird.subprocess, "Popen", unexpected("subprocess.Popen"))
    runtime = register_application().create_runtime(
        paths,
        None,
        open_common_settings=lambda: None,
        open_backup_restore=lambda: None,
    )

    page = runtime.open_screen()

    assert isinstance(runtime, WorkLogRuntime)
    assert isinstance(page, WorkLogPage)
    assert runtime.mail_service is None
    assert page._mail_service is None
    assert page._thunderbird_composer is None
    assert page.mail_history_button.isHidden()

    dialogs: list[WorkLogSettingsDialog] = []
    monkeypatch.setattr(
        WorkLogSettingsDialog,
        "exec",
        lambda dialog: dialogs.append(dialog) or QDialog.DialogCode.Rejected,
    )
    page._edit_settings()
    assert dialogs[0].mail_settings_button.isHidden()
    assert dialogs[0].thunderbird_settings_button.isHidden()
    assert unexpected_calls == []
    runtime.shutdown()


def test_runtime_persists_saved_and_viewed_staff_separately(
    tmp_path: Path, qapp: QApplication
) -> None:
    paths = AppPaths.from_root(tmp_path)
    _create_common(paths)
    runtime = register_application().create_runtime(
        paths,
        None,
        open_common_settings=lambda: None,
        open_backup_restore=lambda: None,
    )
    page = runtime.open_screen()
    assert isinstance(page, WorkLogPage)
    assert page._output_service is not None
    service = page._service

    service.set_last_saved_staff_id(STAFF_ID)
    service.set_last_viewed_staff_id(STAFF_ID)

    assert load_ui_settings(paths.ui_settings_path).applications["work-log"] == {
        "last_saved_staff_id": STAFF_ID,
        "last_viewed_staff_id": STAFF_ID,
    }
    runtime.shutdown()


def test_runtime_closes_common_connection_if_work_log_setup_fails(
    tmp_path: Path, qapp: QApplication
) -> None:
    paths = AppPaths.from_root(tmp_path)
    _create_common(paths)
    opened: list[sqlite3.Connection] = []

    def open_common(path: Path) -> sqlite3.Connection:
        connection = open_common_readonly_database(path)
        opened.append(connection)
        return connection

    runtime = WorkLogRuntime(
        paths,
        dependencies=WorkLogRuntimeDependencies(
            common_database_opener=open_common,
            work_log_database_opener=lambda _path: (_ for _ in ()).throw(OSError("failed")),
        ),
        open_common_settings=lambda: None,
        open_backup_restore=lambda: None,
    )

    with pytest.raises(OSError, match="failed"):
        runtime.open_screen()
    with pytest.raises(sqlite3.ProgrammingError):
        opened[0].execute("SELECT 1")
    runtime.shutdown()


def test_runtime_does_not_expose_mail_service_if_page_creation_fails(tmp_path: Path) -> None:
    paths = AppPaths.from_root(tmp_path)
    _create_common(paths)

    def fail(_service: WorkLogService) -> QWidget:
        raise RuntimeError("画面の作成に失敗")

    runtime = WorkLogRuntime(
        paths,
        dependencies=WorkLogRuntimeDependencies(page_factory=fail),
        open_common_settings=lambda: None,
        open_backup_restore=lambda: None,
    )
    with pytest.raises(RuntimeError, match="画面の作成に失敗"):
        runtime.open_screen()
    assert runtime.output_service is None
    assert runtime.mail_service is None
    runtime.shutdown()


def test_business_date_dependency_requires_a_journal_or_incident(tmp_path: Path) -> None:
    paths = AppPaths.from_root(tmp_path)
    assert not has_business_date_dependencies(paths)
    create_database(paths.work_log_db_path)
    assert not has_business_date_dependencies(paths)
    with closing(sqlite3.connect(paths.work_log_db_path, autocommit=True)) as connection:
        connection.execute(
            "INSERT INTO journals VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "journal",
                CLIENT_ID,
                "2026-04-01",
                1,
                "a" * 64,
                1,
                "2026-04-01 00:00:00",
                "2026-04-01 00:00:00",
                STAFF_ID,
                "担当",
            ),
        )
    assert has_business_date_dependencies(paths)


@pytest.mark.parametrize("version", [1, 2])
def test_work_log_v1_and_v2_readonly_validation_and_common_checks(
    tmp_path: Path, version: int
) -> None:
    paths = AppPaths.from_root(tmp_path)
    _create_common(paths)
    if version == 1:
        paths.work_log_db_path.parent.mkdir(parents=True, exist_ok=True)
        schema = files("work_log_mini.db").joinpath("schema_v1.sql").read_text(encoding="utf-8")
        with closing(sqlite3.connect(paths.work_log_db_path, autocommit=True)) as connection:
            for statement in _work_log_statements(schema):
                connection.execute(statement)
            connection.execute("INSERT INTO work_log_settings (singleton) VALUES (1)")
    else:
        paths.work_log_db_path.parent.mkdir(parents=True, exist_ok=True)
        schema = files("work_log_mini.db").joinpath("schema_v2.sql").read_text(encoding="utf-8")
        with closing(sqlite3.connect(paths.work_log_db_path, autocommit=True)) as connection:
            for statement in _work_log_statements(schema):
                connection.execute(statement)
            connection.execute("INSERT INTO work_log_settings (singleton) VALUES (1)")

    content_hash = calculate_content_hash(
        {"business_date": "2026-04-01", "fields": [], "incidents": []}
    )
    with closing(sqlite3.connect(paths.work_log_db_path, autocommit=True)) as connection:
        connection.execute(
            "INSERT INTO journals VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "journal",
                CLIENT_ID,
                "2026-04-01",
                1,
                content_hash,
                1,
                "2026-04-01 00:00:00",
                "2026-04-01 00:00:00",
                STAFF_ID,
                "担当",
            ),
        )
        connection.execute(
            "INSERT INTO journal_revisions VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "journal",
                1,
                "2026-04-01 00:00:00",
                STAFF_ID,
                "担当",
                content_hash,
                1,
                "journal_saved",
            ),
        )

    registration = register_application()
    migration = registration.database_migrations["work-log"]
    recovery_database = registration.recovery_databases(paths.data_dir)["work-log"]
    backup_database = registration.backup_databases(paths.data_dir)["work-log"]

    migration.validate_schema_version(paths.work_log_db_path, version)
    migration.validate_against_common(paths.work_log_db_path, paths.common_db_path, version)
    recovery_database.validate(paths.work_log_db_path)
    backup_database.validate_candidate(paths.work_log_db_path)
    backup_database.validate_against_common(paths.work_log_db_path, paths.common_db_path)
    assert has_business_date_dependencies(paths)
    assert migration.read_schema_version(paths.work_log_db_path) == version


def test_work_log_records_block_timezone_changes(tmp_path: Path) -> None:
    paths = AppPaths.from_root(tmp_path)
    _create_common(paths)
    registration = register_application()
    create_database(paths.work_log_db_path)
    with closing(connect(paths.work_log_db_path)) as connection, work_log_transaction(connection):
        connection.execute(
            "INSERT INTO journals VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "journal",
                CLIENT_ID,
                "2026-04-01",
                1,
                "a" * 64,
                1,
                "2026-04-01 00:00:00",
                "2026-04-01 00:00:00",
                STAFF_ID,
                "担当",
            ),
        )
    with (
        open_settings_service(paths, None, (registration,)) as service,
        pytest.raises(CommonSettingsError, match="変更できません"),
    ):
        service.save_timezone("America/New_York")


@pytest.mark.parametrize("legacy_version", [2, 3, 6, 7])
def test_registered_legacy_migration_uses_startup_backup_and_validation_flow(
    tmp_path: Path, legacy_version: int
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    _create_common(paths)
    paths.work_log_db_path.parent.mkdir(parents=True, exist_ok=True)
    schema = (
        files("work_log_mini.db")
        .joinpath(f"schema_v{legacy_version}.sql")
        .read_text(encoding="utf-8")
    )
    with closing(sqlite3.connect(paths.work_log_db_path, autocommit=True)) as connection:
        for statement in _work_log_statements(schema):
            connection.execute(statement)
        connection.execute("INSERT INTO work_log_settings (singleton) VALUES (1)")
        if legacy_version >= 3:
            connection.execute("INSERT INTO weather_settings (singleton) VALUES (1)")

    registration = register_application()
    migrations = registration.database_migrations
    recovery = register_recovery_databases(
        paths, registration.recovery_databases(paths.data_dir), migrations
    )
    backups = register_backup_databases(paths, registration.backup_databases(paths.data_dir))

    def validate_set() -> None:
        validate_registered_database_state(paths, (registration,), recovery, backups, migrations)

    assert (
        validate_registered_database_state(paths, (registration,), recovery, backups, migrations)
        is StartupDatabaseState.APPLICATION_MIGRATION_REQUIRED
    )
    assert migrate_registered_application_database(
        paths,
        "work-log",
        migrations["work-log"],
        recovery,
        backups,
        app_version="0.3.0",
        validate_set=validate_set,
        validate_rollback_set=lambda: None,
    )
    validate_set()

    with closing(connect(paths.work_log_db_path)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)
        assert connection.execute(
            "SELECT singleton, available_time FROM weather_settings"
        ).fetchone() == (1, "06:00")
    automatic_bundles = list(paths.backup_root.glob("automatic-*.zip"))
    assert len(automatic_bundles) == 1
    manifest = inspect_bundle_archive(automatic_bundles[0])
    assert {item.database_id: item.schema_version for item in manifest.databases} == {
        "common": 2,
        "work-log": legacy_version,
    }


@pytest.mark.parametrize("legacy_version", [2, 6, 7])
def test_interrupted_registered_migration_restores_original_database(
    tmp_path: Path,
    legacy_version: int,
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    _create_common(paths)
    paths.work_log_db_path.parent.mkdir(parents=True, exist_ok=True)
    schema = (
        files("work_log_mini.db")
        .joinpath(f"schema_v{legacy_version}.sql")
        .read_text(encoding="utf-8")
    )
    with closing(sqlite3.connect(paths.work_log_db_path, autocommit=True)) as connection:
        for statement in _work_log_statements(schema):
            connection.execute(statement)
        connection.execute("INSERT INTO work_log_settings (singleton) VALUES (1)")
        if legacy_version >= 3:
            connection.execute("INSERT INTO weather_settings (singleton) VALUES (1)")

    registration = register_application()
    original_migration = registration.database_migrations["work-log"]

    def migrate_then_interrupt(path: Path) -> None:
        original_migration.migrate(path)
        raise RuntimeError("移行後に中断")

    migration = replace(original_migration, migrate=migrate_then_interrupt)
    migrations = {"work-log": migration}
    recovery = register_recovery_databases(
        paths, registration.recovery_databases(paths.data_dir), migrations
    )
    backups = register_backup_databases(paths, registration.backup_databases(paths.data_dir))

    def validate_set() -> None:
        validate_registered_database_state(paths, (registration,), recovery, backups, migrations)

    with pytest.raises(StartupDatabaseError, match="移行前の DB 状態へ戻しました"):
        migrate_registered_application_database(
            paths,
            "work-log",
            migration,
            recovery,
            backups,
            app_version="0.3.0",
            validate_set=validate_set,
            validate_rollback_set=lambda: validate_application_migration_rollback(
                paths, recovery, backups, migrations
            ),
        )

    with closing(connect(paths.work_log_db_path)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (legacy_version,)
        migration.validate_schema_version(paths.work_log_db_path, legacy_version)
    assert not paths.recovery_pending_path.exists()


def test_work_log_database_without_common_database_is_recovery_only(tmp_path: Path) -> None:
    paths = AppPaths.from_root(tmp_path)
    create_database(paths.work_log_db_path)

    with pytest.raises(StartupDatabaseError, match="共通 DB がありません"):
        _validate_startup(paths)


def test_common_v1_with_work_log_database_is_recovery_only(tmp_path: Path) -> None:
    paths = AppPaths.from_root(tmp_path)
    create_database(paths.work_log_db_path)
    paths.common_db_path.parent.mkdir(parents=True)
    with closing(sqlite3.connect(paths.common_db_path, autocommit=True)) as connection:
        for statement in _statements(_schema_ddl(1)):
            connection.execute(statement)
        connection.execute(
            "INSERT INTO common_settings (singleton, timezone) VALUES (1, ?)", ("Asia/Tokyo",)
        )
        connection.execute("PRAGMA user_version = 1")

    with pytest.raises(StartupDatabaseError, match="復元できない"):
        _validate_startup(paths)


def test_matching_common_and_work_log_databases_pass_registered_state_check(
    tmp_path: Path,
) -> None:
    paths = AppPaths.from_root(tmp_path)
    _create_common(paths)
    create_database(paths.work_log_db_path)

    _validate_startup(paths)
