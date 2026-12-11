"""PyInstaller 試作 exe の A・B・C 構成共通の入口。"""

from __future__ import annotations

import argparse
import importlib
import json
import sys
import time
from pathlib import Path
from types import ModuleType
from typing import Any

from prototypes.sh_phase0.holiday_spike import generate_holiday_report


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(f"{path.suffix}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def _load_base_components(pdf_path: Path) -> dict[str, object]:
    from PySide6 import QtCharts, QtCore, QtWidgets  # noqa: F401
    from weasyprint import HTML

    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    HTML(string="<p>SH-Phase 0 の PyInstaller 共存試作</p>").write_pdf(pdf_path)
    return {
        "qt_version": QtCore.qVersion(),
        "pdf_bytes": pdf_path.stat().st_size,
    }


def _load_solver_modules() -> tuple[ModuleType, ModuleType, ModuleType]:
    checker = importlib.import_module("prototypes.sh_phase0.checker")
    scenario_module = importlib.import_module("prototypes.sh_phase0.scenario")
    solver = importlib.import_module("prototypes.sh_phase0.solver_spike")
    return checker, scenario_module, solver


def _run_solver(
    profile: str,
    scenario: str,
    workers: int,
    time_limit: float,
    modules: tuple[ModuleType, ModuleType, ModuleType],
) -> dict[str, object]:
    checker, scenario_module, solver = modules
    if scenario == "small":
        problem = scenario_module.build_small_scenario()
    else:
        problem = scenario_module.build_standard_scenario()
    summary = solver.solve(
        problem,
        workers=workers,
        time_limit_seconds=time_limit,
    )
    report = checker.evaluate(problem, summary.assignments)
    score_consistent = (
        summary.score_breakdown == report.score
        and summary.objective_value == report.objective_value
    )
    if summary.status not in {"OPTIMAL", "FEASIBLE"} or not report.is_valid or not score_consistent:
        raise RuntimeError(f"{profile} の求解または独立評価に失敗しました: {summary.status}")
    return {
        "scenario": scenario,
        "status": summary.status,
        "mandatory_checks_passed": report.is_valid,
        "errors": report.errors,
        "assignment_count": len(summary.assignments),
        "shortfall_total": report.shortfall_total,
        "shortfall_intervals": report.shortfall_intervals,
        "model_build_seconds": summary.model_build_seconds,
        "first_solution_seconds": summary.first_solution_seconds,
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


def _run_full_smoke(output: Path) -> dict[str, object]:
    openpyxl = importlib.import_module("openpyxl")
    holiday_report = generate_holiday_report()
    if not holiday_report["passed"]:
        raise RuntimeError("C の jpholiday 祝日照合に失敗しました")
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet["A1"] = "SH-Phase 0"
    workbook_path = output.parent / f"{output.stem}.xlsx"
    workbook.save(workbook_path)
    return {
        "jpholiday_year": 2027,
        "jpholiday_count": holiday_report["counts_by_year"]["2027"],
        "holiday_report": holiday_report,
        "xlsx_bytes": workbook_path.stat().st_size,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=("A", "B", "C"), required=True)
    parser.add_argument(
        "--load-order",
        choices=("base-first", "solver-first"),
        default="base-first",
    )
    parser.add_argument("--scenario", choices=("small", "standard"), default="small")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--time-limit", type=float, default=10.0)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--import-marker", type=Path)
    args = parser.parse_args()

    process_entry_started = time.perf_counter()
    pdf_path = args.output.parent / f"{args.output.stem}.pdf"
    base_result: dict[str, object] | None = None
    solver_result: dict[str, object] | None = None
    full_result: dict[str, object] | None = None

    def load_base() -> None:
        nonlocal base_result
        if base_result is None:
            base_result = _load_base_components(pdf_path)

    solver_modules: tuple[ModuleType, ModuleType, ModuleType] | None = None
    if args.load_order == "solver-first" and args.profile != "A":
        solver_import_started = time.perf_counter()
        solver_modules = _load_solver_modules()
        solver_import_seconds: float | None = time.perf_counter() - solver_import_started
        load_base()
    else:
        load_base()
        solver_import_started = time.perf_counter()
        if args.profile != "A":
            solver_modules = _load_solver_modules()
            solver_import_seconds = time.perf_counter() - solver_import_started
        else:
            solver_import_seconds = None
    if args.import_marker is not None:
        _write_json(
            args.import_marker,
            {
                "profile": args.profile,
                "load_order": args.load_order,
                "ortools_import_seconds_inside_process": solver_import_seconds,
                "elapsed_since_module_entry_seconds": time.perf_counter() - process_entry_started,
            },
        )
    if solver_modules is not None:
        solver_result = _run_solver(
            args.profile,
            args.scenario,
            args.workers,
            args.time_limit,
            solver_modules,
        )
        if args.profile == "B":
            full_result = None
    if args.profile == "C":
        full_result = _run_full_smoke(args.output)

    coexistence = importlib.import_module("prototypes.sh_phase0.coexistence_spike")
    loaded_native_modules = coexistence.loaded_native_modules()
    native_module_evidence = coexistence.native_module_evidence(loaded_native_modules)
    native_failures = coexistence.native_module_failures(
        loaded_native_modules,
        require_solver=args.profile != "A",
    )
    if native_failures:
        raise RuntimeError(
            f"{args.profile} のネイティブ DLL 検出に失敗しました: " + "、".join(native_failures)
        )
    result = {
        "profile": args.profile,
        "load_order": args.load_order,
        "process": {
            "frozen": bool(getattr(importlib, "frozen", False))
            or bool(getattr(sys, "frozen", False)),
            "executable": sys.executable,
        },
        "base": base_result,
        "solver": solver_result,
        "full": full_result,
        "ortools_import_seconds_inside_process": solver_import_seconds,
        "loaded_native_modules": loaded_native_modules,
        "native_module_evidence": native_module_evidence,
    }
    _write_json(args.output, result)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
