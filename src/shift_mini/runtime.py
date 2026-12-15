"""シフト管理アプリの実行時組み立て。"""

from __future__ import annotations

import importlib
import sqlite3
import stat
from collections.abc import Callable, Mapping
from contextlib import ExitStack, closing
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import cast

from PySide6.QtWidgets import QApplication, QWidget

from building_manager_mini.core.application_contracts import (
    ApplicationDatabaseMigration,
    ApplicationRegistration,
    ApplicationRuntime,
    BackupDatabase,
    RegisteredDatabase,
    bundled_icon_path,
)
from building_manager_mini.core.settings_contracts import CommonSettingsError
from building_manager_mini.db.migrations import (
    open_database_readonly as open_common_database_readonly,
)
from building_manager_mini.db.settings_repository import SQLiteSettingsRepository
from building_manager_mini.paths import AppPaths
from building_manager_mini.settings import load_ui_settings, set_application_settings
from shift_mini.core.common_settings import CommonStaff
from shift_mini.core.export_contracts import ExportDocument
from shift_mini.core.export_service import ShiftExportService
from shift_mini.core.generation_contracts import ShiftSolver
from shift_mini.core.generation_service import GenerationService
from shift_mini.core.service import ShiftService
from shift_mini.db.boundary_repositories import SQLiteConfirmedAssignmentsReader
from shift_mini.db.confirmation_repositories import SQLiteConfirmationRepository
from shift_mini.db.connection import connect_readonly
from shift_mini.db.export_repositories import SQLiteExportRepository
from shift_mini.db.generation_repositories import SQLiteGenerationRepository
from shift_mini.db.integrity import (
    validate_against_common,
    validate_database,
    validate_database_version,
)
from shift_mini.db.migrations import (
    SCHEMA_VERSION,
    ShiftSchemaError,
    open_database,
    validate_schema,
)
from shift_mini.db.month_repositories import SQLiteMonthRepository
from shift_mini.db.repositories import SQLiteShiftMasterRepository
from shift_mini.ui.main_window import ShiftMainWindow

_APPLICATION_ID = "shift"


def load_solver_backend() -> ModuleType:
    """自動生成を開始するときにだけ CP-SAT バックエンドを読み込む。"""
    return importlib.import_module("shift_mini.solver._cp_sat")


def create_shift_solver() -> ShiftSolver:
    """自動生成を開始するときに CP-SAT ソルバーを遅延生成する。"""
    backend = importlib.import_module("shift_mini.solver.cp_sat")
    solver_type = getattr(backend, "CpSatShiftSolver")  # noqa: B009
    return cast(ShiftSolver, solver_type())


class _CommonSettingsAdapter:
    def __init__(self, repository: SQLiteSettingsRepository) -> None:
        self._repository = repository

    def list_staff(self, *, include_inactive: bool = False) -> tuple[CommonStaff, ...]:
        return tuple(
            CommonStaff(item.staff_id, item.display_name, item.is_active)
            for item in self._repository.list_staff(include_inactive=include_inactive)
        )

    def get_timezone(self) -> str:
        return self._repository.get_timezone()


def _read_schema_version(path: Path) -> int:
    with closing(connect_readonly(path)) as connection:
        row = connection.execute("PRAGMA user_version").fetchone()
    if row is None or type(row[0]) is not int:
        raise ValueError(f"シフト DB のスキーマ版を確認できません: {path}")
    return row[0]


def _migrate_candidate(path: Path) -> None:
    with closing(open_database(path)):
        pass


def _create_page(
    service: ShiftService,
    *,
    open_common_settings: Callable[[], None],
    open_backup_restore: Callable[[], None],
) -> QWidget:
    return ShiftMainWindow(
        service,
        open_common_settings=open_common_settings,
        open_backup_restore=open_backup_restore,
    )


def _render_xlsx(document: ExportDocument) -> bytes:
    from shift_mini.xlsx_export.writer import render_xlsx

    return render_xlsx(document)


