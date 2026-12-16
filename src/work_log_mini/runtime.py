from __future__ import annotations

import sqlite3
import stat
from collections.abc import Callable, Mapping
from contextlib import ExitStack, closing
from dataclasses import dataclass
from datetime import datetime
from importlib.machinery import PathFinder
from importlib.util import find_spec
from pathlib import Path
from zoneinfo import ZoneInfo

from PySide6.QtWidgets import QApplication, QWidget

from building_manager_mini.core.application_contracts import (
    ApplicationDatabaseMigration,
    ApplicationRegistration,
    ApplicationRuntime,
    BackupDatabase,
    RegisteredDatabase,
    bundled_icon_path,
    confirm_registered_leave,
    open_registered_screen,
    shutdown_registered_application,
)
from building_manager_mini.core.timeutil import utc_now
from building_manager_mini.db.migrations import open_database_readonly
from building_manager_mini.db.settings_repository import SQLiteSettingsRepository
from building_manager_mini.paths import AppPaths
from building_manager_mini.settings import load_ui_settings, set_application_settings
from meter_reading_mini.public_api import create_reader
from work_log_mini.core.contracts import (
    ClientRecord,
    CommonSettingsReader,
    MeterCatalogReader,
    StaffRecord,
)
from work_log_mini.core.mail_service import MailService
from work_log_mini.core.output_service import JournalOutputService
from work_log_mini.core.service import WorkLogService
from work_log_mini.core.shift_contracts import ShiftReader
from work_log_mini.core.weather_contracts import WeatherPageFetcher
from work_log_mini.db.connection import connect_readonly
from work_log_mini.db.integrity import (
    validate_against_common,
    validate_database,
    validate_database_version,
)
from work_log_mini.db.mail_repository import SQLiteMailRepository
from work_log_mini.db.migrations import (
    SCHEMA_VERSION,
    SUPPORTED_LEGACY_VERSIONS,
    WorkLogSchemaError,
    migrate_database,
    open_database,
    validate_schema_version,
)
from work_log_mini.db.migrations import (
    read_schema_version as read_work_log_schema_version,
)
from work_log_mini.db.repositories import SQLiteJournalRepository
from work_log_mini.mail_compose.thunderbird import ThunderbirdComposer
from work_log_mini.pdf_render.diagnostic import handle_pdf_diagnostic
from work_log_mini.pdf_render.weasy_renderer import WeasyPrintPdfRenderer
from work_log_mini.shift_adapter import create_shift_reader
from work_log_mini.ui.work_log_page import WorkLogPage
from work_log_mini.weather_fetch.jma_client import JmaDailyClient

_APPLICATION_ID = "work-log"
MAIL_FEATURE_ENABLED = False


def _create_page(service: WorkLogService) -> QWidget:
    return WorkLogPage(
        service,
        meter_settings_service=service,
        weather_settings_service=service,
    )


def _shift_public_api_available() -> bool:
    package_spec = find_spec("shift_mini")
    if package_spec is None or package_spec.submodule_search_locations is None:
        return False
    # dotted find_spec は親パッケージを import するため、PathFinder で未 import のまま調べる。
    return (
        PathFinder.find_spec("shift_mini.public_api", package_spec.submodule_search_locations)
        is not None
    )


class _CommonSettingsAdapter(CommonSettingsReader):
    def __init__(self, repository: SQLiteSettingsRepository) -> None:
        self._repository = repository

    def list_clients(self, *, include_inactive: bool = False) -> list[ClientRecord]:
        return [
            ClientRecord(
                item.client_id,
                item.display_name,
                item.display_order,
                item.is_active,
            )
            for item in self._repository.list_clients(include_inactive=include_inactive)
        ]

    def list_staff(self, *, include_inactive: bool = False) -> list[StaffRecord]:
        return [
            StaffRecord(
                item.staff_id,
                item.display_name,
                item.is_active,
                item.sender_address,
            )
            for item in self._repository.list_staff(include_inactive=include_inactive)
        ]

    def get_timezone(self) -> str:
        return self._repository.get_timezone()


