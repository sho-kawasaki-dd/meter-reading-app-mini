from __future__ import annotations

import sqlite3
from collections.abc import Callable, Mapping, Sequence
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox, QWidget

from building_manager_mini.core.application_contracts import (
    ApplicationDatabaseMigration,
    ApplicationRegistration,
    ApplicationRuntime,
    BackupDatabase,
    RegisteredDatabase,
)
from building_manager_mini.core.backup_bundle import BundleRestorePreview
from building_manager_mini.core.backup_restore_service import (
    BackupRestoreService,
    BackupRestoreSession,
    BundleRestoreFailure,
    LegacyRestoreResult,
    LegacyRestoreSession,
    RestoreDatabaseState,
)
from building_manager_mini.core.legacy_restore import LegacyRestorePlan, LegacyRestorePreview
from building_manager_mini.db import migrations
from building_manager_mini.db.backup_bundle import common_backup_database, create_backup_bundle
from building_manager_mini.db.migrations import open_database
from building_manager_mini.db.settings_repository import SQLiteSettingsRepository, transaction
from building_manager_mini.entrypoint import create_backup_restore_service
from building_manager_mini.paths import AppPaths, StartupPaths
from building_manager_mini.restart import RestartNotice
from building_manager_mini.startup import StartupDatabaseError
from building_manager_mini.ui.application_host import ApplicationHostWindow
from building_manager_mini.ui.application_selection import ApplicationChoice
from building_manager_mini.ui.backup_restore_dialog import BackupRestoreDialog
from building_manager_mini.ui.host_runner import (
    HostDependencies,
    _show_restore_failure,
    announce_restart_ready,
    run_host,
)


class _Lock:
    def __init__(self, events: list[str], name: str) -> None:
        self.events = events
        self.name = name

    def try_acquire(self, timeout_ms: int = 100) -> bool:
        self.events.append(f"{self.name}.acquire")
        return True

    def release(self) -> None:
        self.events.append(f"{self.name}.release")


def _registration(
    events: list[str],
    page: QWidget,
) -> ApplicationRegistration:
    class Runtime:
        def open_screen(self) -> QWidget:
            events.append("screen.open")
            return page

        def can_leave(self, page: object) -> bool:
            del page
            events.append("screen.leave")
            return True

        def shutdown(self) -> None:
            events.append("runtime.shutdown")
            page.close()

    return ApplicationRegistration(
        application_id="example",
        display_name="例示",
        recovery_databases=lambda root: {
            "example": RegisteredDatabase(root / "example.db", lambda _path: None)
        },
        backup_databases=lambda _root: {},
        create_runtime=lambda _paths, _legacy_path, *, open_common_settings, open_backup_restore: (
            events.append("runtime.create") or Runtime()
        ),
        initialize_application=lambda _paths, _application: events.append("application.initialize"),
        screen_opener=lambda runtime: runtime.open_screen(),
        leave_confirmation=lambda runtime, current_page: runtime.can_leave(current_page),
        shutdown=lambda runtime: runtime.shutdown(),
        has_business_date_dependencies=lambda _paths: False,
        reload_common_settings=lambda _runtime: None,
        prepare_common_settings=lambda _paths, _legacy: None,
        skip_automatic_backup=lambda _paths, _snapshots: False,
    )


