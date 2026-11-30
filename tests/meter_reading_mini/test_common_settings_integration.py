from __future__ import annotations

import sqlite3
from contextlib import closing
from dataclasses import replace
from importlib.resources import files
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox
from pytestqt.qtbot import QtBot

from building_manager_mini import settings_context
from building_manager_mini.core.settings_contracts import CommonSettingsError, Staff
from building_manager_mini.db.migrations import open_database, open_database_readonly
from building_manager_mini.db.settings_repository import SQLiteSettingsRepository, transaction
from building_manager_mini.paths import AppPaths, StartupPaths, ensure_dirs
from building_manager_mini.settings_context import open_settings_service
from building_manager_mini.ui.application_host import ApplicationHostWindow
from building_manager_mini.ui.common_settings_dialog import CommonSettingsDialog
from building_manager_mini.ui.host_runner import HostDependencies, run_host
from meter_reading_mini.app_context import (
    CommonStaffRepositoryAdapter,
    build_common_timezone_provider,
    create_app_context,
)
from meter_reading_mini.db.connection import connect
from meter_reading_mini.db.migrations import SCHEMA_VERSION, create_schema, migrate_schema
from meter_reading_mini.db.migrations import open_database as open_meter_database
from meter_reading_mini.runtime import (
    MeterRuntimeDependencies,
    has_business_date_dependencies,
    register_application,
)
from meter_reading_mini.ui.dialogs.master_dialog import MasterDialog
from meter_reading_mini.ui.dialogs.settings_dialog import SettingsDialog
from meter_reading_mini.ui.main_window import MainWindow


def test_meter_context_reads_common_staff_and_timezone_without_write_access(
    memory_conn: sqlite3.Connection, tmp_path: Path
) -> None:
    common_path = tmp_path / "common.db"
    with closing(open_database(common_path)) as writer:
        settings = SQLiteSettingsRepository(writer)
        with transaction(writer):
            settings.insert_staff(
                Staff(
                    "11111111-1111-4111-8111-111111111111",
                    "共通担当",
                    True,
                    "",
                )
            )

    common_connection = open_database_readonly(common_path)
    common_settings = SQLiteSettingsRepository(common_connection)
    staff_repository = CommonStaffRepositoryAdapter(common_settings)
    timezone_provider = build_common_timezone_provider(common_settings)
    context = create_app_context(
        memory_conn,
        staff_repository=staff_repository,
        timezone_provider=timezone_provider,
    )
    try:
        assert common_connection.execute("PRAGMA query_only").fetchone() == (1,)
        assert context.staff.list_staff()[0].display_name == "共通担当"
        assert (
            context.staff.require_active_staff("11111111-1111-4111-8111-111111111111").staff_id
            == "11111111-1111-4111-8111-111111111111"
        )
        assert context.timezone_provider().key == "Asia/Tokyo"
        assert not hasattr(context.staff, "create_staff")
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            common_connection.execute("UPDATE common_settings SET timezone = 'UTC'")
    finally:
        common_connection.close()


def test_common_timezone_provider_reads_updated_value(
    memory_conn: sqlite3.Connection, tmp_path: Path
) -> None:
    common_path = tmp_path / "common.db"
    with closing(open_database(common_path)) as writer:
        writer_settings = SQLiteSettingsRepository(writer)
        readonly = open_database_readonly(common_path)
        try:
            provider = build_common_timezone_provider(SQLiteSettingsRepository(readonly))
            assert provider().key == "Asia/Tokyo"
            with transaction(writer):
                writer_settings.set_timezone("UTC")
            assert provider().key == "UTC"
        finally:
            readonly.close()


def test_common_settings_session_closes_writer_and_blocks_unknown_dependencies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = AppPaths.from_root(tmp_path)
    registration = register_application(initialize_ui=False)
    connections: list[sqlite3.Connection] = []

    def track(path: Path) -> sqlite3.Connection:
        connection = open_database(path)
        connections.append(connection)
        return connection

    monkeypatch.setattr(settings_context, "open_database", track)
    with open_settings_service(paths, None, (registration,)) as service:
        assert not paths.db_path.exists()
        service.save_timezone("UTC")
        service.create_staff("担当")
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        connections[0].execute("SELECT 1")
    assert not paths.db_path.exists()

    def fail(_paths: AppPaths) -> bool:
        raise CommonSettingsError("検査不能")

    broken = replace(registration, has_business_date_dependencies=fail)
    with open_settings_service(paths, None, (broken,)) as service:
        with pytest.raises(CommonSettingsError, match="検査不能"):
            service.save_timezone("Asia/Tokyo")
        assert service.get_timezone().key == "UTC"
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        connections[-1].execute("SELECT 1")


