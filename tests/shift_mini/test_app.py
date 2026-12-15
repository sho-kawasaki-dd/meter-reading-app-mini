from __future__ import annotations

import sqlite3
import uuid
from collections.abc import Callable, Sequence
from contextlib import closing
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication, QScrollArea, QWidget

from building_manager_mini.core.application_contracts import (
    LegacyRestoreDatabase,
    bundled_icon_path,
)
from building_manager_mini.core.backup_bundle import inspect_bundle_archive
from building_manager_mini.core.backup_restore_service import LegacyRestoreContext
from building_manager_mini.core.legacy_restore import LegacyRestoreSource
from building_manager_mini.core.settings_contracts import CommonSettingsError
from building_manager_mini.db.migrations import (
    create_database as create_common_database,
)
from building_manager_mini.db.migrations import (
    open_database_readonly as open_common_database_readonly,
)
from building_manager_mini.entrypoint import (
    create_backup_restore_service,
    load_registered_applications,
)
from building_manager_mini.paths import AppPaths
from building_manager_mini.settings import load_ui_settings, set_application_settings
from building_manager_mini.settings_context import open_settings_service
from building_manager_mini.startup import (
    StartupDatabaseState,
    migrate_registered_application_database,
    register_backup_databases,
    register_recovery_databases,
    validate_registered_database_state,
)
from building_manager_mini.ui.application_host import ApplicationHostWindow
from shift_mini.app import register_application
from shift_mini.core.service import ShiftService
from shift_mini.db import migrations as shift_migrations
from shift_mini.db.connection import connect, transaction
from shift_mini.db.migrations import open_database
from shift_mini.runtime import (
    ShiftRuntime,
    ShiftRuntimeDependencies,
    has_business_date_dependencies,
)
from shift_mini.ui.main_window import ShiftMainWindow


def _create_common(paths: AppPaths) -> None:
    paths.common_db_path.parent.mkdir(parents=True, exist_ok=True)
    create_common_database(paths.common_db_path)


def _insert_staff(paths: AppPaths, name: str) -> str:
    staff_id = str(uuid.uuid4())
    with closing(sqlite3.connect(paths.common_db_path, autocommit=True)) as connection:
        connection.execute(
            "INSERT INTO staff (staff_id, display_name, is_active, sender_address) "
            "VALUES (?, ?, 1, '')",
            (staff_id, name),
        )
    return staff_id


def test_shift_application_registration_is_lazy_and_loadable(tmp_path: Path) -> None:
    opened: list[Path] = []
    dependencies = ShiftRuntimeDependencies(
        common_database_opener=lambda path: opened.append(path) or _connection_error(),
        shift_database_opener=lambda path: opened.append(path) or _connection_error(),
    )

    registration = register_application(dependencies)

    assert registration.application_id == "shift"
    assert registration.display_name == "シフト管理"
    assert registration.icon_path is not None
    assert registration.icon_path == bundled_icon_path("shift.png")
    assert registration.icon_path.is_file()
    assert registration.legacy_restore_database is None
    migration = registration.database_migrations["shift"]
    assert migration.current_version == 7
    assert migration.supported_legacy_versions == frozenset({1, 2, 3, 4, 5, 6})
    assert set(registration.recovery_databases(tmp_path)) == {"shift"}
    assert set(registration.backup_databases(tmp_path)) == {"shift"}
    assert registration.recovery_databases(tmp_path)["shift"].path == (
        AppPaths.from_root(tmp_path).shift_db_path
    )
    assert opened == []


def test_shift_is_an_installed_application_entrypoint() -> None:
    registrations = load_registered_applications()

    assert {registration.application_id for registration in registrations} == {
        "meter-reading",
        "shift",
        "work-log",
    }


