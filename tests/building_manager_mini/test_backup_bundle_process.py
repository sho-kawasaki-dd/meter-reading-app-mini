"""組復元の中断を、共通入口の子プロセスで検証する。"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import pytest

from building_manager_mini.core.application_contracts import BackupDatabase
from building_manager_mini.db.backup_bundle import (
    common_backup_database,
    create_backup_bundle,
)
from building_manager_mini.db.migrations import create_database, open_database
from building_manager_mini.db.settings_repository import SQLiteSettingsRepository, transaction
from building_manager_mini.paths import DATA_DIR_ENV, LEGACY_DATA_DIR_ENV, AppPaths, ensure_dirs
from building_manager_mini.startup import register_backup_databases
from meter_reading_mini.db.connection import connect
from meter_reading_mini.runtime import meter_backup_databases
from tests.meter_reading_mini.test_initial_migration import (
    _create_v6_database,
    _migrate_current,
)

KILL_EXIT_CODE = 77
_NOW = datetime(2026, 12, 1, tzinfo=UTC)

CHILD_SCRIPT = r"""
import json
import os
import runpy
import sys
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

from building_manager_mini import entrypoint
from building_manager_mini.db import backup_bundle, backup_bundle_recovery, recovery
from building_manager_mini.paths import AppPaths
from building_manager_mini.ui import host_runner
from building_manager_mini.ui.application_host import ApplicationHostWindow
from building_manager_mini.ui.backup_restore_dialog import BackupRestoreDialog
from building_manager_mini.ui.host_runner import HostDependencies
from meter_reading_mini.runtime import MeterRuntimeDependencies, register_application

KILL_EXIT_CODE = 77
mode = os.environ["BM_MODE"]
kill_point = os.environ.get("BM_KILL_POINT", "")
marker_dir = Path(os.environ["BM_MARKER_DIR"])
paths = AppPaths.from_root(Path(os.environ["BUILDING_MANAGER_MINI_DATA_DIR"]))


def kill(point):
    if kill_point == point:
        os._exit(KILL_EXIT_CODE)


if kill_point == "before_backup_finalize":
    original_replace = backup_bundle.os.replace

    def replace_before_backup_finalize(source, destination):
        destination = Path(destination)
        if destination.parent == paths.backup_root and destination.name.startswith("automatic-"):
            kill("before_backup_finalize")
        return original_replace(source, destination)

    backup_bundle.os.replace = replace_before_backup_finalize

if kill_point == "applying":
    original_mark = backup_bundle_recovery.mark_operation_applying

    def mark_operation_applying(*args, **kwargs):
        result = original_mark(*args, **kwargs)
        kill("applying")
        return result

    backup_bundle_recovery.mark_operation_applying = mark_operation_applying

if kill_point in {"common_replaced", "meter_replaced", "recovery_midway"}:
    original_replace = os.replace

    def replace_database(source, destination):
        result = original_replace(source, destination)
        destination = Path(destination)
        if kill_point == "common_replaced" and destination == paths.common_db_path:
            kill("common_replaced")
        if kill_point == "meter_replaced" and destination == paths.db_path:
            kill("meter_replaced")
        if kill_point == "recovery_midway" and destination == paths.common_db_path:
            kill("recovery_midway")
        return result

    if kill_point == "recovery_midway":
        recovery.os.replace = replace_database
    else:
        backup_bundle_recovery.os.replace = replace_database


def application_factory():
    (marker_dir / "application-created").write_text("1")
    return host_runner.create_qapplication()


def drive_restore_dialog(dialog):
    (marker_dir / "restore-dialog-opened").write_text("1")
    dialog.source_edit.setText(os.environ["BM_BUNDLE_PATH"])
    dialog._inspect_source()
    QMessageBox.question = lambda *_args, **_kwargs: QMessageBox.StandardButton.Yes
    dialog._confirm_restore()
    return QDialog.DialogCode.Accepted


if mode == "restore":
    BackupRestoreDialog.exec = drive_restore_dialog


