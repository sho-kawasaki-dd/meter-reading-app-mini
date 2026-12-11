"""CP-SAT の試作計測を JSON として保存する。"""

from __future__ import annotations

import argparse
import json
import platform
from pathlib import Path

if __package__:
    from .checker import evaluate
    from .scenario import build_small_scenario, build_standard_scenario
    from .solver_spike import solve
else:
    from checker import evaluate
    from scenario import build_small_scenario, build_standard_scenario
    from solver_spike import solve


def benchmark(
    *,
    scenario_name: str,
    workers: int,
    trials: int,
    time_limit_seconds: float,
    output: Path,
) -> dict[str, object]:
    builder = build_small_scenario if scenario_name == "small" else build_standard_scenario
    records = []
    for trial in range(trials):
        problem = builder(seed=trial if scenario_name == "small" else 202701 + trial)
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
        records.append(
            {
                "trial": trial + 1,
                "status": summary.status,
                "objective_value": summary.objective_value,
                "objective_bound": summary.objective_bound,
                "first_solution_seconds": summary.first_solution_seconds,
                "solve_seconds": summary.elapsed_seconds,
                "model_build_seconds": summary.model_build_seconds,
                "wall_seconds": summary.wall_seconds,
                "variable_count": summary.variable_count,
                "constraint_count": summary.constraint_count,
                "assignment_count": len(summary.assignments),
                "mandatory_checks_passed": report.is_valid,
                "shortfall_total": report.shortfall_total,
                "shortfall_intervals": report.shortfall_intervals,
                "overage_total": report.overage_total,
                "qualification_shortfall": report.qualification_shortfall,
                "score_consistent": score_consistent,
                "solver_score": (
                    summary.score_breakdown.as_dict()
                    if summary.score_breakdown is not None
                    else None
                ),
                "checker_score": report.score.as_dict(),
                "errors": report.errors,
            }
        )
    result: dict[str, object] = {
        "scenario": scenario_name,
        "workers": workers,
        "time_limit_seconds": time_limit_seconds,
        "platform": platform.platform(),
        "python": platform.python_version(),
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
    parser.add_argument("--scenario", choices=("small", "standard"), default="standard")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--trials", type=int, default=1)
    parser.add_argument("--time-limit", type=float, default=10.0)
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


if __name__ == "__main__":
    main()
