"""PyInstaller 試作 exe と依存解決 smoke test の入口。"""

from __future__ import annotations

import argparse
import importlib
import json
import time
from pathlib import Path

from prototypes.sh_phase0.checker import evaluate
from prototypes.sh_phase0.scenario import build_small_scenario, build_standard_scenario


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", choices=("small", "standard"), default="small")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--time-limit", type=float, default=10.0)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    problem = build_small_scenario() if args.scenario == "small" else build_standard_scenario()
    dependency_import_started = time.perf_counter()
    for module_name in ("jpholiday", "openpyxl"):
        importlib.import_module(module_name)
    dependency_import_seconds = time.perf_counter() - dependency_import_started
    import_started = time.perf_counter()
    from prototypes.sh_phase0.solver_spike import solve

    import_seconds = time.perf_counter() - import_started
    summary = solve(
        problem,
        workers=args.workers,
        time_limit_seconds=args.time_limit,
    )
    report = evaluate(problem, summary.assignments)
    score_consistent = (
        summary.score_breakdown == report.score
        and summary.objective_value == report.objective_value
    )
    result = {
        "jpholiday_openpyxl_import_seconds": dependency_import_seconds,
        "ortools_import_seconds": import_seconds,
        "status": summary.status,
        "mandatory_checks_passed": report.is_valid,
        "errors": report.errors,
        "assignment_count": len(summary.assignments),
        "shortfall_total": report.shortfall_total,
        "shortfall_intervals": report.shortfall_intervals,
        "model_build_seconds": summary.model_build_seconds,
        "solve_seconds": summary.elapsed_seconds,
        "wall_seconds": summary.wall_seconds,
        "variable_count": summary.variable_count,
        "constraint_count": summary.constraint_count,
        "score_consistent": score_consistent,
        "solver_score": (
            summary.score_breakdown.as_dict() if summary.score_breakdown is not None else None
        ),
        "checker_score": report.score.as_dict(),
        "objective_value": summary.objective_value,
    }
    text = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text, encoding="utf-8")
    print(text, end="")
    if summary.status not in {"OPTIMAL", "FEASIBLE"} or not report.is_valid or not score_consistent:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
