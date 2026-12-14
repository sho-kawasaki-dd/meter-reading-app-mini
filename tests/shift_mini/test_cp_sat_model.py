from __future__ import annotations

import subprocess
import sys
from dataclasses import replace
from datetime import date

import pytest
from ortools.sat.python import cp_model

from shift_mini.core.calendar_contracts import StaffingAttributeRequirement
from shift_mini.core.constraint_contracts import ConstraintRule
from shift_mini.core.evaluator import evaluate
from shift_mini.core.generation_contracts import (
    GenerationOptions,
    GenerationParameters,
    GenerationStage,
    GenerationStatus,
    InfeasibilityScope,
)
from shift_mini.core.objective import (
    ObjectiveTerm,
    default_objective_weights,
    objective_breakdown,
    weighted_objective_value,
)
from shift_mini.core.problem import (
    ProblemAssignment,
    ProblemAvailability,
    ProblemRequest,
    ProblemSupportSlot,
)
from shift_mini.solver.cp_sat import CpSatShiftSolver
from shift_mini.solver.model import ModelBuilder, build_cp_sat_model
from tests.shift_mini.scenario import (
    build_problem,
    build_small_problem,
    build_standard_problem,
    with_conditions,
)


class _NeverStop:
    def is_stop_requested(self) -> bool:
        return False


def _parameters(
    weights: tuple[tuple[ObjectiveTerm, int], ...] | None = None,
    *,
    seconds: int = 2,
    workers: int = 1,
) -> GenerationParameters:
    return GenerationParameters(
        seconds, workers, workers, 0, weights or default_objective_weights()
    )


def _rule(
    rule_type: str,
    *,
    strength: str = "required",
    priority: int | None = None,
    argument: int | None = None,
    shift_refs: tuple[tuple[str, str], ...] = (),
    attribute_refs: tuple[tuple[str, str], ...] = (),
) -> ConstraintRule:
    return ConstraintRule(
        f"rule-{rule_type}-{strength}",
        rule_type,
        "all",
        None,
        strength,
        priority,
        True,
        0,
        argument,
        shift_refs,
        attribute_refs,
    )


def test_solver_returns_a_feasible_schedule_and_evaluator_itemized_objective() -> None:
    problem = build_small_problem()
    options = GenerationOptions(date(2027, 1, 1), False)
    progress = []
    outcome = CpSatShiftSolver().solve(
        problem, options, _parameters(), progress.append, _NeverStop()
    )

    assert outcome.status in {GenerationStatus.OPTIMAL, GenerationStatus.FEASIBLE}
    assert outcome.objective_value is not None
    evaluated = evaluate(replace(problem, assignments=outcome.assignments))
    expected = objective_breakdown(
        problem,
        evaluated,
        tuple(
            (item.shift_target_id, item.assignment_date, item.shift_type_id)
            for item in outcome.assignments
        ),
    )
    assert outcome.objective_breakdown == expected
    assert outcome.objective_value == weighted_objective_value(
        expected, default_objective_weights()
    )
    assert {item.stage for item in progress} >= {
        GenerationStage.MODEL_BUILDING,
        GenerationStage.FEASIBILITY_SEARCH,
        GenerationStage.IMPROVING,
    }
    assert all(item.category not in {"integrity", "required"} for item in evaluated.issues)


def test_solver_validates_parameters_and_honors_a_stop_before_search() -> None:
    solver = CpSatShiftSolver()
    options = GenerationOptions(date(2027, 1, 1), False)

    with pytest.raises(ValueError, match="1 秒以上"):
        solver.solve(
            build_small_problem(), options, _parameters(seconds=0), lambda _: None, _NeverStop()
        )
    with pytest.raises(ValueError, match="1 以上"):
        solver.solve(
            build_small_problem(), options, _parameters(workers=0), lambda _: None, _NeverStop()
        )

    class Stopped:
        def is_stop_requested(self) -> bool:
            return True

    outcome = solver.solve(build_small_problem(), options, _parameters(), lambda _: None, Stopped())
    assert outcome.status == GenerationStatus.UNKNOWN
    assert outcome.stop_reason.value == "user_stop"
    assert outcome.assignments == ()


@pytest.mark.parametrize(
    ("solver_status", "expected_status"),
    (
        (cp_model.MODEL_INVALID, GenerationStatus.MODEL_INVALID),
        (cp_model.INFEASIBLE, GenerationStatus.INFEASIBLE),
        (cp_model.UNKNOWN, GenerationStatus.UNKNOWN),
    ),
)
def test_solver_maps_non_solution_statuses(
    monkeypatch: pytest.MonkeyPatch,
    solver_status: cp_model.CpSolverStatus,
    expected_status: GenerationStatus,
) -> None:
    import shift_mini.solver.cp_sat as cp_sat

    original_solve = cp_sat.solve
    calls = 0

    def report_status_or_solve(model, solver, callback):
        nonlocal calls
        calls += 1
        if calls == 1 or solver_status != cp_model.INFEASIBLE:
            return solver_status
        return original_solve(model, solver, callback)

    monkeypatch.setattr(cp_sat, "solve", report_status_or_solve)

    outcome = CpSatShiftSolver().solve(
        build_small_problem(),
        GenerationOptions(date(2027, 1, 1), False),
        _parameters(),
        lambda _: None,
        _NeverStop(),
    )

    assert outcome.status == expected_status
    assert outcome.assignments == ()