def run_loop(application):
    host = next(
        widget
        for widget in application.topLevelWidgets()
        if isinstance(widget, ApplicationHostWindow)
    )
    print(json.dumps({"visible": host.isVisible(), "current": host.current_application}))
    if mode == "restore":
        QTimer.singleShot(0, host.selection.backup_restore_button.click)
    else:
        QTimer.singleShot(0, application.quit)
    return application.exec()


registration = register_application(
    MeterRuntimeDependencies(
        legacy_copy_confirmer=lambda _source: True,
        migration_notifier=lambda _legacy, _backup: None,
    ),
    initialize_ui=False,
)
entrypoint.main = lambda: entrypoint.run_host(
    (registration,),
    dependencies=HostDependencies(
        application_factory=application_factory,
        event_loop_runner=run_loop,
        restart_runner=lambda *_args, **_kwargs: None,
        backup_restore_service_factory=entrypoint.create_backup_restore_service,
        application_error_notifier=lambda error: print(
            f"application-error: {error}", file=sys.stderr
        ),
    ),
)
runpy.run_module("building_manager_mini", run_name="__main__")
"""


@dataclass(frozen=True, slots=True)
class ChildResult:
    returncode: int
    stdout: str
    stderr: str
    application_created: bool
    restore_dialog_opened: bool

    @property
    def screen(self) -> dict[str, object]:
        lines = [line for line in self.stdout.splitlines() if line.startswith("{")]
        assert lines, self.stderr
        return json.loads(lines[-1])


@dataclass(frozen=True, slots=True)
class PairState:
    paths: AppPaths
    bundle_path: Path
    common_dump: list[str]
    meter_dump: list[str]


def _dump(path: Path) -> list[str]:
    with closing(
        sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, autocommit=True)
    ) as connection:
        return list(connection.iterdump())


def _sidecars(path: Path) -> list[Path]:
    return [
        sidecar
        for suffix in ("-wal", "-shm", "-journal")
        if (sidecar := Path(f"{path}{suffix}")).exists()
    ]


def _close_test_databases(paths: AppPaths) -> None:
    for database in (paths.common_db_path, paths.db_path):
        if not database.exists():
            continue
        with closing(sqlite3.connect(database, autocommit=True)) as connection:
            checkpoint = connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            assert checkpoint is not None and checkpoint[0] == 0
        for sidecar in _sidecars(database):
            sidecar.unlink()


def _registered_databases(paths: AppPaths) -> dict[str, BackupDatabase]:
    return register_backup_databases(paths, meter_backup_databases(paths.data_dir))


def _prepare_pair(data_dir: Path, bundle_path: Path) -> PairState:
    paths = AppPaths.from_root(data_dir)
    ensure_dirs(paths)
    _create_v6_database(paths.db_path)
    _migrate_current(paths)
    with closing(connect(paths.db_path)) as connection:
        connection.execute(
            "INSERT INTO meter_app_settings "
            "(setting_key, setting_value, updated_at) VALUES (?, ?, ?)",
            ("test.restore.marker", "archive", "2026-12-01 00:00:00"),
        )

    common_dump = _dump(paths.common_db_path)
    meter_dump = _dump(paths.db_path)
    create_backup_bundle(
        bundle_path,
        _registered_databases(paths),
        kind="user",
        app_version="0.3.0",
        now=lambda: _NOW,
    )
    with closing(open_database(paths.common_db_path)) as connection, transaction(connection):
        SQLiteSettingsRepository(connection).set_timezone("America/New_York")
    with closing(connect(paths.db_path)) as connection:
        connection.execute(
            "UPDATE meter_app_settings SET setting_value = ? "
            "WHERE setting_key = 'test.restore.marker'",
            ("current",),
        )
    _close_test_databases(paths)
    return PairState(paths, bundle_path, common_dump, meter_dump)


def _run(
    tmp_path: Path,
    data_dir: Path,
    *,
    mode: Literal["restore", "startup"],
    bundle_path: Path | None = None,
    kill_point: str = "",
) -> ChildResult:
    marker_dir = tmp_path / "markers"
    marker_dir.mkdir(exist_ok=True)
    for marker in ("application-created", "restore-dialog-opened"):
        (marker_dir / marker).unlink(missing_ok=True)
    legacy_data_dir = tmp_path / "legacy-empty"
    legacy_data_dir.mkdir(exist_ok=True)
    environment = os.environ.copy()
    environment.update(
        {
            DATA_DIR_ENV: str(data_dir),
            LEGACY_DATA_DIR_ENV: str(legacy_data_dir),
            "BM_MODE": mode,
            "BM_KILL_POINT": kill_point,
            "BM_MARKER_DIR": str(marker_dir),
            "PYTHONIOENCODING": "utf-8",
        }
    )
    if bundle_path is not None:
        environment["BM_BUNDLE_PATH"] = str(bundle_path)
    if os.name != "nt":
        environment["QT_QPA_PLATFORM"] = "offscreen"
    try:
        completed = subprocess.run(
            [sys.executable, "-c", CHILD_SCRIPT],
            env=environment,
            capture_output=True,
            encoding="utf-8",
            timeout=30,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        stdout = (
            error.stdout.decode("utf-8", errors="replace")
            if isinstance(error.stdout, bytes)
            else error.stdout or ""
        )
        stderr = (
            error.stderr.decode("utf-8", errors="replace")
            if isinstance(error.stderr, bytes)
            else error.stderr or ""
        )
        raise AssertionError(
            f"共通入口の子プロセスが終了しませんでした。\n{stdout}\n{stderr}"
        ) from error
    return ChildResult(
        completed.returncode,
        completed.stdout,
        completed.stderr,
        (marker_dir / "application-created").exists(),
        (marker_dir / "restore-dialog-opened").exists(),
    )


def _mutate_common(paths: AppPaths) -> None:
    with closing(open_database(paths.common_db_path)) as connection, transaction(connection):
        SQLiteSettingsRepository(connection).set_timezone("America/New_York")


def _assert_clean_sidecars(paths: AppPaths) -> None:
    assert not _sidecars(paths.common_db_path)
    assert not _sidecars(paths.db_path)


@pytest.mark.parametrize(
    "kill_point",
    ["before_backup_finalize", "applying", "common_replaced", "meter_replaced"],
)
def test_killed_bundle_restore_is_recovered_by_the_next_common_entry(
    tmp_path: Path, kill_point: str
) -> None:
    state = _prepare_pair(tmp_path / "data", tmp_path / "user-backup.zip")
    paths = state.paths
    original = (_dump(paths.common_db_path), _dump(paths.db_path))
    _close_test_databases(paths)

    killed = _run(
        tmp_path,
        paths.data_dir,
        mode="restore",
        bundle_path=state.bundle_path,
        kill_point=kill_point,
    )

    assert killed.returncode == KILL_EXIT_CODE, killed.stderr
    assert killed.application_created
    assert killed.restore_dialog_opened
    assert paths.common_db_path.exists()
    assert paths.db_path.exists()
    assert paths.recovery_pending_path.exists() is (kill_point != "before_backup_finalize")

    if kill_point == "common_replaced":
        assert _dump(paths.common_db_path) == state.common_dump
        assert _dump(paths.db_path) == original[1]
    elif kill_point == "meter_replaced":
        assert (_dump(paths.common_db_path), _dump(paths.db_path)) == (
            state.common_dump,
            state.meter_dump,
        )
    else:
        assert (_dump(paths.common_db_path), _dump(paths.db_path)) == original

    _close_test_databases(paths)
    if kill_point == "meter_replaced":
        recovery_killed = _run(
            tmp_path, paths.data_dir, mode="startup", kill_point="recovery_midway"
        )
        assert recovery_killed.returncode == KILL_EXIT_CODE, recovery_killed.stderr
        assert not recovery_killed.application_created
        assert paths.recovery_pending_path.exists()

    restarted = _run(tmp_path, paths.data_dir, mode="startup")

    assert restarted.returncode == 0, restarted.stderr
    assert restarted.screen == {"visible": True, "current": None}
    assert restarted.application_created
    assert not restarted.restore_dialog_opened
    assert not paths.recovery_pending_path.exists()
    _assert_clean_sidecars(paths)
    assert (_dump(paths.common_db_path), _dump(paths.db_path)) == original


def test_bundle_restore_round_trip_and_automatic_backup_restore(tmp_path: Path) -> None:
    state = _prepare_pair(tmp_path / "data", tmp_path / "user-backup.zip")
    paths = state.paths
    current = (_dump(paths.common_db_path), _dump(paths.db_path))
    _close_test_databases(paths)

    restored = _run(tmp_path, paths.data_dir, mode="restore", bundle_path=state.bundle_path)

    assert restored.returncode == 0, restored.stderr
    assert restored.screen == {"visible": True, "current": None}
    assert restored.restore_dialog_opened
    _assert_clean_sidecars(paths)
    assert (_dump(paths.common_db_path), _dump(paths.db_path)) == (
        state.common_dump,
        state.meter_dump,
    )
    automatic_backups = list(paths.backup_root.glob("automatic-*.zip"))
    assert len(automatic_backups) == 1
    _close_test_databases(paths)

    automatic_restore = _run(
        tmp_path,
        paths.data_dir,
        mode="restore",
        bundle_path=automatic_backups[0],
    )

    assert automatic_restore.returncode == 0, automatic_restore.stderr
    _assert_clean_sidecars(paths)
    assert (_dump(paths.common_db_path), _dump(paths.db_path)) == current


@pytest.mark.parametrize("with_meter", [False, True])
def test_common_only_bundle_restores_in_new_and_meter_existing_environments(
    tmp_path: Path, with_meter: bool
) -> None:
    data_dir = tmp_path / "data"
    paths = AppPaths.from_root(data_dir)
    bundle_path = tmp_path / "common-only.zip"
    meter_before: list[str] | None = None

    if with_meter:
        pair = _prepare_pair(data_dir, tmp_path / "pair-source.zip")
        paths = pair.paths
        meter_before = _dump(paths.db_path)
        source_common = paths.common_db_path
    else:
        source_common = tmp_path / "source-common.db"
        create_database(source_common)

    expected_common = _dump(source_common)
    create_backup_bundle(
        bundle_path,
        {"common": common_backup_database(source_common)},
        kind="user",
        app_version="0.3.0",
        now=lambda: _NOW,
    )
    if with_meter:
        _mutate_common(paths)
    _close_test_databases(paths)

    restored = _run(tmp_path, data_dir, mode="restore", bundle_path=bundle_path)

    assert restored.returncode == 0, restored.stderr
    assert not _sidecars(paths.common_db_path)
    assert _dump(paths.common_db_path) == expected_common
    if with_meter:
        assert paths.db_path.exists()
        assert _dump(paths.db_path) == meter_before
    else:
        assert not paths.db_path.exists()


def test_bundle_restore_recovers_anomalous_missing_common_database_state(
    tmp_path: Path,
) -> None:
    state = _prepare_pair(tmp_path / "data", tmp_path / "user-backup.zip")
    paths = state.paths
    paths.common_db_path.unlink()
    assert paths.db_path.exists()
    assert not paths.common_db_path.exists()

    restored = _run(tmp_path, paths.data_dir, mode="restore", bundle_path=state.bundle_path)

    assert restored.returncode == 0, restored.stderr
    assert restored.restore_dialog_opened
    assert paths.common_db_path.exists()
    assert paths.db_path.exists()
    _assert_clean_sidecars(paths)
    assert (_dump(paths.common_db_path), _dump(paths.db_path)) == (
        state.common_dump,
        state.meter_dump,
    )
    assert not paths.recovery_pending_path.exists()
