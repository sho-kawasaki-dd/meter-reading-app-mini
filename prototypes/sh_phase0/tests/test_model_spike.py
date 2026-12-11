"""30 人試料と CP-SAT モデルの技術検証を行う。"""

import pytest

from prototypes.sh_phase0.benchmark import benchmark
from prototypes.sh_phase0.checker import evaluate
from prototypes.sh_phase0.problem import Assignment, ScoreBreakdown
from prototypes.sh_phase0.scenario import (
    build_calendar_split_scenario,
    build_fixed_regeneration_scenario,
    build_overstaffed_scenario,
    build_standard_scenario,
    build_unconfirmed_previous_scenario,
)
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
    problem = build_calendar_split_scenario()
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


def test_benchmark_variants_change_only_the_planned_dimensions() -> None:
    standard = build_standard_scenario()
    overstaffed = build_overstaffed_scenario()
    unconfirmed = build_unconfirmed_previous_scenario()

    changed = [
        requirement
        for original, requirement in zip(
            standard.requirements,
            overstaffed.requirements,
            strict=True,
        )
        if original != requirement
    ]

    assert build_calendar_split_scenario().accounting_mode == "calendar_split"
    assert standard.accounting_mode == "start_day"
    assert len(changed) == 2
    assert all(requirement.minimum > len(overstaffed.staff) for requirement in changed)
    assert unconfirmed.previous_assignments == ()
    assert unconfirmed.requests == standard.requests


def test_fixed_regeneration_selects_thirty_percent_of_active_cells() -> None:
    problem = build_standard_scenario()
    assignments = tuple(
        Assignment(staff.id, target_date, "holiday")
        for staff in problem.staff
        for target_date in problem.business_dates
        if staff.is_active_on(target_date)
    )

    regeneration = build_fixed_regeneration_scenario(problem, assignments)

    expected_count = round(len(assignments) * 0.3)
    assert len(regeneration.fixed_assignments) == expected_count
    assert regeneration.fixed_assignments == (
        build_fixed_regeneration_scenario(problem, assignments).fixed_assignments
    )
    assert regeneration.fixed_assignments != (
        build_fixed_regeneration_scenario(
            problem,
            assignments,
            selection_seed=problem.seed + 1,
        ).fixed_assignments
    )


def test_fixed_regeneration_rejects_incomplete_source_assignments() -> None:
    problem = build_standard_scenario()

    with pytest.raises(ValueError, match="在籍セルと完全一致"):
        build_fixed_regeneration_scenario(problem, ())


def test_small_benchmark_records_g4_result(tmp_path) -> None:
    output = tmp_path / "benchmark.json"

    result = benchmark(
        scenario_name="small",
        workers=1,
        trials=1,
        time_limit_seconds=2,
        output=output,
    )

    assert output.exists()
    assert result["g4_passed"] is True
    trial = result["trials"][0]
    assert trial["g4_passed"] is True
    assert trial["g4_failures"] == []
    assert "solver_score" in trial
    assert "environment" in result


@pytest.mark.parametrize(
    ("workers", "trials", "time_limit_seconds"),
    [(0, 1, 1), (1, 0, 1), (1, 1, 0)],
)
def test_benchmark_rejects_non_positive_measurement_settings(
    tmp_path,
    workers: int,
    trials: int,
    time_limit_seconds: float,
) -> None:
    with pytest.raises(ValueError, match="1 以上|0 より大きく"):
        benchmark(
            scenario_name="small",
            workers=workers,
            trials=trials,
            time_limit_seconds=time_limit_seconds,
            output=tmp_path / "benchmark.json",
        )