def _render_pdf(document: ExportDocument) -> tuple[bytes, int]:
    from building_manager_mini.pdf_render.weasy_renderer import WeasyPrintRenderer
    from shift_mini.core.export_html import PAGE_WIDTH_MM, build_export_html

    html, stylesheet = build_export_html(document)
    renderer = WeasyPrintRenderer()
    layout = renderer.render_layout(html, stylesheet)
    return renderer.write_pdf(
        layout,
        title=document.title,
        expected_width_mm=PAGE_WIDTH_MM,
        max_height_pt=600,
    )


def shift_recovery_databases(data_root: Path) -> Mapping[str, RegisteredDatabase]:
    paths = AppPaths.from_root(data_root)

    def validate_references(candidate_path: Path, common_path: Path | None) -> None:
        if common_path is None:
            raise ValueError("シフト DB の担当者参照を検査する共通 DB がありません。")
        validate_against_common(candidate_path, common_path)

    return {
        _APPLICATION_ID: RegisteredDatabase(
            paths.shift_db_path,
            validate_database,
            validate_references,
        )
    }


def shift_backup_databases(data_root: Path) -> Mapping[str, BackupDatabase]:
    paths = AppPaths.from_root(data_root)
    return {
        _APPLICATION_ID: BackupDatabase(
            path=paths.shift_db_path,
            read_schema_version=_read_schema_version,
            migrate_candidate=_migrate_candidate,
            validate_candidate=validate_database,
            validate_against_common=validate_against_common,
        )
    }


def has_business_date_dependencies(paths: AppPaths) -> bool:
    path = paths.shift_db_path
    try:
        info = path.lstat()
    except FileNotFoundError:
        for suffix in ("-wal", "-shm", "-journal"):
            sidecar = Path(f"{path}{suffix}")
            if sidecar.exists():
                raise CommonSettingsError(
                    f"シフト DB がなく関連ファイルだけが残っています: {sidecar}"
                ) from None
        return False
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise CommonSettingsError(f"シフト DB が通常の単独ファイルではありません: {path}")
    try:
        with closing(connect_readonly(path)) as connection:
            version_row = connection.execute("PRAGMA user_version").fetchone()
            if version_row != (SCHEMA_VERSION,):
                raise ShiftSchemaError(
                    f"シフト DB のスキーマ版が未対応です: "
                    f"{version_row[0] if version_row else '不明'}"
                )
            validate_schema(connection)
            return connection.execute(
                "SELECT EXISTS(SELECT 1 FROM fiscal_years "
                "UNION ALL SELECT 1 FROM support_slots "
                "UNION ALL SELECT 1 FROM shift_months)"
            ).fetchone() == (1,)
    except (OSError, sqlite3.Error, ShiftSchemaError) as error:
        raise CommonSettingsError(
            f"シフト管理の業務日依存データを検査できないため変更できません: {error}"
        ) from error


@dataclass(slots=True)
class ShiftRuntimeDependencies:
    common_database_opener: Callable[[Path], sqlite3.Connection] = open_common_database_readonly
    shift_database_opener: Callable[[Path], sqlite3.Connection] = open_database
    page_factory: Callable[[ShiftService, Callable[[], None], Callable[[], None]], QWidget] = (
        lambda service, common_settings, backup_restore: _create_page(
            service,
            open_common_settings=common_settings,
            open_backup_restore=backup_restore,
        )
    )
    solver_factory: Callable[[], ShiftSolver] = create_shift_solver


