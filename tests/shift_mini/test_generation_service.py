from __future__ import annotations

import json
import sqlite3
import time
from contextlib import closing
from dataclasses import replace
from datetime import date
from pathlib import Path
from threading import Event
from uuid import uuid4

import pytest
from PySide6.QtTest import QSignalSpy

from shift_mini.core.common_settings import CommonStaff
from shift_mini.core.generation_contracts import (
    GenerationOptions,
    GenerationOutcome,
    GenerationParameters,
    GenerationProgress,
    GenerationStage,
    GenerationStatus,
    GenerationStopReason,
    InfeasibilityCandidate,
    InfeasibilityScope,
    ProgressCallback,
    StopToken,
)
from shift_mini.core.generation_service import (
    GenerationService,
    default_generation_start_date,
)
from shift_mini.core.master_contracts import (
    TargetMonthlyConditionOverrides,
    TargetShiftTypePreference,
)
from shift_mini.core.month_contracts import ShiftAssignment
from shift_mini.core.month_service import ShiftMonthService
from shift_mini.core.month_snapshot import parse_month_snapshot, snapshot_json, snapshot_sha256
from shift_mini.core.objective import ObjectiveTerm, default_objective_weights
from shift_mini.core.problem import ShiftProblem
from shift_mini.core.service import ShiftService
from shift_mini.db import migrations
from shift_mini.db.generation_repositories import SQLiteGenerationRepository
from shift_mini.db.integrity import (
    _validate_generation_data,
    validate_database,
    validate_database_version,
)
from shift_mini.db.migrations import initialize_schema, open_database, validate_schema_version
from shift_mini.db.month_repositories import SQLiteMonthRepository
from shift_mini.db.repositories import SQLiteShiftMasterRepository
from shift_mini.solver.cp_sat import CpSatShiftSolver
from shift_mini.ui.generation_dialogs import (
    GenerationHistoryDialog,
    GenerationProgressDialog,
    GenerationResultDialog,
)
from shift_mini.ui.generation_worker import GenerationWorker
from shift_mini.ui.main_window import ShiftMainWindow


class _Common:
    def __init__(self, staff: tuple[CommonStaff, ...]) -> None:
        self.staff = staff

    def list_staff(self, *, include_inactive: bool = False) -> tuple[CommonStaff, ...]:
        return tuple(item for item in self.staff if include_inactive or item.is_active)

    def get_timezone(self) -> str:
        return "Asia/Tokyo"


@pytest.fixture
def generation_environment(tmp_path):
    connection = open_database(tmp_path / "shift.db")
    staff = CommonStaff(str(uuid4()), "生成試験担当者", True)
    common = _Common((staff,))
    masters = SQLiteShiftMasterRepository(connection)
    months = SQLiteMonthRepository(connection)
    master_service = ShiftService(common, masters, months)
    master_service.save_settings(replace(master_service.get_settings(), accounting_method="split"))
    connection.execute(
        "UPDATE shift_types SET start_time = '09:00', end_time = '17:00', "
        "credited_hours_start = '8' WHERE name = '日勤'"
    )
    fiscal_year = master_service.calendar.create_fiscal_year(2026)
    category = next(
        item
        for item in master_service.list_employment_categories()
        if item.condition_type == "regular"
    )
    master_service.calendar.save_calendar_month_value(
        fiscal_year.fiscal_year_id,
        1,
        category.employment_category_id,
        8,
        "160",
    )
    target_id = master_service.save_shift_target(
        target_id=None,
        staff_id=staff.staff_id,
        employment_category_id=category.employment_category_id,
        employment_start_date=None,
        employment_end_date=None,
        display_order=0,
        is_active=True,
        attribute_ids=(),
        shift_type_preferences=tuple(
            TargetShiftTypePreference(item.shift_type_id, "normal")
            for item in master_service.list_shift_types()
            if item.name in {"日勤", "公休"}
        ),
        monthly_overrides=TargetMonthlyConditionOverrides("regular"),
        availability=(),
    )
    month_service = ShiftMonthService(months, masters, common)
    shift_month_id = month_service.create_month("2027-01", (target_id,))
    month_service.start_drafting(shift_month_id)
    repository = SQLiteGenerationRepository(connection)
    generation = GenerationService(
        months,
        masters,
        common,
        repository,
        logical_cpu_count=4,
    )
    try:
        yield connection, generation, months, shift_month_id
    finally:
        connection.close()


def _solve(generation: GenerationService, shift_month_id: str, start_day: int = 1):
    prepared = generation.prepare(
        shift_month_id, GenerationOptions(date(2027, 1, start_day), False)
    ).prepared
    outcome = CpSatShiftSolver().solve(
        prepared.problem,
        prepared.options,
        GenerationParameters(
            2,
            prepared.parameters.configured_worker_count,
            1,
            0,
            prepared.parameters.objective_weights,
        ),
        lambda _: None,
        _NeverStop(),
    )
    return prepared, generation.complete(prepared, outcome)


def _generation_window(
    connection: sqlite3.Connection,
    generation: GenerationService,
    months: SQLiteMonthRepository,
    month_id: str,
) -> ShiftMainWindow:
    target = months.list_targets(month_id)[0]
    service = ShiftService(
        _Common((CommonStaff(target.staff_id, target.staff_name_snapshot, True),)),
        SQLiteShiftMasterRepository(connection),
        months,
    )
    window = ShiftMainWindow(
        service,
        open_common_settings=lambda: None,
        open_backup_restore=lambda: None,
    )
    window.configure_generation(generation, on_state_changed=lambda _active: None)
    return window