@pytest.mark.parametrize("version", [1, 2, 3, 4])
def test_shift_legacy_startup_migration_creates_backup(tmp_path: Path, version: int) -> None:
    paths = AppPaths.from_root(tmp_path)
    _create_common(paths)
    staff_id = _insert_staff(paths, "移行対象者")
    paths.shift_db_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(connect(paths.shift_db_path)) as connection, transaction(connection):
        for statement in shift_migrations._statements(shift_migrations._schema_sql(version)):
            connection.execute(statement)
        shift_migrations.insert_initial_data(connection)
        category_id = connection.execute(
            "SELECT employment_category_id FROM employment_categories "
            "WHERE condition_type = 'regular'"
        ).fetchone()[0]
        target_id = str(uuid.uuid4())
        connection.execute(
            "INSERT INTO shift_targets VALUES (?, ?, '移行対象者', ?, NULL, NULL, 0, 1)",
            (target_id, staff_id, category_id),
        )
        if version == 1:
            connection.execute(
                "INSERT INTO monthly_conditions "
                "(monthly_condition_id, shift_target_id, monthly_public_work_limit) "
                "VALUES (?, ?, 2)",
                (str(uuid.uuid4()), target_id),
            )
        else:
            connection.execute(
                "INSERT INTO monthly_conditions "
                "(monthly_condition_id, shift_target_id, monthly_public_work_limit_mode) "
                "VALUES (?, ?, 'inherit')",
                (str(uuid.uuid4()), target_id),
            )
        connection.execute(f"PRAGMA user_version = {version}")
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
        "shift",
        migrations["shift"],
        recovery,
        backups,
        app_version="test",
        validate_set=validate_set,
        validate_rollback_set=lambda: None,
    )
    validate_set()
    backups_created = list(paths.backup_root.glob("automatic-*.zip"))
    assert len(backups_created) == 1
    manifest = inspect_bundle_archive(backups_created[0])
    assert {item.database_id: item.schema_version for item in manifest.databases} == {
        "common": 2,
        "shift": version,
    }
    with closing(connect(paths.shift_db_path)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (7,)


def test_initialize_application_requires_qapplication(tmp_path: Path) -> None:
    registration = register_application()
    with pytest.raises(RuntimeError, match="QApplication"):
        registration.initialize_application(AppPaths.from_root(tmp_path), object())


def test_runtime_opens_databases_only_once_and_reloads_same_page(
    tmp_path: Path,
    qapp: QApplication,
) -> None:
    paths = AppPaths.from_root(tmp_path)
    _create_common(paths)
    staff_id = _insert_staff(paths, "有効担当者")
    set_application_settings(
        paths.ui_settings_path,
        "shift",
        {
            "last_request_staff_id": staff_id,
            "last_confirmation_staff_id": staff_id,
        },
    )
    opened: list[tuple[str, Path]] = []
    pages: list[tuple[_ReloadablePage, ShiftService]] = []

    def open_common(path: Path) -> sqlite3.Connection:
        opened.append(("common", path))
        return open_common_database_readonly(path)

    def open_shift(path: Path) -> sqlite3.Connection:
        opened.append(("shift", path))
        return open_database(path)

    def create_page(
        service: ShiftService,
        _open_common_settings: Callable[[], None],
        _open_backup_restore: Callable[[], None],
    ) -> QWidget:
        page = _ReloadablePage()
        pages.append((page, service))
        return page

    runtime = ShiftRuntime(
        paths,
        dependencies=ShiftRuntimeDependencies(
            common_database_opener=open_common,
            shift_database_opener=open_shift,
            page_factory=create_page,
        ),
        open_common_settings=lambda: None,
        open_backup_restore=lambda: None,
    )

    page = runtime.open_screen()
    assert isinstance(page, _ReloadablePage)
    assert paths.shift_db_path.is_file()
    assert pages[0][1].list_staff()[0].display_name == "有効担当者"
    assert pages[0][1].get_last_request_staff_id() == staff_id
    assert pages[0][1].get_last_confirmation_staff_id() == staff_id
    pages[0][1].set_last_request_staff_id(staff_id)
    pages[0][1].set_last_confirmation_staff_id(staff_id)
    assert (
        load_ui_settings(paths.ui_settings_path).applications["shift"]["last_request_staff_id"]
        == staff_id
    )
    with closing(sqlite3.connect(paths.common_db_path, autocommit=True)) as common:
        common.execute("UPDATE staff SET is_active = 0 WHERE staff_id = ?", (staff_id,))
    assert pages[0][1].get_last_request_staff_id() is None
    assert pages[0][1].get_last_confirmation_staff_id() is None
    assert (
        "last_request_staff_id"
        not in load_ui_settings(paths.ui_settings_path).applications["shift"]
    )
    assert (
        "last_confirmation_staff_id"
        not in load_ui_settings(paths.ui_settings_path).applications["shift"]
    )
    assert pages[0][1].timezone() == "Asia/Tokyo"
    assert opened == [
        ("common", paths.common_db_path),
        ("shift", paths.shift_db_path),
    ]
    assert runtime.open_screen() is page
    assert page.reload_count == 1
    runtime.reload_common_settings()
    assert page.reload_count == 2
    assert runtime.can_leave(page)
    assert not runtime.can_leave(QWidget())

    runtime.shutdown()
    assert pages[0][0].reload_count == 2


def test_runtime_releases_only_shift_resources_after_open_failure(
    tmp_path: Path,
    qapp: QApplication,
) -> None:
    paths = AppPaths.from_root(tmp_path)
    _create_common(paths)
    opened_common: list[sqlite3.Connection] = []

    def open_common(path: Path) -> sqlite3.Connection:
        connection = open_common_database_readonly(path)
        opened_common.append(connection)
        return connection

    attempts = 0

    def open_shift(_path: Path) -> sqlite3.Connection:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("シフト DB 準備失敗")
        return open_database(paths.shift_db_path)

    page = QWidget()
    runtime = ShiftRuntime(
        paths,
        dependencies=ShiftRuntimeDependencies(
            common_database_opener=open_common,
            shift_database_opener=open_shift,
            page_factory=lambda _service, _common, _backup: page,
        ),
        open_common_settings=lambda: None,
        open_backup_restore=lambda: None,
    )

    with pytest.raises(RuntimeError, match="準備失敗"):
        runtime.open_screen()
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        opened_common[0].execute("SELECT 1")

    assert runtime.open_screen() is page
    assert len(opened_common) == 2
    runtime.shutdown()
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        opened_common[1].execute("SELECT 1")


def test_shift_database_failure_returns_host_to_application_selection(
    tmp_path: Path,
    qapp: QApplication,
) -> None:
    paths = AppPaths.from_root(tmp_path)
    _create_common(paths)
    dependencies = ShiftRuntimeDependencies(shift_database_opener=lambda _path: _connection_error())
    runtime = ShiftRuntime(
        paths,
        dependencies=dependencies,
        open_common_settings=lambda: None,
        open_backup_restore=lambda: None,
    )
    meter_page = QWidget()
    errors: list[Exception] = []

    host = ApplicationHostWindow(
        (("meter-reading", "検針"), ("shift", "シフト管理")),
        opener=lambda application_id: (
            meter_page if application_id == "meter-reading" else runtime.open_screen()
        ),
        on_selected=lambda _application_id: None,
        on_error=errors.append,
    )

    assert not host.open_application("shift")
    assert host.current_application is None
    assert len(errors) == 1
    assert host.open_application("meter-reading")
    assert host.current_page is meter_page
    host.close()
    runtime.shutdown()


def test_runtime_rejects_writable_common_database_connection(
    tmp_path: Path,
    qapp: QApplication,
) -> None:
    paths = AppPaths.from_root(tmp_path)
    _create_common(paths)

    def open_common(path: Path) -> sqlite3.Connection:
        return sqlite3.connect(path, autocommit=True)

    runtime = ShiftRuntime(
        paths,
        dependencies=ShiftRuntimeDependencies(common_database_opener=open_common),
        open_common_settings=lambda: None,
        open_backup_restore=lambda: None,
    )

    with pytest.raises(RuntimeError, match="読取専用"):
        runtime.open_screen()
    assert not paths.shift_db_path.exists()


def test_business_date_dependencies_cover_calendar_and_support_slots(
    tmp_path: Path,
) -> None:
    paths = AppPaths.from_root(tmp_path)
    assert not has_business_date_dependencies(paths)

    with closing(open_database(paths.shift_db_path)) as connection:
        assert not has_business_date_dependencies(paths)
        connection.execute(
            "INSERT INTO fiscal_years VALUES (?, 2027, '2027-04-01', "
            "'2028-03-31', '2026-12-12T00:00:00Z')",
            (str(uuid.uuid4()),),
        )
    assert has_business_date_dependencies(paths)

    with closing(open_database(paths.shift_db_path)) as connection:
        connection.execute("DELETE FROM fiscal_years")
        connection.execute(
            """
            INSERT INTO support_slots (
                support_slot_id, slot_date, start_time, end_time, staff_count,
                source_name, staff_name, notes, status, created_at, updated_at
            ) VALUES (?, '2027-04-01', '09:00', '10:00', 1, '派遣元',
                      NULL, '', 'unconfirmed', '2026-12-12T00:00:00Z',
                      '2026-12-12T00:00:00Z')
            """,
            (str(uuid.uuid4()),),
        )
    assert has_business_date_dependencies(paths)

    with closing(open_database(paths.shift_db_path)) as connection:
        connection.execute("DELETE FROM support_slots")
        connection.execute(
            "INSERT INTO shift_months VALUES (?, '2027-04', 'preparing', '{}', 1, ?, "
            "'時刻', '時刻', '時刻', NULL, NULL)",
            (str(uuid.uuid4()), "a" * 64),
        )
    assert has_business_date_dependencies(paths)


def test_business_date_dependencies_reject_sidecar_only_database(tmp_path: Path) -> None:
    paths = AppPaths.from_root(tmp_path)
    paths.shift_dir.mkdir(parents=True)
    sidecar = Path(f"{paths.shift_db_path}-wal")
    sidecar.touch()

    with pytest.raises(CommonSettingsError, match="関連ファイル"):
        has_business_date_dependencies(paths)


def test_shift_dependencies_block_timezone_change(tmp_path: Path) -> None:
    paths = AppPaths.from_root(tmp_path)
    _create_common(paths)
    registration = register_application()
    with closing(open_database(paths.shift_db_path)) as connection:
        connection.execute(
            "INSERT INTO fiscal_years VALUES (?, 2027, '2027-04-01', "
            "'2028-03-31', '2026-12-12T00:00:00Z')",
            (str(uuid.uuid4()),),
        )

    with (
        open_settings_service(paths, None, (registration,)) as service,
        pytest.raises(CommonSettingsError, match="業務日依存データ"),
    ):
        service.save_timezone("Asia/Seoul")


def test_legacy_meter_restore_inspection_includes_shift_dependencies(
    tmp_path: Path,
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    paths.data_dir.mkdir(parents=True)
    _create_common(paths)
    shift_registration = register_application()
    with closing(open_database(paths.shift_db_path)) as connection:
        connection.execute(
            "INSERT INTO support_slots VALUES (?, '2027-04-01', '09:00', '10:00', "
            "1, '派遣元', NULL, '', 'confirmed', '2026-12-12T00:00:00Z', "
            "'2026-12-12T00:00:00Z')",
            (str(uuid.uuid4()),),
        )

    def prepare_candidate(_source: Path, candidate: Path) -> LegacyRestoreSource:
        candidate.touch()
        return LegacyRestoreSource(6, candidate, (), "Asia/Seoul")

    legacy = LegacyRestoreDatabase(
        read_schema_version=lambda _path: 6,
        prepare_candidate=prepare_candidate,
        migrate_candidate=lambda *_args: None,
        validate_set=lambda *_args: None,
        read_series_id=lambda _path: None,
    )
    backup_databases = shift_registration.backup_databases(paths.data_dir)
    recovery_databases = shift_registration.recovery_databases(paths.data_dir)
    service = create_backup_restore_service(
        paths,
        backup_databases,
        recovery_databases,
        business_date_dependencies={"shift": lambda: True},
        skip_automatic_backup=lambda _snapshots: False,
        validate_set=lambda: None,
        app_version="test",
        legacy_restore_database=legacy,
        legacy_database_path=tmp_path / "legacy.db",
    )
    source = tmp_path / "legacy.db"
    with closing(sqlite3.connect(source)) as connection:
        connection.execute("PRAGMA user_version = 6")

    context = service.inspect_legacy_restore_source(source)

    assert isinstance(context, LegacyRestoreContext)
    assert context.business_date_dependencies is True
    assert context.current_timezone == "Asia/Tokyo"


def test_shift_page_exposes_skeleton_tabs_and_shared_settings_actions(
    tmp_path: Path,
    qapp: QApplication,
) -> None:
    paths = AppPaths.from_root(tmp_path)
    _create_common(paths)
    requested: list[str] = []
    runtime = register_application().create_runtime(
        paths,
        None,
        open_common_settings=lambda: requested.append("settings"),
        open_backup_restore=lambda: requested.append("backup"),
    )

    page = runtime.open_screen()
    assert isinstance(page, ShiftMainWindow)
    assert [page.tabs.tabText(index) for index in range(page.tabs.count())] == [
        "月間シフト",
        "対象者",
        "雇用区分と属性",
        "勤務種類",
        "カレンダー",
        "必要人員",
        "受入応援枠",
        "制約ルール",
        "設定",
    ]
    page.common_settings_button.click()
    page.backup_restore_button.click()
    page.shift_types_page.qualification_rules_button.click()

    assert requested == ["settings", "backup"]
    assert page.tabs.currentWidget() is page.tab_pages["制約ルール"]
    runtime.shutdown()


def test_registered_app_pages_switch_between_meter_work_log_and_shift(
    qapp: QApplication,
    tmp_path: Path,
    qtbot,
) -> None:
    paths = AppPaths.from_root(tmp_path)
    _create_common(paths)
    registrations = load_registered_applications()
    choices: Sequence[tuple[str, str, object]] = tuple(
        (item.application_id, item.display_name, item.icon_path) for item in registrations
    )
    shift_registration = next(item for item in registrations if item.application_id == "shift")
    shift_runtime = shift_registration.create_runtime(
        paths,
        None,
        open_common_settings=lambda: None,
        open_backup_restore=lambda: None,
    )
    assert isinstance(shift_runtime, ShiftRuntime)
    pages: dict[str, QWidget] = {
        "meter-reading": QWidget(),
        "work-log": QWidget(),
    }

    def open_page(application_id: str) -> QWidget:
        if application_id == "shift":
            return shift_runtime.open_screen()
        return pages[application_id]

    host = ApplicationHostWindow(
        choices,
        opener=open_page,
        on_selected=lambda _application_id: None,
        on_error=lambda error: pytest.fail(str(error)),
        can_leave=lambda application_id, page: (
            shift_runtime.can_leave(page) if application_id == "shift" else True
        ),
    )
    qtbot.addWidget(host)

    assert host.open_application("meter-reading")
    assert host.open_application("shift")
    shift_page = host.current_page
    assert isinstance(shift_page, ShiftMainWindow)
    assert shift_page.solver_settings_page is not None
    shift_page.tabs.setCurrentWidget(shift_page.tab_pages["設定"])
    host.resize(800, 400)
    host.show()
    qtbot.waitUntil(lambda: host.isVisible())
    assert host.height() <= 400
    settings_area = shift_page.tab_pages["設定"].findChild(QScrollArea)
    assert settings_area is not None
    qtbot.waitUntil(lambda: settings_area.verticalScrollBar().maximum() > 0)
    settings_area.ensureWidgetVisible(shift_page.solver_settings_page)
    assert settings_area.verticalScrollBar().value() > 0
    assert host.open_application("work-log")
    assert host.open_application("shift")
    assert host.current_page is shift_page

    host.close()
    shift_runtime.shutdown()


def test_generation_state_blocks_navigation_and_shared_actions(
    tmp_path: Path,
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    paths = AppPaths.from_root(tmp_path)
    _create_common(paths)
    requested: list[str] = []
    runtime = register_application().create_runtime(
        paths,
        None,
        open_common_settings=lambda: requested.append("settings"),
        open_backup_restore=lambda: requested.append("backup"),
    )
    assert isinstance(runtime, ShiftRuntime)
    page = runtime.open_screen()
    assert isinstance(page, ShiftMainWindow)
    assert page.solver_settings_page is not None
    warnings: list[str] = []

    def show_warning(_parent: QWidget, _title: str, message: str) -> None:
        warnings.append(message)

    monkeypatch.setattr("PySide6.QtWidgets.QMessageBox.warning", show_warning)
    page.set_generation_active(True)
    assert not runtime.can_leave(page)
    assert len(page._shared_action_buttons) == 4
    assert all(not button.isEnabled() for button in page._shared_action_buttons)
    runtime._guard_shared_action(lambda: requested.append("guarded-settings"))()
    assert requested == []
    assert warnings == ["自動生成中は共通設定・バックアップを開けません。"]

    page.set_generation_active(False)
    assert runtime.can_leave(page)
    assert all(button.isEnabled() for button in page._shared_action_buttons)
    runtime.shutdown()


class _ReloadablePage(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.reload_count = 0

    def reload(self) -> None:
        self.reload_count += 1


def _connection_error() -> sqlite3.Connection:
    raise AssertionError("DB を開いてはいけません")