def test_infeasible_solve_extracts_grouped_assumption_core_candidates() -> None:
    problem = build_problem(
        target_count=1,
        attributes=(frozenset(),),
        requests=(
            ProblemRequest(
                "target-1", "fixed-night", "2027-01-01", "fixed_leave", "night", None, None, None
            ),
        ),
        rules=(
            _rule(
                "qualification",
                shift_refs=(("shift_type", "night"),),
                attribute_refs=(("attribute", "qualified"),),
            ),
        ),
    )
    progress = []
    outcome = CpSatShiftSolver().solve(
        problem,
        GenerationOptions(date(2027, 1, 1), False),
        _parameters(),
        progress.append,
        _NeverStop(),
    )

    assert outcome.status == GenerationStatus.INFEASIBLE
    assert outcome.assignments == ()
    assert outcome.objective_value is None
    assert GenerationStage.INFEASIBILITY_SEARCH in {item.stage for item in progress}
    assert any(
        item.rule_type == "qualification"
        and item.rule_id == "rule-qualification-required"
        and item.scope == InfeasibilityScope.RULE_DATE
        and item.assignment_date == date(2027, 1, 1)
        for item in outcome.infeasibility_candidates
    )
    assert any(
        item.rule_type == "fixed_leave"
        and item.scope == InfeasibilityScope.TARGET_DATE
        and item.shift_target_id == "target-1"
        and item.assignment_date == date(2027, 1, 1)
        for item in outcome.infeasibility_candidates
    )


def test_infeasibility_core_identifies_fixed_leave_conflicting_with_zero_days_off() -> None:
    problem = build_problem(
        target_count=1,
        requests=(
            ProblemRequest(
                "target-1", "fixed-paid", "2027-01-01", "fixed_leave", "paid", None, None, None
            ),
        ),
    )
    target = replace(
        problem.targets[0],
        monthly_conditions=replace(
            problem.targets[0].monthly_conditions,
            fixed_days_off_enabled=True,
            fixed_days_off=0,
        ),
    )
    problem = replace(
        problem,
        targets=(target,),
        shift_types=tuple(
            replace(item, counts_as_day_off=True) if item.shift_type_id == "paid" else item
            for item in problem.shift_types
        ),
    )

    outcome = CpSatShiftSolver().solve(
        problem,
        GenerationOptions(date(2027, 1, 1), False),
        _parameters(),
        lambda _: None,
        _NeverStop(),
    )

    assert outcome.status == GenerationStatus.INFEASIBLE
    assert any(
        item.rule_id == "fixed_days_off"
        and item.scope == InfeasibilityScope.RULE_TARGET
        and item.shift_target_id == "target-1"
        for item in outcome.infeasibility_candidates
    )
    assert any(
        item.rule_type == "fixed_leave"
        and item.scope == InfeasibilityScope.TARGET_DATE
        and item.assignment_date == date(2027, 1, 1)
        for item in outcome.infeasibility_candidates
    )


def test_infeasibility_core_identifies_qualification_and_unavailability_conflict() -> None:
    problem = build_problem(
        target_count=1,
        attributes=(frozenset(),),
        requests=(
            ProblemRequest(
                "target-1", "unavailable-day", "2027-01-01", "unavailable", None, 540, 1020, None
            ),
        ),
        rules=(
            _rule(
                "qualification",
                shift_refs=(("shift_type", "night"),),
                attribute_refs=(("attribute", "qualified"),),
            ),
        ),
    )
    problem = replace(
        problem,
        shift_types=tuple(
            replace(item, auto_assignable=item.shift_type_id in {"day", "night"})
            for item in problem.shift_types
        ),
    )

    outcome = CpSatShiftSolver().solve(
        problem,
        GenerationOptions(date(2027, 1, 1), False),
        _parameters(),
        lambda _: None,
        _NeverStop(),
    )

    assert outcome.status == GenerationStatus.INFEASIBLE
    assert any(
        item.rule_type == "qualification"
        and item.scope == InfeasibilityScope.RULE_DATE
        and item.assignment_date == date(2027, 1, 1)
        for item in outcome.infeasibility_candidates
    )
    assert any(
        item.rule_type == "unavailable"
        and item.scope == InfeasibilityScope.TARGET_DATE
        and item.shift_target_id == "target-1"
        and item.assignment_date == date(2027, 1, 1)
        for item in outcome.infeasibility_candidates
    )


def test_infeasibility_core_identifies_required_sequence_and_fixed_leave_conflict() -> None:
    problem = build_problem(
        target_count=1,
        assignments=(ProblemAssignment("target-1", "2027-01-01", "night", is_fixed=True),),
        requests=(
            ProblemRequest(
                "target-1", "fixed-paid", "2027-01-02", "fixed_leave", "paid", None, None, None
            ),
        ),
        rules=(
            _rule(
                "sequence",
                shift_refs=(("previous", "night"), ("following", "day")),
            ),
        ),
    )

    outcome = CpSatShiftSolver().solve(
        problem,
        GenerationOptions(date(2027, 1, 1), False),
        _parameters(),
        lambda _: None,
        _NeverStop(),
    )

    assert outcome.status == GenerationStatus.INFEASIBLE
    assert any(
        item.rule_type == "sequence"
        and item.scope == InfeasibilityScope.RULE_TARGET_DATE
        and item.assignment_date == date(2027, 1, 1)
        for item in outcome.infeasibility_candidates
    )
    assert any(
        item.rule_type == "fixed_leave"
        and item.scope == InfeasibilityScope.TARGET_DATE
        and item.assignment_date == date(2027, 1, 2)
        for item in outcome.infeasibility_candidates
    )


def test_solver_keeps_the_feasible_solution_when_improvement_finds_no_solution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import shift_mini.solver.cp_sat as cp_sat

    original_solve = cp_sat.solve
    calls = 0

    def solve_first_stage_then_unknown(model, solver, callback):
        nonlocal calls
        calls += 1
        if calls == 1:
            return original_solve(model, solver, callback)
        return cp_model.UNKNOWN

    monkeypatch.setattr(cp_sat, "solve", solve_first_stage_then_unknown)
    outcome = CpSatShiftSolver().solve(
        build_small_problem(),
        GenerationOptions(date(2027, 1, 1), False),
        _parameters(),
        lambda _: None,
        _NeverStop(),
    )

    assert outcome.status == GenerationStatus.FEASIBLE
    assert outcome.assignments
    assert calls == 2