class _NeverStop:
    def is_stop_requested(self) -> bool:
        return False


def test_prepare_complete_and_adopt_preserves_start_boundary_and_records_history(
    generation_environment,
) -> None:
    connection, generation, months, month_id = generation_environment
    preparation = generation.prepare(month_id, GenerationOptions(date(2027, 1, 3), True))
    prepared = preparation.prepared
    preview = generation.preview(month_id, date(2027, 1, 3))
    _validate_generation_data(connection)

    assert preparation.empty_before_start_count == 2
    assert preview.empty_before_start_count == 2
    assert not preview.previous_month_confirmed
    assert preview.snapshot_format_version == 3
    assert prepared.previous_month_confirmed is False
    assert prepared.parameters.worker_count == 2
    outcome = CpSatShiftSolver().solve(
        prepared.problem,
        prepared.options,
        replace(prepared.parameters, worker_count=1, time_limit_seconds=2),
        lambda _: None,
        _NeverStop(),
    )
    completed = generation.complete(prepared, outcome)
    _validate_generation_data(connection)

    assert completed.status in {"optimal", "feasible"}, completed.infeasibility_candidates
    assert completed.evaluator_mismatch is False, (
        outcome.objective_value,
        outcome.objective_breakdown,
        generation._evaluate_outcome(prepared, outcome),
    )
    assert completed.infeasibility_candidates == ()
    assert completed.assignments
    changed = generation.adopt(completed.generation_run_id)
    _validate_generation_data(connection)
    assert changed > 0
    assert generation.list_runs(month_id)[0].adoption_status == "adopted"
    target = months.list_targets(month_id)[0]
    saved = months.list_assignments(target.shift_month_target_id)
    assert all(item.assignment_date >= "2027-01-03" for item in saved)
    assert len(saved) == 29
    assert connection.execute(
        "SELECT status, adoption_status FROM shift_generation_runs WHERE generation_run_id = ?",
        (completed.generation_run_id,),
    ).fetchone() == (completed.status, "adopted")


def test_generation_worker_forwards_progress_and_completes_on_qthread(
    generation_environment, qtbot
) -> None:
    _connection, generation, _months, month_id = generation_environment
    prepared = generation.prepare(month_id, GenerationOptions(date(2027, 1, 1), False)).prepared
    result = GenerationOutcome(
        GenerationStatus.UNKNOWN,
        GenerationStopReason.TIME_LIMIT,
        (),
        None,
        (),
        3,
        7,
    )

    class FakeSolver:
        def solve(
            self,
            problem: ShiftProblem,
            options: GenerationOptions,
            parameters: GenerationParameters,
            on_progress: ProgressCallback,
            stop_token: StopToken,
        ) -> GenerationOutcome:
            del problem, options, parameters, stop_token
            on_progress(GenerationProgress(GenerationStage.FEASIBILITY_SEARCH, 0.1, None))
            return result

    worker = GenerationWorker(FakeSolver(), prepared)
    progress = GenerationProgressDialog()
    worker.progress.connect(progress.update_progress)
    completed = QSignalSpy(worker.completed)
    worker.start()
    qtbot.waitUntil(lambda: completed.count() == 1, timeout=5000)
    assert worker.wait(5000)
    assert progress.stage_label.text() == "実行可能解を探索中"
    assert worker.outcome == result
    progress.finish()
    progress.close()
    assert generation.complete(prepared, result).status == "unknown"


def test_generation_worker_stop_is_forwarded_to_result_dialog(
    generation_environment, qtbot, monkeypatch: pytest.MonkeyPatch
) -> None:
    connection, generation, months, month_id = generation_environment
    prepared = generation.prepare(month_id, GenerationOptions(date(2027, 1, 1), False)).prepared
    result = GenerationOutcome(
        GenerationStatus.UNKNOWN,
        GenerationStopReason.USER_STOP,
        (),
        None,
        (),
        0,
        0,
    )

    class StopAwareSolver:
        def solve(
            self,
            problem: ShiftProblem,
            options: GenerationOptions,
            parameters: GenerationParameters,
            on_progress: ProgressCallback,
            stop_token: StopToken,
        ) -> GenerationOutcome:
            del problem, options, parameters
            on_progress(GenerationProgress(GenerationStage.FEASIBILITY_SEARCH, 0.1, None))
            while not stop_token.is_stop_requested():
                time.sleep(0.001)
            return result

    worker = GenerationWorker(StopAwareSolver(), prepared)
    worker.progress.connect(lambda _progress: worker.request_stop())
    completed = QSignalSpy(worker.completed)
    worker.start()
    qtbot.waitUntil(lambda: completed.count() == 1, timeout=5000)
    assert worker.wait(5000)
    assert worker.outcome == result
    assert worker.is_stop_requested()

    shown: list[bool] = []

    def reject_result(dialog: GenerationResultDialog) -> int:
        dialog.reject()
        shown.append(True)
        return dialog.result()

    monkeypatch.setattr(GenerationResultDialog, "exec", reject_result)
    window = _generation_window(connection, generation, months, month_id)
    window._worker = worker
    window._prepared = prepared
    window._finish_worker(worker.outcome, None)

    assert shown == [True]
    assert generation.list_runs(month_id)[0].stop_reason == "user_stop"
    window.close()


