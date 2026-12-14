"""組復元の中断を、共通入口の子プロセスで検証する。"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Literal, NamedTuple
from uuid import uuid4

import pytest

from building_manager_mini.core.application_contracts import BackupDatabase
from building_manager_mini.db import backup_bundle as backup_bundle_module
from building_manager_mini.db import migrations as common_migrations
from building_manager_mini.db.backup_bundle import (
    common_backup_database,
    create_backup_bundle,
    inspect_bundle_archive,
)
from building_manager_mini.db.migrations import create_database, open_database
from building_manager_mini.db.settings_repository import SQLiteSettingsRepository, transaction
from building_manager_mini.paths import DATA_DIR_ENV, LEGACY_DATA_DIR_ENV, AppPaths, ensure_dirs
from building_manager_mini.startup import register_backup_databases
from meter_reading_mini.db.connection import connect
from meter_reading_mini.db.migrations import SCHEMA_VERSION
from meter_reading_mini.db.migrations import open_database as open_meter_database
from meter_reading_mini.runtime import meter_backup_databases
from shift_mini.core.common_settings import CommonStaff
from shift_mini.core.generation_contracts import GenerationOptions
from shift_mini.core.generation_service import GenerationService
from shift_mini.core.master_contracts import TargetMonthlyConditionOverrides
from shift_mini.core.service import ShiftService
from shift_mini.db.connection import connect as connect_shift
from shift_mini.db.connection import transaction as shift_transaction
from shift_mini.db.generation_repositories import SQLiteGenerationRepository
from shift_mini.db.migrations import open_database as open_shift_database
from shift_mini.db.month_repositories import SQLiteMonthRepository
from shift_mini.db.repositories import SQLiteShiftMasterRepository
from shift_mini.runtime import shift_backup_databases
from tests.meter_reading_mini.test_initial_migration import (
    _create_v6_database,
    _migrate_current,
)
from work_log_mini.db.connection import connect as connect_work_log
from work_log_mini.db.connection import transaction as work_log_transaction
from work_log_mini.db.migrations import create_database as create_work_log_database
from work_log_mini.runtime import work_log_backup_databases

KILL_EXIT_CODE = 77
_NOW = datetime(2026, 12, 1, tzinfo=UTC)

CHILD_SCRIPT = r"""
import json
import os
import runpy
import sys
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

from building_manager_mini import entrypoint
from building_manager_mini.core.application_contracts import BackupDatabase
from building_manager_mini.db import backup_bundle, backup_bundle_recovery, recovery
from building_manager_mini.paths import AppPaths
from building_manager_mini.ui import host_runner
from building_manager_mini.ui.application_host import ApplicationHostWindow
from building_manager_mini.ui.backup_restore_dialog import (
    BackupRestoreDialog,
    LegacyRestoreDialog,
)
from building_manager_mini.ui.host_runner import HostDependencies
from meter_reading_mini.runtime import MeterRuntimeDependencies, register_application
from work_log_mini.runtime import register_application as register_work_log_application
from shift_mini.runtime import register_application as register_shift_application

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

if kill_point in {
    "common_replaced",
    "meter_replaced",
    "work_log_replaced",
    "shift_replaced",
    "recovery_midway",
}:
    original_replace = os.replace

    def replace_database(source, destination):
        result = original_replace(source, destination)
        destination = Path(destination)
        if kill_point == "common_replaced" and destination == paths.common_db_path:
            kill("common_replaced")
        if kill_point == "meter_replaced" and destination == paths.db_path:
            kill("meter_replaced")
        if kill_point == "work_log_replaced" and destination == paths.work_log_db_path:
            kill("work_log_replaced")
        if kill_point == "shift_replaced" and destination == paths.shift_db_path:
            kill("shift_replaced")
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
    dialog._run_guarded(dialog._inspect_source)
    if os.environ.get("BM_RESTORE_KIND") == "legacy":
        if not (marker_dir / "legacy-restore-confirmed").exists():
            QApplication.instance().quit()
        return QDialog.DialogCode.Accepted
    QMessageBox.question = lambda *_args, **_kwargs: QMessageBox.StandardButton.Yes
    dialog._confirm_restore()
    return QDialog.DialogCode.Accepted


def drive_legacy_wizard(dialog):
    (marker_dir / "legacy-dialog-opened").write_text("1")
    series_choice = os.environ.get("BM_LEGACY_SERIES", "separate")
    dialog.series_combo.setCurrentIndex(dialog.series_combo.findData(series_choice))
    dialog.next_button.click()

    resolutions = json.loads(os.environ.get("BM_LEGACY_RESOLUTIONS", "{}"))
    for row in range(dialog.staff_table.rowCount()):
        legacy_id = dialog.staff_table.item(row, 0).text()
        resolution = resolutions.get(legacy_id, f"new:復元担当{legacy_id}")
        combo = dialog.staff_table.cellWidget(row, 4)
        name_edit = dialog.staff_table.cellWidget(row, 5)
        if resolution.startswith("match:"):
            combo.setCurrentIndex(combo.findText(resolution.removeprefix("match:")))
        else:
            combo.setCurrentIndex(combo.findData("new"))
            name_edit.setText(resolution.removeprefix("new:"))
    dialog.next_button.click()

    if dialog.pages.currentIndex() == 2:
        if os.environ.get("BM_LEGACY_BLOCK_TIMEZONE") == "1":
            (marker_dir / "timezone-dependency-blocked").write_text("1")
            assert not dialog.timezone_checkbox.isEnabled()
            assert not dialog.next_button.isEnabled()
            dialog.reject()
            return QDialog.DialogCode.Rejected
        if os.environ.get("BM_LEGACY_CONFIRM_TIMEZONE") == "1":
            dialog.timezone_checkbox.setChecked(True)
        dialog.next_button.click()

    assert dialog.pages.currentIndex() == 3
    if os.environ.get("BM_LEGACY_CANCEL") == "1":
        dialog.reject()
        return QDialog.DialogCode.Rejected

    if os.environ.get("BM_LEGACY_CANCEL_CONFIRMATION") == "1":
        QMessageBox.question = lambda *_args, **_kwargs: QMessageBox.StandardButton.No
        dialog.restore_button.click()
        dialog.reject()
        return QDialog.DialogCode.Rejected

    QMessageBox.question = lambda *_args, **_kwargs: QMessageBox.StandardButton.Yes
    dialog.restore_button.click()
    (marker_dir / "legacy-restore-confirmed").write_text("1")
    return QDialog.DialogCode.Accepted