class ShiftRuntime:
    def __init__(
        self,
        paths: AppPaths,
        *,
        dependencies: ShiftRuntimeDependencies,
        open_common_settings: Callable[[], None],
        open_backup_restore: Callable[[], None],
    ) -> None:
        self.paths = paths
        self.dependencies = dependencies
        self.open_common_settings = open_common_settings
        self.open_backup_restore = open_backup_restore
        self._resources: ExitStack | None = None
        self._page: QWidget | None = None
        self._closed = False
        self._generation_active = False

    def open_screen(self) -> QWidget:
        if self._closed:
            raise RuntimeError("終了済みのシフト管理アプリは再利用できません。")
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

            shift = self.dependencies.shift_database_opener(self.paths.shift_db_path)
            resources.callback(shift.close)
            if shift.execute("PRAGMA query_only").fetchone() not in ((0,), None):
                raise RuntimeError("シフト DB の接続が不正です。")

            common_adapter = _CommonSettingsAdapter(SQLiteSettingsRepository(common))
            master_repository = SQLiteShiftMasterRepository(shift)
            month_repository = SQLiteMonthRepository(shift)
            boundary_reader = SQLiteConfirmedAssignmentsReader(shift)
            service = ShiftService(
                common_adapter,
                master_repository,
                month_repository,
                boundary_reader=boundary_reader,
                confirmation_repository=SQLiteConfirmationRepository(shift),
                last_request_staff_id=_last_request_staff_id(self.paths),
                save_last_request_staff_id=lambda staff_id: _save_last_request_staff_id(
                    self.paths, staff_id
                ),
                last_confirmation_staff_id=_last_confirmation_staff_id(self.paths),
                save_last_confirmation_staff_id=lambda staff_id: _save_last_confirmation_staff_id(
                    self.paths, staff_id
                ),
            )
            generation_service = GenerationService(
                month_repository,
                master_repository,
                common_adapter,
                SQLiteGenerationRepository(shift),
                boundary_reader=boundary_reader,
                solver_factory=self.dependencies.solver_factory,
            )
            page = self.dependencies.page_factory(
                service,
                self._guard_shared_action(self.open_common_settings),
                self._guard_shared_action(self.open_backup_restore),
            )
            if isinstance(page, ShiftMainWindow):
                page.configure_export(
                    ShiftExportService(
                        service,
                        SQLiteExportRepository(shift),
                        xlsx_renderer=_render_xlsx,
                        pdf_renderer=_render_pdf,
                    )
                )
                page.configure_generation(
                    generation_service,
                    on_state_changed=self._set_generation_active,
                )
            resources.callback(page.close)
            self._resources = resources
            self._page = page
            return page
        except BaseException:
            resources.close()
            raise

    def can_leave(self, page: object) -> bool:
        if page is not self._page or self._generation_active:
            return False
        has_unsaved = getattr(page, "has_unsaved_changes", None)
        return not callable(has_unsaved) or not bool(has_unsaved())

    def reload_common_settings(self) -> None:
        if self._page is not None:
            reload_page = getattr(self._page, "reload", None)
            if callable(reload_page):
                reload_page()

    def shutdown(self) -> None:
        if self._closed:
            return
        self._closed = True
        page = self._page
        shutdown_page = getattr(page, "shutdown", None)
        if callable(shutdown_page):
            shutdown_page()
        resources = self._resources
        self._resources = None
        self._page = None
        if resources is not None:
            resources.close()

    def _set_generation_active(self, active: bool) -> None:
        self._generation_active = active

    def _guard_shared_action(self, callback: Callable[[], None]) -> Callable[[], None]:
        def guarded() -> None:
            if self._generation_active:
                from PySide6.QtWidgets import QMessageBox

                QMessageBox.warning(
                    self._page,
                    "操作できません",
                    "自動生成中は共通設定・バックアップを開けません。",
                )
                return
            callback()

        return guarded


def create_runtime(
    paths: AppPaths,
    legacy_path: Path | None,
    /,
    *,
    open_common_settings: Callable[[], None],
    open_backup_restore: Callable[[], None],
) -> ShiftRuntime:
    del legacy_path
    if not isinstance(paths, AppPaths):
        raise TypeError("シフト管理アプリの保存先が不正です。")
    return ShiftRuntime(
        paths,
        dependencies=ShiftRuntimeDependencies(),
        open_common_settings=open_common_settings,
        open_backup_restore=open_backup_restore,
    )


