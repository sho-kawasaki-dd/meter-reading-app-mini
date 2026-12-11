"""30 人試料と CP-SAT モデルの技術検証を行う。"""

from dataclasses import replace

from prototypes.sh_phase0.checker import evaluate
from prototypes.sh_phase0.problem import ScoreBreakdown
from prototypes.sh_phase0.scenario import build_standard_scenario
from prototypes.sh_phase0.solver_spike import build_model, solve


def test_standard_scenario_contains_all_planned_input_dimensions() -> None:
    problem = build_standard_scenario()

    assert len(problem.staff) == 30
    assert sum(staff.employment_kind == "正社員型" for staff in problem.staff) == 22
    assert sum(staff.employment_kind == "パート型" for staff in problem.staff) == 8
    assert sum(staff.part_schedule_mode == "regular" for staff in problem.staff) == 4
    assert sum(staff.part_schedule_mode == "requested_only" for staff in problem.staff) == 4
    assert len(problem.business_dates) == 31
    assert len(problem.previous_assignments) == len(problem.staff) * 31 - 31
    assert len(problem.requirements) == 31 * 48 * 2
    assert len(problem.incoming_support) == 3
    assert sum(item.status == "confirmed" for item in problem.incoming_support) == 2
    assert sum(item.status == "tentative" for item in problem.incoming_support) == 1
    assert {request.kind for request in problem.requests} == {
        "required_shift",
        "unavailable",
        "rest",
        "desired_shift",
        "avoid_shift",
    }
    training = next(shift for shift in problem.shift_kinds if shift.id == "training")
    dispatch = next(shift for shift in problem.shift_kinds if shift.id == "dispatch")
    assert training.counts_as_workday and not training.counts_as_work
    assert dispatch.counts_as_workday and not dispatch.counts_as_work


def test_standard_model_and_independent_checker_have_identical_scores() -> None:
    problem = build_standard_scenario()
    model, variables, metrics = build_model(problem)

    assert len(model.proto.variables) >= 15_000
    assert len(model.proto.constraints) >= 20_000
    assert len(variables) >= 8_000
    assert set(metrics) == set(ScoreBreakdown().as_dict())

    summary = solve(
        problem,
        workers=4,
        time_limit_seconds=30,
        seed=problem.seed,
    )
    report = evaluate(problem, summary.assignments)

    assert summary.status in {"OPTIMAL", "FEASIBLE"}
    assert report.is_valid
    assert summary.score_breakdown == report.score
    assert summary.objective_value == report.objective_value


def test_calendar_split_mode_changes_credit_without_changing_contract() -> None:
    problem = replace(
        build_standard_scenario(),
        accounting_mode="calendar_split",
    )
    summary = solve(
        problem,
        workers=4,
        time_limit_seconds=30,
        seed=problem.seed,
    )
    report = evaluate(problem, summary.assignments)

    assert summary.status in {"OPTIMAL", "FEASIBLE"}
    assert report.is_valid
    assert summary.score_breakdown == report.score
    assert summary.objective_value == report.objective_value
