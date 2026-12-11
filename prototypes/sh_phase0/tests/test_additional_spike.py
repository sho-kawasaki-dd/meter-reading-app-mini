"""5.8 の求解制御と追加検証契約をテストする。"""

from prototypes.sh_phase0.additional_spike import _changed_problem
from prototypes.sh_phase0.scenario import build_small_scenario, build_standard_scenario
from prototypes.sh_phase0.solver_spike import SolveProgress, new_solver, solve_direct


def test_direct_solve_reports_progress_and_stops_with_latest_solution() -> None:
    problem = build_small_scenario()
    solver = new_solver()
    progress = []

    def stop_after_first_solution(item: SolveProgress) -> None:
        progress.append(item)
        solver.stop_search()

    summary = solve_direct(
        problem,
        workers=1,
        time_limit_seconds=3.0,
        seed=problem.seed,
        progress_consumer=stop_after_first_solution,
        solver=solver,
    )

    assert progress
    assert summary.status in {"OPTIMAL", "FEASIBLE"}
    assert summary.assignments
    assert summary.first_solution_seconds is not None
    assert summary.objective_value is not None


def test_direct_solve_is_reproducible_with_deterministic_limit() -> None:
    problem = build_small_scenario()
    results = [
        solve_direct(
            problem,
            workers=1,
            time_limit_seconds=3.0,
            max_deterministic_time=0.25,
            seed=problem.seed,
        )
        for _ in range(2)
    ]

    assert [result.status for result in results] == [results[0].status] * 2
    assert results[0].assignments == results[1].assignments


def test_changed_problem_adds_three_request_changes_and_one_absence() -> None:
    source = build_standard_scenario()
    changed, changes = _changed_problem(source)

    assert len(changed.requests) == len(source.requests) + 1
    assert changes["changed_request_count"] == 3
    assert changes["absence"]["staff_id"] == "staff-01"
    assert (
        sum(
            before != after
            for before, after in zip(
                source.requests,
                changed.requests[:-1],
                strict=True,
            )
        )
        == 3
    )
    assert changed.requests[-1].kind == "unavailable"
