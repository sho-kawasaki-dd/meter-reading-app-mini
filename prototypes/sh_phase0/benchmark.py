"""CP-SAT の試作計測を JSON として保存する。"""

from __future__ import annotations

import argparse
import json
import os
import platform
import sys
import time
from collections.abc import Callable
from importlib.metadata import version
from pathlib import Path
from typing import Any

if __package__:
    from .checker import evaluate
    from .problem import ShiftProblem
    from .scenario import (
        FIXED_REGENERATION_RATIO,
        build_calendar_split_scenario,
        build_fixed_regeneration_scenario,
        build_overstaffed_scenario,
        build_small_scenario,
        build_standard_scenario,
        build_unconfirmed_previous_scenario,
    )
    from .solver_spike import solve
else:
    from checker import evaluate
    from problem import ShiftProblem
    from scenario import (
        FIXED_REGENERATION_RATIO,
        build_calendar_split_scenario,
        build_fixed_regeneration_scenario,
        build_overstaffed_scenario,
        build_small_scenario,
        build_standard_scenario,
        build_unconfirmed_previous_scenario,
    )
    from solver_spike import solve

ScenarioBuilder = Callable[[int], ShiftProblem]
SCENARIO_BUILDERS: dict[str, ScenarioBuilder] = {
    "standard": build_standard_scenario,
    "calendar_split": build_calendar_split_scenario,
    "fixed_30_percent": build_standard_scenario,
    "overstaffed": build_overstaffed_scenario,
    "previous_unconfirmed": build_unconfirmed_previous_scenario,
}


def _scenario_problem(
    scenario_name: str,
    seed: int,
    *,
    workers: int,
    time_limit_seconds: float,
) -> tuple[ShiftProblem, float, int]:
    problem = SCENARIO_BUILDERS[scenario_name](seed)
    if scenario_name != "fixed_30_percent":
        return problem, 0.0, 0
    started = time.perf_counter()
    baseline = solve(
        problem,
        workers=workers,
        time_limit_seconds=time_limit_seconds,
        seed=seed,
    )
    preparation_seconds = time.perf_counter() - started
    baseline_report = evaluate(problem, baseline.assignments)
    if baseline.status not in {"OPTIMAL", "FEASIBLE"}:
        raise RuntimeError(f"固定元の求解に失敗しました: {baseline.status}")
    if not baseline_report.is_valid:
        raise RuntimeError(
            "固定元の必須条件検査に失敗しました: " + "; ".join(baseline_report.errors)
        )
    problem = build_fixed_regeneration_scenario(problem, baseline.assignments)
    return problem, preparation_seconds, len(problem.fixed_assignments)


def _g4_failures(record: dict[str, Any]) -> list[str]:
    failures = []
    if record["status"] not in {"OPTIMAL", "FEASIBLE"}:
        failures.append(f"解なし: {record['status']}")
    if not record["mandatory_checks_passed"]:
        failures.append("必須条件の検査に失敗")
    if not record["score_consistent"]:
        failures.append("評価内訳が一致しない")
    return failures


def benchmark(
    *,
    scenario_name: str,
    workers: int,
    trials: int,
    time_limit_seconds: float,
    output: Path,
) -> dict[str, object]:
    if workers <= 0:
        raise ValueError("ワーカー数は 1 以上でなければなりません")
    if trials <= 0:
        raise ValueError("試行回数は 1 以上でなければなりません")
    if time_limit_seconds <= 0:
        raise ValueError("求解時間上限は 0 より大きくなければなりません")
    records = []
    for trial in range(trials):
        seed = trial if scenario_name == "small" else 202701 + trial
        if scenario_name == "small":
            problem = build_small_scenario(seed=seed)
            preparation_seconds = 0.0
            fixed_assignment_count = 0
        else:
            problem, preparation_seconds, fixed_assignment_count = _scenario_problem(
                scenario_name,
                seed,
                workers=workers,
                time_limit_seconds=time_limit_seconds,
            )
        summary = solve(
            problem,
            workers=workers,
            time_limit_seconds=time_limit_seconds,
            seed=problem.seed,
        )
        report = evaluate(problem, summary.assignments)
        score_consistent = (
            summary.score_breakdown == report.score
            and summary.objective_value == report.objective_value
        )
        record: dict[str, Any] = {
            "trial": trial + 1,
            "seed": seed,
            "status": summary.status,
            "objective_value": summary.objective_value,
            "objective_bound": summary.objective_bound,
            "first_solution_seconds": summary.first_solution_seconds,
            "solve_seconds": summary.elapsed_seconds,
            "model_build_seconds": summary.model_build_seconds,
            "wall_seconds": summary.wall_seconds,
            "preparation_seconds": preparation_seconds,
            "variable_count": summary.variable_count,
            "constraint_count": summary.constraint_count,
            "assignment_count": len(summary.assignments),
            "fixed_assignment_count": fixed_assignment_count,
            "fixed_assignment_ratio": (
                fixed_assignment_count / len(summary.assignments)
                if fixed_assignment_count and summary.assignments
                else 0.0
            ),
            "mandatory_checks_passed": report.is_valid,
            "shortfall_total": report.shortfall_total,
            "shortfall_intervals": report.shortfall_intervals,
            "overage_total": report.overage_total,
            "qualification_shortfall": report.qualification_shortfall,
            "score_consistent": score_consistent,
            "solver_score": (
                summary.score_breakdown.as_dict() if summary.score_breakdown is not None else None
            ),
            "checker_score": report.score.as_dict(),
            "errors": report.errors,
        }
        record["g4_passed"] = not _g4_failures(record)
        record["g4_failures"] = _g4_failures(record)
        records.append(record)
    passed_trials = sum(record["g4_passed"] for record in records)
    result: dict[str, object] = {
        "scenario": scenario_name,
        "workers": workers,
        "time_limit_seconds": time_limit_seconds,
        "fixed_regeneration_target_ratio": (
            FIXED_REGENERATION_RATIO if scenario_name == "fixed_30_percent" else None
        ),
        "environment": {
            "platform": platform.platform(),
            "python": platform.python_version(),
            "implementation": platform.python_implementation(),
            "machine": platform.machine(),
            "processor": platform.processor(),
            "cpu_count": os.cpu_count(),
            "ortools": version("ortools"),
        },
        "passed_trials": passed_trials,
        "g4_passed": passed_trials == len(records),
        "trials": records,
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", choices=("small", *SCENARIO_BUILDERS), default="standard")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--trials", type=int, default=1)
    parser.add_argument("--time-limit", type=float, default=10.0)
    parser.add_argument(
        "--require-g4",
        action="store_true",
        help="いずれかの試行が G4 を満たさない場合に失敗する",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("prototypes/sh_phase0/out/benchmark.json"),
    )
    args = parser.parse_args()
    result = benchmark(
        scenario_name=args.scenario,
        workers=args.workers,
        trials=args.trials,
        time_limit_seconds=args.time_limit,
        output=args.output,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if args.require_g4 and not result["g4_passed"]:
        print("G4 の必須条件を満たしませんでした。", file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