def test_solver_stop_after_feasibility_keeps_the_first_solution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import shift_mini.solver.cp_sat as cp_sat

    original_solve = cp_sat.solve
    requested = False

    class StopAfterFirst:
        def is_stop_requested(self) -> bool:
            return requested

    stop_token = StopAfterFirst()

    def solve_and_request_stop(model, solver, callback):
        nonlocal requested
        result = original_solve(model, solver, callback)
        requested = True
        return result

    monkeypatch.setattr(cp_sat, "solve", solve_and_request_stop)
    outcome = CpSatShiftSolver().solve(
        build_small_problem(),
        GenerationOptions(date(2027, 1, 1), False),
        _parameters(),
        lambda _: None,
        stop_token,
    )

    assert outcome.status == GenerationStatus.FEASIBLE
    assert outcome.stop_reason.value == "user_stop"
    assert outcome.assignments


def test_solver_reports_improvement_model_invalid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import shift_mini.solver.cp_sat as cp_sat

    original_solve = cp_sat.solve
    calls = 0

    def invalidate_improvement(model, solver, callback):
        nonlocal calls
        calls += 1
        if calls == 1:
            return original_solve(model, solver, callback)
        return cp_model.MODEL_INVALID

    monkeypatch.setattr(cp_sat, "solve", invalidate_improvement)
    outcome = CpSatShiftSolver().solve(
        build_small_problem(),
        GenerationOptions(date(2027, 1, 1), False),
        _parameters(),
        lambda _: None,
        _NeverStop(),
    )

    assert outcome.status == GenerationStatus.MODEL_INVALID
    assert outcome.assignments == ()


def test_solver_uses_feasible_solution_when_first_stage_hits_time_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import time

    import shift_mini.solver.cp_sat as cp_sat

    original_solve = cp_sat.solve

    def delay_after_feasible(model, solver, callback):
        result = original_solve(model, solver, callback)
        time.sleep(1.05)
        return result

    monkeypatch.setattr(cp_sat, "solve", delay_after_feasible)
    outcome = CpSatShiftSolver().solve(
        build_small_problem(),
        GenerationOptions(date(2027, 1, 1), False),
        _parameters(seconds=1),
        lambda _: None,
        _NeverStop(),
    )

    assert outcome.status == GenerationStatus.FEASIBLE
    assert outcome.stop_reason.value == "time_limit"
    assert outcome.assignments


def test_solver_preserves_the_current_assignment_when_minimizing_changes() -> None:
    problem = build_problem(
        target_count=2,
        employed_days=3,
        assignments=(ProblemAssignment("target-1", "2027-01-01", "day"),),
    )
    outcome = CpSatShiftSolver().solve(
        problem,
        GenerationOptions(date(2027, 1, 1), True),
        _parameters(seconds=3),
        lambda _: None,
        _NeverStop(),
    )

    assert outcome.status in {GenerationStatus.OPTIMAL, GenerationStatus.FEASIBLE}
    assert (
        next(
            item.shift_type_id
            for item in outcome.assignments
            if item.shift_target_id == "target-1" and item.assignment_date == "2027-01-01"
        )
        == "day"
    )
    assert dict(outcome.objective_breakdown)[ObjectiveTerm.CHANGED_CELLS] == 5


def test_single_worker_fixed_seed_is_deterministic() -> None:
    problem = build_small_problem()
    options = GenerationOptions(date(2027, 1, 1), False)
    parameters = _parameters(seconds=2, workers=1)
    solver = CpSatShiftSolver()
    outcomes = tuple(
        solver.solve(problem, options, parameters, lambda _: None, _NeverStop()) for _ in range(2)
    )

    assert outcomes[0].assignments == outcomes[1].assignments


def test_standard_problem_contains_required_benchmark_shape() -> None:
    problem = build_standard_problem()

    assert len(problem.targets) == 30
    assert len(problem.days) == 31
    assert len(problem.shift_types) == 13
    assert problem.targets[0].staff_name == "staff-1"
    assert problem.targets[-1].staff_name == "staff-30"


def test_start_date_fixed_cells_and_auto_assignability_define_domains() -> None:
    problem = build_problem(
        assignments=(ProblemAssignment("target-1", "2027-01-01", "paid"),),
        requests=(
            ProblemRequest(
                "target-1", "fixed", "2027-01-03", "fixed_leave", "paid", None, None, None
            ),
        ),
        public_work_auto_assignment=False,
    )
    _, built = build_cp_sat_model(
        problem,
        start_date=date(2027, 1, 2),
        minimize_changes=False,
        objective_weights=default_objective_weights(),
    )

    assert ("target-1", "2027-01-01") not in built.variable_cells
    assert ("target-1", "2027-01-02") in built.variable_cells
    assert ("target-1", "2027-01-03", "paid") in built.variables
    assert not any(key[2] == "paid" for key in built.variables if key[1] == "2027-01-02")
    assert not any(key[2] == "public" for key in built.variables)
    assert built.fixed_assignments[("target-1", "2027-01-01")].shift_type_id == "paid"


def test_fixed_leave_conflicting_with_availability_is_infeasible() -> None:
    problem = build_problem(
        requests=(
            ProblemRequest(
                "target-1", "leave", "2027-01-01", "fixed_leave", "day", None, None, None
            ),
        )
    )
    target = replace(
        problem.targets[0],
        monthly_conditions=replace(
            problem.targets[0].monthly_conditions,
            condition_type="part",
            part_method="regular",
        ),
    )
    problem = replace(problem, targets=(target, *problem.targets[1:]))
    _, built = build_cp_sat_model(
        problem,
        start_date=date(2027, 1, 1),
        minimize_changes=False,
        objective_weights=default_objective_weights(),
    )
    solver = cp_model.CpSolver()

    assert solver.solve(built.model) == cp_model.INFEASIBLE


