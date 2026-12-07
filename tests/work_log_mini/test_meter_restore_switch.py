from __future__ import annotations

import json
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from decimal import Decimal
from functools import partial
from pathlib import Path

import pytest
from PySide6.QtCore import QDate
from PySide6.QtWidgets import QDialog

from building_manager_mini.core.legacy_restore import (
    AddNewStaff,
    LegacyRestoreChoices,
    build_legacy_restore_plan,
)
from building_manager_mini.db.backup_bundle import create_backup_bundle
from building_manager_mini.db.migrations import open_database
from building_manager_mini.db.migrations import open_database_readonly as open_common_readonly
from building_manager_mini.db.settings_repository import SQLiteSettingsRepository
from building_manager_mini.entrypoint import create_backup_restore_service
from building_manager_mini.paths import AppPaths, ensure_dirs
from building_manager_mini.startup import (
    register_backup_databases,
    register_recovery_databases,
    validate_recovery_databases,
)
from building_manager_mini.ui.application_host import ApplicationHostWindow
from meter_reading_mini.app_context import CommonStaffRepositoryAdapter, create_app_context
from meter_reading_mini.core.contract_models import ResultStatus
from meter_reading_mini.core.meter_reading_sync_repositories import ManualReadingInput
from meter_reading_mini.core.reading_write_orchestration import ReadingWriteOrchestrationService
from meter_reading_mini.db.connection import connect as connect_meter
from meter_reading_mini.db.connection import transaction as meter_transaction
from meter_reading_mini.db.repositories import SQLiteRepository
from meter_reading_mini.public_api import create_reader
from meter_reading_mini.runtime import (
    MeterReadingRuntime,
    MeterRuntimeDependencies,
    meter_backup_databases,
    meter_legacy_restore_database,
    meter_recovery_databases,
)
from meter_reading_mini.ui.main_window import MainWindow
from tests.meter_reading_mini.test_initial_migration import _create_v6_database, _migrate_current
from work_log_mini.core.contracts import ClientMeterItemRecord, JournalMeterComparisonState
from work_log_mini.core.service import WorkLogService
from work_log_mini.db.connection import connect as connect_work_log
from work_log_mini.db.migrations import create_database as create_work_log_database
from work_log_mini.db.repositories import SQLiteJournalRepository
from work_log_mini.runtime import (
    WorkLogRuntime,
    WorkLogRuntimeDependencies,
    _CommonSettingsAdapter,
    work_log_backup_databases,
    work_log_recovery_databases,
)
from work_log_mini.ui.journal_editor_dialog import JournalEditorDialog
from work_log_mini.ui.work_log_page import WorkLogPage

CLIENT_ID = "00000000-0000-4000-8000-000000000001"
BUSINESS_DATE = date(2026, 2, 4)
SCHEDULED_AT = datetime(2026, 2, 4, 16, tzinfo=UTC)
NOW = datetime(2026, 2, 5, 20, tzinfo=UTC)
DEFINITION_ID = "restore-definition"
PLAN_ID = "restore-plan"


@dataclass(frozen=True)
class _Environment:
    paths: AppPaths
    legacy: Path
    series_id: str
    staff_id: str