if mode == "restore":
    BackupRestoreDialog.exec = drive_restore_dialog
    if os.environ.get("BM_RESTORE_KIND") == "legacy":
        LegacyRestoreDialog.exec = drive_legacy_wizard
QMessageBox.warning = lambda *_args, **_kwargs: None
QMessageBox.critical = lambda *_args, **_kwargs: None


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
registrations = (registration,)
if os.environ.get("BM_INCLUDE_WORK_LOG") == "1":
    registrations += (register_work_log_application(),)
if os.environ.get("BM_INCLUDE_SHIFT") == "1":
    registrations += (register_shift_application(),)
if os.environ.get("BM_EXTRA_DEPENDENCY") == "1":
    original_backup_databases = registration.backup_databases

    def backup_databases_with_other_application(data_root):
        databases = dict(original_backup_databases(data_root))
        databases["other-application"] = BackupDatabase(
            data_root / "other-application.db",
            lambda _path: 1,
            lambda _path: None,
            lambda _path: None,
            lambda _candidate, _common: None,
        )
        return databases

    registration = replace(
        registration,
        backup_databases=backup_databases_with_other_application,
        has_business_date_dependencies=lambda _paths: True,
    )
entrypoint.main = lambda: entrypoint.run_host(
    registrations,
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
    legacy_dialog_opened: bool
    legacy_restore_confirmed: bool
    timezone_dependency_blocked: bool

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


@dataclass(frozen=True, slots=True)
class LegacyState:
    paths: AppPaths
    source_path: Path
    common_dump: list[str]
    meter_dump: list[str]
    original_series_id: str | None


@dataclass(frozen=True)
class ThreeDatabaseState:
    paths: AppPaths
    bundle_path: Path
    backup_dumps: dict[Path, list[str]]
    current_dumps: dict[Path, list[str]]


@dataclass(frozen=True)
class FourDatabaseState:
    paths: AppPaths
    bundle_path: Path
    backup_dumps: dict[Path, list[str]]
    current_dumps: dict[Path, list[str]]


class _DiskUsage(NamedTuple):
    free: int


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
    for database in (
        paths.common_db_path,
        paths.db_path,
        paths.work_log_db_path,
        paths.shift_db_path,
    ):
        if not database.exists():
            continue
        with closing(sqlite3.connect(database, autocommit=True)) as connection:
            checkpoint = connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            assert checkpoint is not None and checkpoint[0] == 0
        for sidecar in _sidecars(database):
            sidecar.unlink()


def _registered_databases(
    paths: AppPaths, *, include_work_log: bool = False, include_shift: bool = False
) -> dict[str, BackupDatabase]:
    applications = dict(meter_backup_databases(paths.data_dir))
    if include_work_log:
        applications.update(work_log_backup_databases(paths.data_dir))
    if include_shift:
        applications.update(shift_backup_databases(paths.data_dir))
    return register_backup_databases(paths, applications)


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


def _prepare_three_database_state(data_dir: Path, bundle_path: Path) -> ThreeDatabaseState:
    pair = _prepare_pair(data_dir, bundle_path)
    paths = pair.paths
    create_work_log_database(paths.work_log_db_path)
    with (
        closing(connect_work_log(paths.work_log_db_path)) as work_log,
        work_log_transaction(work_log),
    ):
        work_log.execute("UPDATE work_log_settings SET max_photo_count = 12")

    backup_dumps = {
        path: _dump(path) for path in (paths.common_db_path, paths.db_path, paths.work_log_db_path)
    }
    bundle_path.unlink()
    create_backup_bundle(
        bundle_path,
        _registered_databases(paths, include_work_log=True),
        kind="user",
        app_version="0.3.0",
        now=lambda: _NOW,
    )

    with closing(open_database(paths.common_db_path)) as common:
        SQLiteSettingsRepository(common).set_timezone("Asia/Tokyo")
    with closing(connect(paths.db_path)) as meter:
        meter.execute(
            "UPDATE meter_app_settings SET setting_value = ? "
            "WHERE setting_key = 'test.restore.marker'",
            ("changed-after-backup",),
        )
    with (
        closing(connect_work_log(paths.work_log_db_path)) as work_log,
        work_log_transaction(work_log),
    ):
        work_log.execute("UPDATE work_log_settings SET max_photo_count = 30")
    current_dumps = {
        path: _dump(path) for path in (paths.common_db_path, paths.db_path, paths.work_log_db_path)
    }
    _close_test_databases(paths)
    return ThreeDatabaseState(paths, bundle_path, backup_dumps, current_dumps)


def _prepare_four_database_state(
    data_dir: Path, bundle_path: Path, *, include_generation_data: bool = False
) -> FourDatabaseState:
    pair = _prepare_pair(data_dir, bundle_path)
    paths = pair.paths
    create_work_log_database(paths.work_log_db_path)
    with (
        closing(connect_work_log(paths.work_log_db_path)) as work_log,
        work_log_transaction(work_log),
    ):
        work_log.execute("UPDATE work_log_settings SET max_photo_count = 12")
    with closing(open_shift_database(paths.shift_db_path)) as shift:
        shift.execute("UPDATE shift_settings SET week_start_day = 0")
        if include_generation_data:
            _seed_shift_generation_data(shift, paths.common_db_path)

    backup_paths = (
        paths.common_db_path,
        paths.db_path,
        paths.work_log_db_path,
        paths.shift_db_path,
    )
    backup_dumps = {path: _dump(path) for path in backup_paths}
    bundle_path.unlink()
    create_backup_bundle(
        bundle_path,
        _registered_databases(paths, include_work_log=True, include_shift=True),
        kind="user",
        app_version="0.3.0",
        now=lambda: _NOW,
    )

    _mutate_common(paths)
    with closing(connect(paths.db_path)) as meter:
        meter.execute(
            "UPDATE meter_app_settings SET setting_value = ? "
            "WHERE setting_key = 'test.restore.marker'",
            ("changed-after-backup",),
        )
    with (
        closing(connect_work_log(paths.work_log_db_path)) as work_log,
        work_log_transaction(work_log),
    ):
        work_log.execute("UPDATE work_log_settings SET max_photo_count = 30")
    with closing(connect_shift(paths.shift_db_path)) as shift, shift_transaction(shift):
        shift.execute("UPDATE shift_settings SET week_start_day = 1")
    current_dumps = {path: _dump(path) for path in backup_paths}
    _close_test_databases(paths)
    return FourDatabaseState(paths, bundle_path, backup_dumps, current_dumps)


def _seed_shift_generation_data(connection: sqlite3.Connection, common_db_path: Path) -> None:
    staff = CommonStaff(str(uuid4()), "テスト担当者", True)
    with closing(open_database(common_db_path)) as common_connection:
        common_connection.execute(
            "INSERT INTO staff (staff_id, display_name, is_active, sender_address) "
            "VALUES (?, ?, 1, '')",
            (staff.staff_id, staff.display_name),
        )

    class CommonSettings:
        def list_staff(self, *, include_inactive: bool = False) -> tuple[CommonStaff, ...]:
            return (staff,) if include_inactive or staff.is_active else ()

        def get_timezone(self) -> str:
            return "Asia/Tokyo"

    common = CommonSettings()
    masters = SQLiteShiftMasterRepository(connection)
    months = SQLiteMonthRepository(connection)
    service = ShiftService(common, masters, months)
    service.save_settings(replace(service.get_settings(), accounting_method="split"))
    service.calendar.create_fiscal_year(2027)
    category = next(
        item for item in service.list_employment_categories() if item.condition_type == "regular"
    )
    target_id = service.save_shift_target(
        target_id=None,
        staff_id=staff.staff_id,
        employment_category_id=category.employment_category_id,
        employment_start_date=None,
        employment_end_date=None,
        display_order=0,
        is_active=True,
        attribute_ids=(),
        shift_type_preferences=(),
        monthly_overrides=TargetMonthlyConditionOverrides("regular"),
        availability=(),
    )
    assert service.months is not None
    month_id = service.months.create_month("2027-04", (target_id,))
    service.months.start_drafting(month_id)
    generation = GenerationService(
        months,
        masters,
        common,
        SQLiteGenerationRepository(connection),
        logical_cpu_count=4,
    )
    settings = generation.get_settings()
    generation.save_settings(
        replace(
            settings,
            objective_weights=tuple(
                (term, weight + 1) for term, weight in settings.objective_weights
            ),
        )
    )
    generation.prepare(month_id, GenerationOptions(date(2027, 4, 1), minimize_changes=True))


def _replace_with_common_v1(path: Path) -> None:
    candidate = path.with_name("common-v1.db")
    with closing(sqlite3.connect(candidate, autocommit=True)) as connection:
        for statement in common_migrations._statements(common_migrations._schema_ddl(1)):
            connection.execute(statement)
        connection.execute(
            "INSERT INTO common_settings (singleton, timezone) VALUES (1, ?)",
            (common_migrations.DEFAULT_TIMEZONE,),
        )
        connection.execute("PRAGMA user_version = 1")
    path.unlink()
    candidate.replace(path)


def _prepare_legacy_state(
    data_dir: Path,
    source_path: Path,
    *,
    source_timezone: str = "America/Los_Angeles",
    use_initial_backup: bool = False,
    with_business_date_dependencies: bool = False,
    pure_new_environment: bool = False,
) -> LegacyState:
    paths = AppPaths.from_root(data_dir)
    ensure_dirs(paths)
    migration = None
    if pure_new_environment:
        create_database(paths.common_db_path)
        with closing(
            open_meter_database(
                paths.db_path,
                paths.backup_root,
                backup_timestamp=lambda: "20261201-000000",
            )
        ):
            pass
    else:
        _create_v6_database(paths.db_path)
        migration = _migrate_current(paths)
    if use_initial_backup:
        assert migration is not None
        assert migration.automatic_backup_path is not None
        source_path = migration.automatic_backup_path
    else:
        _create_v6_database(source_path)
        with closing(sqlite3.connect(source_path, autocommit=True)) as connection:
            connection.execute(
                "UPDATE meter_app_settings SET setting_value = ? "
                "WHERE setting_key = 'app.timezone.v1'",
                (source_timezone,),
            )
    if with_business_date_dependencies:
        with closing(connect(paths.db_path)) as connection:
            connection.execute(
                "INSERT INTO reading_cycle_schedule_defaults "
                "(reading_cycle, effective_from_date, schedule_json, created_at) "
                "VALUES (?, ?, ?, ?)",
                ("daily_1x", "2026-01-01", "{}", "2026-01-01"),
            )
    with closing(connect(paths.db_path)) as connection:
        series_row = connection.execute(
            "SELECT source_series_id FROM meter_app_metadata WHERE singleton = 1"
        ).fetchone()
        series_id = str(series_row[0]) if series_row is not None else None
    common_dump = _dump(paths.common_db_path)
    meter_dump = _dump(paths.db_path)
    _close_test_databases(paths)
    return LegacyState(paths, source_path, common_dump, meter_dump, series_id)


def _run(
    tmp_path: Path,
    data_dir: Path,
    *,
    mode: Literal["restore", "startup"],
    bundle_path: Path | None = None,
    kill_point: str = "",
    legacy_restore: bool = False,
    legacy_options: dict[str, str] | None = None,
    include_work_log: bool = False,
    include_shift: bool = False,
) -> ChildResult:
    marker_dir = tmp_path / "markers"
    marker_dir.mkdir(exist_ok=True)
    for marker in (
        "application-created",
        "restore-dialog-opened",
        "legacy-dialog-opened",
        "legacy-restore-confirmed",
        "timezone-dependency-blocked",
    ):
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
            "BM_RESTORE_KIND": "legacy" if legacy_restore else "bundle",
            "BM_INCLUDE_WORK_LOG": "1" if include_work_log else "0",
            "BM_INCLUDE_SHIFT": "1" if include_shift else "0",
            "PYTHONIOENCODING": "utf-8",
        }
    )
    if bundle_path is not None:
        environment["BM_BUNDLE_PATH"] = str(bundle_path)
    if legacy_options:
        environment.update(legacy_options)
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
        (marker_dir / "legacy-dialog-opened").exists(),
        (marker_dir / "legacy-restore-confirmed").exists(),
        (marker_dir / "timezone-dependency-blocked").exists(),
    )