def test_part_time_domains_and_unavailability_are_enforced() -> None:
    problem = build_problem(
        requests=(
            ProblemRequest(
                "target-1", "available", "2027-01-01", "part_available", None, 0, 1440, None
            ),
            ProblemRequest(
                "target-1",
                "available-later",
                "2027-01-05",
                "part_available",
                None,
                4 * 1440 + 480,
                4 * 1440 + 1020,
                None,
            ),
            ProblemRequest(
                "target-1", "fixed-day-later", "2027-01-05", "fixed_leave", "day", None, None, None
            ),
        ),
    )
    targets = list(problem.targets)
    targets[0] = replace(
        targets[0],
        monthly_conditions=replace(
            targets[0].monthly_conditions,
            condition_type="part",
            part_method="requested_days_only",
        ),
    )
    problem = replace(problem, targets=tuple(targets))
    _, built = build_cp_sat_model(
        problem,
        start_date=date(2027, 1, 1),
        minimize_changes=False,
        objective_weights=default_objective_weights(),
    )

    part_solver = cp_model.CpSolver()
    assert part_solver.solve(built.model) == cp_model.OPTIMAL
    assert part_solver.value(built.variables[("target-1", "2027-01-02", "holiday")]) == 1
    assert all(
        part_solver.value(variable) == 0
        for key, variable in built.variables.items()
        if key[:2] == ("target-1", "2027-01-02") and key[2] != "holiday"
    )
    assert part_solver.value(built.variables[("target-1", "2027-01-05", "day")]) == 1

    unavailable_problem = build_problem(
        requests=(
            ProblemRequest(
                "target-1", "unavailable", "2027-01-01", "unavailable", None, 540, 1020, None
            ),
            ProblemRequest(
                "target-1", "fixed", "2027-01-01", "fixed_leave", "day", None, None, None
            ),
        )
    )
    _, unavailable_model = build_cp_sat_model(
        unavailable_problem,
        start_date=date(2027, 1, 1),
        minimize_changes=False,
        objective_weights=default_objective_weights(),
    )

    assert cp_model.CpSolver().solve(unavailable_model.model) == cp_model.INFEASIBLE


def test_regular_part_availability_and_monthly_caps_are_enforced() -> None:
    problem = build_problem(
        target_count=1,
        employed_days=3,
        availability=(ProblemAvailability(4, 540, 1020),),
    )
    target = replace(
        problem.targets[0],
        monthly_conditions=replace(
            problem.targets[0].monthly_conditions,
            condition_type="part",
            part_method="regular",
            part_monthly_hours_limit_minutes=480,
            part_weekly_hours_limit_minutes=480,
        ),
    )
    problem = replace(problem, targets=(target,))
    _, built = build_cp_sat_model(
        problem,
        start_date=date(2027, 1, 1),
        minimize_changes=False,
        objective_weights=default_objective_weights(),
    )
    solver = cp_model.CpSolver()

    assert solver.solve(built.model) == cp_model.OPTIMAL
    assignments = tuple(
        ProblemAssignment(target_id, day, shift_id)
        for (target_id, day, shift_id), variable in built.variables.items()
        if solver.value(variable)
    )
    assert len(assignments) == 3
    assert (
        sum(
            problem.shift_types[
                next(
                    index
                    for index, shift in enumerate(problem.shift_types)
                    if shift.shift_type_id == item.shift_type_id
                )
            ].credited_start_minutes
            for item in assignments
        )
        <= 480
    )


def test_overnight_unavailability_blocks_the_previous_day_assignment() -> None:
    problem = build_problem(
        target_count=1,
        employed_days=2,
        assignments=(ProblemAssignment("target-1", "2027-01-01", "night"),),
        requests=(
            ProblemRequest(
                "target-1",
                "early-unavailable",
                "2027-01-02",
                "unavailable",
                None,
                1440,
                1740,
                None,
            ),
        ),
    )
    _, built = build_cp_sat_model(
        problem,
        start_date=date(2027, 1, 1),
        minimize_changes=False,
        objective_weights=default_objective_weights(),
    )
    solver = cp_model.CpSolver()

    assert solver.solve(built.model) == cp_model.OPTIMAL
    assert solver.value(built.variables[("target-1", "2027-01-01", "night")]) == 0


def test_fixed_days_off_and_monthly_public_work_limit_are_hard_constraints() -> None:
    problem = build_problem(target_count=1, employed_days=3)
    target = replace(
        problem.targets[0],
        monthly_conditions=replace(
            problem.targets[0].monthly_conditions,
            fixed_days_off_enabled=True,
            fixed_days_off=2,
            regular_days_range_enabled=True,
            regular_days_min=1,
            regular_days_max=3,
            monthly_public_work_limit=0,
            condition_strength="required",
        ),
    )
    problem = replace(problem, targets=(target,), accounting_method="start_day")
    _, built = build_cp_sat_model(
        problem,
        start_date=date(2027, 1, 1),
        minimize_changes=False,
        objective_weights=default_objective_weights(),
    )
    solver = cp_model.CpSolver()

    assert solver.solve(built.model) == cp_model.OPTIMAL
    assignments = tuple(
        (day, shift_id)
        for (target_id, day, shift_id), variable in built.variables.items()
        if target_id == "target-1" and solver.value(variable)
    )
    assert (
        sum(
            shift_id in {"post_rest", "holiday", "paid", "special", "public"}
            for _day, shift_id in assignments
        )
        == 2
    )
    assert all(shift_id != "public" for _day, shift_id in assignments)