def _read_schema_version(path: Path) -> int:
    with closing(connect_readonly(path)) as connection:
        row = connection.execute("PRAGMA user_version").fetchone()
    if row is None or type(row[0]) is not int:
        raise ValueError(f"業務日誌 DB のスキーマ版を確認できません: {path}")
    return row[0]


def _migrate_candidate(path: Path) -> None:
    version = _read_schema_version(path)
    if version != SCHEMA_VERSION and version not in SUPPORTED_LEGACY_VERSIONS:
        raise ValueError(f"業務日誌 DB のスキーマ版が未対応です: {version}")
    migrate_database(path)


def _validate_candidate(path: Path) -> None:
    validate_database(path)


def _validate_candidate_against_common(work_log_path: Path, common_path: Path) -> None:
    validate_against_common(work_log_path, common_path)


def _validate_migration_schema(path: Path, version: int) -> None:
    validate_database_version(path, version)


def _validate_migration_against_common(
    work_log_path: Path, common_path: Path, version: int
) -> None:
    validate_against_common(work_log_path, common_path, expected_version=version)


def work_log_recovery_databases(data_root: Path) -> Mapping[str, RegisteredDatabase]:
    paths = AppPaths.from_root(data_root)
    return {_APPLICATION_ID: RegisteredDatabase(paths.work_log_db_path, validate_database)}


def work_log_backup_databases(data_root: Path) -> Mapping[str, BackupDatabase]:
    paths = AppPaths.from_root(data_root)
    return {
        _APPLICATION_ID: BackupDatabase(
            path=paths.work_log_db_path,
            read_schema_version=_read_schema_version,
            migrate_candidate=_migrate_candidate,
            validate_candidate=_validate_candidate,
            validate_against_common=_validate_candidate_against_common,
        )
    }


def has_business_date_dependencies(paths: AppPaths) -> bool:
    path = paths.work_log_db_path
    try:
        info = path.lstat()
    except FileNotFoundError:
        for suffix in ("-wal", "-shm", "-journal"):
            sidecar = Path(f"{path}{suffix}")
            if sidecar.exists():
                raise ValueError(
                    f"業務日誌 DB がなく関連ファイルだけが残っています: {sidecar}"
                ) from None
        return False
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise OSError(f"業務日誌 DB が通常の単独ファイルではありません: {path}")
    with closing(connect_readonly(path)) as connection:
        version = read_work_log_schema_version(connection)
        if version != SCHEMA_VERSION and version not in SUPPORTED_LEGACY_VERSIONS:
            raise WorkLogSchemaError(f"業務日誌 DB のスキーマ版が未対応です: {version}")
        validate_schema_version(connection, version)
        return connection.execute(
            "SELECT EXISTS(SELECT 1 FROM journals UNION ALL SELECT 1 FROM incidents)"
        ).fetchone() == (1,)


@dataclass(slots=True)
class WorkLogRuntimeDependencies:
    common_database_opener: Callable[[Path], sqlite3.Connection] = open_database_readonly
    work_log_database_opener: Callable[[Path], sqlite3.Connection] = open_database
    page_factory: Callable[[WorkLogService], QWidget] = _create_page
    meter_reader_factory: Callable[[Path, ZoneInfo, Callable[[], datetime]], MeterCatalogReader] = (
        create_reader
    )
    weather_fetcher_factory: Callable[[], WeatherPageFetcher] = JmaDailyClient
    shift_reader_factory: Callable[[Path], ShiftReader] = create_shift_reader