def register_application(
    runtime_dependencies: ShiftRuntimeDependencies | None = None,
) -> ApplicationRegistration:
    dependencies = runtime_dependencies or ShiftRuntimeDependencies()

    def create_runtime(
        paths: AppPaths,
        legacy_path: Path | None,
        *,
        open_common_settings: Callable[[], None],
        open_backup_restore: Callable[[], None],
    ) -> ShiftRuntime:
        del legacy_path
        if not isinstance(paths, AppPaths):
            raise TypeError("シフト管理アプリの保存先が不正です。")
        return ShiftRuntime(
            paths,
            dependencies=dependencies,
            open_common_settings=open_common_settings,
            open_backup_restore=open_backup_restore,
        )

    def initialize_application(paths: AppPaths, application: object) -> None:
        if not isinstance(paths, AppPaths):
            raise TypeError("シフト管理アプリの保存先が不正です。")
        if not isinstance(application, QApplication):
            raise RuntimeError("シフト管理を初期化できません: QApplication がありません。")

    def screen_opener(runtime: ApplicationRuntime) -> QWidget:
        if not isinstance(runtime, ShiftRuntime):
            raise TypeError("シフト管理の実行時情報が不正です。")
        return runtime.open_screen()

    def leave_confirmation(runtime: ApplicationRuntime, page: object) -> bool:
        if not isinstance(runtime, ShiftRuntime):
            raise TypeError("シフト管理の実行時情報が不正です。")
        return runtime.can_leave(page)

    def shutdown(runtime: ApplicationRuntime) -> None:
        if not isinstance(runtime, ShiftRuntime):
            raise TypeError("シフト管理の実行時情報が不正です。")
        runtime.shutdown()

    def reload_common_settings(runtime: ApplicationRuntime) -> None:
        if not isinstance(runtime, ShiftRuntime):
            raise TypeError("シフト管理の実行時情報が不正です。")
        runtime.reload_common_settings()

    return ApplicationRegistration(
        application_id=_APPLICATION_ID,
        display_name="シフト管理",
        icon_path=bundled_icon_path("shift.png"),
        recovery_databases=shift_recovery_databases,
        backup_databases=shift_backup_databases,
        create_runtime=create_runtime,
        initialize_application=initialize_application,
        screen_opener=screen_opener,
        leave_confirmation=leave_confirmation,
        shutdown=shutdown,
        has_business_date_dependencies=has_business_date_dependencies,
        reload_common_settings=reload_common_settings,
        prepare_common_settings=lambda paths, legacy_path: prepare_common_settings(
            paths, legacy_path
        ),
        skip_automatic_backup=lambda _paths, _snapshots: False,
        database_migrations={
            _APPLICATION_ID: ApplicationDatabaseMigration(
                current_version=SCHEMA_VERSION,
                supported_legacy_versions=frozenset({1, 2, 3, 4, 5, 6}),
                read_schema_version=_read_schema_version,
                validate_schema_version=validate_database_version,
                validate_against_common=validate_against_common,
                migrate=_migrate_candidate,
            )
        },
    )


def prepare_common_settings(paths: AppPaths, legacy_path: Path | None) -> None:
    del legacy_path
    if not paths.common_db_path.is_file():
        return
    with closing(open_common_database_readonly(paths.common_db_path)):
        pass


def _last_request_staff_id(paths: AppPaths) -> str | None:
    value = (
        load_ui_settings(paths.ui_settings_path)
        .applications.get(_APPLICATION_ID, {})
        .get("last_request_staff_id")
    )
    return value if isinstance(value, str) else None


def _save_last_request_staff_id(paths: AppPaths, staff_id: str | None) -> None:
    values = dict(load_ui_settings(paths.ui_settings_path).applications.get(_APPLICATION_ID, {}))
    if staff_id is None:
        values.pop("last_request_staff_id", None)
    else:
        values["last_request_staff_id"] = staff_id
    set_application_settings(paths.ui_settings_path, _APPLICATION_ID, values)


def _last_confirmation_staff_id(paths: AppPaths) -> str | None:
    value = (
        load_ui_settings(paths.ui_settings_path)
        .applications.get(_APPLICATION_ID, {})
        .get("last_confirmation_staff_id")
    )
    return value if isinstance(value, str) else None


def _save_last_confirmation_staff_id(paths: AppPaths, staff_id: str | None) -> None:
    values = dict(load_ui_settings(paths.ui_settings_path).applications.get(_APPLICATION_ID, {}))
    if staff_id is None:
        values.pop("last_confirmation_staff_id", None)
    else:
        values["last_confirmation_staff_id"] = staff_id
    set_application_settings(paths.ui_settings_path, _APPLICATION_ID, values)
