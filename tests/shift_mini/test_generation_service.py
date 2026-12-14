from __future__ import annotations

import json
import sqlite3
from dataclasses import replace
from datetime import date
from uuid import uuid4

import pytest

from shift_mini.core.common_settings import CommonStaff
from shift_mini.core.generation_contracts import (
    GenerationOptions,
    GenerationOutcome,
    GenerationParameters,
    GenerationStatus,
    GenerationStopReason,
    InfeasibilityCandidate,
    InfeasibilityScope,
)
from shift_mini.core.generation_service import GenerationService
from shift_mini.core.master_contracts import (
    TargetMonthlyConditionOverrides,
    TargetShiftTypePreference,
)
from shift_mini.core.month_contracts import ShiftAssignment
from shift_mini.core.month_service import ShiftMonthService
from shift_mini.core.objective import ObjectiveTerm, default_objective_weights
from shift_mini.core.service import ShiftService
from shift_mini.db.generation_repositories import SQLiteGenerationRepository
from shift_mini.db.integrity import _validate_generation_data
from shift_mini.db.migrations import open_database
from shift_mini.db.month_repositories import SQLiteMonthRepository
from shift_mini.db.repositories import SQLiteShiftMasterRepository
from shift_mini.solver.cp_sat import CpSatShiftSolver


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


class _NeverStop:
    def is_stop_requested(self) -> bool:
        return False


def test_prepare_complete_and_adopt_preserves_start_boundary_and_records_history(
    generation_environment,
) -> None:
    connection, generation, months, month_id = generation_environment
    preparation = generation.prepare(month_id, GenerationOptions(date(2027, 1, 3), True))
    prepared = preparation.prepared
    _validate_generation_data(connection)

    assert preparation.empty_before_start_count == 2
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