class WorkLogRuntime(ApplicationRuntime):
    def __init__(
        self,
        paths: AppPaths,
        *,
        dependencies: WorkLogRuntimeDependencies,
        open_common_settings: Callable[[], None],
        open_backup_restore: Callable[[], None],
    ) -> None:
        self.paths = paths
        self.dependencies = dependencies
        self.open_common_settings = open_common_settings
        self.open_backup_restore = open_backup_restore
        self._resources: ExitStack | None = None
        self._page: QWidget | None = None
        self.output_service: JournalOutputService | None = None
        self.mail_service: MailService | None = None
        self._closed = False

    def open_screen(self) -> QWidget:
        if self._closed:
            raise RuntimeError("終了済みの業務日誌アプリは再利用できません。")
        if self._page is not None:
            reload_page = getattr(self._page, "reload", None)
            if callable(reload_page):
                reload_page()
            return self._page

        resources = ExitStack()
        try:
            common = self.dependencies.common_database_opener(self.paths.common_db_path)
            resources.callback(common.close)
            if common.execute("PRAGMA query_only").fetchone() != (1,):
                raise RuntimeError("共通 DB の接続が読取専用ではありません。")

            work_log = self.dependencies.work_log_database_opener(self.paths.work_log_db_path)
            resources.callback(work_log.close)
            common_repository = SQLiteSettingsRepository(common)
            settings = load_ui_settings(self.paths.ui_settings_path)
            application_settings = settings.applications.get(_APPLICATION_ID, {})
            saved_staff_id = application_settings.get("last_saved_staff_id")
            viewed_staff_id = application_settings.get("last_viewed_staff_id")

            def save_staff_selection(setting_key: str, staff_id: str | None) -> None:
                updated_settings = load_ui_settings(self.paths.ui_settings_path)
                values = dict(updated_settings.applications.get(_APPLICATION_ID, {}))
                if staff_id is None:
                    values.pop(setting_key, None)
                else:
                    values[setting_key] = staff_id
                set_application_settings(
                    self.paths.ui_settings_path,
                    _APPLICATION_ID,
                    values,
                )

            journal_repository = SQLiteJournalRepository(work_log)
            shift_reader = (
                self.dependencies.shift_reader_factory(self.paths.shift_db_path)
                if _shift_public_api_available()
                else None
            )
            service = WorkLogService(
                _CommonSettingsAdapter(common_repository),
                journal_repository,
                meter_reader_factory=lambda timezone: self.dependencies.meter_reader_factory(
                    self.paths.db_path, timezone, utc_now
                ),
                meter_settings_repository=journal_repository,
                weather_repository=journal_repository,
                weather_fetcher=self.dependencies.weather_fetcher_factory(),
                shift_reader=shift_reader,
                last_saved_staff_id=(saved_staff_id if isinstance(saved_staff_id, str) else None),
                save_last_staff_id=lambda staff_id: save_staff_selection(
                    "last_saved_staff_id", staff_id
                ),
                last_viewed_staff_id=(
                    viewed_staff_id if isinstance(viewed_staff_id, str) else None
                ),
                save_last_viewed_staff_id=lambda staff_id: save_staff_selection(
                    "last_viewed_staff_id", staff_id
                ),
            )
            output_service = JournalOutputService(
                service, journal_repository, WeasyPrintPdfRenderer()
            )
            mail_service: MailService | None = None
            thunderbird_settings: (
                tuple[
                    ThunderbirdComposer,
                    Callable[[], tuple[Path | None, Path | None]],
                    Callable[[Path | None, Path | None], None],
                ]
                | None
            ) = None
            if MAIL_FEATURE_ENABLED:
                executable = application_settings.get("thunderbird_executable")
                profile = application_settings.get("thunderbird_profile")
                composer = ThunderbirdComposer(
                    executable=(
                        Path(executable) if isinstance(executable, str) and executable else None
                    ),
                    profile=Path(profile) if isinstance(profile, str) and profile else None,
                )
                mail_service = MailService(
                    service,
                    output_service,
                    SQLiteMailRepository(work_log),
                    self.paths.work_log_outbox_dir,
                    composer,
                )

                def read_thunderbird_settings() -> tuple[Path | None, Path | None]:
                    values = load_ui_settings(self.paths.ui_settings_path).applications.get(
                        _APPLICATION_ID, {}
                    )
                    exe = values.get("thunderbird_executable")
                    prof = values.get("thunderbird_profile")
                    return (
                        Path(exe) if isinstance(exe, str) and exe else None,
                        Path(prof) if isinstance(prof, str) and prof else None,
                    )

                def save_thunderbird_settings(exe: Path | None, prof: Path | None) -> None:
                    updated = load_ui_settings(self.paths.ui_settings_path)
                    values = dict(updated.applications.get(_APPLICATION_ID, {}))
                    for key, path in (
                        ("thunderbird_executable", exe),
                        ("thunderbird_profile", prof),
                    ):
                        if path is None:
                            values.pop(key, None)
                        else:
                            values[key] = str(path)
                    set_application_settings(self.paths.ui_settings_path, _APPLICATION_ID, values)
                    composer.set_configuration(exe, prof)

                thunderbird_settings = (
                    composer,
                    read_thunderbird_settings,
                    save_thunderbird_settings,
                )

            page = self.dependencies.page_factory(service)
            resources.callback(page.close)
            if isinstance(page, WorkLogPage):
                page.set_output_service(output_service)
                page.set_shift_settings_service(service if shift_reader is not None else None)
                if mail_service is not None and thunderbird_settings is not None:
                    page.set_mail_service(mail_service)
                    page.set_thunderbird_settings(*thunderbird_settings)
            self.output_service = output_service
            self.mail_service = mail_service
            self._page = page
            self._resources = resources
            return page
        except BaseException:
            resources.close()
            raise

    def can_leave(self, page: object) -> bool:
        del page
        return self.mail_service is None or not self.mail_service.is_launching()

    def reload_common_settings(self) -> None:
        if self._page is not None:
            reload_page = getattr(self._page, "reload", None)
            if callable(reload_page):
                reload_page()

    def shutdown(self) -> None:
        if self._closed:
            return
        self._closed = True
        resources = self._resources
        self._resources = None
        self.output_service = None
        self.mail_service = None
        if resources is not None:
            resources.close()