@pytest.mark.parametrize("version", [1, 2, 3, 4, 5, 6])
def test_common_settings_entry_migrates_legacy_database_before_opening(
    tmp_path: Path, version: int
) -> None:
    paths = AppPaths.from_root(tmp_path)
    ensure_dirs(paths)
    ddl = files("meter_reading_mini.db").joinpath("schema_v1.sql").read_text("utf-8")
    with closing(connect(paths.db_path)) as connection:
        create_schema(connection, ddl, version=1)
        migrate_schema(connection, 1, version)
    with pytest.raises(CommonSettingsError, match="未移行"):
        has_business_date_dependencies(paths)
    completed: list[tuple[Path | None, Path | None]] = []
    registration = register_application(
        MeterRuntimeDependencies(
            migration_notifier=lambda legacy, backup: completed.append((legacy, backup))
        ),
        initialize_ui=False,
    )

    with open_settings_service(paths, None, (registration,)) as service:
        assert service.get_timezone().key == "Asia/Tokyo"
        assert not has_business_date_dependencies(paths)

    [(legacy_source, backup)] = completed
    assert legacy_source is None
    assert backup is not None and backup.is_file()
    with closing(open_database_readonly(paths.common_db_path)):
        pass
    with closing(connect(paths.db_path)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)


def test_common_settings_entry_keeps_legacy_database_when_migration_is_not_possible(
    tmp_path: Path,
) -> None:
    paths = AppPaths.from_root(tmp_path)
    paths.db_path.parent.mkdir(parents=True)
    ddl = files("meter_reading_mini.db").joinpath("schema_v1.sql").read_text("utf-8")
    with closing(connect(paths.db_path)) as connection:
        create_schema(connection, ddl, version=1)
        connection.execute("PRAGMA user_version = 99")
    before = paths.db_path.read_bytes()
    with (
        pytest.raises(CommonSettingsError, match="検針 DB"),
        open_settings_service(paths, None, (register_application(initialize_ui=False),)),
    ):
        pytest.fail("検査できない DB で共通設定を開きました")
    assert not paths.common_db_path.exists()
    assert paths.db_path.read_bytes() == before


def test_registered_dependency_check_rejects_missing_schema_and_orphan_sidecar(
    tmp_path: Path,
) -> None:
    paths = AppPaths.from_root(tmp_path)
    assert not has_business_date_dependencies(paths)
    paths.db_path.parent.mkdir(parents=True)
    sidecar = Path(f"{paths.db_path}-wal")
    sidecar.write_bytes(b"orphan")
    with pytest.raises(CommonSettingsError, match="関連ファイル"):
        has_business_date_dependencies(paths)
    sidecar.unlink()
    paths.db_path.write_bytes(b"not sqlite")
    with pytest.raises(CommonSettingsError, match="検査できない"):
        has_business_date_dependencies(paths)