def _mutate_common(paths: AppPaths) -> None:
    with closing(open_database(paths.common_db_path)) as connection, transaction(connection):
        SQLiteSettingsRepository(connection).set_timezone("America/New_York")


def _assert_clean_sidecars(paths: AppPaths) -> None:
    assert not _sidecars(paths.common_db_path)
    assert not _sidecars(paths.db_path)
    assert not _sidecars(paths.work_log_db_path)


def _common_state(
    paths: AppPaths, series_id: str
) -> tuple[str, set[tuple[str, bool]], dict[int, str]]:
    with closing(open_database(paths.common_db_path)) as connection:
        repository = SQLiteSettingsRepository(connection)
        timezone = repository.get_timezone()
        staff = {
            (item.display_name, item.is_active)
            for item in repository.list_staff(include_inactive=True)
        }
        mapping = repository.list_legacy_staff_id_map("meter-reading", series_id)
    return timezone, staff, mapping


def _assert_original_legacy_state(state: LegacyState) -> None:
    paths = state.paths
    assert paths.common_db_path.is_file()
    assert paths.db_path.is_file()
    assert not paths.recovery_pending_path.exists()
    assert _dump(paths.common_db_path) == state.common_dump
    assert _dump(paths.db_path) == state.meter_dump
    assert state.original_series_id is not None
    timezone, staff, mapping = _common_state(paths, state.original_series_id)
    assert timezone == "America/Los_Angeles"
    assert staff == {("担当A", True), ("無効担当", False)}
    assert set(mapping) == {1, 5}
    _close_test_databases(paths)
    _assert_clean_sidecars(paths)