def register_application(
    runtime_dependencies: WorkLogRuntimeDependencies | None = None,
) -> ApplicationRegistration:
    dependencies = runtime_dependencies or WorkLogRuntimeDependencies()

    def create_runtime(
        paths: AppPaths,
        legacy_path: Path | None,
        *,
        open_common_settings: Callable[[], None],
        open_backup_restore: Callable[[], None],
    ) -> WorkLogRuntime:
        if not isinstance(paths, AppPaths):
            raise TypeError("業務日誌アプリの保存先が不正です。")
        del legacy_path
        return WorkLogRuntime(
            paths,
            dependencies=dependencies,
            open_common_settings=open_common_settings,
            open_backup_restore=open_backup_restore,
        )

    def prepare_common_settings(paths: AppPaths, legacy_path: Path | None) -> None:
        del legacy_path
        if not paths.common_db_path.is_file():
            return
        with closing(open_database_readonly(paths.common_db_path)):
            pass

    def reload_runtime_settings(runtime: ApplicationRuntime) -> None:
        if not isinstance(runtime, WorkLogRuntime):
            raise TypeError("業務日誌アプリの実行時情報が不正です。")
        runtime.reload_common_settings()

    def initialize_application(paths: AppPaths, application: object) -> None:
        del paths
        if not isinstance(application, QApplication):
            raise RuntimeError("業務日誌を初期化できません: QApplication がありません。")

    return ApplicationRegistration(
        application_id=_APPLICATION_ID,
        display_name="業務日誌",
        recovery_databases=work_log_recovery_databases,
        backup_databases=work_log_backup_databases,
        create_runtime=create_runtime,
        initialize_application=initialize_application,
        screen_opener=open_registered_screen,
        leave_confirmation=confirm_registered_leave,
        shutdown=shutdown_registered_application,
        has_business_date_dependencies=has_business_date_dependencies,
        reload_common_settings=reload_runtime_settings,
        prepare_common_settings=prepare_common_settings,
        skip_automatic_backup=lambda _paths, _snapshots: False,
        diagnostic_handler=handle_pdf_diagnostic,
        icon_path=bundled_icon_path("work-log.png"),
        database_migrations={
            _APPLICATION_ID: ApplicationDatabaseMigration(
                current_version=SCHEMA_VERSION,
                supported_legacy_versions=SUPPORTED_LEGACY_VERSIONS,
                read_schema_version=_read_schema_version,
                validate_schema_version=_validate_migration_schema,
                validate_against_common=_validate_migration_against_common,
                migrate=migrate_database,
            )
        },
    )
