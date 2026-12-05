from __future__ import annotations

import logging
import os
import runpy
import shutil
import sqlite3
import subprocess
import sys
import zipfile
from collections.abc import Callable, Iterator, Mapping
from contextlib import ExitStack, closing
from functools import partial
from importlib.resources import files
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import QApplication, QMainWindow, QMessageBox

from building_manager_mini import entrypoint as common_entrypoint
from building_manager_mini.db.migrations import open_database as open_common_database
from building_manager_mini.db.recovery import mark_operation_applying, prepare_operation
from building_manager_mini.paths import (
    DATA_DIR_ENV,
    LEGACY_DATA_DIR_ENV,
    AppPaths,
    StartupPaths,
    ensure_dirs,
    resolve_paths,
)
from building_manager_mini.settings import load_ui_settings
from building_manager_mini.startup import register_recovery_databases
from building_manager_mini.ui.application_host import ApplicationHostWindow
from meter_reading_mini import app as app_module
from meter_reading_mini.core.errors import MigrationError, ValidationError
from meter_reading_mini.core.timeutil import local_timestamp_for_filename
from meter_reading_mini.db import migrations
from meter_reading_mini.db.backup import copy_database
from meter_reading_mini.db.connection import connect, connect_readonly, transaction
from meter_reading_mini.db.migrations import SCHEMA_VERSION, create_schema, open_database
from meter_reading_mini.runtime import MeterRuntimeDependencies, read_meter_series_id
from meter_reading_mini.ui.display_settings import DisplaySettings
from tests.meter_reading_mini.app_host_helpers import run_meter_host


class FakeLock:
    def __init__(self, events: list[str], acquired: bool = True) -> None:
        self.events = events
        self.acquired = acquired

    def try_acquire(self, timeout_ms: int = 100) -> bool:
        self.events.append("lock.acquire")
        return self.acquired

    def release(self) -> None:
        self.events.append("lock.release")


@pytest.fixture
def restore_root_handlers() -> Iterator[None]:
    root_logger = logging.getLogger()
    original_handlers = root_logger.handlers[:]
    for handler in original_handlers:
        root_logger.removeHandler(handler)

    try:
        yield
    finally:
        for handler in root_logger.handlers[:]:
            root_logger.removeHandler(handler)
            if handler not in original_handlers:
                handler.close()
        for handler in original_handlers:
            if handler not in root_logger.handlers:
                root_logger.addHandler(handler)


@pytest.fixture(autouse=True)
def choose_meter_reading_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        app_module,
        "run_app",
        partial(
            run_meter_host,
            application_selector=lambda applications, *, last_application=None: "meter-reading",
        ),
    )


def _tracked_database(events: list[str]) -> sqlite3.Connection:
    class Connection(sqlite3.Connection):
        def close(self) -> None:
            events.append("db.close")
            super().close()

    return sqlite3.connect(":memory:", factory=Connection)


def _write_meter_marker(connection: sqlite3.Connection, value: str) -> None:
    connection.execute(
        "INSERT INTO meter_app_settings (setting_key, setting_value, updated_at) "
        "VALUES ('test.app.marker', ?, '2026-01-01 00:00:00') "
        "ON CONFLICT(setting_key) DO UPDATE SET setting_value = excluded.setting_value",
        (value,),
    )