def test_required_monthly_and_sequence_rules_are_encoded() -> None:
    conditions = replace(
        build_small_problem().targets[0].monthly_conditions,
        fixed_days_off_enabled=True,
        fixed_days_off=2,
    )
    problem = with_conditions(build_small_problem(), 0, conditions)
    problem = replace(
        problem,
        constraint_rules=(
            _rule(
                "sequence_forbidden",
                shift_refs=(("previous", "night"), ("following", "day")),
            ),
            _rule(
                "max_consecutive_days",
                strength="preferred",
                priority=2,
                argument=3,
            ),
        ),
    )
    _, built = build_cp_sat_model(
        problem,
        start_date=date(2027, 1, 1),
        minimize_changes=False,
        objective_weights=default_objective_weights(),
    )
    solver = cp_model.CpSolver()

    assert solver.solve(built.model) == cp_model.OPTIMAL
    assignments = tuple(
        ProblemAssignment(target, day, shift)
        for (target, day, shift), variable in built.variables.items()
        if solver.value(variable)
    )
    full_problem = replace(problem, assignments=assignments)
    assert not any(
        issue.category in {"integrity", "required"} for issue in evaluate(full_problem).issues
    )


def test_required_multi_day_sequence_pattern_is_enforced() -> None:
    forbidden_problem = build_problem(
        target_count=1,
        employed_days=3,
        assignments=(
            ProblemAssignment("target-1", "2027-01-01", "night", is_fixed=True),
            ProblemAssignment("target-1", "2027-01-02", "holiday", is_fixed=True),
        ),
        rules=(
            _rule(
                "sequence_forbidden",
                shift_refs=(
                    ("step_0", "night"),
                    ("step_1", "holiday"),
                    ("step_2", "day"),
                    ("step_2", "night"),
                ),
            ),
        ),
    )
    _, built = build_cp_sat_model(
        forbidden_problem,
        start_date=date(2027, 1, 1),
        minimize_changes=False,
        objective_weights=default_objective_weights(),
    )
    solver = cp_model.CpSolver()

    assert solver.solve(built.model) in {cp_model.OPTIMAL, cp_model.FEASIBLE}
    assert solver.value(built.variables[("target-1", "2027-01-03", "day")]) == 0
    assert solver.value(built.variables[("target-1", "2027-01-03", "night")]) == 0

    required_problem = replace(
        forbidden_problem,
        constraint_rules=(
            replace(
                forbidden_problem.constraint_rules[0],
                rule_type="sequence",
                shift_type_refs=(
                    ("step_0", "night"),
                    ("step_1", "holiday"),
                    ("step_2", "day"),
                ),
            ),
        ),
    )
    _, built = build_cp_sat_model(
        required_problem,
        start_date=date(2027, 1, 1),
        minimize_changes=False,
        objective_weights=default_objective_weights(),
    )
    solver = cp_model.CpSolver()

    assert solver.solve(built.model) in {cp_model.OPTIMAL, cp_model.FEASIBLE}
    assert solver.value(built.variables[("target-1", "2027-01-03", "day")]) == 1


def test_soft_multi_day_sequence_pattern_scores_each_matching_window() -> None:
    problem = build_problem(
        target_count=1,
        employed_days=4,
        assignments=(
            ProblemAssignment("target-1", "2027-01-01", "night", is_fixed=True),
            ProblemAssignment("target-1", "2027-01-02", "holiday", is_fixed=True),
            ProblemAssignment("target-1", "2027-01-03", "night", is_fixed=True),
            ProblemAssignment("target-1", "2027-01-04", "holiday", is_fixed=True),
        ),
        rules=(
            _rule(
                "sequence_forbidden",
                strength="preferred",
                priority=3,
                shift_refs=(
                    ("step_0", "night"),
                    ("step_1", "holiday"),
                    ("step_2", "night"),
                ),
            ),
        ),
    )
    builder, built = build_cp_sat_model(
        problem,
        start_date=date(2027, 1, 1),
        minimize_changes=False,
        objective_weights=default_objective_weights(),
    )

    assert builder.cost_upper_bounds[ObjectiveTerm.SOFT_RULE_VIOLATION] == 6
    evaluation = evaluate(problem)
    breakdown = objective_breakdown(problem, evaluation, (), minimize_changes=False)
    assert dict(breakdown)[ObjectiveTerm.SOFT_RULE_VIOLATION] == 3


def test_required_qualification_and_combination_constraints_are_enforced() -> None:
    unqualified = build_problem(
        requests=(
            ProblemRequest(
                "target-1", "fixed-night", "2027-01-01", "fixed_leave", "night", None, None, None
            ),
        ),
        rules=(
            _rule(
                "qualification",
                shift_refs=(("shift_type", "night"),),
                attribute_refs=(("attribute", "qualified"),),
            ),
        ),
        attributes=(frozenset(), frozenset({"qualified"}), frozenset()),
    )
    _, qualification_model = build_cp_sat_model(
        unqualified,
        start_date=date(2027, 1, 1),
        minimize_changes=False,
        objective_weights=default_objective_weights(),
    )
    assert cp_model.CpSolver().solve(qualification_model.model) == cp_model.INFEASIBLE

    combined = build_problem(
        target_count=2,
        assignments=(
            ProblemAssignment("target-1", "2027-01-01", "day"),
            ProblemAssignment("target-2", "2027-01-01", "day"),
        ),
        rules=(
            _rule(
                "combination_exclude",
                argument=1,
                attribute_refs=(("member", "member"),),
            ),
        ),
        attributes=(frozenset({"member"}), frozenset({"member"})),
    )
    _, combination_model = build_cp_sat_model(
        combined,
        start_date=date(2027, 1, 1),
        minimize_changes=False,
        objective_weights=default_objective_weights(),
    )
    combination_solver = cp_model.CpSolver()
    assert combination_solver.solve(combination_model.model) == cp_model.OPTIMAL
    assert (
        sum(
            combination_solver.value(combination_model.variables[key])
            for key in (
                ("target-1", "2027-01-01", "day"),
                ("target-2", "2027-01-01", "day"),
            )
        )
        <= 1
    )


