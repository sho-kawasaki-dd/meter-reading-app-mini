"""solver_spike.py の型・再現性・カバレッジ計測用試作テスト。"""

from dataclasses import replace

from prototypes.sh_phase0.checker import evaluate
from prototypes.sh_phase0.problem import StaffingRequirement
from prototypes.sh_phase0.scenario import build_small_scenario, build_standard_scenario
from prototypes.sh_phase0.solver_spike import solve


def test_small_solver_result_is_reproducible_with_one_worker() -> None:
    base = build_small_scenario(seed=202701)
    dates = build_standard_scenario(seed=202701).business_dates[:7]
    requirements = tuple(
        StaffingRequirement(
            target_date=target_date,
            slot=slot,
            minimum=1 if 16 <= slot < 34 else 0,
        )
        for target_date in dates
        for slot in range(48)
    )
    problem = replace(
        base,
        month="2027-01-quality-spike",
        business_dates=dates,
        requirements=requirements,
    )

    first = solve(problem, workers=1, time_limit_seconds=2, seed=17)
    second = solve(problem, workers=1, time_limit_seconds=2, seed=17)
    report = evaluate(problem, first.assignments)

    assert first.status in {"OPTIMAL", "FEASIBLE"}
    assert second.status in {"OPTIMAL", "FEASIBLE"}
    assert first.assignments == second.assignments
    assert len(first.assignments) == len(problem.staff) * len(problem.business_dates)
    assert report.is_valid
    assert first.score_breakdown == report.score
    assert first.objective_value == report.objective_value