def test_main_window_shutdown_waits_for_worker_and_finishes_history(
    generation_environment, qtbot
) -> None:
    connection, generation, months, month_id = generation_environment
    prepared = generation.prepare(month_id, GenerationOptions(date(2027, 1, 1), False)).prepared
    started = Event()
    result = GenerationOutcome(
        GenerationStatus.UNKNOWN,
        GenerationStopReason.USER_STOP,
        (),
        None,
        (),
        0,
        0,
    )

    class StopAwareSolver:
        def solve(
            self,
            problem: ShiftProblem,
            options: GenerationOptions,
            parameters: GenerationParameters,
            on_progress: ProgressCallback,
            stop_token: StopToken,
        ) -> GenerationOutcome:
            del problem, options, parameters
            on_progress(GenerationProgress(GenerationStage.MODEL_BUILDING, 0.0, None))
            started.set()
            while not stop_token.is_stop_requested():
                time.sleep(0.001)
            return result

    window = _generation_window(connection, generation, months, month_id)
    worker = GenerationWorker(StopAwareSolver(), prepared)
    window._worker = worker
    window._prepared = prepared
    window.set_generation_active(True)
    worker.start()
    qtbot.waitUntil(started.is_set, timeout=5000)
    window.shutdown()

    assert worker.isFinished()
    assert window._worker is None
    assert generation.list_runs(month_id)[0].stop_reason == "user_stop"
    window.close()


def test_generation_worker_records_exception_as_error_history(
    generation_environment, qtbot, monkeypatch: pytest.MonkeyPatch
) -> None:
    connection, generation, months, month_id = generation_environment
    prepared = generation.prepare(month_id, GenerationOptions(date(2027, 1, 1), False)).prepared

    class FailingSolver:
        def solve(
            self,
            problem: ShiftProblem,
            options: GenerationOptions,
            parameters: GenerationParameters,
            on_progress: ProgressCallback,
            stop_token: StopToken,
        ) -> GenerationOutcome:
            del problem, options, parameters, on_progress, stop_token
            raise RuntimeError("solver failure")

    worker = GenerationWorker(FailingSolver(), prepared)
    failed = QSignalSpy(worker.failed)
    worker.start()
    qtbot.waitUntil(lambda: failed.count() == 1, timeout=5000)
    assert worker.wait(5000)
    assert isinstance(worker.error, RuntimeError)

    errors: list[str] = []
    monkeypatch.setattr(
        "PySide6.QtWidgets.QMessageBox.critical",
        lambda _parent, _title, message: errors.append(message),
    )
    window = _generation_window(connection, generation, months, month_id)
    window._worker = worker
    window._prepared = prepared
    window._finish_worker(None, worker.error)

    assert errors == ["予期しないエラーが発生しました。"]
    assert generation.list_runs(month_id)[0].display_status == "error"
    window.close()


def test_generation_history_displays_orphaned_running_row_as_error(
    generation_environment, qtbot
) -> None:
    _connection, generation, _months, month_id = generation_environment
    generation.prepare(month_id, GenerationOptions(date(2027, 1, 1), False))
    dialog = GenerationHistoryDialog(generation.list_runs(month_id))
    status_item = dialog.table.item(0, 1)
    assert status_item is not None
    assert status_item.text() == "異常終了"
    assert "異常終了" in dialog.details.toPlainText()


@pytest.mark.parametrize("adopt", [True, False])
def test_generation_worker_runs_real_cpsat_solver_in_separate_thread(
    generation_environment,
    qtbot,
    monkeypatch: pytest.MonkeyPatch,
    adopt: bool,
) -> None:
    connection, generation, months, month_id = generation_environment
    prepared = generation.prepare(month_id, GenerationOptions(date(2027, 1, 1), False)).prepared
    worker = GenerationWorker(CpSatShiftSolver(), prepared)
    completed = QSignalSpy(worker.completed)
    worker.start()
    qtbot.waitUntil(lambda: completed.count() == 1, timeout=15000)
    assert worker.wait(5000)
    assert worker.outcome is not None
    assert worker.outcome.status in {GenerationStatus.OPTIMAL, GenerationStatus.FEASIBLE}

    target = months.list_targets(month_id)[0]
    window = _generation_window(connection, generation, months, month_id)
    previous_evaluation = window.months_page._evaluation

    def finish_result(dialog: GenerationResultDialog) -> int:
        if adopt:
            dialog.accept()
        else:
            dialog.reject()
        return dialog.result()

    monkeypatch.setattr(GenerationResultDialog, "exec", finish_result)
    window._worker = worker
    window._prepared = prepared
    window._finish_worker(worker.outcome, None)

    assert generation.list_runs(month_id)[0].adoption_status == (
        "adopted" if adopt else "discarded"
    )
    assert len(months.list_assignments(target.shift_month_target_id)) == (31 if adopt else 0)
    assert (window.months_page._evaluation is not previous_evaluation) is adopt
    window.close()


def test_real_cpsat_worker_honors_stop_requested_during_progress(
    generation_environment, qtbot
) -> None:
    _connection, generation, _months, month_id = generation_environment
    prepared = generation.prepare(month_id, GenerationOptions(date(2027, 1, 1), False)).prepared
    worker = GenerationWorker(CpSatShiftSolver(), prepared)
    worker.progress.connect(lambda _progress: worker.request_stop())
    completed = QSignalSpy(worker.completed)
    worker.start()
    qtbot.waitUntil(lambda: completed.count() == 1, timeout=15000)
    assert worker.wait(5000)
    assert worker.outcome is not None
    assert worker.outcome.status in {GenerationStatus.UNKNOWN, GenerationStatus.FEASIBLE}
    assert worker.outcome.stop_reason is GenerationStopReason.USER_STOP