@pytest.mark.parametrize(
    "kill_point",
    ["before_backup_finalize", "applying", "common_replaced", "meter_replaced"],
)
def test_killed_legacy_restore_is_rolled_back_by_the_next_common_entry(
    tmp_path: Path, kill_point: str
) -> None:
    state = _prepare_legacy_state(
        tmp_path / "data",
        tmp_path / "legacy-v6.db",
        source_timezone="Asia/Tokyo",
    )
    paths = state.paths
    source_identity = (state.source_path.read_bytes(), state.source_path.stat().st_mtime_ns)

    killed = _run(
        tmp_path,
        paths.data_dir,
        mode="restore",
        bundle_path=state.source_path,
        kill_point=kill_point,
        legacy_restore=True,
        legacy_options={"BM_LEGACY_CONFIRM_TIMEZONE": "1"},
    )

    assert killed.returncode == KILL_EXIT_CODE, killed.stderr
    assert killed.application_created
    assert killed.restore_dialog_opened
    assert killed.legacy_dialog_opened
    assert killed.legacy_restore_confirmed
    assert paths.common_db_path.exists()
    assert paths.db_path.exists()
    assert paths.recovery_pending_path.exists() is (kill_point != "before_backup_finalize")
    assert (state.source_path.read_bytes(), state.source_path.stat().st_mtime_ns) == source_identity

    _close_test_databases(paths)
    if kill_point == "meter_replaced":
        recovery_killed = _run(
            tmp_path, paths.data_dir, mode="startup", kill_point="recovery_midway"
        )
        assert recovery_killed.returncode == KILL_EXIT_CODE, recovery_killed.stderr
        assert not recovery_killed.application_created
        assert not recovery_killed.restore_dialog_opened
        assert not recovery_killed.legacy_dialog_opened
        assert paths.recovery_pending_path.exists()

    restarted = _run(tmp_path, paths.data_dir, mode="startup")

    assert restarted.returncode == 0, restarted.stderr
    assert restarted.screen == {"visible": True, "current": None}
    assert restarted.application_created
    assert not restarted.restore_dialog_opened
    assert not restarted.legacy_dialog_opened
    _assert_original_legacy_state(state)