def test_combination_include_and_soft_sequence_terms_are_built() -> None:
    problem = build_problem(
        target_count=2,
        assignments=(ProblemAssignment("target-1", "2027-01-01", "day", is_fixed=True),),
        rules=(
            _rule(
                "combination_include",
                attribute_refs=(("source", "leader"), ("required", "qualified")),
            ),
            _rule(
                "combination_include",
                strength="preferred",
                priority=2,
                attribute_refs=(("source", "leader"), ("required", "qualified")),
            ),
            _rule(
                "sequence",
                strength="preferred",
                priority=2,
                shift_refs=(("previous", "night"), ("following", "day")),
            ),
            _rule(
                "max_consecutive_shift_type",
                strength="preferred",
                priority=1,
                argument=1,
                shift_refs=(("shift_type", "day"),),
            ),
        ),
        attributes=(frozenset({"leader"}), frozenset({"qualified"})),
    )
    _, built = build_cp_sat_model(
        problem,
        start_date=date(2027, 1, 1),
        minimize_changes=False,
        objective_weights=default_objective_weights(),
    )
    solver = cp_model.CpSolver()

    assert solver.solve(built.model) in {cp_model.OPTIMAL, cp_model.FEASIBLE}
    assignments = tuple(
        ProblemAssignment(target_id, day, shift_id)
        for (target_id, day, shift_id), variable in built.variables.items()
        if solver.value(variable)
    )
    first_day_work = {
        item.shift_type_id
        for item in assignments
        if item.shift_target_id == "target-2" and item.assignment_date == "2027-01-01"
    }
    assert first_day_work & {"day", "post_work", "public"}
    assert dict(built.objective_terms)[ObjectiveTerm.SOFT_RULE_VIOLATION]


def test_soft_sequence_runs_score_fixed_violations() -> None:
    problem = build_problem(
        target_count=1,
        employed_days=3,
        assignments=(
            ProblemAssignment("target-1", "2027-01-01", "day", is_fixed=True),
            ProblemAssignment("target-1", "2027-01-02", "day", is_fixed=True),
            ProblemAssignment("target-1", "2027-01-03", "day", is_fixed=True),
        ),
        rules=(_rule("max_consecutive_days", strength="preferred", priority=2, argument=1),),
    )
    builder, built = build_cp_sat_model(
        problem,
        start_date=date(2027, 1, 1),
        minimize_changes=False,
        objective_weights=default_objective_weights(),
    )

    assert cp_model.CpSolver().solve(built.model) == cp_model.OPTIMAL
    assert builder.cost_upper_bounds[ObjectiveTerm.SOFT_RULE_VIOLATION] == 4


def test_monthly_objectives_and_balance_rules_accept_a_feasible_model() -> None:
    problem = build_problem(target_count=2, employed_days=31)
    targets = tuple(
        replace(
            target,
            monthly_conditions=replace(
                target.monthly_conditions,
                prescribed_work_minutes=480,
                regular_hours_target_enabled=True,
                regular_hours_target_minutes=480,
                regular_hours_tolerance_minutes=60,
            ),
        )
        for target in problem.targets
    )
    problem = replace(
        problem,
        targets=targets,
        requests=(
            ProblemRequest("target-1", "off-1", "2027-01-01", "day_off", None, None, None, "high"),
            ProblemRequest("target-2", "off-2", "2027-01-01", "day_off", None, None, None, "high"),
        ),
        constraint_rules=(
            _rule("work_hours_balance", strength="preferred", priority=2),
            _rule("preference_fulfillment_balance", strength="preferred", priority=1),
        ),
    )
    builder, built = build_cp_sat_model(
        problem,
        start_date=date(2027, 1, 1),
        minimize_changes=True,
        objective_weights=default_objective_weights(),
    )
    built.model.minimize(builder.objective_expression(built))
    solver = cp_model.CpSolver()

    assert solver.solve(built.model) in {cp_model.OPTIMAL, cp_model.FEASIBLE}
    assert builder.cost_upper_bounds[ObjectiveTerm.WORK_HOUR_BALANCE_RANGE] > 0
    assert builder.cost_upper_bounds[ObjectiveTerm.CHANGED_CELLS] == 62
    assignments = tuple(
        ProblemAssignment(target_id, day, shift_id)
        for (target_id, day, shift_id), variable in built.variables.items()
        if solver.value(variable)
    )
    evaluation = evaluate(replace(problem, assignments=assignments))
    breakdown = objective_breakdown(
        problem,
        evaluation,
        tuple(
            (item.shift_target_id, item.assignment_date, item.shift_type_id) for item in assignments
        ),
        minimize_changes=True,
        changed_cells=62,
    )
    assert dict(breakdown)[ObjectiveTerm.WORK_HOUR_BALANCE_RANGE] > 0
    assert round(solver.objective_value) == weighted_objective_value(
        breakdown, default_objective_weights()
    )


def test_required_monthly_hours_include_next_day_credits_within_month() -> None:
    problem = build_problem(
        target_count=1,
        employed_days=2,
        assignments=(ProblemAssignment("target-1", "2027-01-01", "night", is_fixed=True),),
    )
    target = replace(
        problem.targets[0],
        monthly_conditions=replace(
            problem.targets[0].monthly_conditions,
            regular_hours_range_enabled=True,
            regular_hours_min_minutes=600,
            regular_hours_max_minutes=600,
        ),
    )
    problem = replace(problem, targets=(target,))
    builder, built = build_cp_sat_model(
        problem,
        start_date=date(2027, 1, 1),
        minimize_changes=False,
        objective_weights=default_objective_weights(),
    )
    dates = (date(2027, 1, 1), date(2027, 1, 2))
    assert builder._max_work_minutes(target, dates) == 1080
    solver = cp_model.CpSolver()
    assert solver.solve(built.model) == cp_model.OPTIMAL

    assignments = tuple(built.fixed_assignments.values()) + tuple(
        ProblemAssignment(target_id, day, shift_id)
        for (target_id, day, shift_id), variable in built.variables.items()
        if solver.value(variable)
    )
    evaluation = evaluate(replace(problem, assignments=assignments))
    assert not any(issue.category in {"integrity", "required"} for issue in evaluation.issues)


