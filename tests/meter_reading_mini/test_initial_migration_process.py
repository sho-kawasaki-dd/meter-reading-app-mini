"""初回移行の中断を、子プロセスの強制終了と共通入口の再起動で検証する。"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import pytest

from building_manager_mini.db.migrations import open_database_readonly as open_common_readonly
from building_manager_mini.db.settings_repository import SQLiteSettingsRepository
from building_manager_mini.paths import DATA_DIR_ENV, LEGACY_DATA_DIR_ENV, AppPaths
from meter_reading_mini.db.connection import connect, connect_readonly
from meter_reading_mini.db.migrations import SCHEMA_VERSION
from tests.meter_reading_mini.test_initial_migration import _create_v6_database

KILL_EXIT_CODE = 77
STARTUP_FAILURE = 1

CHILD_SCRIPT = r"""
import json
import os
import runpy
import sys
from pathlib import Path

from PySide6.QtCore import QTimer

from building_manager_mini import entrypoint
from building_manager_mini.ui import host_runner
from building_manager_mini.ui.application_host import ApplicationHostWindow
from building_manager_mini.ui.host_runner import HostDependencies
from meter_reading_mini import initial_migration
from meter_reading_mini.db import legacy_migration
from meter_reading_mini.runtime import MeterRuntimeDependencies, register_application

KILL_EXIT_CODE = 77
kill_point = os.environ.get("MRM_KILL_POINT", "")
mode = os.environ["MRM_MODE"]
competitor_name = os.environ.get("MRM_COMPETITOR", "")
marker_dir = Path(os.environ["MRM_MARKER_DIR"])


def kill(point):
    if kill_point == point:
        os._exit(KILL_EXIT_CODE)


original_prepare = initial_migration.prepare_operation


def prepare_operation(*args, create_and_verify_backup, **kwargs):
    def create_backup(snapshots):
        result = create_and_verify_backup(snapshots)
        kill("backup_created")
        return result

    return original_prepare(*args, create_and_verify_backup=create_backup, **kwargs)


original_mark = initial_migration.mark_operation_applying


def mark_operation_applying(*args, **kwargs):
    result = original_mark(*args, **kwargs)
    kill("applying")
    return result


original_publish = legacy_migration.publish_database_exclusively


def publish_database_exclusively(candidate, destination):
    if competitor_name and destination.name == competitor_name:
        destination.write_bytes(b"competitor")
    original_publish(candidate, destination)
    if destination.name == "common.db":
        kill("common_published")


original_complete = initial_migration.complete_operation


def complete_operation(*args, **kwargs):
    kill("before_complete")
    return original_complete(*args, **kwargs)


initial_migration.prepare_operation = prepare_operation
initial_migration.mark_operation_applying = mark_operation_applying
initial_migration.publish_database_exclusively = publish_database_exclusively
legacy_migration.publish_database_exclusively = publish_database_exclusively
initial_migration.complete_operation = complete_operation

if kill_point == "recovery_midway":
    original_unlink = Path.unlink

    def unlink(path, *args, **kwargs):
        result = original_unlink(path, *args, **kwargs)
        if path.name == "common.db" and path.parent.name == "common":
            os._exit(KILL_EXIT_CODE)
        return result

    Path.unlink = unlink


def create_application():
    (marker_dir / "application-created").write_text("1")
    return host_runner.create_qapplication()


def run_loop(application):
    host = next(
        widget
        for widget in application.topLevelWidgets()
        if isinstance(widget, ApplicationHostWindow)
    )
    print(json.dumps({"visible": host.isVisible(), "current": host.current_application}))
    QTimer.singleShot(0, application.quit)
    return application.exec()