def test_host_runs_registered_callbacks_and_persists_selection(
    tmp_path: Path,
    qapp: QApplication,
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    events: list[str] = []
    lock = _Lock(events, "lock")
    guard = _Lock(events, "guard")
    page = QWidget()
    registration = _registration(events, page)
    hosts: list[ApplicationHostWindow] = []

    def create_host(
        applications: Sequence[ApplicationChoice],
        *,
        opener: Callable[[str], QWidget],
        on_selected: Callable[[str], None],
        on_error: Callable[[Exception], None],
        can_leave: Callable[[str, QWidget], bool],
        last_application: str | None = None,
    ) -> ApplicationHostWindow:
        host = ApplicationHostWindow(
            applications,
            opener=opener,
            on_selected=on_selected,
            on_error=on_error,
            can_leave=can_leave,
            last_application=last_application,
        )
        hosts.append(host)
        return host

    def recovery(
        pending_path: Path,
        safety_root: Path,
        databases: Mapping[str, RegisteredDatabase],
        *,
        validate_set: Callable[[], None],
    ) -> bool:
        del pending_path, safety_root
        events.append("recovery")
        assert set(databases) == {"common", "example"}
        validate_set()
        return False

    def run_loop(application: QApplication) -> int:
        events.append("event-loop")
        assert hosts
        host = hosts[-1]
        assert host.current_page is page
        assert host.close()
        return 0

    result = run_host(
        (registration,),
        paths,
        dependencies=HostDependencies(
            path_resolver=lambda _environment: StartupPaths(paths, None),
            lock_factory=lambda _path: lock,
            installation_guard_factory=lambda: guard,
            directory_ensurer=lambda paths: events.append("directories"),
            logging_configurator=lambda **_kwargs: events.append("logging"),
            recovery_handler=recovery,
            application_factory=lambda: qapp,
            application_selector=lambda applications, *, last_application=None: (
                events.append("select")
                or (applications[0][0] if last_application is None else last_application)
            ),
            event_loop_runner=run_loop,
            application_window_factory=create_host,
        ),
    )

    assert result == 0
    assert paths.ui_settings_path.is_file()
    assert events == [
        "lock.acquire",
        "guard.acquire",
        "directories",
        "logging",
        "recovery",
        "application.initialize",
        "select",
        "runtime.create",
        "screen.open",
        "event-loop",
        "screen.leave",
        "runtime.shutdown",
        "lock.release",
        "guard.release",
    ]


def test_host_migrates_common_v1_before_opening_selected_application(
    tmp_path: Path,
    qapp: QApplication,
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    paths.common_db_path.parent.mkdir(parents=True)
    with closing(sqlite3.connect(paths.common_db_path, autocommit=True)) as conn:
        for statement in migrations._statements(migrations._schema_ddl(1)):
            conn.execute(statement)
        conn.execute("INSERT INTO common_settings (singleton, timezone) VALUES (1, 'Asia/Tokyo')")
        conn.execute("PRAGMA user_version = 1")
    registration = _registration([], QWidget())

    result = run_host(
        (registration,),
        paths,
        dependencies=HostDependencies(
            path_resolver=lambda _environment: StartupPaths(paths, None),
            directory_ensurer=lambda paths: None,
            logging_configurator=lambda **_kwargs: None,
            application_factory=lambda: qapp,
            application_selector=lambda applications, **_kwargs: applications[0][0],
            event_loop_runner=lambda _application: 0,
        ),
    )

    assert result == 0
    with closing(sqlite3.connect(paths.common_db_path)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone() == (2,)
    assert len(list(paths.backup_root.glob("automatic-*.zip"))) == 1


@pytest.mark.parametrize("entry", ["application", "settings", "backup_restore"])
def test_host_migrates_registered_application_database_before_each_entry(
    tmp_path: Path,
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
    entry: str,
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    migrations.create_database(paths.common_db_path)
    database_path = paths.data_dir / "example.db"
    database_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(database_path, autocommit=True)) as connection:
        connection.execute("CREATE TABLE sample (id INTEGER PRIMARY KEY, value TEXT NOT NULL)")
        connection.execute("INSERT INTO sample (value) VALUES ('before')")
        connection.execute("PRAGMA user_version = 1")
    events: list[str] = []

    def read_version(path: Path) -> int:
        with closing(sqlite3.connect(path)) as connection:
            return int(connection.execute("PRAGMA user_version").fetchone()[0])

    def validate_version(path: Path, version: int) -> None:
        with closing(sqlite3.connect(path)) as connection:
            if connection.execute("PRAGMA user_version").fetchone() != (version,):
                raise ValueError("schema version mismatch")
            columns = {row[1] for row in connection.execute("PRAGMA table_info(sample)")}
            expected = {"id", "value"} | ({"source"} if version == 2 else set())
            if columns != expected:
                raise ValueError("schema mismatch")

    def migrate(path: Path) -> None:
        with closing(sqlite3.connect(path, autocommit=True)) as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("ALTER TABLE sample ADD COLUMN source TEXT NOT NULL DEFAULT ''")
            connection.execute("PRAGMA user_version = 2")
            connection.execute("COMMIT")
        if path.resolve() == database_path.resolve():
            events.append("database.migrated")

    migration = ApplicationDatabaseMigration(
        current_version=2,
        supported_legacy_versions=frozenset({1}),
        read_schema_version=read_version,
        validate_schema_version=validate_version,
        validate_against_common=lambda path, _common, version: validate_version(path, version),
        migrate=migrate,
    )
    backup_database = BackupDatabase(
        path=database_path,
        read_schema_version=read_version,
        migrate_candidate=lambda path: migrate(path) if read_version(path) == 1 else None,
        validate_candidate=lambda path: validate_version(path, read_version(path)),
        validate_against_common=lambda _path, _common: None,
    )
    page = QWidget()
    registration = _registration(events, page)
    registration = replace(
        registration,
        recovery_databases=lambda _root: {
            "example": RegisteredDatabase(database_path, lambda path: validate_version(path, 2))
        },
        backup_databases=lambda _root: {"example": backup_database},
        database_migrations={"example": migration},
    )
    hosts: list[ApplicationHostWindow] = []

    class SettingsDialog:
        def __init__(self, *_args, **_kwargs) -> None:
            events.append("settings.open")

        def exec(self) -> None:
            events.append("settings.exec")

        def deleteLater(self) -> None:
            pass

    class BackupDialog:
        def __init__(self, *_args, **_kwargs) -> None:
            events.append("backup.open")

        def exec(self) -> None:
            events.append("backup.exec")

        def deleteLater(self) -> None:
            pass

    monkeypatch.setattr("building_manager_mini.ui.host_runner.CommonSettingsDialog", SettingsDialog)
    monkeypatch.setattr("building_manager_mini.ui.host_runner.BackupRestoreDialog", BackupDialog)

    def create_host(
        applications: Sequence[ApplicationChoice],
        *,
        opener: Callable[[str], QWidget],
        on_selected: Callable[[str], None],
        on_error: Callable[[Exception], None],
        can_leave: Callable[[str, QWidget], bool],
        last_application: str | None = None,
    ) -> ApplicationHostWindow:
        host = ApplicationHostWindow(
            applications,
            opener=opener,
            on_selected=on_selected,
            on_error=on_error,
            can_leave=can_leave,
            last_application=last_application,
        )
        hosts.append(host)
        return host

    def run_loop(_application: QApplication) -> int:
        host = hosts[0]
        if entry == "settings":
            host.common_settings_requested.emit()
        elif entry == "backup_restore":
            host.selection.backup_restore_button.click()
        else:
            assert host.current_page is page
        return 0

    def select_application(
        applications: Sequence[ApplicationChoice],
        *,
        last_application: str | None = None,
    ) -> str | None:
        del applications, last_application
        return "example"

    result = run_host(
        (registration,),
        paths,
        dependencies=HostDependencies(
            path_resolver=lambda _environment: StartupPaths(paths, None),
            directory_ensurer=lambda paths: None,
            logging_configurator=lambda **_kwargs: None,
            application_factory=lambda: qapp,
            application_selector=select_application if entry == "application" else None,
            event_loop_runner=run_loop,
            application_window_factory=create_host,
            backup_restore_service_factory=create_backup_restore_service,
        ),
    )

    assert result == 0
    assert events.count("database.migrated") == 1
    assert read_version(database_path) == 2
    required_event = {
        "application": "screen.open",
        "settings": "settings.exec",
        "backup_restore": "backup.exec",
    }[entry]
    assert events.index("database.migrated") < events.index(required_event)


def test_unknown_selected_application_fails_and_releases_both_locks(
    tmp_path: Path,
    qapp: QApplication,
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    events: list[str] = []
    errors: list[str] = []
    registration = _registration(events, QWidget())
    dependencies = HostDependencies(
        path_resolver=lambda _environment: StartupPaths(paths, None),
        lock_factory=lambda _path: _Lock(events, "lock"),
        installation_guard_factory=lambda: _Lock(events, "guard"),
        directory_ensurer=lambda paths: events.append("directories"),
        logging_configurator=lambda **_kwargs: events.append("logging"),
        application_factory=lambda: qapp,
        application_selector=lambda applications, *, last_application=None: "not-registered",
        startup_error_reporter=lambda message, **_kwargs: errors.append(message),
    )

    assert run_host((registration,), paths, dependencies=dependencies) == 1
    assert events == [
        "lock.acquire",
        "guard.acquire",
        "directories",
        "logging",
        "application.initialize",
        "lock.release",
        "guard.release",
    ]
    assert errors and "not-registered" in errors[0]


def test_restart_notice_shows_selection_without_opening_an_application(
    tmp_path: Path,
    qapp: QApplication,
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    events: list[str] = []
    hosts: list[ApplicationHostWindow] = []
    notice = RestartNotice(
        ready_path=paths.data_dir / ".meter-reading-restart-test" / "ready",
        token="a" * 32,
        backup_path=paths.backup_root / "automatic-test.zip",
        log_dir=paths.log_dir,
    )
    registration = _registration(events, QWidget())

    def create_host(
        applications: Sequence[ApplicationChoice],
        *,
        opener: Callable[[str], QWidget],
        on_selected: Callable[[str], None],
        on_error: Callable[[Exception], None],
        can_leave: Callable[[str, QWidget], bool],
        last_application: str | None = None,
    ) -> ApplicationHostWindow:
        host = ApplicationHostWindow(
            applications,
            opener=opener,
            on_selected=on_selected,
            on_error=on_error,
            can_leave=can_leave,
            last_application=last_application,
        )
        hosts.append(host)
        return host

    def run_loop(_application: QApplication) -> int:
        assert hosts and hosts[0].current_application is None
        assert hosts[0].selection.isVisible()
        loop = QEventLoop()
        QTimer.singleShot(0, loop.quit)
        return loop.exec()

    def announce(ready_notice: RestartNotice) -> None:
        assert ready_notice is notice
        assert hosts[0].current_application is None
        assert hosts[0].isVisible()
        events.append("ready")

    result = run_host(
        (registration,),
        paths,
        dependencies=HostDependencies(
            path_resolver=lambda _environment: StartupPaths(paths, None),
            lock_factory=lambda _path: _Lock(events, "lock"),
            installation_guard_factory=lambda: _Lock(events, "guard"),
            directory_ensurer=lambda paths: None,
            logging_configurator=lambda **_kwargs: None,
            application_factory=lambda: qapp,
            application_selector=lambda *_args, **_kwargs: pytest.fail(
                "再起動後にアプリを自動選択しました。"
            ),
            event_loop_runner=run_loop,
            application_window_factory=create_host,
            restart_notice_reader=lambda _environment, _data_dir: notice,
            restart_ready_notifier=announce,
        ),
    )

    assert result == 0
    assert events.count("ready") == 1
    assert hosts[0].current_application is None


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        ("unchanged", "現行 DB は変更されていません。"),
        ("rolled_back", "現行 DB を操作前の状態へ戻しました。"),
        ("recovery_pending", "復旧が完了していません。"),
    ],
)
def test_restore_failure_notice_includes_database_state_and_safety_path(
    monkeypatch: pytest.MonkeyPatch,
    state: RestoreDatabaseState,
    expected: str,
) -> None:
    messages: list[str] = []
    backup_path = Path("safety/automatic.zip")
    monkeypatch.setattr(
        QMessageBox,
        "critical",
        lambda _parent, _title, message: messages.append(message),
    )

    _show_restore_failure(
        BundleRestoreFailure("復元処理の失敗", state=state, backup_path=backup_path),
        state,
        backup_path,
    )

    assert len(messages) == 1
    assert expected in messages[0]
    assert str(backup_path) in messages[0]


def test_restart_notice_explains_when_only_safety_snapshot_is_available(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    restart_directory = tmp_path / ".meter-reading-restart-test"
    restart_directory.mkdir()
    notice = RestartNotice(
        ready_path=restart_directory / "ready",
        token="b" * 32,
        backup_path=tmp_path / "safety" / ("c" * 32),
        log_dir=tmp_path / "logs",
    )
    messages: list[str] = []
    monkeypatch.setattr(
        QMessageBox,
        "information",
        lambda _parent, _title, message: messages.append(message),
    )

    announce_restart_ready(notice)

    assert notice.ready_path.read_text(encoding="ascii") == notice.token
    assert len(messages) == 1
    assert "自動保全 ZIP は作成されず" in messages[0]
    assert str(notice.backup_path) in messages[0]


def test_restart_notice_reports_legacy_restore_details(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    restart_directory = tmp_path / ".meter-reading-restart-test"
    restart_directory.mkdir()
    notice = RestartNotice(
        ready_path=restart_directory / "ready",
        token="d" * 32,
        backup_path=tmp_path / "automatic.zip",
        log_dir=tmp_path / "logs",
        series_choice="separate",
        added_staff_count=3,
    )
    messages: list[str] = []
    monkeypatch.setattr(
        QMessageBox,
        "information",
        lambda _parent, _title, message: messages.append(message),
    )

    announce_restart_ready(notice)

    assert len(messages) == 1
    assert "系統の扱い: 別系統" in messages[0]
    assert "追加した担当者: 3 名" in messages[0]
    assert str(notice.backup_path) in messages[0]


def test_event_loop_failure_during_restore_uses_host_restore_reporter(
    tmp_path: Path,
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    events: list[str] = []
    restore_callbacks: list[Callable[[], None]] = []
    failures: list[tuple[str, Path | None, str]] = []
    session = BackupRestoreSession(
        preview=BundleRestorePreview(
            kind="user",
            created_at="2026-12-01 00:00:00",
            app_version="0.3.0",
            databases=(),
            replacement_database_ids=("common",),
            preserved_database_ids=(),
            will_create_automatic_backup=False,
            archive_sha256="0" * 64,
        ),
        operation_id="d" * 32,
        _discard=lambda: events.append("preview.discard"),
        _restore=lambda: pytest.fail("イベントループ異常後に復元を実行しました。"),
    )
    service = BackupRestoreService(
        paths,
        {},
        skip_automatic_backup=lambda _snapshots: False,
        create_backup=lambda *_args: None,
        prepare_restore=lambda *_args: session,
        app_version="0.3.0",
    )
    registration = _registration(events, QWidget())
    create_runtime = registration.create_runtime

    def create_runtime_with_restore_callback(
        runtime_paths: AppPaths,
        legacy_path: Path | None,
        *,
        open_common_settings: Callable[[], None],
        open_backup_restore: Callable[[], None],
    ) -> ApplicationRuntime:
        del open_common_settings
        restore_callbacks.append(open_backup_restore)
        return create_runtime(
            runtime_paths,
            legacy_path,
            open_common_settings=lambda: None,
            open_backup_restore=open_backup_restore,
        )

    registration = replace(registration, create_runtime=create_runtime_with_restore_callback)

    def execute_dialog(dialog: BackupRestoreDialog) -> int:
        dialog._request_restore(session)
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(BackupRestoreDialog, "exec", execute_dialog)

    def run_loop(application: QApplication) -> int:
        loop = QEventLoop()
        monkeypatch.setattr(application, "quit", loop.quit)
        QTimer.singleShot(0, restore_callbacks[0])
        loop.exec()
        raise RuntimeError("event-loop-failure")

    result = run_host(
        (registration,),
        paths,
        dependencies=HostDependencies(
            path_resolver=lambda _environment: StartupPaths(paths, None),
            lock_factory=lambda _path: _Lock(events, "lock"),
            installation_guard_factory=lambda: _Lock(events, "guard"),
            directory_ensurer=lambda paths: None,
            logging_configurator=lambda **_kwargs: None,
            application_factory=lambda: qapp,
            application_selector=lambda applications, *, last_application=None: "example",
            event_loop_runner=run_loop,
            backup_restore_service_factory=lambda *_args, **_kwargs: service,
            restore_error_reporter=lambda error, state, backup: failures.append(
                (state, backup, str(error))
            ),
        ),
    )

    assert result == 1
    assert failures == [("unchanged", None, "event-loop-failure")]
    assert events.count("preview.discard") == 1


def test_legacy_restore_restarts_with_series_and_staff_summary(
    tmp_path: Path,
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    events: list[str] = []
    restore_callbacks: list[Callable[[], None]] = []
    restart_arguments: list[tuple[Path | None, dict[str, object]]] = []
    page = QWidget()
    registration = _registration(events, page)
    original_create_runtime = registration.create_runtime

    def create_runtime(
        runtime_paths: AppPaths,
        legacy_path: Path | None,
        *,
        open_common_settings: Callable[[], None],
        open_backup_restore: Callable[[], None],
    ) -> ApplicationRuntime:
        restore_callbacks.append(open_backup_restore)
        return original_create_runtime(
            runtime_paths,
            legacy_path,
            open_common_settings=open_common_settings,
            open_backup_restore=open_backup_restore,
        )

    registration = replace(registration, create_runtime=create_runtime)
    plan = LegacyRestorePlan(
        series_choice="separate",
        source_series_id="00000000-0000-4000-8000-000000000001",
        staff_matches=(),
        staff_id_map=(),
        mapping_additions=(),
        staff_to_add=(),
        timezone="Asia/Tokyo",
        timezone_changed=False,
        replacement_database_ids=("meter-reading",),
    )
    session = LegacyRestoreSession(
        preview=LegacyRestorePreview(
            source_schema_version=6,
            source_sha256="a" * 64,
            source_timezone="Asia/Tokyo",
            source_record_counts=(),
            plan=plan,
            will_create_automatic_backup=False,
        ),
        operation_id="e" * 32,
        _discard=lambda: None,
        _restore=lambda: LegacyRestoreResult(
            automatic_backup_path=None,
            retained_safety_path=None,
            series_choice="separate",
            added_staff_count=2,
        ),
    )
    service = BackupRestoreService(
        paths,
        {},
        skip_automatic_backup=lambda _snapshots: False,
        create_backup=lambda *_args: None,
        prepare_restore=lambda *_args: pytest.fail("ZIP 復元は実行しません。"),
        app_version="0.3.0",
    )

    def request_legacy_restore(dialog: BackupRestoreDialog) -> int:
        dialog._request_restore(session)
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(BackupRestoreDialog, "exec", request_legacy_restore)

    def run_loop(application: QApplication) -> int:
        loop = QEventLoop()
        monkeypatch.setattr(application, "quit", loop.quit)
        QTimer.singleShot(0, restore_callbacks[0])
        return loop.exec()

    def restart_runner(_paths: AppPaths, backup: Path | None, **kwargs: object) -> None:
        restart_arguments.append((backup, kwargs))

    result = run_host(
        (registration,),
        paths,
        dependencies=HostDependencies(
            path_resolver=lambda _environment: StartupPaths(paths, None),
            lock_factory=lambda _path: _Lock(events, "lock"),
            installation_guard_factory=lambda: _Lock(events, "guard"),
            directory_ensurer=lambda paths: None,
            logging_configurator=lambda **_kwargs: None,
            application_factory=lambda: qapp,
            application_selector=lambda applications, *, last_application=None: "example",
            event_loop_runner=run_loop,
            restart_runner=restart_runner,
            backup_restore_service_factory=lambda *_args, **_kwargs: service,
        ),
    )

    assert result == 0
    assert len(restart_arguments) == 1
    backup_path, restart_kwargs = restart_arguments[0]
    assert backup_path is None
    assert restart_kwargs == {
        "launcher": None,
        "timeout": 30.0,
        "series_choice": "separate",
        "added_staff_count": 2,
    }


def test_common_bundle_restore_closes_runtime_before_apply_and_restarts(
    tmp_path: Path,
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    paths.data_dir.mkdir()
    paths.backup_root.mkdir()
    paths.common_db_path.parent.mkdir()
    with closing(open_database(paths.common_db_path)) as current, transaction(current):
        SQLiteSettingsRepository(current).set_timezone("Asia/Tokyo")

    source_db = tmp_path / "source-common.db"
    source_db.parent.mkdir(exist_ok=True)
    with closing(open_database(source_db)) as source, transaction(source):
        SQLiteSettingsRepository(source).set_timezone("America/New_York")
    bundle_path = tmp_path / "source.zip"
    create_backup_bundle(
        bundle_path,
        {"common": common_backup_database(source_db)},
        kind="user",
        app_version="0.3.0",
        now=lambda: datetime(2026, 12, 1, tzinfo=UTC),
    )

    events: list[str] = []
    restarted_with: list[Path | None] = []
    restore_callbacks: list[Callable[[], None]] = []
    page = QWidget()

    class Runtime:
        def open_screen(self) -> QWidget:
            return page

        def can_leave(self, page: object) -> bool:
            del page
            return True

        def shutdown(self) -> None:
            events.append("runtime.shutdown")
            page.close()

    runtime = Runtime()

    def create_runtime(
        _paths: AppPaths,
        _legacy: Path | None,
        *,
        open_common_settings: Callable[[], None],
        open_backup_restore: Callable[[], None],
    ) -> Runtime:
        del open_common_settings
        restore_callbacks.append(open_backup_restore)
        return runtime

    registration = ApplicationRegistration(
        application_id="example",
        display_name="例示",
        recovery_databases=lambda _root: {},
        backup_databases=lambda _root: {},
        create_runtime=create_runtime,
        initialize_application=lambda _paths, _application: None,
        screen_opener=lambda current_runtime: current_runtime.open_screen(),
        leave_confirmation=lambda current_runtime, current_page: current_runtime.can_leave(
            current_page
        ),
        shutdown=lambda runtime: runtime.shutdown(),
        has_business_date_dependencies=lambda _paths: False,
        reload_common_settings=lambda _runtime: None,
        prepare_common_settings=lambda _paths, _legacy: None,
        skip_automatic_backup=lambda _paths, _snapshots: False,
    )

    def drive_dialog(dialog: BackupRestoreDialog) -> int:
        dialog.source_edit.setText(str(bundle_path))
        dialog._inspect_source()
        monkeypatch.setattr(
            QMessageBox,
            "question",
            lambda *_args, **_kwargs: QMessageBox.StandardButton.Yes,
        )
        dialog._confirm_restore()
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(BackupRestoreDialog, "exec", drive_dialog)

    def run_loop(application: QApplication) -> int:
        loop = QEventLoop()
        monkeypatch.setattr(application, "quit", loop.quit)
        QTimer.singleShot(0, restore_callbacks[0])
        return loop.exec()

    def restart_runner(_paths: AppPaths, backup: Path | None, **_kwargs: object) -> None:
        events.append("restart")
        restarted_with.append(backup)

    result = run_host(
        (registration,),
        paths,
        dependencies=HostDependencies(
            path_resolver=lambda _environment: StartupPaths(paths, None),
            lock_factory=lambda _path: _Lock(events, "lock"),
            installation_guard_factory=lambda: _Lock(events, "guard"),
            directory_ensurer=lambda paths: None,
            logging_configurator=lambda **_kwargs: None,
            application_factory=lambda: qapp,
            application_selector=lambda applications, *, last_application=None: "example",
            event_loop_runner=run_loop,
            restart_runner=restart_runner,
            app_version="0.3.0",
            backup_restore_service_factory=create_backup_restore_service,
        ),
    )

    assert result == 0
    assert events.index("runtime.shutdown") < events.index("restart")
    assert restarted_with and restarted_with[0] is not None
    assert list(paths.backup_root.glob("automatic-*.zip"))
    with closing(open_database(paths.common_db_path)) as restored:
        assert SQLiteSettingsRepository(restored).get_timezone() == "America/New_York"


def test_abnormal_database_state_opens_restore_only_from_selection(
    tmp_path: Path,
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    paths.data_dir.mkdir(parents=True)
    (paths.data_dir / "example.db").touch()
    paths.shift_dir.mkdir()
    Path(f"{paths.shift_db_path}-wal").touch()
    events: list[str] = []
    registration = _registration(events, QWidget())
    base_recovery_databases = registration.recovery_databases
    registration = replace(
        registration,
        recovery_databases=lambda root: {
            **base_recovery_databases(root),
            "shift": RegisteredDatabase(paths.shift_db_path, lambda _path: None),
        },
    )

    def reject_database_state(_paths: AppPaths, _legacy: Path | None) -> None:
        raise StartupDatabaseError("検針 DB の片側欠損です。")

    registration = replace(registration, prepare_common_settings=reject_database_state)
    observed: list[str] = []

    def inspect_dialog(dialog: BackupRestoreDialog) -> int:
        assert not dialog.backup_button.isEnabled()
        assert dialog.inspect_button.isEnabled()
        assert dialog._restore_only_required_database_ids == frozenset(
            {"common", "example", "shift"}
        )
        observed.append(dialog.status_label.text())
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(BackupRestoreDialog, "exec", inspect_dialog)
    hosts: list[ApplicationHostWindow] = []

    def create_host(
        applications: Sequence[ApplicationChoice],
        *,
        opener: Callable[[str], QWidget],
        on_selected: Callable[[str], None],
        on_error: Callable[[Exception], None],
        can_leave: Callable[[str, QWidget], bool],
        last_application: str | None = None,
    ) -> ApplicationHostWindow:
        host = ApplicationHostWindow(
            applications,
            opener=opener,
            on_selected=on_selected,
            on_error=on_error,
            can_leave=can_leave,
            last_application=last_application,
        )
        hosts.append(host)
        return host

    def event_loop(_application: QApplication) -> int:
        hosts[0].selection.backup_restore_button.click()
        return 0

    result = run_host(
        (registration,),
        paths,
        dependencies=HostDependencies(
            path_resolver=lambda _environment: StartupPaths(paths, None),
            lock_factory=lambda _path: _Lock(events, "lock"),
            installation_guard_factory=lambda: _Lock(events, "guard"),
            directory_ensurer=lambda paths: None,
            logging_configurator=lambda **_kwargs: None,
            application_factory=lambda: qapp,
            application_window_factory=create_host,
            backup_restore_service_factory=create_backup_restore_service,
            event_loop_runner=event_loop,
        ),
    )

    assert result == 0
    assert observed
    assert not paths.common_db_path.exists()