def test_fixed_inputs_match_all_evaluator_objective_terms() -> None:
    problem = build_problem(
        target_count=3,
        employed_days=1,
        assignments=(
            ProblemAssignment("target-1", "2027-01-01", "day", is_fixed=True),
            ProblemAssignment("target-2", "2027-01-01", "day", is_fixed=True),
            ProblemAssignment("target-3", "2027-01-01", "public", is_fixed=True),
        ),
        requests=(
            ProblemRequest(
                "target-1", "off-high", "2027-01-01", "day_off", None, None, None, "high"
            ),
            ProblemRequest(
                "target-2",
                "want-high",
                "2027-01-01",
                "shift_type_want",
                "night",
                None,
                None,
                "high",
            ),
            ProblemRequest(
                "target-2",
                "avoid-medium",
                "2027-01-01",
                "shift_type_avoid",
                "day",
                None,
                None,
                "medium",
            ),
        ),
        rules=(
            _rule(
                "combination_exclude",
                strength="preferred",
                priority=2,
                argument=1,
                attribute_refs=(("member", "member"),),
            ),
            _rule("preference", strength="preferred", priority=3),
            _rule(
                "max_consecutive_days",
                strength="preferred",
                priority=1,
                argument=0,
            ),
        ),
        supports=(
            ProblemSupportSlot(
                "unconfirmed", "2027-01-01", 540, 1020, 1, "unconfirmed", frozenset()
            ),
            ProblemSupportSlot("cancelled", "2027-01-01", 540, 1020, 2, "cancelled", frozenset()),
        ),
        attributes=(frozenset({"member"}), frozenset({"member"}), frozenset()),
    )
    targets = list(problem.targets)
    preferences = tuple(
        (identifier, "avoid" if identifier == "day" else preference)
        for identifier, preference in targets[0].shift_type_preferences
    )
    targets[0] = replace(targets[0], shift_type_preferences=preferences)
    conditions = replace(
        targets[0].monthly_conditions,
        regular_hours_range_enabled=True,
        regular_hours_min_minutes=600,
        regular_hours_max_minutes=900,
        condition_strength="preferred",
    )
    targets[0] = replace(targets[0], monthly_conditions=conditions)
    problem_day = problem.days[0]
    minimum = list(problem_day.minimum_staff)
    maximum = list(problem_day.maximum_staff)
    minimum[18:34] = [4] * 16
    maximum[18:34] = [1] * 16
    problem = replace(
        problem,
        targets=tuple(targets),
        days=(
            replace(problem_day, minimum_staff=tuple(minimum), maximum_staff=tuple(maximum)),
            *problem.days[1:],
        ),
    )
    builder, built = build_cp_sat_model(
        problem,
        start_date=date(2027, 1, 1),
        minimize_changes=False,
        objective_weights=default_objective_weights(),
    )
    expression = builder.objective_expression(built)
    built.model.minimize(expression)
    solver = cp_model.CpSolver()
    assert solver.solve(built.model) == cp_model.OPTIMAL

    evaluation = evaluate(problem)
    assignments = tuple(
        (item.shift_target_id, item.assignment_date, item.shift_type_id)
        for item in problem.assignments
    )
    breakdown = objective_breakdown(problem, evaluation, assignments)
    assert dict(breakdown)[ObjectiveTerm.STAFFING_SHORTAGE] == 16
    assert dict(breakdown)[ObjectiveTerm.STAFFING_EXCESS] == 32
    assert dict(breakdown)[ObjectiveTerm.PUBLIC_WORK] == 1
    assert dict(breakdown)[ObjectiveTerm.MONTHLY_CONDITION_DEVIATION] == 120
    assert dict(breakdown)[ObjectiveTerm.SOFT_RULE_VIOLATION] > 0
    assert dict(breakdown)[ObjectiveTerm.DAY_OFF_PREFERENCE_HIGH] == 1
    assert dict(breakdown)[ObjectiveTerm.SHIFT_TYPE_WANT_HIGH] == 1
    assert dict(breakdown)[ObjectiveTerm.SHIFT_TYPE_AVOID_MEDIUM] == 1
    assert dict(breakdown)[ObjectiveTerm.SHIFT_AVOIDANCE] == 3
    assert round(solver.objective_value) == weighted_objective_value(
        breakdown, default_objective_weights()
    )


def test_attribute_staffing_is_scored_without_general_staffing_requirement() -> None:
    problem = build_problem(target_count=2, employed_days=1)
    requirements = tuple(
        StaffingAttributeRequirement("qualified", interval, int(18 <= interval < 34))
        for interval in range(48)
    )
    problem = replace(
        problem,
        days=(
            replace(
                problem.days[0],
                minimum_staff=(0,) * 48,
                attribute_requirements=requirements,
            ),
            *problem.days[1:],
        ),
    )
    builder, built = build_cp_sat_model(
        problem,
        start_date=date(2027, 1, 1),
        minimize_changes=False,
        objective_weights=default_objective_weights(),
    )
    built.model.minimize(builder.objective_expression(built))
    solver = cp_model.CpSolver()
    assert solver.solve(built.model) == cp_model.OPTIMAL
    assignments = tuple(
        ProblemAssignment(target_id, day, shift_id)
        for (target_id, day, shift_id), variable in built.variables.items()
        if solver.value(variable)
    )

    evaluation = evaluate(replace(problem, assignments=assignments))
    breakdown = objective_breakdown(
        problem,
        evaluation,
        tuple(
            (item.shift_target_id, item.assignment_date, item.shift_type_id) for item in assignments
        ),
    )
    assert dict(breakdown)[ObjectiveTerm.STAFFING_SHORTAGE] == 16
    assert builder.cost_upper_bounds[ObjectiveTerm.STAFFING_SHORTAGE] == 16