def test_infeasible_result_candidate_navigates_to_assignment_cell(
    generation_environment, qtbot, monkeypatch: pytest.MonkeyPatch
) -> None:
    connection, generation, months, month_id = generation_environment
    prepared = generation.prepare(month_id, GenerationOptions(date(2027, 1, 1), False)).prepared
    target_id = prepared.problem.targets[0].shift_target_id
    candidate = InfeasibilityCandidate(
        "shift_request",
        "request-rule",
        InfeasibilityScope.RULE_TARGET_DATE,
        target_id,
        date(2027, 1, 3),
    )
    outcome = GenerationOutcome(
        GenerationStatus.INFEASIBLE,
        GenerationStopReason.COMPLETED,
        (),
        None,
        (),
        0,
        0,
        (candidate,),
    )

    class InfeasibleSolver:
        def solve(
            self,
            problem: ShiftProblem,
            options: GenerationOptions,
            parameters: GenerationParameters,
            on_progress: ProgressCallback,
            stop_token: StopToken,
        ) -> GenerationOutcome:
            del problem, options, parameters, on_progress, stop_token
            return outcome

    worker = GenerationWorker(InfeasibleSolver(), prepared)
    completed = QSignalSpy(worker.completed)
    worker.start()
    qtbot.waitUntil(lambda: completed.count() == 1, timeout=5000)
    assert worker.wait(5000)
    window = _generation_window(connection, generation, months, month_id)

    def select_candidate(dialog: GenerationResultDialog) -> int:
        dialog.candidate_table.cellClicked.emit(0, 0)
        dialog.reject()
        return dialog.result()

    monkeypatch.setattr(GenerationResultDialog, "exec", select_candidate)
    window._worker = worker
    window._prepared = prepared
    window._finish_worker(worker.outcome, None)

    cell = window.months_page.assignment_grid.currentItem()
    assert window.months_page.tabs.currentIndex() == 2
    assert cell is not None
    assert window.months_page.assignment_grid.date_at(cell.column()) == "2027-01-03"
    window.close()


def test_solver_settings_page_saves_and_tracks_unsaved_changes(
    generation_environment, qtbot, monkeypatch: pytest.MonkeyPatch
) -> None:
    connection, generation, months, month_id = generation_environment
    window = _generation_window(connection, generation, months, month_id)
    page = window.solver_settings_page
    assert page is not None
    assert not page.has_unsaved_changes()
    page.time_limit.setValue(7)
    assert page.has_unsaved_changes()
    assert window.has_unsaved_changes()
    assert page.save()
    assert not page.has_unsaved_changes()
    assert not window.has_unsaved_changes()
    assert generation.get_settings().time_limit_seconds == 7

    warnings: list[str] = []
    first_weight = next(iter(page.weight_inputs.values()))
    first_weight.setText("0")
    monkeypatch.setattr(
        "PySide6.QtWidgets.QMessageBox.warning",
        lambda _parent, _title, message: warnings.append(message),
    )
    assert not page.save()
    assert warnings == ["staffing_shortageの重みは正の整数にしてください。"]
    page.restore_defaults_button.click()
    assert dict(default_objective_weights()) == {
        ObjectiveTerm(key): int(editor.text()) for key, editor in page.weight_inputs.items()
    }
    assert page.save()

    masters = SQLiteShiftMasterRepository(connection)
    stale_settings = masters.get_settings()
    updated_solver = replace(generation.get_settings(), worker_limit=3)
    generation.save_settings(updated_solver)
    masters.save_settings(replace(stale_settings, week_start_day=1))
    assert generation.get_settings().worker_limit == 3
    window.close()


def test_adopt_rejects_changed_inputs_and_discard_updates_pending_history(
    generation_environment,
) -> None:
    _connection, generation, months, month_id = generation_environment
    prepared, completed = _solve(generation, month_id)
    target = months.list_targets(month_id)[0]
    shift_id = next(
        item.shift_type_id for item in prepared.problem.shift_types if item.is_default_holiday
    )
    months.save_assignment(
        ShiftAssignment(
            target.shift_month_target_id,
            "2027-01-01",
            shift_id,
            False,
            "2027-01-01T00:00:00Z",
        )
    )

    with pytest.raises(ValueError):
        generation.adopt(completed.generation_run_id)
    assert generation.list_runs(month_id)[0].adoption_status == "pending"
    generation.discard(completed.generation_run_id)
    assert generation.list_runs(month_id)[0].adoption_status == "discarded"