@pytest.mark.parametrize(
    (
        "scenario",
        "series_choice",
        "resolutions",
        "source_timezone",
        "use_initial_backup",
        "expected_added",
        "expected_timezone",
        "meter_only",
    ),
    [
        ("same-series", "same", {}, "America/Los_Angeles", False, 0, "America/Los_Angeles", False),
        (
            "existing-and-new-staff",
            "separate",
            {"1": "match:担当A", "5": "new:追加担当"},
            "America/Los_Angeles",
            False,
            1,
            "America/Los_Angeles",
            False,
        ),
        ("adopt-timezone", "separate", {}, "Asia/Tokyo", False, 2, "Asia/Tokyo", False),
        ("meter-only", "same", {}, "America/Los_Angeles", False, 0, "America/Los_Angeles", True),
        (
            "new-v7-environment",
            "separate",
            {},
            "Asia/Tokyo",
            False,
            2,
            "Asia/Tokyo",
            False,
        ),
        (
            "initial-migration-backup",
            "same",
            {},
            "America/Los_Angeles",
            True,
            0,
            "America/Los_Angeles",
            False,
        ),
    ],
)
def test_legacy_restore_succeeds_through_common_entry(
    tmp_path: Path,
    scenario: str,
    series_choice: str,
    resolutions: dict[str, str],
    source_timezone: str,
    use_initial_backup: bool,
    expected_added: int,
    expected_timezone: str,
    meter_only: bool,
) -> None:
    state = _prepare_legacy_state(
        tmp_path / "data",
        tmp_path / f"{scenario}.db",
        source_timezone=source_timezone,
        use_initial_backup=use_initial_backup,
        pure_new_environment=scenario == "new-v7-environment",
    )
    paths = state.paths
    source_identity = (state.source_path.read_bytes(), state.source_path.stat().st_mtime_ns)
    original_common = _dump(paths.common_db_path)

    restored = _run(
        tmp_path,
        paths.data_dir,
        mode="restore",
        bundle_path=state.source_path,
        legacy_restore=True,
        legacy_options={
            "BM_LEGACY_SERIES": series_choice,
            "BM_LEGACY_RESOLUTIONS": json.dumps(resolutions, ensure_ascii=False),
            "BM_LEGACY_CONFIRM_TIMEZONE": "1" if source_timezone != "America/Los_Angeles" else "0",
        },
    )

    assert restored.returncode == 0, restored.stderr
    assert restored.application_created
    assert restored.restore_dialog_opened
    assert restored.legacy_dialog_opened
    assert restored.legacy_restore_confirmed
    assert not paths.recovery_pending_path.exists()
    assert (state.source_path.read_bytes(), state.source_path.stat().st_mtime_ns) == source_identity

    if meter_only:
        assert _dump(paths.common_db_path) == original_common
    with closing(connect(paths.db_path)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)
        restored_series_id = str(
            connection.execute(
                "SELECT source_series_id FROM meter_app_metadata WHERE singleton = 1"
            ).fetchone()[0]
        )
    if series_choice == "same":
        assert restored_series_id == state.original_series_id
    else:
        assert restored_series_id != state.original_series_id
    timezone, staff, mapping = _common_state(paths, restored_series_id)
    assert timezone == expected_timezone
    expected_existing_staff = 0 if scenario == "new-v7-environment" else 2
    assert len(staff) == expected_existing_staff + expected_added
    assert set(mapping) == {1, 5}
    if scenario == "existing-and-new-staff":
        assert ("追加担当", False) in staff
    if scenario in {"adopt-timezone", "new-v7-environment"}:
        assert ("復元担当1", True) in staff
        assert ("復元担当5", False) in staff
    automatic_backups = list(paths.backup_root.glob("automatic-*.zip"))
    assert len(automatic_backups) == 1
    _close_test_databases(paths)
    _assert_clean_sidecars(paths)


