"""5.8 の求解制御と追加検証契約をテストする。"""

import json
from pathlib import Path

from prototypes.sh_phase0 import additional_spike
from prototypes.sh_phase0.additional_spike import _changed_problem
from prototypes.sh_phase0.coexistence_spike import native_module_evidence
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


def test_native_module_evidence_keeps_both_zlib_paths() -> None:
    evidence = native_module_evidence(
        [
            r"C:\bundle\_internal\Qt6Charts.dll",
            r"C:\bundle\_internal\libpango-1.0-0.dll",
            r"C:\bundle\_internal\ortools\.libs\ortools.dll",
            r"C:\bundle\_internal\ortools\.libs\zlib1.dll",
            r"C:\bundle\_internal\zlib1.dll",
        ]
    )

    assert evidence["qt_charts"] == [r"C:\bundle\_internal\Qt6Charts.dll"]
    assert evidence["pango"] == [r"C:\bundle\_internal\libpango-1.0-0.dll"]
    assert evidence["ortools"] == [r"C:\bundle\_internal\ortools\.libs\ortools.dll"]
    assert evidence["zlib1"] == [
        r"C:\bundle\_internal\ortools\.libs\zlib1.dll",
        r"C:\bundle\_internal\zlib1.dll",
    ]


def test_coexistence_checks_load_orders_in_separate_processes(
    monkeypatch,
    tmp_path: Path,
) -> None:
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        order = command[command.index("--order") + 1]
        output = Path(command[command.index("--output") + 1])
        payload = {
            "order": order.split(","),
            "solver_status": "OPTIMAL",
            "mandatory_checks_passed": True,
            "pdf_bytes": 1,
            "loaded_native_modules": [
                r"C:\bundle\_internal\Qt6Charts.dll",
                r"C:\bundle\_internal\libpango-1.0-0.dll",
                r"C:\bundle\_internal\ortools\.libs\ortools.dll",
                r"C:\bundle\_internal\ortools\.libs\zlib1.dll",
            ],
        }
        output.write_text(json.dumps(payload), encoding="utf-8")
        return type("Completed", (), {"returncode": 0, "stderr": ""})()

    monkeypatch.setattr(additional_spike.subprocess, "run", run)

    result = additional_spike.coexistence(output_dir=tmp_path)

    assert len(calls) == 2
    assert result["isolated_processes"] is True
    assert [order["order"] for order in result["orders"]] == [
        ["qt", "weasyprint", "solver"],
        ["solver", "weasyprint", "qt"],
    ]