def test_generation_history_keeps_snapshot_when_month_targets_change(
    generation_environment, qtbot, tmp_path
) -> None:
    connection, generation, months, month_id = generation_environment
    prepared, completed = _solve(generation, month_id)
    original_snapshot = completed.snapshot_json
    assert original_snapshot is not None
    common = generation._common
    second_staff = CommonStaff(str(uuid4()), "追加担当者", True)
    common.staff = (*common.staff, second_staff)
    masters = generation._masters
    service = ShiftService(common, masters, months)
    first_target = months.list_targets(month_id)[0]
    original_target = next(
        target
        for target in masters.list_shift_targets()
        if target.shift_target_id == first_target.shift_target_id
    )
    holiday_id = next(
        shift.shift_type_id for shift in prepared.problem.shift_types if shift.is_default_holiday
    )
    second_id = service.save_shift_target(
        target_id=None,
        staff_id=second_staff.staff_id,
        employment_category_id=original_target.employment_category_id,
        employment_start_date=None,
        employment_end_date=None,
        display_order=1,
        is_active=True,
        attribute_ids=(),
        shift_type_preferences=(TargetShiftTypePreference(holiday_id, "normal"),),
        monthly_overrides=TargetMonthlyConditionOverrides("regular"),
        availability=(),
    )
    month_service = ShiftMonthService(months, masters, common)
    month_service.add_target(month_id, second_id)
    month_service.remove_target(month_id, first_target.shift_month_target_id)

    _validate_generation_data(connection)
    backup_path = tmp_path / "generation-backup.db"
    with closing(sqlite3.connect(backup_path, autocommit=True)) as backup:
        connection.backup(backup)
    validate_database(backup_path)
    assert generation.list_runs(month_id)[0].snapshot_json == original_snapshot
    with pytest.raises(ValueError, match="入力が変更"):
        generation.adopt(completed.generation_run_id)
    dialog = GenerationHistoryDialog(generation.list_runs(month_id))
    assert "生成時の写し: 保存済み" in dialog.details.toPlainText()
    dialog.close()

    connection.execute(
        "UPDATE shift_generation_runs SET snapshot_json = NULL WHERE generation_run_id = ?",
        (completed.generation_run_id,),
    )
    _validate_generation_data(connection)
    connection.execute(
        "UPDATE shift_generation_runs SET snapshot_json = ? WHERE generation_run_id = ?",
        ("{}", completed.generation_run_id),
    )
    with pytest.raises(ValueError, match="写しの SHA-256"):
        _validate_generation_data(connection)


@pytest.mark.parametrize("version", [4, 5])
def test_history_migration_preserves_targets_and_generation_runs(
    generation_environment, qtbot, tmp_path: Path, version: int
) -> None:
    connection, generation, months, month_id = generation_environment
    old = generation.prepare(month_id, GenerationOptions(date(2027, 1, 1), False)).prepared
    common = generation._common
    common.staff = (replace(common.staff[0], display_name="更新後の担当者"),)
    month_service = ShiftMonthService(months, generation._masters, common)
    month_service.refresh_month(month_service.preview_refresh(month_id))
    current = generation.prepare(month_id, GenerationOptions(date(2027, 1, 1), False)).prepared
    original_rows = connection.execute(
        "SELECT generation_run_id, snapshot_sha256 FROM shift_generation_runs "
        "ORDER BY generation_run_id"
    ).fetchall()
    original_targets = connection.execute(
        "SELECT * FROM shift_month_targets WHERE shift_month_id = ? ORDER BY shift_month_target_id",
        (month_id,),
    ).fetchall()
    database_path = tmp_path / f"legacy-v{version}.db"
    with closing(sqlite3.connect(database_path, autocommit=True)) as legacy:
        connection.backup(legacy)
        legacy.execute("PRAGMA foreign_keys = OFF")
        legacy.execute("ALTER TABLE shift_types DROP COLUMN paid_leave_half_units")
        month_target_rows = legacy.execute(
            "SELECT shift_month_target_id, shift_month_id, shift_target_id, staff_id, "
            "staff_name_snapshot, display_order, notes, added_at FROM shift_month_targets"
        ).fetchall()
        assert month_target_rows == original_targets
        for shift_month_id, serialized in legacy.execute(
            "SELECT shift_month_id, snapshot_json FROM shift_months"
        ).fetchall():
            legacy_snapshot_json = snapshot_json(
                replace(parse_month_snapshot(serialized), format_version=2)
            )
            previous_sha256 = snapshot_sha256(serialized)
            legacy_sha256 = snapshot_sha256(legacy_snapshot_json)
            legacy.execute(
                "UPDATE shift_months SET snapshot_json = ?, snapshot_format_version = 2, "
                "snapshot_sha256 = ? WHERE shift_month_id = ?",
                (legacy_snapshot_json, legacy_sha256, shift_month_id),
            )
            legacy.execute(
                "UPDATE shift_generation_runs SET snapshot_sha256 = ?, snapshot_json = ? "
                "WHERE shift_month_id = ? AND snapshot_sha256 = ?",
                (legacy_sha256, legacy_snapshot_json, shift_month_id, previous_sha256),
            )
        original_rows = legacy.execute(
            "SELECT generation_run_id, snapshot_sha256 FROM shift_generation_runs "
            "ORDER BY generation_run_id"
        ).fetchall()
        for table in (
            "shift_exports",
            "shift_version_support_changes",
            "shift_version_support_slots",
            "shift_version_assignment_changes",
            "shift_version_requests",
            "shift_version_assignments",
            "shift_version_targets",
            "shift_month_versions",
        ):
            legacy.execute(f"DROP TABLE {table}")
        old_month_sql = next(
            statement
            for statement in migrations._statements(migrations._schema_sql(version))
            if statement.startswith("CREATE TABLE shift_months (")
        )
        legacy.execute(
            old_month_sql.replace(
                "CREATE TABLE shift_months (",
                "CREATE TABLE shift_months_v4 (",
                1,
            )
        )
        legacy.execute(
            """
            INSERT INTO shift_months_v4 (
                shift_month_id, target_month, status, snapshot_json,
                snapshot_format_version, snapshot_sha256, snapshot_at, created_at,
                updated_at, drafting_started_at
            )
            SELECT shift_month_id, target_month, status, snapshot_json,
                   snapshot_format_version, snapshot_sha256, snapshot_at, created_at,
                   updated_at, drafting_started_at
            FROM shift_months
            """
        )
        legacy.execute("DROP TABLE shift_months")
        legacy.execute("ALTER TABLE shift_months_v4 RENAME TO shift_months")
        existing_target_ids = {
            row[0]
            for row in legacy.execute("SELECT shift_month_target_id FROM shift_month_targets")
        }
        legacy.executemany(
            "INSERT INTO shift_month_targets (shift_month_target_id, shift_month_id, "
            "shift_target_id, staff_id, staff_name_snapshot, display_order, notes, added_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (row for row in month_target_rows if row[0] not in existing_target_ids),
        )
        if version == 4:
            legacy.execute("ALTER TABLE shift_generation_runs DROP COLUMN snapshot_json")
        legacy.execute(f"PRAGMA user_version = {version}")
        legacy.execute("PRAGMA foreign_keys = ON")
        validate_schema_version(legacy, version)
        _validate_generation_data(legacy, version)
        validate_database_version(database_path, version)

        initialize_schema(legacy)
        _validate_generation_data(legacy)
        validate_database(database_path)
        migrated_rows = legacy.execute(
            "SELECT generation_run_id, snapshot_sha256 FROM shift_generation_runs "
            "ORDER BY generation_run_id"
        ).fetchall()
        assert (
            legacy.execute(
                "SELECT * FROM shift_month_targets WHERE shift_month_id = ? "
                "ORDER BY shift_month_target_id",
                (month_id,),
            ).fetchall()
            == original_targets
        )
        assert legacy.execute("PRAGMA foreign_key_check").fetchall() == []
    assert migrated_rows == original_rows
    with closing(sqlite3.connect(database_path, autocommit=True)) as migrated:
        runs = {
            run.generation_run_id: run
            for run in SQLiteGenerationRepository(migrated).list_runs(month_id)
        }
    assert (runs[old.generation_run_id].snapshot_json is None) == (version == 4)
    assert runs[current.generation_run_id].snapshot_json is not None
    dialog = GenerationHistoryDialog((runs[old.generation_run_id],))
    if version == 4:
        assert "過去の参照を検証できません" in dialog.details.toPlainText()
    dialog.close()