registration = register_application(
    MeterRuntimeDependencies(
        legacy_copy_confirmer=lambda _source: True,
        migration_notifier=lambda _legacy, _backup: None,
    )
)
entrypoint.main = lambda: entrypoint.run_host(
    (registration,),
    dependencies=HostDependencies(
        application_factory=create_application,
        application_selector=(
            (lambda applications, *, last_application=None: "meter-reading")
            if mode == "meter"
            else None
        ),
        application_error_notifier=lambda error: print(
            f"application-error: {error}", file=sys.stderr
        ),
        event_loop_runner=run_loop,
    ),
)
runpy.run_module("building_manager_mini", run_name="__main__")
"""


@dataclass(frozen=True, slots=True)
class Scenario:
    route: Literal["new_root", "legacy"]
    tmp_path: Path
    paths: AppPaths
    legacy_db: Path

    @property
    def original_db(self) -> Path:
        return self.paths.db_path if self.route == "new_root" else self.legacy_db


@dataclass(frozen=True, slots=True)
class ChildResult:
    returncode: int
    stdout: str
    stderr: str
    application_created: bool

    @property
    def screen(self) -> dict[str, object]:
        lines = [line for line in self.stdout.splitlines() if line.startswith("{")]
        assert lines, self.stderr
        return json.loads(lines[-1])


def _scenario(tmp_path: Path, route: Literal["new_root", "legacy"]) -> Scenario:
    paths = AppPaths.from_root(tmp_path / "data")
    legacy_db = tmp_path / "legacy" / "meter_reading.db"
    legacy_db.parent.mkdir()
    _create_v6_database(paths.db_path if route == "new_root" else legacy_db)
    return Scenario(route, tmp_path, paths, legacy_db)


def _run(
    scenario: Scenario,
    *,
    mode: Literal["meter", "select"],
    kill_point: str = "",
    competitor: str = "",
) -> ChildResult:
    marker_dir = scenario.tmp_path / "markers"
    marker_dir.mkdir(exist_ok=True)
    (marker_dir / "application-created").unlink(missing_ok=True)
    environment = os.environ.copy()
    environment.update(
        {
            DATA_DIR_ENV: str(scenario.paths.data_dir),
            LEGACY_DATA_DIR_ENV: str(scenario.legacy_db.parent),
            "MRM_MODE": mode,
            "MRM_KILL_POINT": kill_point,
            "MRM_COMPETITOR": competitor,
            "MRM_MARKER_DIR": str(marker_dir),
            "PYTHONIOENCODING": "utf-8",
        }
    )
    completed = subprocess.run(
        [sys.executable, "-c", CHILD_SCRIPT],
        env=environment,
        capture_output=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    return ChildResult(
        completed.returncode,
        completed.stdout,
        completed.stderr,
        (marker_dir / "application-created").exists(),
    )


def _digest(path: Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


def _dump(path: Path) -> list[str]:
    with closing(connect_readonly(path)) as connection:
        return list(connection.iterdump())


def _version(path: Path) -> int:
    with closing(connect_readonly(path)) as connection:
        return int(connection.execute("PRAGMA user_version").fetchone()[0])


def _sidecars(path: Path) -> list[Path]:
    return [
        sidecar
        for suffix in ("-wal", "-shm", "-journal")
        if (sidecar := Path(f"{path}{suffix}")).exists()
    ]


def _assert_recovered_to_original(
    scenario: Scenario, original_dump: list[str], *, orphan_safety_allowed: bool = False
) -> None:
    paths = scenario.paths
    assert not paths.recovery_pending_path.exists()
    if not orphan_safety_allowed:
        assert not list(paths.safety_backup_root.glob("*"))
    assert not paths.common_db_path.exists()
    assert not _sidecars(paths.common_db_path)
    assert not _sidecars(paths.db_path)
    if scenario.route == "new_root":
        assert _version(paths.db_path) == 6
        assert _dump(paths.db_path) == original_dump
    else:
        assert not paths.db_path.exists()
        assert _dump(scenario.legacy_db) == original_dump


def _assert_migrated(paths: AppPaths) -> None:
    assert not paths.recovery_pending_path.exists()
    assert _version(paths.db_path) == SCHEMA_VERSION
    with (
        closing(connect_readonly(paths.db_path)) as meter,
        closing(open_common_readonly(paths.common_db_path)) as common,
    ):
        series_id = meter.execute("SELECT source_series_id FROM meter_app_metadata").fetchone()[0]
        repository = SQLiteSettingsRepository(common)
        assert sorted(repository.list_legacy_staff_id_map("meter-reading", series_id)) == [1, 5]
        assert repository.get_timezone() == "America/Los_Angeles"


def _interrupted_state(scenario: Scenario, point: str) -> None:
    """強制終了した時点で、狙った段階まで進んでいたことを確認する。"""
    paths = scenario.paths
    pending_expected = point != "backup_created"
    assert paths.recovery_pending_path.exists() is pending_expected
    common_expected = point in {"common_published", "before_complete"}
    assert paths.common_db_path.exists() is common_expected
    if point == "before_complete":
        assert _version(paths.db_path) == SCHEMA_VERSION
    elif scenario.route == "new_root":
        assert _version(paths.db_path) == 6
    else:
        assert not paths.db_path.exists()


NEW_ROOT_POINTS = ["backup_created", "applying", "common_published", "before_complete"]
LEGACY_POINTS = ["applying", "common_published", "before_complete"]


@pytest.mark.parametrize(
    ("route", "point"),
    [("new_root", point) for point in NEW_ROOT_POINTS]
    + [("legacy", point) for point in LEGACY_POINTS],
)
def test_killed_initial_migration_is_restored_by_the_next_entry(
    tmp_path: Path, route: Literal["new_root", "legacy"], point: str
) -> None:
    scenario = _scenario(tmp_path, route)
    original_dump = _dump(scenario.original_db)
    original_legacy = _digest(scenario.legacy_db)

    killed = _run(scenario, mode="meter", kill_point=point)

    assert killed.returncode == KILL_EXIT_CODE, killed.stderr
    _interrupted_state(scenario, point)

    restarted = _run(scenario, mode="select")

    assert restarted.returncode == 0, restarted.stderr
    assert restarted.screen == {"visible": True, "current": None}
    # 中断記録の確定前に終了した場合、記録のない保全ディレクトリが残るが復旧対象ではない
    _assert_recovered_to_original(
        scenario, original_dump, orphan_safety_allowed=point == "backup_created"
    )
    assert _digest(scenario.legacy_db) == original_legacy

    retried = _run(scenario, mode="meter")

    assert retried.returncode == 0, retried.stderr
    assert retried.screen["current"] == "meter-reading"
    _assert_migrated(scenario.paths)
    assert _digest(scenario.legacy_db) == original_legacy


@pytest.mark.parametrize("route", ["new_root", "legacy"])
def test_process_killed_during_startup_recovery_resumes_before_any_screen(
    tmp_path: Path, route: Literal["new_root", "legacy"]
) -> None:
    scenario = _scenario(tmp_path, route)
    original_dump = _dump(scenario.original_db)
    assert _run(scenario, mode="meter", kill_point="before_complete").returncode == KILL_EXIT_CODE

    interrupted = _run(scenario, mode="select", kill_point="recovery_midway")

    assert interrupted.returncode == KILL_EXIT_CODE, interrupted.stderr
    assert not interrupted.application_created
    assert scenario.paths.recovery_pending_path.exists()
    assert not scenario.paths.common_db_path.exists()

    resumed = _run(scenario, mode="select")

    assert resumed.returncode == 0, resumed.stderr
    assert resumed.screen == {"visible": True, "current": None}
    _assert_recovered_to_original(scenario, original_dump)


def _corrupt_flip(scenario: Scenario) -> tuple[Path, bytes]:
    (safety_file,) = scenario.paths.safety_backup_root.glob("*/meter-reading.db")
    original = safety_file.read_bytes()
    safety_file.write_bytes(original[:-1] + bytes([original[-1] ^ 0xFF]))
    return safety_file, original


def _corrupt_truncate(scenario: Scenario) -> tuple[Path, bytes]:
    (safety_file,) = scenario.paths.safety_backup_root.glob("*/meter-reading.db")
    original = safety_file.read_bytes()
    safety_file.write_bytes(original[:-1])
    return safety_file, original


def _corrupt_record(scenario: Scenario) -> tuple[Path, bytes]:
    pending = scenario.paths.recovery_pending_path
    original = pending.read_bytes()
    pending.write_text("{壊れた記録", encoding="utf-8")
    return pending, original


@pytest.mark.parametrize("corrupt", [_corrupt_flip, _corrupt_truncate, _corrupt_record])
def test_corrupt_safety_data_or_record_blocks_startup_and_is_kept(tmp_path: Path, corrupt) -> None:
    scenario = _scenario(tmp_path, "new_root")
    original_dump = _dump(scenario.original_db)
    assert _run(scenario, mode="meter", kill_point="before_complete").returncode == KILL_EXIT_CODE
    paths = scenario.paths
    damaged_path, original_bytes = corrupt(scenario)
    damaged_bytes = damaged_path.read_bytes()
    databases_before = (_digest(paths.common_db_path), _digest(paths.db_path))

    blocked = _run(scenario, mode="select")

    assert blocked.returncode == STARTUP_FAILURE
    assert not blocked.application_created
    assert str(paths.recovery_pending_path) in blocked.stderr
    assert paths.recovery_pending_path.exists()
    assert damaged_path.read_bytes() == damaged_bytes
    assert list(paths.safety_backup_root.glob("*/meter-reading.db"))
    assert (_digest(paths.common_db_path), _digest(paths.db_path)) == databases_before

    damaged_path.write_bytes(original_bytes)
    repaired = _run(scenario, mode="select")

    assert repaired.returncode == 0, repaired.stderr
    _assert_recovered_to_original(scenario, original_dump)


@pytest.mark.parametrize("route", ["new_root", "legacy"])
def test_candidate_failure_keeps_originals_and_creates_nothing(
    tmp_path: Path, route: Literal["new_root", "legacy"]
) -> None:
    scenario = _scenario(tmp_path, route)
    with closing(connect(scenario.original_db)) as connection:
        connection.execute("INSERT INTO staff (id, name, is_active) VALUES (6, ' 担当A ', 1)")
    original = _digest(scenario.original_db)

    failed = _run(scenario, mode="meter")

    assert failed.returncode == STARTUP_FAILURE
    assert "重複" in failed.stderr
    paths = scenario.paths
    assert _digest(scenario.original_db) == original
    assert not paths.common_db_path.exists()
    assert not paths.recovery_pending_path.exists()
    assert not list(paths.safety_backup_root.glob("*"))
    assert not list(paths.meter_reading_dir.glob(".*"))
    if route == "legacy":
        assert not paths.db_path.exists()


def test_publication_conflict_keeps_competitor_and_legacy_database(tmp_path: Path) -> None:
    scenario = _scenario(tmp_path, "legacy")
    original = _digest(scenario.legacy_db)

    conflicted = _run(scenario, mode="meter", competitor="meter_reading.db")

    assert conflicted.returncode == STARTUP_FAILURE
    paths = scenario.paths
    assert paths.db_path.read_bytes() == b"competitor"
    assert not paths.common_db_path.exists()
    assert not paths.recovery_pending_path.exists()
    assert not list(paths.safety_backup_root.glob("*"))
    assert _digest(scenario.legacy_db) == original
    with closing(sqlite3.connect(scenario.legacy_db)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (6,)