@pytest.mark.parametrize("cancel_kind", ["user-cancel", "timezone-dependency"])
def test_cancelled_legacy_restore_keeps_both_databases_unchanged(
    tmp_path: Path, cancel_kind: str
) -> None:
    state = _prepare_legacy_state(
        tmp_path / "data",
        tmp_path / "legacy-v6.db",
        source_timezone=(
            "Asia/Tokyo" if cancel_kind == "timezone-dependency" else "America/Los_Angeles"
        ),
        with_business_date_dependencies=cancel_kind == "timezone-dependency",
    )
    source_identity = (state.source_path.read_bytes(), state.source_path.stat().st_mtime_ns)
    options = (
        {"BM_LEGACY_BLOCK_TIMEZONE": "1", "BM_EXTRA_DEPENDENCY": "1"}
        if cancel_kind == "timezone-dependency"
        else {"BM_LEGACY_CANCEL": "1"}
    )

    cancelled = _run(
        tmp_path,
        state.paths.data_dir,
        mode="restore",
        bundle_path=state.source_path,
        legacy_restore=True,
        legacy_options=options,
    )

    assert cancelled.returncode == 0, cancelled.stderr
    assert cancelled.restore_dialog_opened
    assert cancelled.legacy_dialog_opened
    assert not cancelled.legacy_restore_confirmed
    assert cancelled.timezone_dependency_blocked is (cancel_kind == "timezone-dependency")
    assert (state.source_path.read_bytes(), state.source_path.stat().st_mtime_ns) == source_identity
    assert not state.paths.recovery_pending_path.exists()
    assert _dump(state.paths.common_db_path) == state.common_dump
    assert _dump(state.paths.db_path) == state.meter_dump
    _close_test_databases(state.paths)
    _assert_clean_sidecars(state.paths)


@pytest.mark.parametrize("source_kind", ["v7", "corrupt"])
def test_unsupported_legacy_source_is_rejected_through_common_entry(
    tmp_path: Path, source_kind: str
) -> None:
    state = _prepare_legacy_state(
        tmp_path / "data",
        tmp_path / "unused-v6.db",
    )
    source = tmp_path / f"{source_kind}.db"
    if source_kind == "v7":
        source.write_bytes(state.paths.db_path.read_bytes())
    else:
        source.write_bytes(b"not a SQLite database")
    source_identity = (source.read_bytes(), source.stat().st_mtime_ns)

    rejected = _run(
        tmp_path,
        state.paths.data_dir,
        mode="restore",
        bundle_path=source,
        legacy_restore=True,
    )

    assert rejected.returncode == 0, rejected.stderr
    assert rejected.restore_dialog_opened
    assert not rejected.legacy_dialog_opened
    assert not rejected.legacy_restore_confirmed
    assert (source.read_bytes(), source.stat().st_mtime_ns) == source_identity
    assert _dump(state.paths.common_db_path) == state.common_dump
    assert _dump(state.paths.db_path) == state.meter_dump
    assert not state.paths.recovery_pending_path.exists()
    _close_test_databases(state.paths)
    _assert_clean_sidecars(state.paths)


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


@pytest.mark.parametrize(
    "kill_point",
    [
        "before_backup_finalize",
        "applying",
        "common_replaced",
        "meter_replaced",
        "work_log_replaced",
    ],
)
def test_killed_three_database_restore_is_recovered_as_a_complete_set(
    tmp_path: Path,
    kill_point: str,
) -> None:
    state = _prepare_three_database_state(tmp_path / "data", tmp_path / "three-database.zip")
    paths = state.paths

    killed = _run(
        tmp_path,
        paths.data_dir,
        mode="restore",
        bundle_path=state.bundle_path,
        kill_point=kill_point,
        include_work_log=True,
    )

    assert killed.returncode == KILL_EXIT_CODE, killed.stderr
    assert paths.recovery_pending_path.exists() is (kill_point != "before_backup_finalize")
    expected_partial_state = state.current_dumps.copy()
    if kill_point in {"common_replaced", "meter_replaced", "work_log_replaced"}:
        expected_partial_state[paths.common_db_path] = state.backup_dumps[paths.common_db_path]
    if kill_point in {"meter_replaced", "work_log_replaced"}:
        expected_partial_state[paths.db_path] = state.backup_dumps[paths.db_path]
    if kill_point == "work_log_replaced":
        expected_partial_state[paths.work_log_db_path] = state.backup_dumps[paths.work_log_db_path]
    assert {path: _dump(path) for path in state.current_dumps} == expected_partial_state
    _close_test_databases(paths)

    if kill_point == "work_log_replaced":
        recovery_killed = _run(
            tmp_path,
            paths.data_dir,
            mode="startup",
            kill_point="recovery_midway",
            include_work_log=True,
        )

        assert recovery_killed.returncode == KILL_EXIT_CODE, recovery_killed.stderr
        assert not recovery_killed.application_created
        assert paths.recovery_pending_path.exists()
    restarted = _run(
        tmp_path,
        paths.data_dir,
        mode="startup",
        include_work_log=True,
    )

    assert restarted.returncode == 0, restarted.stderr
    assert restarted.application_created
    assert paths.recovery_pending_path.exists() is False
    _close_test_databases(paths)
    assert {path: _dump(path) for path in state.current_dumps} == state.current_dumps
    _close_test_databases(paths)
    _assert_clean_sidecars(paths)