def test_missing_historical_snapshot_still_checks_reference_format(
    generation_environment,
) -> None:
    connection, generation, months, month_id = generation_environment
    _prepared, run = _solve(generation, month_id)
    common = generation._common
    common.staff = (replace(common.staff[0], display_name="更新後の担当者"),)
    month_service = ShiftMonthService(months, generation._masters, common)
    month_service.refresh_month(month_service.preview_refresh(month_id))
    connection.execute(
        "UPDATE shift_generation_runs SET snapshot_json = NULL WHERE generation_run_id = ?",
        (run.generation_run_id,),
    )
    _validate_generation_data(connection)
    row = connection.execute(
        "SELECT assignments_json FROM shift_generation_runs WHERE generation_run_id = ?",
        (run.generation_run_id,),
    ).fetchone()
    assignments = json.loads(row[0])
    assignments[0][0] = "invalid-target"
    connection.execute(
        "UPDATE shift_generation_runs SET assignments_json = ? WHERE generation_run_id = ?",
        (json.dumps(assignments, separators=(",", ":")), run.generation_run_id),
    )
    with pytest.raises(ValueError, match="生成割当結果"):
        _validate_generation_data(connection)


@pytest.mark.parametrize("failure", ["write", "commit"])
def test_adopt_rolls_back_assignments_and_history_on_failure(
    generation_environment, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    connection, generation, months, month_id = generation_environment
    _prepared, completed = _solve(generation, month_id)
    original_save = months.save_assignment

    if failure == "write":
        calls = 0

        def fail_second_write(assignment):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise RuntimeError("割当書込失敗")
            original_save(assignment)

        monkeypatch.setattr(months, "save_assignment", fail_second_write)
        with pytest.raises(RuntimeError, match="割当書込失敗"):
            generation.adopt(completed.generation_run_id)
    else:

        def deny_commit(action, arg1, _arg2, _database, _trigger):
            if action == sqlite3.SQLITE_TRANSACTION and arg1 == "COMMIT":
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        connection.set_authorizer(deny_commit)
        try:
            with pytest.raises(sqlite3.DatabaseError):
                generation.adopt(completed.generation_run_id)
        finally:
            connection.set_authorizer(None)

    target = months.list_targets(month_id)[0]
    assert months.list_assignments(target.shift_month_target_id) == ()
    run = generation.list_runs(month_id)[0]
    assert run.adoption_status == "pending"
    assert run.status in {"optimal", "feasible"}


def test_error_and_infeasible_outcomes_are_persisted_with_candidates(
    generation_environment,
) -> None:
    connection, generation, _months, month_id = generation_environment
    prepared = generation.prepare(month_id, GenerationOptions(date(2027, 1, 1), False)).prepared
    failed = generation.record_error(prepared.generation_run_id, build_ms=3, solve_ms=4)
    _validate_generation_data(connection)
    assert (failed.status, failed.adoption_status, failed.build_ms, failed.solve_ms) == (
        "error",
        "no_solution",
        3,
        4,
    )

    second = generation.prepare(month_id, GenerationOptions(date(2027, 1, 1), False)).prepared
    target_id = second.problem.targets[0].shift_target_id
    candidate = (
        InfeasibilityCandidate(
            "fixed_days_off",
            "monthly-condition",
            InfeasibilityScope.RULE_TARGET,
            target_id,
        ),
        InfeasibilityCandidate(
            "sequence_required",
            "rule-target-date",
            InfeasibilityScope.RULE_TARGET_DATE,
            target_id,
            date(2027, 1, 3),
        ),
        InfeasibilityCandidate(
            "qualification",
            "rule-date",
            InfeasibilityScope.RULE_DATE,
            assignment_date=date(2027, 1, 3),
        ),
        InfeasibilityCandidate(
            "fixed_leave",
            None,
            InfeasibilityScope.TARGET_DATE,
            target_id,
            date(2027, 1, 3),
        ),
    )
    outcome = GenerationOutcome(
        GenerationStatus.INFEASIBLE,
        GenerationStopReason.COMPLETED,
        (),
        None,
        (),
        5,
        6,
        candidate,
    )
    infeasible = generation.complete(second, outcome)
    _validate_generation_data(connection)
    assert infeasible.status == "infeasible"
    assert infeasible.objective_value is None
    assert infeasible.infeasibility_candidates == candidate
    run = next(
        item
        for item in generation.list_runs(month_id)
        if item.generation_run_id == second.generation_run_id
    )
    assert run.infeasibility_candidates == candidate


def test_unknown_outcome_and_corrupt_candidate_json_are_handled(
    generation_environment,
) -> None:
    connection, generation, _months, month_id = generation_environment
    prepared = generation.prepare(month_id, GenerationOptions(date(2027, 1, 1), False)).prepared
    unknown = generation.complete(
        prepared,
        GenerationOutcome(
            GenerationStatus.UNKNOWN,
            GenerationStopReason.TIME_LIMIT,
            (),
            None,
            (),
            2,
            3,
        ),
    )
    _validate_generation_data(connection)
    assert unknown.status == "unknown"
    assert unknown.infeasibility_candidates is None

    prepared = generation.prepare(month_id, GenerationOptions(date(2027, 1, 1), False)).prepared
    target_id = prepared.problem.targets[0].shift_target_id
    candidate = InfeasibilityCandidate(
        "fixed_leave",
        None,
        InfeasibilityScope.TARGET_DATE,
        target_id,
        date(2027, 1, 3),
    )
    outcome = GenerationOutcome(
        GenerationStatus.INFEASIBLE,
        GenerationStopReason.COMPLETED,
        (),
        None,
        (),
        5,
        6,
        (candidate,),
    )
    run = generation.complete(prepared, outcome)
    _validate_generation_data(connection)
    assert run.status == "infeasible"
    assert run.infeasibility_candidates == (candidate,)

    connection.execute(
        "UPDATE shift_generation_runs SET infeasibility_candidates_json = ? "
        "WHERE generation_run_id = ?",
        ("{}", prepared.generation_run_id),
    )
    with pytest.raises(ValueError, match="矛盾候補"):
        _validate_generation_data(connection)


def test_generation_repository_rejects_malformed_history_json(generation_environment) -> None:
    connection, generation, _months, month_id = generation_environment
    prepared = generation.prepare(month_id, GenerationOptions(date(2027, 1, 1), False)).prepared
    candidate = InfeasibilityCandidate(
        "fixed_leave",
        None,
        InfeasibilityScope.TARGET_DATE,
        prepared.problem.targets[0].shift_target_id,
        date(2027, 1, 3),
    )
    run = generation.complete(
        prepared,
        GenerationOutcome(
            GenerationStatus.INFEASIBLE,
            GenerationStopReason.COMPLETED,
            (),
            None,
            (),
            1,
            2,
            (candidate,),
        ),
    )
    valid_weights = connection.execute(
        "SELECT objective_weights_json FROM shift_generation_runs WHERE generation_run_id = ?",
        (run.generation_run_id,),
    ).fetchone()[0]
    valid_candidates = connection.execute(
        "SELECT infeasibility_candidates_json FROM shift_generation_runs "
        "WHERE generation_run_id = ?",
        (run.generation_run_id,),
    ).fetchone()[0]

    corruptions = (
        ("objective_weights_json", "{", "JSON"),
        ("objective_weights_json", "{}", "重み設定"),
        ("objective_weights_json", '[["unknown", 1]]', "重み設定"),
        ("objective_weights_json", '[["staffing_shortage", "1"]]', "整数"),
        ("infeasibility_candidates_json", "{", "JSON"),
        ("infeasibility_candidates_json", "{}", "矛盾候補"),
        ("infeasibility_candidates_json", '[["rule"]]', "矛盾候補"),
        ("infeasibility_candidates_json", '[["rule", null, "unknown", null, null]]', "矛盾候補"),
        (
            "infeasibility_candidates_json",
            '[["rule", null, "target_date", null, "2027-02-30"]]',
            "日付",
        ),
        ("infeasibility_candidates_json", '[[1, null, "target_date", null, null]]', "文字列"),
    )
    for column, invalid_json, error in corruptions:
        connection.execute(
            f"UPDATE shift_generation_runs SET {column} = ? WHERE generation_run_id = ?",
            (invalid_json, run.generation_run_id),
        )
        with pytest.raises(ValueError, match=error):
            generation.list_runs(month_id)
        valid = valid_weights if column == "objective_weights_json" else valid_candidates
        connection.execute(
            f"UPDATE shift_generation_runs SET {column} = ? WHERE generation_run_id = ?",
            (valid, run.generation_run_id),
        )

    connection.execute("DELETE FROM shift_settings")
    with pytest.raises(RuntimeError, match="ソルバー設定"):
        generation.get_settings()


def test_generation_integrity_rejects_invalid_candidate_scopes_weights_and_holidays(
    generation_environment,
) -> None:
    connection, generation, _months, month_id = generation_environment
    prepared = generation.prepare(month_id, GenerationOptions(date(2027, 1, 1), False)).prepared
    candidate = InfeasibilityCandidate(
        "fixed_leave",
        None,
        InfeasibilityScope.TARGET_DATE,
        prepared.problem.targets[0].shift_target_id,
        date(2027, 1, 3),
    )
    run = generation.complete(
        prepared,
        GenerationOutcome(
            GenerationStatus.INFEASIBLE,
            GenerationStopReason.COMPLETED,
            (),
            None,
            (),
            1,
            2,
            (candidate,),
        ),
    )
    _validate_generation_data(connection)

    invalid_scope = json.dumps(
        [["rule", "rule-id", "target_date", None, "2027-01-03"]],
        separators=(",", ":"),
    )
    connection.execute(
        "UPDATE shift_generation_runs SET infeasibility_candidates_json = ? "
        "WHERE generation_run_id = ?",
        (invalid_scope, run.generation_run_id),
    )
    with pytest.raises(ValueError, match="表示単位"):
        _validate_generation_data(connection)
    connection.execute(
        "UPDATE shift_generation_runs SET infeasibility_candidates_json = ? "
        "WHERE generation_run_id = ?",
        (
            json.dumps(
                [
                    [
                        "fixed_leave",
                        None,
                        "target_date",
                        candidate.shift_target_id,
                        "2027-01-03",
                    ]
                ],
                separators=(",", ":"),
            ),
            run.generation_run_id,
        ),
    )

    connection.execute("UPDATE shift_types SET auto_assignable = 0 WHERE is_default_holiday = 1")
    with pytest.raises(ValueError):
        _validate_generation_data(connection)
    connection.execute("UPDATE shift_types SET auto_assignable = 1 WHERE is_default_holiday = 1")

    connection.execute(
        "UPDATE shift_objective_weights SET weight = ? WHERE objective_term = ?",
        (1 << 62, ObjectiveTerm.STAFFING_SHORTAGE.value),
    )
    with pytest.raises(ValueError):
        _validate_generation_data(connection)


def test_settings_validation_and_default_weight_restore(generation_environment) -> None:
    _connection, generation, _months, _month_id = generation_environment
    original = generation.get_settings()
    custom = replace(
        original,
        objective_weights=tuple(
            (term, max(1, weight // 2)) for term, weight in default_objective_weights()
        ),
    )
    generation.save_settings(custom)
    assert dict(generation.get_settings().objective_weights) == dict(custom.objective_weights)
    assert dict(generation.restore_default_weights().objective_weights) == dict(
        default_objective_weights()
    )
    with pytest.raises(ValueError, match="時間上限"):
        generation.save_settings(replace(custom, time_limit_seconds=True))
    with pytest.raises(ValueError, match="ワーカー数"):
        generation.save_settings(replace(custom, worker_limit=0))
    weights = list(default_objective_weights())
    weights[0] = (ObjectiveTerm.STAFFING_SHORTAGE, 1 << 62)
    with pytest.raises(ValueError, match="2\\^62"):
        generation.save_settings(replace(custom, objective_weights=tuple(weights)))


def test_generation_can_run_in_revising_month_and_includes_month_end_support(
    generation_environment,
) -> None:
    connection, generation, months, month_id = generation_environment
    with months.transaction():
        month = months.list_months()[0]
        months.save_month(
            replace(
                month,
                status="revising",
                revision_started_at="2027-01-15T00:00:00Z",
            )
        )
    support_id = str(uuid4())
    connection.execute(
        """
        INSERT INTO support_slots (
            support_slot_id, slot_date, start_time, end_time, staff_count,
            source_name, staff_name, notes, status, created_at, updated_at
        ) VALUES (?, '2027-01-31', '09:00', '10:00', 1, '派遣元', NULL, '',
                  'confirmed', '2027-01-01T00:00:00Z', '2027-01-01T00:00:00Z')
        """,
        (support_id,),
    )

    prepared, run = _solve(generation, month_id)
    assert run.status in {"optimal", "feasible"}
    assert any(item.support_slot_id == support_id for item in prepared.problem.support_slots)
    with months.transaction():
        month = months.list_months()[0]
        months.save_month(replace(month, status="confirmed", revision_started_at=None))
    with pytest.raises(ValueError, match="作成中または変更編集中"):
        generation.adopt(run.generation_run_id)
    with months.transaction():
        month = months.list_months()[0]
        months.save_month(
            replace(month, status="revising", revision_started_at="2027-01-15T00:00:00Z")
        )
    generation.adopt(run.generation_run_id)
    assert months.list_months()[0].status == "revising"


@pytest.mark.parametrize(
    ("target_month", "today", "expected"),
    (
        ("2027-04", date(2027, 4, 17), date(2027, 4, 17)),
        ("2027-04", date(2027, 5, 1), date(2027, 4, 1)),
        ("2027-04", date(2027, 3, 31), date(2027, 4, 1)),
    ),
)
def test_default_generation_start_date_uses_today_only_inside_target_month(
    target_month: str,
    today: date,
    expected: date,
) -> None:
    assert default_generation_start_date(target_month, today) == expected


def test_default_generation_start_date_rejects_noncanonical_month() -> None:
    with pytest.raises(ValueError, match="YYYY-MM"):
        default_generation_start_date("2027-4", date(2027, 4, 17))