def _create_meter_database(path: Path, version: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    schema_file = "schema.sql" if version == SCHEMA_VERSION else f"schema_v{version}.sql"
    schema = files("meter_reading_mini.db").joinpath(schema_file).read_text(encoding="utf-8")
    with closing(connect(path)) as connection:
        create_schema(connection, schema, version=version)


def _create_common_database(path: Path, *, source_application: str | None = None) -> str | None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(open_common_database(path)) as connection:
        if source_application is not None:
            staff_id = str(uuid4())
            source_database_id = str(uuid4())
            connection.execute("INSERT INTO staff VALUES (?, '旧担当者', 1, '')", (staff_id,))
            connection.execute(
                "INSERT INTO staff_legacy_id_map VALUES (?, ?, ?, ?)",
                (source_application, source_database_id, 42, staff_id),
            )
            return source_database_id
    return None


def test_pending_recovery_blocks_before_ui_and_database_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    paths.recovery_pending_path.parent.mkdir(parents=True)
    paths.recovery_pending_path.write_text("未完了", encoding="utf-8")
    events: list[str] = []
    messages: list[str] = []
    lock = FakeLock(events)

    def fail_ui() -> QApplication:
        raise AssertionError("中断記録がある場合は UI を作成しません")

    def fail_database(
        path: Path, backup_dir: Path, *, backup_timestamp: Callable[[], str]
    ) -> sqlite3.Connection:
        raise AssertionError("中断記録がある場合は DB を開きません")

    monkeypatch.setattr(
        app_module,
        "_report_startup_error",
        lambda message, *, gui_message=None: messages.append(str(gui_message)),
    )
    result = run_meter_host(
        paths,
        lock_factory=lambda _path: lock,
        install_guard_factory=lambda: None,
        logging_configurator=lambda *, log_dir: events.append("logging"),
        application_factory=fail_ui,
        database_opener=fail_database,
    )

    assert result == app_module.STARTUP_FAILURE
    assert events == ["lock.acquire", "logging", "lock.release"]
    assert str(paths.recovery_pending_path) in messages[0]
    assert str(paths.safety_backup_root) in messages[0]
    assert paths.recovery_pending_path.read_text(encoding="utf-8") == "未完了"
    assert not paths.db_path.exists()


def test_pending_recovery_restores_database_before_startup(
    tmp_path: Path, qapp: QApplication
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    paths.db_path.parent.mkdir(parents=True)
    paths.common_db_path.parent.mkdir(parents=True)
    paths.backup_dir.mkdir(parents=True)
    with closing(open_common_database(paths.common_db_path)):
        pass
    connection = open_database(
        paths.db_path,
        paths.backup_dir,
        backup_timestamp=local_timestamp_for_filename,
    )
    _write_meter_marker(connection, "保全時点")
    connection.close()

    def create_backup(snapshots: Mapping[str, Path]) -> Path:
        backup_path = paths.backup_root / "automatic.zip"
        with zipfile.ZipFile(backup_path, "w") as archive:
            for database_id, snapshot_path in snapshots.items():
                archive.write(snapshot_path, f"{database_id}.db")
        return backup_path

    recovery_databases = register_recovery_databases(
        paths,
        {
            "meter-reading": app_module.RegisteredDatabase(
                paths.db_path, app_module._validate_meter_reading_database
            )
        },
    )
    prepare_operation(
        paths.recovery_pending_path,
        paths.safety_backup_root,
        recovery_databases,
        ["meter-reading", "common"],
        operation_id="a" * 32,
        operation_kind="restore_bundle",
        copy_database=copy_database,
        create_and_verify_backup=create_backup,
    )
    with closing(sqlite3.connect(paths.db_path, autocommit=True)) as changed:
        _write_meter_marker(changed, "変更後")

    result = run_meter_host(
        paths,
        application_selector=lambda applications, *, last_application=None: None,
        lock_factory=lambda _path: FakeLock([]),
        install_guard_factory=lambda: None,
        logging_configurator=lambda *, log_dir: None,
        event_loop_runner=lambda _application: 0,
    )

    assert result == app_module.STARTUP_SUCCESS
    with closing(connect_readonly(paths.db_path)) as restored:
        assert restored.execute(
            "SELECT setting_value FROM meter_app_settings WHERE setting_key = 'test.app.marker'"
        ).fetchone() == ("保全時点",)
    assert not paths.recovery_pending_path.exists()
    assert (paths.backup_root / "automatic.zip").exists()


def test_run_app_initializes_in_order_and_reuses_existing_qapplication(
    tmp_path: Path, qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    events: list[str] = []
    connection = _tracked_database(events)
    factory_calls: list[bool] = []
    original_excepthook = sys.excepthook
    register_excepthook = app_module.register_excepthook

    class TrackedWindow(QMainWindow):
        def show(self) -> None:
            events.append("window.show")
            super().show()

        def closeEvent(self, event: QCloseEvent) -> None:
            events.append("window.close")
            super().closeEvent(event)

    def install_hook(resources: ExitStack, path: Path) -> None:
        events.append("hook.install")
        assert path == paths.log_path
        register_excepthook(resources, path)

    def recover_pending(
        pending_path: Path,
        safety_root: Path,
        databases: dict[str, app_module.RegisteredDatabase],
        *,
        validate_set: Callable[[], None],
    ) -> bool:
        events.append("recovery")
        assert pending_path == paths.recovery_pending_path
        assert safety_root == paths.safety_backup_root
        assert set(databases) == {"common", "meter-reading"}
        validate_set()
        return False

    def make_window(context: app_module.AppContext) -> QMainWindow:
        events.append("window.create")
        assert sys.excepthook is not original_excepthook
        return TrackedWindow()

    def run_loop(application: QApplication) -> int:
        events.append("loop")
        assert application is qapp
        assert not application.windowIcon().isNull()
        assert connection.execute("SELECT 1").fetchone() == (1,)
        assert "lock.release" not in events
        assert "db.close" not in events
        return 0

    def ensure_dirs(actual_paths: AppPaths) -> None:
        events.append("directories")
        assert actual_paths is paths

    def open_database(
        path: Path, backup_dir: Path, *, backup_timestamp: Callable[[], str]
    ) -> sqlite3.Connection:
        events.append("db.open")
        assert path == paths.db_path
        assert backup_dir == paths.backup_dir
        assert backup_timestamp is local_timestamp_for_filename
        return connection

    monkeypatch.setattr(app_module, "ensure_dirs", ensure_dirs)
    monkeypatch.setattr(app_module, "recover_pending", recover_pending)
    monkeypatch.setattr(app_module, "register_excepthook", install_hook)
    monkeypatch.setattr(
        app_module,
        "load_display_settings",
        lambda path: events.append("settings.load") or DisplaySettings(),
    )
    monkeypatch.setattr(
        app_module, "apply_display_settings", lambda settings: events.append("settings.apply")
    )

    result = run_meter_host(
        paths,
        application_factory=lambda: factory_calls.append(True) or qapp,
        database_opener=open_database,
        lock_factory=lambda path: events.append("lock.create") or FakeLock(events),
        logging_configurator=lambda *, log_dir: events.append("logging"),
        startup_preparer=lambda conn: events.append("startup.prepare"),
        main_window_factory=make_window,
        event_loop_runner=run_loop,
    )

    assert result == app_module.STARTUP_SUCCESS
    assert sys.excepthook is original_excepthook
    assert factory_calls == []
    assert QApplication.instance() is qapp
    assert events == [
        "lock.create",
        "lock.acquire",
        "directories",
        "logging",
        "recovery",
        "hook.install",
        "settings.load",
        "settings.apply",
        "recovery",
        "db.open",
        "startup.prepare",
        "window.create",
        "window.show",
        "loop",
        "window.close",
        "db.close",
        "lock.release",
    ]
    with pytest.raises(sqlite3.ProgrammingError):
        connection.execute("SELECT 1")


def test_selector_defers_database_and_reuses_prepared_application(
    tmp_path: Path, qapp: QApplication
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    events: list[str] = []

    def run_loop(application: QApplication) -> int:
        host = next(
            widget
            for widget in application.topLevelWidgets()
            if isinstance(widget, ApplicationHostWindow) and widget.isVisible()
        )
        assert host.selection.isVisible()
        assert host.current_application is None
        assert not paths.db_path.exists()
        assert events == ["lock.acquire", "logging"]

        assert host.open_application(app_module.METER_READING_APPLICATION_ID)
        first_page = host.current_page
        assert first_page is not None
        assert paths.db_path.is_file()
        assert events == ["lock.acquire", "logging", "database.open", "startup.prepare"]

        host.return_to_selection()
        assert host.selection.isVisible()
        assert host.open_application(app_module.METER_READING_APPLICATION_ID)
        assert host.current_page is first_page
        assert events == ["lock.acquire", "logging", "database.open", "startup.prepare"]
        return app_module.STARTUP_SUCCESS

    def open_db(
        path: Path, backup_dir: Path, *, backup_timestamp: Callable[[], str]
    ) -> sqlite3.Connection:
        events.append("database.open")
        return open_database(path, backup_dir, backup_timestamp=backup_timestamp)

    result = run_meter_host(
        paths,
        database_opener=open_db,
        lock_factory=lambda path: FakeLock(events),
        logging_configurator=lambda **kwargs: events.append("logging"),
        startup_preparer=lambda conn: (
            events.append("startup.prepare")
            or app_module.create_app_context(conn).startup_preparation.prepare()
        ),
        startup_error_notifier=lambda error: pytest.fail(str(error)),
        application_selector=None,
        event_loop_runner=run_loop,
    )

    assert result == app_module.STARTUP_SUCCESS
    assert load_ui_settings(paths.ui_settings_path).last_application == (
        app_module.METER_READING_APPLICATION_ID
    )


def test_failed_application_preparation_releases_only_its_resources_and_can_retry(
    tmp_path: Path, qapp: QApplication
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    connections: list[sqlite3.Connection] = []
    connection_closed: list[bool] = []
    windows: list[QMainWindow] = []
    failures: list[str] = []
    preparation_calls = 0

    class TrackedConnection(sqlite3.Connection):
        def close(self) -> None:
            for index, connection in enumerate(connections):
                if connection is self:
                    connection_closed[index] = True
                    break
            super().close()

    def open_db(
        path: Path, backup_dir: Path, *, backup_timestamp: Callable[[], str]
    ) -> sqlite3.Connection:
        connection = sqlite3.connect(":memory:", factory=TrackedConnection)
        connections.append(connection)
        connection_closed.append(False)
        return connection

    def prepare(conn: sqlite3.Connection) -> None:
        nonlocal preparation_calls
        preparation_calls += 1
        if preparation_calls == 1:
            raise RuntimeError("起動時準備に失敗")

    def run_loop(application: QApplication) -> int:
        host = next(
            widget
            for widget in application.topLevelWidgets()
            if isinstance(widget, ApplicationHostWindow) and widget.isVisible()
        )
        assert not host.open_application(app_module.METER_READING_APPLICATION_ID)
        assert host.current_application is None
        assert connection_closed[0]
        assert failures == ["起動時準備に失敗"]

        assert host.open_application(app_module.METER_READING_APPLICATION_ID)
        assert host.current_application == app_module.METER_READING_APPLICATION_ID
        assert len(windows) == 1
        assert (
            len(
                [
                    widget
                    for widget in application.topLevelWidgets()
                    if isinstance(widget, QMainWindow) and widget.isVisible()
                ]
            )
            == 1
        )
        return app_module.STARTUP_SUCCESS

    result = run_meter_host(
        paths,
        database_opener=open_db,
        lock_factory=lambda path: FakeLock([]),
        logging_configurator=lambda **kwargs: None,
        startup_preparer=prepare,
        startup_error_notifier=lambda error: failures.append(str(error)),
        main_window_factory=lambda context: windows.append(QMainWindow()) or windows[-1],
        application_selector=None,
        event_loop_runner=run_loop,
    )

    assert result == app_module.STARTUP_SUCCESS
    assert preparation_calls == 2
    assert connection_closed[1]


def test_run_app_lock_contention_stops_before_logging_database_and_ui(
    tmp_path: Path,
    qapp: QApplication,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    events: list[str] = []

    monkeypatch.setattr(
        app_module, "ensure_dirs", lambda actual_paths: events.append("directories")
    )
    result = run_meter_host(
        paths,
        application_factory=lambda: events.append("application") or qapp,
        database_opener=lambda path, backup_dir, *, backup_timestamp: (
            events.append("database") or sqlite3.connect(":memory:")
        ),
        lock_factory=lambda path: FakeLock(events, acquired=False),
        logging_configurator=lambda **kwargs: events.append("logging"),
    )

    assert result == app_module.STARTUP_LOCKED
    assert events == ["lock.acquire"]
    assert capsys.readouterr().err == "アプリケーションは既に起動しています。\n"


def test_install_guard_contention_stops_before_logging_and_releases_data_lock(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    events: list[str] = []

    class BusyGuard:
        def try_acquire(self) -> bool:
            events.append("guard.acquire")
            return False

        def release(self) -> None:
            pytest.fail("取得できなかったガードを解放しました")

    result = run_meter_host(
        paths,
        lock_factory=lambda path: FakeLock(events),
        install_guard_factory=BusyGuard,
        logging_configurator=lambda **kwargs: events.append("logging"),
    )

    assert result == app_module.STARTUP_LOCKED
    assert events == ["lock.acquire", "guard.acquire", "lock.release"]
    assert "更新または削除が進行中" in capsys.readouterr().err
    assert not paths.db_path.exists()


def test_install_guard_failure_notifies_and_releases_data_lock(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    events: list[str] = []

    class BrokenGuard:
        def try_acquire(self) -> bool:
            raise app_module.InstallationGuardError("ガードの保存先を確認してください。")

        def release(self) -> None:
            pytest.fail("取得できなかったガードを解放しました")

    result = run_meter_host(
        paths,
        lock_factory=lambda path: FakeLock(events),
        install_guard_factory=BrokenGuard,
    )

    assert result == app_module.STARTUP_FAILURE
    assert events == ["lock.acquire", "lock.release"]
    assert "ガードの保存先を確認" in capsys.readouterr().err
    assert not paths.db_path.exists()


def test_windowed_startup_reports_lock_contention_without_stderr(
    tmp_path: Path, qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    messages: list[tuple[str, str]] = []
    monkeypatch.setattr(sys, "stderr", None)
    monkeypatch.setattr(
        QMessageBox,
        "critical",
        lambda parent, title, text: messages.append((title, text)) or QMessageBox.StandardButton.Ok,
    )

    result = run_meter_host(paths, lock_factory=lambda path: FakeLock([], acquired=False))

    assert result == app_module.STARTUP_LOCKED
    assert messages == [
        ("アプリケーションを起動できません", "アプリケーションは既に起動しています。")
    ]
    assert not paths.db_path.exists()


def test_windowed_startup_creates_an_application_for_early_errors(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    messages: list[tuple[str, str]] = []
    monkeypatch.setattr(sys, "stderr", None)
    monkeypatch.setattr(QApplication, "instance", lambda: None)
    monkeypatch.setattr(app_module, "_create_qapplication", lambda: qapp)
    monkeypatch.setattr(
        QMessageBox,
        "critical",
        lambda parent, title, text: messages.append((title, text)) or QMessageBox.StandardButton.Ok,
    )

    app_module._report_startup_error("起動に失敗しました。")

    assert messages == [("アプリケーションを起動できません", "起動に失敗しました。")]


def test_windowed_startup_reports_database_failure_without_stderr(
    tmp_path: Path,
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    messages: list[tuple[str, str]] = []
    monkeypatch.setattr(sys, "stderr", None)
    monkeypatch.setattr(
        QMessageBox,
        "critical",
        lambda parent, title, text: messages.append((title, text)) or QMessageBox.StandardButton.Ok,
    )

    def fail_open(*args: object, **kwargs: object) -> sqlite3.Connection:
        raise OSError("DB を開けません")

    result = run_meter_host(
        paths,
        lock_factory=lambda path: FakeLock([]),
        logging_configurator=lambda **kwargs: None,
        database_opener=fail_open,
    )

    assert result == app_module.STARTUP_FAILURE
    assert len(messages) == 1
    assert messages[0][0] == "エラー"
    assert messages[0][1].startswith(
        "予期しないエラーが発生しました。詳細はログを確認してください。"
    )
    assert "DB を開けません" in caplog.text


def test_windowed_startup_reports_domain_failure_without_stderr(
    tmp_path: Path, qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    messages: list[tuple[str, str]] = []
    monkeypatch.setattr(sys, "stderr", None)
    monkeypatch.setattr(
        QMessageBox,
        "critical",
        lambda parent, title, text: messages.append((title, text)) or QMessageBox.StandardButton.Ok,
    )
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        lambda parent, title, text: messages.append((title, text)) or QMessageBox.StandardButton.Ok,
    )

    def fail_open(*args: object, **kwargs: object) -> sqlite3.Connection:
        raise ValidationError("復元候補が不正です")

    result = run_meter_host(
        paths,
        lock_factory=lambda path: FakeLock([]),
        logging_configurator=lambda **kwargs: None,
        database_opener=fail_open,
    )

    assert result == app_module.STARTUP_FAILURE
    assert messages == [("入力内容を確認してください", "復元候補が不正です")]


def test_windowed_startup_reports_failure_before_logging_without_stderr(
    tmp_path: Path, qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    messages: list[tuple[str, str]] = []
    monkeypatch.setattr(sys, "stderr", None)
    monkeypatch.setattr(
        QMessageBox,
        "critical",
        lambda parent, title, text: messages.append((title, text)) or QMessageBox.StandardButton.Ok,
    )

    def fail_logging(*, log_dir: Path) -> None:
        raise OSError("ログを作成できません")

    result = run_meter_host(
        paths,
        lock_factory=lambda path: FakeLock([]),
        logging_configurator=fail_logging,
    )

    assert result == app_module.STARTUP_FAILURE
    assert messages == [
        (
            "アプリケーションを起動できません",
            "アプリケーションの起動に失敗しました。保存先と実行環境を確認してください。",
        )
    ]


@pytest.mark.parametrize(
    ("failure", "message"),
    [
        (
            ValidationError("表示設定が不正です"),
            "アプリケーションの起動に失敗しました: 表示設定が不正です",
        ),
        (
            RuntimeError("内部エラー"),
            "予期しないエラーが発生しました。詳細はログを確認してください。",
        ),
    ],
)
def test_windowed_startup_reports_failure_before_ui_without_stderr(
    tmp_path: Path,
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
    failure: Exception,
    message: str,
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    messages: list[tuple[str, str]] = []
    monkeypatch.setattr(sys, "stderr", None)
    monkeypatch.setattr(QApplication, "instance", lambda: None)
    monkeypatch.setattr(app_module, "_create_qapplication", lambda: qapp)
    monkeypatch.setattr(
        QMessageBox,
        "critical",
        lambda parent, title, text: messages.append((title, text)) or QMessageBox.StandardButton.Ok,
    )

    def fail_ui(*args: object, **kwargs: object) -> QApplication:
        raise failure

    monkeypatch.setattr(app_module, "_initialize_ui", fail_ui)
    result = run_meter_host(
        paths,
        lock_factory=lambda path: FakeLock([]),
        logging_configurator=lambda **kwargs: None,
        database_opener=lambda *args, **kwargs: sqlite3.connect(":memory:"),
    )

    assert result == app_module.STARTUP_FAILURE
    assert messages == [("アプリケーションを起動できません", message)]


def test_run_app_reports_database_open_failure_and_releases_lock(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    events: list[str] = []

    def fail_open(
        path: Path, backup_dir: Path, *, backup_timestamp: Callable[[], str]
    ) -> sqlite3.Connection:
        raise OSError("DB を開けません")

    with caplog.at_level(logging.ERROR):
        result = run_meter_host(
            paths,
            database_opener=fail_open,
            lock_factory=lambda path: FakeLock(events),
            logging_configurator=lambda **kwargs: None,
            startup_error_notifier=lambda error: events.append(str(error)),
        )

    assert result == app_module.STARTUP_FAILURE
    assert events == ["lock.acquire", "DB を開けません", "lock.release"]
    assert "DB を開けません" in caplog.text
    assert capsys.readouterr().err == ""


def test_run_app_closes_database_before_releasing_lock_on_ui_failure(
    tmp_path: Path,
    qapp: QApplication,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    events: list[str] = []
    connection = _tracked_database(events)
    monkeypatch.setattr(app_module, "ensure_dirs", lambda actual_paths: None)
    monkeypatch.setattr(app_module, "load_display_settings", lambda path: DisplaySettings())
    monkeypatch.setattr(app_module, "apply_display_settings", lambda settings: None)

    def fail_window(context: app_module.AppContext) -> QMainWindow:
        raise RuntimeError("UI failed")

    with caplog.at_level(logging.ERROR):
        result = run_meter_host(
            paths,
            database_opener=lambda *args, **kwargs: connection,
            lock_factory=lambda path: FakeLock(events),
            logging_configurator=lambda **kwargs: None,
            startup_preparer=lambda conn: None,
            startup_error_notifier=lambda error: events.append("startup.error"),
            main_window_factory=fail_window,
        )

    assert result == app_module.STARTUP_FAILURE
    assert events == ["lock.acquire", "db.close", "startup.error", "lock.release"]
    assert "アプリケーションを開けませんでした" in caplog.text
    with pytest.raises(sqlite3.ProgrammingError):
        connection.execute("SELECT 1")


def test_run_app_startup_failure_notifies_after_rollback(
    tmp_path: Path,
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    events: list[str] = []
    connection = _tracked_database(events)
    connection.execute("CREATE TABLE startup_probe (value TEXT NOT NULL)")
    monkeypatch.setattr(app_module, "ensure_dirs", lambda actual_paths: None)
    monkeypatch.setattr(app_module, "load_display_settings", lambda path: DisplaySettings())
    monkeypatch.setattr(app_module, "apply_display_settings", lambda settings: None)

    def fail_startup(conn: sqlite3.Connection) -> None:
        try:
            with transaction(conn):
                conn.execute("INSERT INTO startup_probe VALUES ('partial')")
                raise RuntimeError("startup failed")
        except RuntimeError:
            rollback_counts.append(conn.execute("SELECT COUNT(*) FROM startup_probe").fetchone()[0])
            raise

    rollback_counts: list[int] = []

    def notify_startup_error(error: BaseException) -> None:
        events.append("startup.error")

    result = run_meter_host(
        paths,
        database_opener=lambda *args, **kwargs: connection,
        lock_factory=lambda path: FakeLock(events),
        logging_configurator=lambda **kwargs: None,
        startup_preparer=fail_startup,
        startup_error_notifier=notify_startup_error,
        main_window_factory=lambda context: pytest.fail("起動失敗時に画面を作成しました"),
        event_loop_runner=lambda application: pytest.fail("起動失敗時にループを実行しました"),
    )

    assert result == app_module.STARTUP_FAILURE
    assert events == ["lock.acquire", "db.close", "startup.error", "lock.release"]
    assert rollback_counts == [0]


def test_run_app_migrates_database_and_writes_log_to_app_paths(
    tmp_path: Path,
    qapp: QApplication,
    restore_root_handlers: None,
) -> None:
    data_dir = tmp_path / "configured-data"
    paths = resolve_paths({DATA_DIR_ENV: str(data_dir)})

    result = run_meter_host(paths, event_loop_runner=lambda application: 0)

    assert result == app_module.STARTUP_SUCCESS
    assert paths.db_path.is_file()
    assert paths.log_path == data_dir / "logs" / "app.log"
    assert paths.log_path.is_file()
    with closing(sqlite3.connect(paths.db_path)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)


def test_run_app_migrates_v8_with_automatic_bundle(
    tmp_path: Path, qapp: QApplication, restore_root_handlers: None
) -> None:
    paths = resolve_paths({DATA_DIR_ENV: str(tmp_path / "configured-data")})
    _create_common_database(paths.common_db_path)
    _create_meter_database(paths.db_path, 8)
    errors: list[BaseException] = []
    result = run_meter_host(
        paths,
        event_loop_runner=lambda application: 0,
        startup_error_notifier=errors.append,
    )
    assert result == app_module.STARTUP_SUCCESS, errors
    with closing(sqlite3.connect(paths.db_path)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)
    assert read_meter_series_id(paths.db_path) is not None
    assert len(list(paths.backup_root.glob("automatic-*.zip"))) == 1
    assert not paths.recovery_pending_path.exists()


def test_legacy_environment_alone_stops_before_creating_paths_or_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    legacy_data = tmp_path / "old-data"
    monkeypatch.setenv(LEGACY_DATA_DIR_ENV, str(legacy_data))
    monkeypatch.delenv(DATA_DIR_ENV, raising=False)
    calls: list[str] = []

    result = run_meter_host(
        lock_factory=lambda path: calls.append("lock") or FakeLock([]),
        database_opener=lambda *args, **kwargs: (
            calls.append("database") or sqlite3.connect(":memory:")
        ),
    )

    assert result == app_module.STARTUP_FAILURE
    assert calls == []
    assert not legacy_data.exists()
    assert DATA_DIR_ENV in capsys.readouterr().err


def test_legacy_environment_error_is_explained_without_stderr(
    tmp_path: Path, qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(LEGACY_DATA_DIR_ENV, str(tmp_path / "old-data"))
    monkeypatch.delenv(DATA_DIR_ENV, raising=False)
    monkeypatch.setattr(sys, "stderr", None)
    messages: list[tuple[str, str]] = []
    monkeypatch.setattr(
        QMessageBox,
        "critical",
        lambda parent, title, text: messages.append((title, text)) or QMessageBox.StandardButton.Ok,
    )

    result = run_meter_host()

    assert result == app_module.STARTUP_FAILURE
    assert messages[0][1].startswith(f"{LEGACY_DATA_DIR_ENV} は廃止されました")


@pytest.mark.parametrize(
    ("source_application", "current_version", "legacy_version", "expected_detail"),
    [
        (None, SCHEMA_VERSION, None, "共通 DB がありません"),
        (None, 7, None, "共通 DB がありません"),
        ("other-app", None, 6, "旧単体復元"),
        ("other-app", 6, None, "共通 DB があるのに"),
        ("meter-reading", None, None, "担当者移行記録がありますが"),
        (None, None, 7, "旧保存先に移行済みの検針 DB"),
        (None, None, SCHEMA_VERSION, "旧保存先に移行済みの検針 DB"),
    ],
)
def test_meter_selection_rejects_states_without_touching_databases(
    tmp_path: Path,
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
    source_application: str | None,
    current_version: int | None,
    legacy_version: int | None,
    expected_detail: str,
) -> None:
    paths = AppPaths.from_root(tmp_path / "new")
    old_database_path = tmp_path / "old" / "meter_reading.db"
    if source_application is not None:
        _create_common_database(paths.common_db_path, source_application=source_application)
    if current_version is not None:
        _create_meter_database(paths.db_path, current_version)
    if legacy_version is not None:
        _create_meter_database(old_database_path, legacy_version)
    monkeypatch.setattr(
        app_module,
        "resolve_startup_paths",
        lambda env: StartupPaths(paths, old_database_path),
    )

    def database_files() -> dict[Path, tuple[bytes, int]]:
        return {
            path: (path.read_bytes(), path.stat().st_mtime_ns) for path in tmp_path.rglob("*.db*")
        }

    before = database_files()
    errors: list[str] = []
    result = run_meter_host(
        lock_factory=lambda _path: FakeLock([]),
        install_guard_factory=lambda: None,
        logging_configurator=lambda *, log_dir: None,
        database_opener=lambda *args, **kwargs: pytest.fail("拒否時に検針 DB を開きました"),
        startup_error_notifier=lambda error: errors.append(str(error)),
    )

    assert result == app_module.STARTUP_FAILURE
    assert len(errors) == 1 and expected_detail in errors[0]
    assert database_files() == before
    assert not (old_database_path.parent / "meter_reading.lock").exists()
    assert not paths.recovery_pending_path.exists()


def _create_v6_database_with_staff(path: Path) -> None:
    _create_meter_database(path, 6)
    with closing(connect(path)) as connection:
        connection.executemany(
            "INSERT INTO staff (id, name, is_active) VALUES (?, ?, ?)",
            [(1, "担当A", 1), (5, "無効担当", 0)],
        )


def _common_staff_state(
    paths: AppPaths,
) -> tuple[list[tuple[str, int]], list[tuple[str, int]]]:
    with closing(connect_readonly(paths.common_db_path)) as common:
        staff = common.execute(
            "SELECT display_name, is_active FROM staff ORDER BY display_name"
        ).fetchall()
        mapping = common.execute(
            "SELECT source_application, legacy_staff_id FROM staff_legacy_id_map ORDER BY 2"
        ).fetchall()
    return staff, mapping


@pytest.mark.parametrize("from_legacy_path", [False, True])
def test_meter_selection_migrates_unmigrated_database_once(
    tmp_path: Path, qapp: QApplication, monkeypatch: pytest.MonkeyPatch, from_legacy_path: bool
) -> None:
    paths = AppPaths.from_root(tmp_path / "new")
    old_database_path = tmp_path / "old" / "meter_reading.db"
    source = old_database_path if from_legacy_path else paths.db_path
    _create_v6_database_with_staff(source)
    monkeypatch.setattr(
        app_module,
        "resolve_startup_paths",
        lambda env: StartupPaths(paths, old_database_path),
    )
    source_files = {path: path.read_bytes() for path in source.parent.rglob("*") if path.is_file()}
    completed: list[tuple[Path | None, Path | None]] = []

    def run() -> int:
        return run_meter_host(
            lock_factory=lambda _path: FakeLock([]),
            install_guard_factory=lambda: None,
            logging_configurator=lambda *, log_dir: None,
            event_loop_runner=lambda _application: 0,
            startup_error_notifier=lambda error: pytest.fail(str(error)),
            migration_notifier=lambda legacy, backup: completed.append((legacy, backup)),
            legacy_lock_factory=lambda _path: FakeLock([]),
        )

    assert run() == app_module.STARTUP_SUCCESS

    expected_state = (
        [("担当A", 1), ("無効担当", 0)],
        [("meter-reading", 1), ("meter-reading", 5)],
    )
    assert _common_staff_state(paths) == expected_state
    with closing(connect_readonly(paths.db_path)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)
    if from_legacy_path:
        assert completed == [(old_database_path, None)]
        assert {
            path: path.read_bytes() for path in source.parent.rglob("*") if path.is_file()
        } == source_files
        assert not list(paths.backup_root.glob("initial-migration-*"))
    else:
        [(legacy_source, backup)] = completed
        assert legacy_source is None
        assert backup is not None and backup.parent == paths.backup_root
        assert backup.is_file()
    common_after_first_run = paths.common_db_path.read_bytes()
    # 汎用のアプリ DB 移行 (自動保全 ZIP) を経ず、初回移行だけで最新版になる
    assert not list(paths.backup_root.glob("automatic-*.zip"))

    assert run() == app_module.STARTUP_SUCCESS
    assert len(completed) == 1
    assert _common_staff_state(paths) == expected_state
    assert paths.common_db_path.read_bytes() == common_after_first_run
    assert not paths.recovery_pending_path.exists()


def test_meter_selection_stops_without_changes_when_legacy_copy_is_declined(
    tmp_path: Path, qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = AppPaths.from_root(tmp_path / "new")
    old_database_path = tmp_path / "old" / "meter_reading.db"
    _create_v6_database_with_staff(old_database_path)
    monkeypatch.setattr(
        app_module,
        "resolve_startup_paths",
        lambda env: StartupPaths(paths, old_database_path),
    )
    errors: list[str] = []

    result = run_meter_host(
        lock_factory=lambda _path: FakeLock([]),
        install_guard_factory=lambda: None,
        logging_configurator=lambda *, log_dir: None,
        startup_error_notifier=lambda error: errors.append(str(error)),
        legacy_copy_confirmer=lambda _source: False,
        legacy_lock_factory=lambda _path: FakeLock([]),
        database_opener=lambda *args, **kwargs: pytest.fail("取消後に検針 DB を開きました"),
    )

    assert result == app_module.STARTUP_FAILURE
    assert len(errors) == 1 and "初回移行を取り消しました" in errors[0]
    assert not paths.db_path.exists()
    assert not paths.common_db_path.exists()
    assert not paths.recovery_pending_path.exists()


def test_common_settings_entry_runs_the_same_initial_migration(tmp_path: Path) -> None:
    paths = AppPaths.from_root(tmp_path / "new")
    ensure_dirs(paths)
    _create_v6_database_with_staff(paths.db_path)
    completed: list[tuple[Path | None, Path | None]] = []
    dependencies = MeterRuntimeDependencies(
        migration_notifier=lambda legacy, backup: completed.append((legacy, backup)),
        legacy_lock_factory=lambda _path: FakeLock([]),
    )
    registration = app_module.register_application(dependencies)

    registration.prepare_common_settings(paths, None)

    assert len(completed) == 1
    assert _common_staff_state(paths)[0] == [("担当A", 1), ("無効担当", 0)]
    with closing(connect_readonly(paths.db_path)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)


def test_common_settings_entry_does_not_create_common_database_when_migration_fails(
    tmp_path: Path,
) -> None:
    paths = AppPaths.from_root(tmp_path / "new")
    ensure_dirs(paths)
    _create_v6_database_with_staff(paths.db_path)
    with closing(connect(paths.db_path)) as connection:
        connection.execute("UPDATE staff SET name = '担当A ' WHERE id = 5")
    registration = app_module.register_application(
        MeterRuntimeDependencies(legacy_lock_factory=lambda _path: FakeLock([]))
    )

    with pytest.raises(MigrationError, match="重複"):
        registration.prepare_common_settings(paths, None)

    assert not paths.common_db_path.exists()
    assert not paths.recovery_pending_path.exists()


@pytest.mark.parametrize("with_current_database", [False, True])
def test_meter_selection_preserves_common_staff_and_migration_records_on_reopen(
    tmp_path: Path, qapp: QApplication, monkeypatch: pytest.MonkeyPatch, with_current_database: bool
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    old_database_path = tmp_path / "old" / "meter_reading.db"
    monkeypatch.setattr(
        app_module,
        "resolve_startup_paths",
        lambda env: StartupPaths(paths, old_database_path),
    )
    source = "meter-reading" if with_current_database else "other-app"
    source_database_id = _create_common_database(paths.common_db_path, source_application=source)
    if with_current_database:
        assert source_database_id is not None
        expected_metadata = [(1, source_database_id)]
        _create_meter_database(paths.db_path, SCHEMA_VERSION)
        with closing(connect(paths.db_path)) as meter:
            meter.execute(
                "INSERT INTO meter_app_metadata (singleton, source_series_id) VALUES (1, ?)",
                (source_database_id,),
            )
        old_database_path.parent.mkdir()
        old_database_path.write_bytes(b"old database must not be inspected")
    else:
        expected_metadata = None
    original_common = paths.common_db_path.read_bytes()

    for _ in range(2):
        assert (
            run_meter_host(
                lock_factory=lambda _path: FakeLock([]),
                install_guard_factory=lambda: None,
                logging_configurator=lambda *, log_dir: None,
                event_loop_runner=lambda _application: 0,
                startup_error_notifier=lambda error: pytest.fail(str(error)),
            )
            == app_module.STARTUP_SUCCESS
        )

    assert paths.common_db_path.read_bytes() == original_common
    with closing(connect_readonly(paths.db_path)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)
        metadata = conn.execute("SELECT * FROM meter_app_metadata").fetchall()
        if expected_metadata is None:
            assert len(metadata) == 1
            assert str(UUID(metadata[0][1])) == metadata[0][1]
        else:
            assert metadata == expected_metadata


def test_meter_creation_failure_keeps_only_valid_common_database_and_allows_retry(
    tmp_path: Path, qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = AppPaths.from_root(tmp_path)
    failures: list[str] = []

    def run() -> int:
        return run_meter_host(
            paths,
            lock_factory=lambda _path: FakeLock([]),
            install_guard_factory=lambda: None,
            logging_configurator=lambda *, log_dir: None,
            startup_error_notifier=lambda error: failures.append(str(error)),
            event_loop_runner=lambda _application: 0,
        )

    def fail_inspection(*args: object, **kwargs: object) -> list[str]:
        return ["新規検針 DB の検査失敗"]

    with monkeypatch.context() as patch:
        patch.setattr(migrations, "inspect_schema", fail_inspection)
        assert run() == app_module.STARTUP_FAILURE
    assert failures and "新規検針 DB の検査失敗" in failures[0]
    assert not list(paths.db_path.parent.iterdir())
    original_common = paths.common_db_path.read_bytes()

    assert run() == app_module.STARTUP_SUCCESS
    assert paths.db_path.is_file()
    assert paths.common_db_path.read_bytes() == original_common


def test_cancelling_application_selection_does_not_inspect_or_open_databases(
    tmp_path: Path,
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old_database_path = tmp_path / "old" / "meter_reading.db"
    old_database_path.parent.mkdir()
    with closing(
        open_database(
            old_database_path,
            old_database_path.parent / "backups",
            backup_timestamp=lambda: "test",
        )
    ):
        pass

    paths = AppPaths.from_root(tmp_path / "new")
    monkeypatch.setattr(
        app_module,
        "resolve_startup_paths",
        lambda env: StartupPaths(paths, old_database_path),
    )
    monkeypatch.setattr(app_module, "load_display_settings", lambda path: DisplaySettings())
    monkeypatch.setattr(app_module, "apply_display_settings", lambda settings: None)
    events: list[str] = []
    result = run_meter_host(
        lock_factory=lambda path: FakeLock(events),
        logging_configurator=lambda *, log_dir: events.append("logging"),
        application_selector=lambda applications, *, last_application=None: (
            events.append("selection.cancel") or None
        ),
        database_opener=lambda *args, **kwargs: pytest.fail("選択取消後に DB を開きました"),
    )

    assert result == app_module.STARTUP_SUCCESS
    assert events == ["lock.acquire", "logging", "selection.cancel", "lock.release"]
    assert not paths.db_path.exists()
    assert not paths.common_db_path.exists()
    assert not paths.ui_settings_path.exists()


def test_unreadable_legacy_database_prevents_opening_meter_reading_database(
    tmp_path: Path,
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old_database_path = tmp_path / "old" / "meter_reading.db"
    old_database_path.parent.mkdir()
    old_database_path.write_bytes(b"not a database")
    paths = AppPaths.from_root(tmp_path / "new")
    monkeypatch.setattr(
        app_module,
        "resolve_startup_paths",
        lambda env: StartupPaths(paths, old_database_path),
    )
    monkeypatch.setattr(app_module, "load_display_settings", lambda path: DisplaySettings())
    monkeypatch.setattr(app_module, "apply_display_settings", lambda settings: None)
    failures: list[str] = []

    result = run_meter_host(
        lock_factory=lambda path: FakeLock([]),
        logging_configurator=lambda *, log_dir: None,
        startup_error_notifier=lambda error: failures.append(str(error)),
        database_opener=lambda *args, **kwargs: pytest.fail(
            "移行に失敗した後で検針 DB を開きました"
        ),
    )

    assert result == app_module.STARTUP_FAILURE
    assert failures and "DB の状態を確認できません" in failures[0]
    assert not paths.db_path.exists()
    assert not paths.common_db_path.exists()
    assert list(old_database_path.parent.iterdir()) == [old_database_path]


def test_run_app_releases_resources_when_event_loop_fails(
    tmp_path: Path, qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    events: list[str] = []
    connection = _tracked_database(events)
    original_excepthook = sys.excepthook
    monkeypatch.setattr(app_module, "load_display_settings", lambda path: DisplaySettings())
    monkeypatch.setattr(app_module, "apply_display_settings", lambda settings: None)

    def fail_loop(application: QApplication) -> int:
        assert connection.execute("SELECT 1").fetchone() == (1,)
        assert events == ["lock.acquire"]
        raise RuntimeError("event loop failed")

    result = run_meter_host(
        paths,
        database_opener=lambda *args, **kwargs: connection,
        lock_factory=lambda path: FakeLock(events),
        logging_configurator=lambda **kwargs: None,
        startup_preparer=lambda conn: None,
        startup_error_notifier=lambda error: events.append(str(error)),
        main_window_factory=lambda context: QMainWindow(),
        event_loop_runner=fail_loop,
    )

    assert result == app_module.STARTUP_FAILURE
    assert events == ["lock.acquire", "event loop failed", "db.close", "lock.release"]
    assert sys.excepthook is original_excepthook
    with pytest.raises(sqlite3.ProgrammingError):
        connection.execute("SELECT 1")


def test_run_app_does_not_show_window_when_initial_refresh_has_domain_error(
    tmp_path: Path, qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    events: list[str] = []
    connection = _tracked_database(events)
    monkeypatch.setattr(app_module, "load_display_settings", lambda path: DisplaySettings())
    monkeypatch.setattr(app_module, "apply_display_settings", lambda settings: None)
    monkeypatch.setattr(
        app_module,
        "show_domain_error",
        lambda parent, error: events.append(error.message),
    )

    def fail_window(context: app_module.AppContext) -> QMainWindow:
        raise ValidationError("予定枠の初期更新に失敗しました")

    result = run_meter_host(
        paths,
        database_opener=lambda *args, **kwargs: connection,
        lock_factory=lambda path: FakeLock(events),
        logging_configurator=lambda **kwargs: None,
        startup_preparer=lambda conn: None,
        main_window_factory=fail_window,
        event_loop_runner=lambda application: pytest.fail("エラー時にループを実行しました"),
    )

    assert result == app_module.STARTUP_FAILURE
    assert events == [
        "lock.acquire",
        "db.close",
        "予定枠の初期更新に失敗しました",
        "lock.release",
    ]


def test_legacy_module_entry_point_guides_to_new_command_without_creating_data(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "legacy-data"
    environment = os.environ.copy()
    environment[DATA_DIR_ENV] = str(data_dir)
    environment["PYTHONIOENCODING"] = "utf-8"
    completed = subprocess.run(
        [sys.executable, "-m", "meter_reading_mini"],
        env=environment,
        capture_output=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )

    assert completed.returncode == 2
    assert "uv run python -m building_manager_mini" in completed.stderr
    assert not data_dir.exists()


def test_common_module_entry_point_exits_with_run_app_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(common_entrypoint, "run_host", lambda registrations, **kwargs: 23)

    with pytest.raises(SystemExit) as exc:
        runpy.run_module("building_manager_mini", run_name="__main__")

    assert exc.value.code == 23


def test_application_registration_is_created_without_opening_database(tmp_path: Path) -> None:
    registration = app_module.register_application()

    assert registration.application_id == app_module.METER_READING_APPLICATION_ID
    assert registration.display_name == "検針"
    databases = registration.recovery_databases(tmp_path)
    assert set(databases) == {app_module.METER_READING_APPLICATION_ID}
    assert databases[app_module.METER_READING_APPLICATION_ID].path == (
        tmp_path / "meter_reading" / "meter_reading.db"
    )
    assert not databases[app_module.METER_READING_APPLICATION_ID].path.exists()


def test_real_event_loop_and_environment_data_directory(tmp_path: Path) -> None:
    data_dir = tmp_path / "temporary-data"
    paths = AppPaths.from_root(data_dir)
    environment = os.environ.copy()
    environment[DATA_DIR_ENV] = str(data_dir)
    script = """
from pathlib import Path
import os
import runpy
from contextlib import closing
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QMainWindow
from building_manager_mini import entrypoint
from building_manager_mini.db.migrations import open_database_readonly
from building_manager_mini.ui.host_runner import HostDependencies

def run_loop(application):
    data_dir = Path(os.environ["BUILDING_MANAGER_MINI_DATA_DIR"])
    assert (data_dir / "meter_reading" / "meter_reading.db").is_file()
    with closing(open_database_readonly(data_dir / "common" / "common.db")) as common:
        assert common.execute("SELECT * FROM staff_legacy_id_map").fetchall() == []
    assert (data_dir / "app.lock").is_file()
    assert any(isinstance(widget, QMainWindow) and widget.isVisible()
               for widget in application.topLevelWidgets())
    QTimer.singleShot(0, application.quit)
    return application.exec()

entrypoint.main = lambda: entrypoint.run_host(
    entrypoint.load_registered_applications(),
    dependencies=HostDependencies(
        application_selector=lambda applications, *, last_application=None: "meter-reading",
        event_loop_runner=run_loop,
    ),
)
runpy.run_module("building_manager_mini", run_name="__main__")
"""

    completed = subprocess.run(
        [sys.executable, "-c", script],
        env=environment,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert (data_dir / "logs" / "app.log").is_file()
    assert not (data_dir / "app.lock").exists()
    assert paths.common_db_path.is_file()
    with closing(sqlite3.connect(paths.db_path)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)
        metadata = connection.execute("SELECT * FROM meter_app_metadata").fetchall()
        assert len(metadata) == 1
        assert str(UUID(metadata[0][1])) == metadata[0][1]


def test_common_entry_point_recovers_interrupted_initial_migration_before_selection(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "new-data"
    legacy_data_dir = tmp_path / "legacy-data"
    legacy_data_dir.mkdir()
    legacy_database_path = legacy_data_dir / "meter_reading.db"
    with closing(
        open_database(
            legacy_database_path,
            legacy_data_dir / "backups",
            backup_timestamp=lambda: "test",
        )
    ) as connection:
        _write_meter_marker(connection, "旧版担当者")

    paths = AppPaths.from_root(data_dir)
    paths.db_path.parent.mkdir(parents=True)
    databases = register_recovery_databases(
        paths, app_module.register_application().recovery_databases(data_dir)
    )
    prepare_operation(
        paths.recovery_pending_path,
        paths.safety_backup_root,
        databases,
        ["meter-reading"],
        operation_id="a" * 32,
        operation_kind="initial_migration",
        copy_database=copy_database,
        create_and_verify_backup=lambda _snapshots: pytest.fail("新規 DB を自動保全しました"),
    )
    mark_operation_applying(paths.recovery_pending_path, paths.safety_backup_root, databases)
    shutil.copyfile(legacy_database_path, paths.db_path)
    environment = os.environ.copy()
    environment[DATA_DIR_ENV] = str(data_dir)
    environment[LEGACY_DATA_DIR_ENV] = str(legacy_data_dir)
    environment["PYTHONIOENCODING"] = "utf-8"
    interrupt_recovery_script = """
import os
import runpy
from pathlib import Path
from building_manager_mini.ui import host_runner

target = Path(os.environ["BUILDING_MANAGER_MINI_DATA_DIR"]) / "meter_reading" / "meter_reading.db"
original_unlink = Path.unlink
def interrupt_after_rollback(path, *args, **kwargs):
    result = original_unlink(path, *args, **kwargs)
    if path == target:
        os._exit(74)
    return result
Path.unlink = interrupt_after_rollback

class Lock:
    def try_acquire(self, timeout_ms=100):
        return True
    def release(self):
        pass

host_runner.SingleInstanceLock = lambda _path: Lock()
runpy.run_module("building_manager_mini", run_name="__main__")
"""
    interrupted_recovery = subprocess.run(
        [sys.executable, "-c", interrupt_recovery_script],
        env=environment,
        capture_output=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )

    assert interrupted_recovery.returncode == 74, interrupted_recovery.stderr
    assert not paths.db_path.exists()
    assert paths.recovery_pending_path.is_file()

    resume_script = """
import os
import runpy
from pathlib import Path
from PySide6.QtCore import QTimer
from building_manager_mini import entrypoint
from building_manager_mini.ui import host_runner
from building_manager_mini.ui.host_runner import HostDependencies
from building_manager_mini.ui.application_host import ApplicationHostWindow

class Lock:
    def try_acquire(self, timeout_ms=100):
        return True
    def release(self):
        pass

host_runner.SingleInstanceLock = lambda _path: Lock()
def inspect_recovered_startup(application):
    data_dir = Path(os.environ["BUILDING_MANAGER_MINI_DATA_DIR"])
    assert not (data_dir / "meter_reading" / "meter_reading.db").exists()
    assert not (data_dir / "recovery" / "pending.json").exists()
    assert not list((data_dir / "backups" / "safety").iterdir())
    host = next(
        widget
        for widget in application.topLevelWidgets()
        if isinstance(widget, ApplicationHostWindow)
    )
    assert host.isVisible()
    assert host.current_application is None
    QTimer.singleShot(0, application.quit)
    return application.exec()

entrypoint.main = lambda: entrypoint.run_host(
    entrypoint.load_registered_applications(),
    dependencies=HostDependencies(
        event_loop_runner=inspect_recovered_startup,
    ),
)
runpy.run_module("building_manager_mini", run_name="__main__")
"""
    resumed = subprocess.run(
        [sys.executable, "-c", resume_script],
        env=environment,
        capture_output=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )

    assert resumed.returncode == 0, resumed.stderr
    assert not paths.db_path.exists()
    with closing(sqlite3.connect(legacy_database_path)) as connection:
        assert connection.execute(
            "SELECT setting_value FROM meter_app_settings WHERE setting_key = 'test.app.marker'"
        ).fetchall() == [("旧版担当者",)]


@pytest.mark.parametrize(
    ("setup", "expected"),
    [
        (
            "from PySide6.QtCore import QCoreApplication\napplication = QCoreApplication([])",
            "QApplication 以外のアプリケーション",
        ),
        ("", "QApplication ファクトリ"),
    ],
)
def test_invalid_application_instance_fails_without_a_dialog(
    tmp_path: Path, setup: str, expected: str
) -> None:
    environment = os.environ.copy()
    environment[DATA_DIR_ENV] = str(tmp_path / "temporary-data")
    environment["PYTHONIOENCODING"] = "utf-8"
    script = f"""
{setup}
from building_manager_mini.ui.host_runner import HostDependencies, run_host
from meter_reading_mini.app import register_application
raise SystemExit(
    run_host(
        (register_application(),),
        dependencies=HostDependencies(application_factory=lambda: None)
    )
)
"""
    completed = subprocess.run(
        [sys.executable, "-c", script],
        env=environment,
        capture_output=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )

    assert completed.returncode == app_module.STARTUP_FAILURE
    assert expected in completed.stderr