def test_killed_four_database_restore_after_shift_replacement_recovers_before_startup(
    tmp_path: Path,
) -> None:
    state = _prepare_four_database_state(tmp_path / "data", tmp_path / "four-database.zip")
    paths = state.paths

    killed = _run(
        tmp_path,
        paths.data_dir,
        mode="restore",
        bundle_path=state.bundle_path,
        kill_point="shift_replaced",
        include_work_log=True,
        include_shift=True,
    )

    assert killed.returncode == KILL_EXIT_CODE, killed.stderr
    expected_partial = state.current_dumps.copy()
    for path in (paths.common_db_path, paths.db_path, paths.shift_db_path):
        expected_partial[path] = state.backup_dumps[path]
    assert {path: _dump(path) for path in state.current_dumps} == expected_partial
    assert paths.recovery_pending_path.exists()
    _close_test_databases(paths)

    recovery_killed = _run(
        tmp_path,
        paths.data_dir,
        mode="startup",
        kill_point="recovery_midway",
        include_work_log=True,
        include_shift=True,
    )
    assert recovery_killed.returncode == KILL_EXIT_CODE, recovery_killed.stderr
    assert not recovery_killed.application_created
    assert paths.recovery_pending_path.exists()

    restarted = _run(
        tmp_path,
        paths.data_dir,
        mode="startup",
        include_work_log=True,
        include_shift=True,
    )
    assert restarted.returncode == 0, restarted.stderr
    assert restarted.application_created
    assert not restarted.restore_dialog_opened
    assert not paths.recovery_pending_path.exists()
    _close_test_databases(paths)
    assert {path: _dump(path) for path in state.current_dumps} == state.current_dumps
    _assert_clean_sidecars(paths)


def test_missing_common_database_restores_three_database_bundle_with_safety_copy(
    tmp_path: Path,
) -> None:
    state = _prepare_three_database_state(tmp_path / "data", tmp_path / "three-database.zip")
    paths = state.paths
    paths.common_db_path.unlink()
    _close_test_databases(paths)

    restored = _run(
        tmp_path,
        paths.data_dir,
        mode="restore",
        bundle_path=state.bundle_path,
        include_work_log=True,
    )

    assert restored.returncode == 0, restored.stderr
    assert paths.common_db_path.is_file()
    assert {path: _dump(path) for path in state.backup_dumps} == state.backup_dumps
    assert not list(paths.backup_root.glob("automatic-*.zip"))
    safety_copies = [path for path in paths.safety_backup_root.iterdir() if path.is_dir()]
    assert len(safety_copies) == 1
    assert (safety_copies[0] / "meter-reading.db").is_file()
    assert (safety_copies[0] / "work-log.db").is_file()
    _close_test_databases(paths)
    _assert_clean_sidecars(paths)


def test_common_v1_anomaly_restores_complete_three_database_bundle(
    tmp_path: Path,
) -> None:
    state = _prepare_three_database_state(tmp_path / "data", tmp_path / "three-database.zip")
    paths = state.paths
    _replace_with_common_v1(paths.common_db_path)
    _close_test_databases(paths)

    restored = _run(
        tmp_path,
        paths.data_dir,
        mode="restore",
        bundle_path=state.bundle_path,
        include_work_log=True,
    )

    assert restored.returncode == 0, restored.stderr
    assert {path: _dump(path) for path in state.backup_dumps} == state.backup_dumps
    assert not paths.recovery_pending_path.exists()
    automatic_backups = list(paths.backup_root.glob("automatic-*.zip"))
    assert len(automatic_backups) == 1
    common = inspect_bundle_archive(automatic_backups[0]).database("common")
    assert common is not None
    assert common.schema_version == 1
    _close_test_databases(paths)
    _assert_clean_sidecars(paths)


def test_interrupted_restore_from_missing_common_recovers_to_safe_original_state(
    tmp_path: Path,
) -> None:
    state = _prepare_three_database_state(tmp_path / "data", tmp_path / "three-database.zip")
    paths = state.paths
    paths.common_db_path.unlink()
    before = {path: state.current_dumps[path] for path in (paths.db_path, paths.work_log_db_path)}

    killed = _run(
        tmp_path,
        paths.data_dir,
        mode="restore",
        bundle_path=state.bundle_path,
        kill_point="work_log_replaced",
        include_work_log=True,
    )

    assert killed.returncode == KILL_EXIT_CODE, killed.stderr
    assert paths.recovery_pending_path.exists()
    _close_test_databases(paths)
    restarted = _run(
        tmp_path,
        paths.data_dir,
        mode="startup",
        include_work_log=True,
    )

    assert restarted.returncode == 0, restarted.stderr
    assert not paths.common_db_path.exists()
    assert not paths.recovery_pending_path.exists()
    assert {path: _dump(path) for path in before} == before
    _close_test_databases(paths)
    _assert_clean_sidecars(paths)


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