def test_model_rejects_an_objective_upper_bound_at_signed_62_bits() -> None:
    weights = dict(default_objective_weights())
    weights[ObjectiveTerm.STAFFING_SHORTAGE] = 1 << 62

    try:
        build_cp_sat_model(
            build_small_problem(),
            start_date=date(2027, 1, 1),
            minimize_changes=False,
            objective_weights=tuple(weights.items()),
        )
    except ValueError as error:
        assert "2^62" in str(error)
    else:
        raise AssertionError("目的関数の上界超過が拒否されませんでした。")


def test_model_helpers_handle_fixed_values_boundaries_and_rule_scopes() -> None:
    problem = build_problem(
        assignments=(ProblemAssignment("target-1", "2027-01-01", "day", is_fixed=True),)
    )
    target = replace(problem.targets[0], attribute_ids=frozenset({"qualification"}))
    problem = replace(problem, targets=(target, *problem.targets[1:]))
    builder = ModelBuilder(
        problem,
        start_date=date(2027, 1, 1),
        minimize_changes=False,
        objective_weights=default_objective_weights(),
    )
    built = builder.build()
    variable = built.variables[("target-1", "2027-01-02", "day")]

    assert builder._assignment_value("target-1", "2027-01-01", "day") == 1
    assert builder._assignment_value("target-1", "2027-01-01", "night") == 0
    assert builder._or_expression([], "empty") == 0
    assert builder._or_expression([1, variable], "constant") == 1
    assert builder._or_expression([variable], "single") is variable
    assert builder._and_expression(0, variable, "and_zero") == 0
    assert builder._and_expression(1, variable, "and_one") is variable
    assert builder._not_expression(0) == 1
    assert builder._cell_known(target, date(2027, 1, 1))
    assert builder._cell_has_variable(target, date(2027, 1, 2))
    assert builder._has_variables(target, (date(2027, 1, 2),))
    assert builder._known_assignment_day(date(2026, 12, 31)) is False
    assert builder._known_assignment_day(date(2027, 2, 1)) is False
    assert builder._work_hours_goal(target) is None

    target_with_range = replace(
        target,
        monthly_conditions=replace(
            target.monthly_conditions,
            regular_hours_range_enabled=True,
            regular_hours_min_minutes=300,
            regular_hours_max_minutes=700,
        ),
    )
    assert builder._work_hours_goal(target_with_range) == 500
    target_with_target = replace(
        target,
        monthly_conditions=replace(
            target.monthly_conditions,
            regular_hours_target_enabled=True,
            regular_hours_target_minutes=480,
        ),
    )
    assert builder._work_hours_goal(target_with_target) == 480

    individual = replace(_rule("preference"), target_scope="individual", target_id="target-1")
    category = replace(_rule("preference"), target_scope="employment_category", target_id="regular")
    attribute = replace(_rule("preference"), target_scope="attribute", target_id="qualification")
    unknown = replace(_rule("preference"), target_scope="unknown")
    assert builder._rule_applies(individual, target)
    assert builder._rule_applies(category, target)
    assert builder._rule_applies(attribute, target)
    assert not builder._rule_applies(unknown, target)


def test_model_rejects_invalid_inputs_and_ignores_unconfirmed_boundaries() -> None:
    problem = build_problem(
        assignments=(
            ProblemAssignment("target-1", "2026-12-31", "night", is_boundary=True),
            ProblemAssignment("target-1", "2027-01-01", "day"),
        ),
    )
    with pytest.raises(ValueError, match="対象開始日"):
        build_cp_sat_model(
            problem,
            start_date=date(2026, 12, 31),
            minimize_changes=False,
            objective_weights=default_objective_weights(),
        )
    with pytest.raises(ValueError, match="評価項目"):
        ModelBuilder(
            problem,
            start_date=date(2027, 1, 1),
            minimize_changes=False,
            objective_weights=(),
        )
    with pytest.raises(ValueError, match="複数"):
        ModelBuilder(
            replace(
                problem,
                assignments=(
                    ProblemAssignment("target-1", "2027-01-01", "day"),
                    ProblemAssignment("target-1", "2027-01-01", "night"),
                ),
            ),
            start_date=date(2027, 1, 1),
            minimize_changes=False,
            objective_weights=default_objective_weights(),
        )

    builder, built = build_cp_sat_model(
        problem,
        start_date=date(2027, 1, 1),
        minimize_changes=False,
        objective_weights=default_objective_weights(),
    )
    assert ("target-1", "2026-12-31") not in builder.assignments
    assert ("target-1", "2026-12-31") not in built.fixed_assignments

    confirmed = replace(problem, previous_month_confirmed=True)
    _, confirmed_model = build_cp_sat_model(
        confirmed,
        start_date=date(2027, 1, 1),
        minimize_changes=False,
        objective_weights=default_objective_weights(),
    )
    assert confirmed_model.fixed_assignments[("target-1", "2026-12-31")].shift_type_id == "night"


def test_cp_sat_does_not_attempt_network_access() -> None:
    script = """
import sys
from datetime import date
from shift_mini.core.generation_contracts import (
    GenerationOptions,
    GenerationParameters,
    GenerationStatus,
)
from shift_mini.core.objective import default_objective_weights
from shift_mini.solver.cp_sat import CpSatShiftSolver
from tests.shift_mini.scenario import build_problem

class NeverStop:
    def is_stop_requested(self):
        return False

def deny_network(event, args):
    del args
    if event.startswith(("socket.", "urllib.")):
        raise AssertionError(f"外部通信イベントを検出しました: {event}")

sys.addaudithook(deny_network)
outcome = CpSatShiftSolver().solve(
    build_problem(),
    GenerationOptions(date(2027, 1, 1), False),
    GenerationParameters(2, 1, 1, 0, default_objective_weights()),
    lambda _progress: None,
    NeverStop(),
)
assert outcome.status in {GenerationStatus.OPTIMAL, GenerationStatus.FEASIBLE}
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        check=False,
        timeout=30,
    )

    assert result.returncode == 0, result.stderr.decode(errors="replace")