@pytest.fixture
def integrated_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Environment:
    paths = AppPaths.from_root(tmp_path / "data")
    ensure_dirs(paths)
    _create_v6_database(paths.db_path)
    with closing(sqlite3.connect(paths.db_path, autocommit=True)) as connection:
        connection.execute(
            "INSERT INTO physical_meters VALUES ('m', 'l', '場所', '計器', 'water', NULL, 1)"
        )
        connection.execute(
            "INSERT INTO measurement_definitions VALUES "
            "(?, 'l', 'm', '測定', 'water', 'm3', 'decimal_string', '1', 2, NULL, "
            "NULL, 'raw_only', 'daily_1x', 'operational', '2026-02-04', 1)",
            (DEFINITION_ID,),
        )
        connection.execute(
            "INSERT INTO meter_assignments VALUES "
            "(?, 'm', '2026-02-04 00:00:00', NULL, '1', NULL, NULL)",
            (DEFINITION_ID,),
        )
        connection.execute(
            "INSERT INTO reading_cycle_schedule_defaults VALUES (?, ?, ?, ?)",
            (
                "daily_1x",
                "2026-02-04",
                '{"reading_sessions":[{"reading_session":"08:00","day_offset":0}]}',
                "2026-02-04 00:00:00",
            ),
        )
        connection.execute(
            "INSERT INTO reading_session_release_offsets VALUES "
            "('08:00', '2026-02-04', 0, '2026-02-04 00:00:00')"
        )
        connection.execute(
            "INSERT INTO planned_readings "
            "(planned_reading_id, measurement_definition_id, meter_id, location_id, "
            "business_date, release_date, reading_session, scheduled_at, task_state) "
            "VALUES (?, ?, 'm', 'l', '2026-02-04', '2026-02-04', '08:00', "
            "'2026-02-04 16:00:00', 'completed')",
            (PLAN_ID, DEFINITION_ID),
        )
        connection.execute(
            "INSERT INTO reading_transactions VALUES "
            "(?, 'measured', '2026-02-04 16:00:00', '2026-02-04 17:00:00', "
            "'12', NULL, NULL, NULL, '', '担当A', 'signature', NULL, 'manual', 1)",
            (PLAN_ID,),
        )
    migration = _migrate_current(paths)
    assert migration.automatic_backup_path is not None
    legacy = migration.automatic_backup_path
    with closing(open_database(paths.common_db_path)) as common:
        common.execute("INSERT INTO clients VALUES (?, '建物', 0, 1)", (CLIENT_ID,))
        staff_id = SQLiteSettingsRepository(common).list_staff(include_inactive=False)[0].staff_id
    with closing(connect_meter(paths.db_path)) as meter:
        series_id = meter.execute("SELECT source_series_id FROM meter_app_metadata").fetchone()[0]
    create_work_log_database(paths.work_log_db_path)
    monkeypatch.setattr("work_log_mini.core.service.utc_now", lambda: NOW)
    monkeypatch.setattr("work_log_mini.runtime.utc_now", lambda: NOW)
    return _Environment(paths, legacy, series_id, staff_id)


def _write_reading(environment: _Environment, value: str, now: datetime = NOW) -> None:
    with (
        closing(connect_meter(environment.paths.db_path)) as connection,
        closing(open_common_readonly(environment.paths.common_db_path)) as common,
    ):
        repository = SQLiteRepository(connection)
        writer = ReadingWriteOrchestrationService(
            repository,
            repository,
            repository,
            planned_reading_repository=repository,
            assignment_repository=repository,
            boundary_repository=repository,
            boundary_maintenance_repository=repository,
            staff_repository=CommonStaffRepositoryAdapter(SQLiteSettingsRepository(common)),
            transaction_factory=partial(meter_transaction, connection),
            now_provider=lambda: now,
        )
        result = writer.save_manual_reading(
            ManualReadingInput(PLAN_ID, ResultStatus.MEASURED, SCHEDULED_AT, Decimal(value), None),
            staff_id=environment.staff_id,
        )
        assert result.accepted


@contextmanager
def _work_service(environment: _Environment):
    with (
        closing(open_database(environment.paths.common_db_path)) as common,
        closing(connect_work_log(environment.paths.work_log_db_path)) as connection,
    ):
        repository = SQLiteJournalRepository(connection)
        yield WorkLogService(
            _CommonSettingsAdapter(SQLiteSettingsRepository(common)),
            repository,
            meter_reader_factory=lambda zone: create_reader(
                environment.paths.db_path, zone, lambda: NOW
            ),
            meter_settings_repository=repository,
        )


def _save_snapshot(environment: _Environment) -> str:
    with _work_service(environment) as service:
        item = ClientMeterItemRecord(
            "item",
            CLIENT_ID,
            environment.series_id,
            "definition",
            DEFINITION_ID,
            "day_readings",
            False,
            "検針",
            0,
        )
        service.save_client_meter_settings(
            CLIENT_ID, environment.series_id, [DEFINITION_ID], [item]
        )
        journal = service.create_journal(CLIENT_ID, BUSINESS_DATE, environment.staff_id)
        preview = service.preview_meter_import(journal.journal_id)
        assert len(preview) == 1 and preview[0].error is None
        staged = service.merge_meter_import(journal.journal_id, [], preview)
        service.save_journal(journal.journal_id, [], environment.staff_id, staged)
        assert service.recompare_journal_meter_items(journal.journal_id)[0].state is (
            JournalMeterComparisonState.MATCH
        )
        return journal.journal_id