def test_four_database_backup_round_trip_estimate_and_automatic_restore(
    tmp_path: Path,
) -> None:
    state = _prepare_four_database_state(
        tmp_path / "data", tmp_path / "initial.zip", include_generation_data=True
    )
    paths = state.paths
    databases = _registered_databases(paths, include_work_log=True, include_shift=True)
    output = tmp_path / "estimated-four-database.zip"
    snapshot_bytes = sum(
        backup_bundle_module.database_size(database.path) for database in databases.values()
    )
    validation_snapshot_bytes = backup_bundle_module.database_size(paths.common_db_path)
    archive_overhead = max(
        backup_bundle_module._ARCHIVE_OVERHEAD_BYTES
        + backup_bundle_module._ARCHIVE_ENTRY_OVERHEAD_BYTES * (len(databases) + 1),
        snapshot_bytes // 100,
    )
    required_bytes = snapshot_bytes + validation_snapshot_bytes + snapshot_bytes + archive_overhead
    expected_free = required_bytes + max(1024 * 1024, int(required_bytes * 0.1))
    checked: list[Path] = []

    manifest = create_backup_bundle(
        output,
        databases,
        kind="user",
        app_version="0.3.0",
        now=lambda: _NOW,
        disk_usage=lambda path: checked.append(path) or _DiskUsage(expected_free),
    )
    assert checked == [output.parent]
    assert {item.database_id for item in manifest.databases} == {
        "common",
        "meter-reading",
        "shift",
        "work-log",
    }
    with closing(open_database(paths.common_db_path)) as common, transaction(common):
        SQLiteSettingsRepository(common).set_timezone("Europe/London")
    with closing(connect(paths.db_path)) as meter:
        meter.execute(
            "UPDATE meter_app_settings SET setting_value = ? "
            "WHERE setting_key = 'test.restore.marker'",
            ("changed-again",),
        )
    with (
        closing(connect_work_log(paths.work_log_db_path)) as work_log,
        work_log_transaction(work_log),
    ):
        work_log.execute("UPDATE work_log_settings SET max_photo_count = 40")
    with closing(connect_shift(paths.shift_db_path)) as shift, shift_transaction(shift):
        shift.execute("UPDATE shift_settings SET week_start_day = 2")
    before_restore = {
        path: _dump(path)
        for path in (
            paths.common_db_path,
            paths.db_path,
            paths.work_log_db_path,
            paths.shift_db_path,
        )
    }
    _close_test_databases(paths)

    restored = _run(
        tmp_path,
        paths.data_dir,
        mode="restore",
        bundle_path=output,
        include_work_log=True,
        include_shift=True,
    )
    assert restored.returncode == 0, restored.stderr
    assert restored.restore_dialog_opened
    _close_test_databases(paths)
    assert {path: _dump(path) for path in state.current_dumps} == state.current_dumps
    with closing(open_shift_database(paths.shift_db_path)) as shift:
        assert shift.execute(
            "SELECT COUNT(*) FROM shift_generation_runs WHERE status = 'running'"
        ).fetchone() == (1,)
        assert shift.execute("SELECT COUNT(*) FROM shift_objective_weights").fetchone()[0] > 0
    automatic_backups = list(paths.backup_root.glob("automatic-*.zip"))
    assert len(automatic_backups) == 1
    assert {
        item.database_id for item in inspect_bundle_archive(automatic_backups[0]).databases
    } == {"common", "meter-reading", "shift", "work-log"}
    _close_test_databases(paths)

    automatic_restore = _run(
        tmp_path,
        paths.data_dir,
        mode="restore",
        bundle_path=automatic_backups[0],
        include_work_log=True,
        include_shift=True,
    )
    assert automatic_restore.returncode == 0, automatic_restore.stderr
    _close_test_databases(paths)
    assert {path: _dump(path) for path in before_restore} == before_restore
    _assert_clean_sidecars(paths)


@pytest.mark.parametrize("include_work_log", [False, True])
def test_restore_without_shift_database_preserves_current_shift_database(
    tmp_path: Path, include_work_log: bool
) -> None:
    if include_work_log:
        state = _prepare_three_database_state(tmp_path / "data", tmp_path / "three-database.zip")
    else:
        pair = _prepare_pair(tmp_path / "data", tmp_path / "two-database.zip")
        state = ThreeDatabaseState(
            pair.paths,
            pair.bundle_path,
            {
                pair.paths.common_db_path: pair.common_dump,
                pair.paths.db_path: pair.meter_dump,
            },
            {},
        )
    paths = state.paths
    with closing(open_shift_database(paths.shift_db_path)) as shift:
        shift.execute("UPDATE shift_settings SET week_start_day = 0")
    shift_before = _dump(paths.shift_db_path)
    _close_test_databases(paths)

    restored = _run(
        tmp_path,
        paths.data_dir,
        mode="restore",
        bundle_path=state.bundle_path,
        include_work_log=include_work_log,
        include_shift=True,
    )

    assert restored.returncode == 0, restored.stderr
    _close_test_databases(paths)
    assert _dump(paths.shift_db_path) == shift_before


def test_restore_only_bundle_cleans_orphan_shift_sidecar_and_restores_all_databases(
    tmp_path: Path,
) -> None:
    state = _prepare_four_database_state(tmp_path / "data", tmp_path / "four-database.zip")
    paths = state.paths
    paths.common_db_path.unlink()
    paths.shift_db_path.unlink()
    orphan_sidecar = Path(f"{paths.shift_db_path}-wal")
    orphan_sidecar.write_bytes(b"orphan")
    _close_test_databases(paths)

    restored = _run(
        tmp_path,
        paths.data_dir,
        mode="restore",
        bundle_path=state.bundle_path,
        include_work_log=True,
        include_shift=True,
    )

    assert restored.returncode == 0, restored.stderr
    assert restored.restore_dialog_opened
    assert paths.common_db_path.is_file()
    assert paths.shift_db_path.is_file()
    assert not orphan_sidecar.exists()
    _close_test_databases(paths)
    assert {path: _dump(path) for path in state.backup_dumps} == state.backup_dumps


def test_uncreated_shift_database_is_not_added_to_backup_bundle(tmp_path: Path) -> None:
    state = _prepare_three_database_state(tmp_path / "data", tmp_path / "three-database.zip")
    paths = state.paths
    assert not paths.shift_db_path.exists()
    bundle_path = tmp_path / "with-uncreated-shift-registration.zip"

    manifest = create_backup_bundle(
        bundle_path,
        _registered_databases(paths, include_work_log=True, include_shift=True),
        kind="user",
        app_version="0.3.0",
        now=lambda: _NOW,
    )

    assert {item.database_id for item in manifest.databases} == {
        "common",
        "meter-reading",
        "work-log",
    }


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