def test_registered_dependency_check_uses_existing_meter_rules(
    tmp_path: Path, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = AppPaths.from_root(tmp_path)
    registration = register_application(initialize_ui=False)
    with open_settings_service(paths, None, (registration,)):
        pass
    paths.db_path.parent.mkdir(parents=True)
    with closing(
        open_meter_database(
            paths.db_path, paths.backup_dir, backup_timestamp=lambda: "20261201-000000"
        )
    ) as conn:
        assert not has_business_date_dependencies(paths)
        conn.execute(
            "INSERT INTO reading_session_release_offsets "
            "(reading_session, effective_from_date, offset_days, created_at) "
            "VALUES ('08:00', '2026-01-01', 1, '2026-01-01 00:00:00')"
        )
        assert has_business_date_dependencies(paths)
        messages: list[str] = []
        monkeypatch.setattr(QMessageBox, "warning", lambda _p, _t, text: messages.append(text))
        with open_settings_service(paths, None, (registration,)) as service:
            dialog = CommonSettingsDialog(service, on_saved=lambda: pytest.fail("拒否が必要"))
            qtbot.addWidget(dialog)
            dialog.timezone_edit.setText("UTC")
            dialog.save_timezone_button.click()
            assert service.get_timezone().key == "Asia/Tokyo"
        assert len(messages) == 1 and "業務日依存データ" in messages[0]


def test_host_and_both_meter_entries_open_same_settings_and_refresh(
    tmp_path: Path,
    qapp: QApplication,
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    paths = AppPaths.from_root(tmp_path)
    dialogs: list[CommonSettingsDialog] = []
    messages: list[str] = []
    connections: list[sqlite3.Connection] = []
    monkeypatch.setattr(QMessageBox, "critical", lambda _p, _t, text: messages.append(text))
    monkeypatch.setattr(QMessageBox, "warning", lambda _p, _t, text: messages.append(text))

    def track(path: Path) -> sqlite3.Connection:
        connection = open_database(path)
        connections.append(connection)
        return connection

    monkeypatch.setattr(settings_context, "open_database", track)

    def edit_common(dialog: CommonSettingsDialog) -> int:
        dialogs.append(dialog)
        if len(dialogs) == 1:
            dialog.name_edit.setText("共通担当")
            dialog.save_staff_button.click()
            dialog.timezone_edit.setText("UTC")
            dialog.save_timezone_button.click()
        elif len(dialogs) == 2:
            dialog.table.selectRow(0)
            dialog.name_edit.setText("改名担当")
            dialog.save_staff_button.click()
        else:
            dialog.table.selectRow(0)
            dialog.active_check.setChecked(False)
            dialog.save_staff_button.click()
            dialog.timezone_edit.setText("Asia/Tokyo")
            dialog.save_timezone_button.click()
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(CommonSettingsDialog, "exec", edit_common)

    def edit_master(dialog: MasterDialog) -> int:
        qtbot.addWidget(dialog)
        assert dialog.correction_page.staff_combo.itemText(1) == "共通担当"
        dialog.staff_page.common_settings_button.click()
        assert dialog.correction_page.staff_combo.itemText(1) == "改名担当"
        return QDialog.DialogCode.Accepted

    def edit_settings(dialog: SettingsDialog) -> int:
        qtbot.addWidget(dialog)
        assert dialog.timezone_label.text() == "UTC"
        dialog.common_settings_button.click()
        assert dialog.timezone_label.text() == "Asia/Tokyo"
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(MasterDialog, "exec", edit_master)
    monkeypatch.setattr(SettingsDialog, "exec", edit_settings)

    class Lock:
        def try_acquire(self, timeout_ms: int = 100) -> bool:
            return True

        def release(self) -> None:
            pass

    hosts: list[ApplicationHostWindow] = []

    class RecordingHost(ApplicationHostWindow):
        def show(self) -> None:
            hosts.append(self)
            super().show()

    def run_loop(_application: QApplication) -> int:
        host = hosts[0]
        assert host.current_application is None
        host.selection.common_settings_button.click()
        assert paths.common_db_path.is_file() and not paths.db_path.exists()
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            connections[-1].execute("SELECT 1")
        assert host.open_application("meter-reading")
        window = host.current_page
        assert isinstance(window, MainWindow)
        window.master_action.trigger()
        window.settings_action.trigger()
        assert not window._services.staff.list_staff()
        return 0

    result = run_host(
        (register_application(initialize_ui=False),),
        paths,
        dependencies=HostDependencies(
            path_resolver=lambda _env: StartupPaths(paths, None),
            lock_factory=lambda _path: Lock(),
            installation_guard_factory=lambda: None,
            logging_configurator=lambda **_kwargs: None,
            application_factory=lambda: qapp,
            application_window_factory=RecordingHost,
            event_loop_runner=run_loop,
            application_error_notifier=lambda error: messages.append(str(error)),
        ),
    )
    assert result == 0
    assert len(dialogs) == 3
    assert not messages
    for connection in connections:
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            connection.execute("SELECT 1")