def _restore_service(environment: _Environment):
    paths = environment.paths
    app_backups = dict(meter_backup_databases(paths.data_dir))
    app_backups.update(work_log_backup_databases(paths.data_dir))
    app_recovery = dict(meter_recovery_databases(paths.data_dir))
    app_recovery.update(work_log_recovery_databases(paths.data_dir))
    backups = register_backup_databases(paths, app_backups)
    recovery = register_recovery_databases(paths, app_recovery)
    return create_backup_restore_service(
        paths,
        backups,
        recovery,
        business_date_dependencies={"meter-reading": lambda: True, "work-log": lambda: True},
        skip_automatic_backup=lambda _snapshots: False,
        validate_set=lambda: validate_recovery_databases(recovery),
        app_version="0.3.0",
        legacy_restore_database=meter_legacy_restore_database(),
    )


@pytest.mark.parametrize("restore_kind", ["bundle", "legacy"])
@pytest.mark.parametrize("separate", [False, True])
def test_restored_meter_database_is_recompared_without_changing_journal(
    integrated_environment: _Environment,
    tmp_path: Path,
    restore_kind: str,
    separate: bool,
    qapp,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    environment = integrated_environment
    paths = environment.paths
    _write_reading(environment, "12", NOW)
    archive = tmp_path / "previous.zip"
    backups = register_backup_databases(paths, meter_backup_databases(paths.data_dir))
    create_backup_bundle(archive, backups, kind="user", app_version="0.3.0", now=lambda: NOW)
    _write_reading(environment, "25", NOW.replace(hour=21))
    journal_id = _save_snapshot(environment)
    with _work_service(environment) as service:
        before = service.get_journal_meter_items(journal_id)
        assert '"25"' in before[0].value_json

    with closing(connect_work_log(paths.work_log_db_path)) as connection:
        before_dump = tuple(connection.iterdump())

    restore = _restore_service(environment)
    if restore_kind == "bundle":
        if separate:
            separate_meter = tmp_path / "separate.db"
            with (
                closing(connect_meter(paths.db_path)) as meter,
                closing(sqlite3.connect(separate_meter, autocommit=True)) as copy,
            ):
                meter.backup(copy)
            with closing(connect_meter(separate_meter)) as meter:
                meter.execute(
                    "UPDATE meter_app_metadata SET source_series_id = ?",
                    ("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",),
                )
            separate_common = tmp_path / "separate-common.db"
            with (
                closing(open_database(paths.common_db_path)) as common,
                closing(sqlite3.connect(separate_common, autocommit=True)) as copy,
            ):
                common.backup(copy)
            with closing(open_database(separate_common)) as common:
                common.execute(
                    "UPDATE staff_legacy_id_map SET source_database_id = ? "
                    "WHERE source_application = ?",
                    ("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb", "meter-reading"),
                )
            archive = tmp_path / "separate.zip"
            separate_backups = dict(backups)
            separate_backups["common"] = replace(backups["common"], path=separate_common)
            separate_backups["meter-reading"] = replace(
                backups["meter-reading"], path=separate_meter
            )
            create_backup_bundle(
                archive, separate_backups, kind="user", app_version="0.3.0", now=lambda: NOW
            )
        session = restore.prepare_restore(archive)
        assert session.preview.replacement_database_ids == ("common", "meter-reading")
    else:
        context = restore.inspect_legacy_restore_source(environment.legacy)
        choices = (
            LegacyRestoreChoices(
                "separate",
                tuple(
                    AddNewStaff(item.legacy_staff_id, f"復元担当{item.legacy_staff_id}")
                    for item in context.legacy_staff
                ),
            )
            if separate
            else LegacyRestoreChoices("same")
        )
        session = restore.prepare_legacy_restore(
            environment.legacy, build_legacy_restore_plan(context, choices)
        )
        assert session.preview.plan.replacement_database_ids == (
            ("common", "meter-reading") if separate else ("meter-reading",)
        )
    restore.restore(session)

    with _work_service(environment) as service:
        assert service.get_journal_meter_items(journal_id) == before
        comparison = service.recompare_journal_meter_items(journal_id)[0]
        if separate:
            assert comparison.state is JournalMeterComparisonState.SOURCE_MISSING
            assert comparison.detail == "別系統"
            assert not comparison.can_update
        else:
            assert comparison.state is JournalMeterComparisonState.CHANGED
            assert comparison.latest_value_json is not None
            assert json.loads(comparison.latest_value_json) != json.loads(before[0].value_json)
            assert '"12"' in comparison.latest_value_json
        page = WorkLogPage(service)
        dialogs: list[JournalEditorDialog] = []

        def execute(dialog: JournalEditorDialog) -> int:
            dialogs.append(dialog)
            dialog.show()
            qapp.processEvents()
            dialog.hide()
            return QDialog.DialogCode.Rejected

        monkeypatch.setattr(JournalEditorDialog, "exec", execute)
        try:
            page.staff_combo.setCurrentIndex(0)
            page.business_date_edit.setDate(QDate(2026, 2, 4))
            page._open_selected_date()
            qapp.processEvents()
            note = dialogs[-1].meter_list.item(0).text()
            if separate:
                assert "取得元で削除・無効化" in note and "別系統" in note
            else:
                assert "差分あり" in note and "25" in note and "12" in note
        finally:
            page.close()
    with closing(connect_work_log(paths.work_log_db_path)) as connection:
        assert tuple(connection.iterdump()) == before_dump


def test_switching_back_to_work_log_displays_corrected_meter_value(
    integrated_environment: _Environment, qapp, monkeypatch: pytest.MonkeyPatch
) -> None:
    environment = integrated_environment
    _write_reading(environment, "12")
    journal_id = _save_snapshot(environment)
    runtime = WorkLogRuntime(
        environment.paths,
        dependencies=WorkLogRuntimeDependencies(),
        open_common_settings=lambda: None,
        open_backup_restore=lambda: None,
    )
    clock = [NOW]
    monkeypatch.setattr(
        "meter_reading_mini.runtime.create_app_context",
        partial(create_app_context, clock=lambda: clock[0]),
    )
    meter_runtime = MeterReadingRuntime(
        environment.paths,
        None,
        dependencies=MeterRuntimeDependencies(),
    )
    host = ApplicationHostWindow(
        (("meter-reading", "検針"), ("work-log", "業務日誌")),
        opener=lambda app: (
            runtime.open_screen() if app == "work-log" else meter_runtime.open_screen()
        ),
        on_selected=lambda _app: None,
        on_error=lambda error: pytest.fail(str(error)),
    )
    dialogs: list[JournalEditorDialog] = []

    def execute(dialog: JournalEditorDialog) -> int:
        dialogs.append(dialog)
        dialog.show()
        qapp.processEvents()
        dialog.hide()
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(JournalEditorDialog, "exec", execute)
    try:
        host.show()
        assert host.open_application("work-log")
        page = host.current_page
        assert isinstance(page, WorkLogPage)
        page.staff_combo.setCurrentIndex(0)
        page.business_date_edit.setDate(QDate(2026, 2, 4))
        page._open_selected_date()
        qapp.processEvents()
        assert "一致" in dialogs[-1].meter_list.item(0).text()
        assert host.open_application("meter-reading")
        meter_page = host.current_page
        assert isinstance(meter_page, MainWindow)
        clock[0] = NOW.replace(hour=21)
        result = meter_page._services.reading_writer.save_manual_reading(
            ManualReadingInput(PLAN_ID, ResultStatus.MEASURED, SCHEDULED_AT, Decimal("25"), None),
            staff_id=environment.staff_id,
        )
        assert result.accepted
        assert host.open_application("work-log")
        qapp.processEvents()
        assert host.current_page is page
        page._open_selected_date()
        text = dialogs[-1].meter_list.item(0).text()
        assert "差分あり" in text and "12" in text and "25" in text
        with _work_service(environment) as service:
            assert '"12"' in service.get_journal_meter_items(journal_id)[0].value_json
    finally:
        host.close()
        runtime.shutdown()
        meter_runtime.shutdown()
