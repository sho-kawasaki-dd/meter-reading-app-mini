"""PySide6・WeasyPrint・CP-SAT を同一プロセスで読む共存試作。"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
from pathlib import Path
from typing import Any

if __package__:
    from .checker import evaluate
    from .scenario import build_small_scenario
else:
    from checker import evaluate
    from scenario import build_small_scenario


def loaded_native_modules() -> list[str]:
    keywords = (
        "zlib1",
        "pango",
        "glib-",
        "gobject-",
        "ortools",
        "protobuf",
        "highs",
        "scip",
        "qt6charts",
    )
    if os.name == "nt":
        powershell = (
            Path(os.environ.get("SYSTEMROOT", r"C:\Windows"))
            / "System32"
            / "WindowsPowerShell"
            / "v1.0"
            / "powershell.exe"
        )
        command = (
            f"$modules = Get-Process -Id {os.getpid()} -Module "
            "-ErrorAction SilentlyContinue | Select-Object -ExpandProperty FileName; "
            "$modules | ConvertTo-Json -Compress"
        )
        completed = subprocess.run(
            [str(powershell), "-NoProfile", "-NonInteractive", "-Command", command],
            check=True,
            capture_output=True,
            text=True,
        )
        payload = json.loads(completed.stdout or "[]")
        if isinstance(payload, str):
            payload = [payload]
        paths = [str(path) for path in payload]
    else:
        paths = [
            line.split()[-1]
            for line in Path("/proc/self/maps").read_text(encoding="utf-8").splitlines()
            if "/" in line
        ]
    normalized = sorted(set(path for path in paths if any(key in path.lower() for key in keywords)))
    return normalized


def native_module_evidence(paths: list[str]) -> dict[str, list[str]]:
    def matching(*needles: str) -> list[str]:
        return [
            path
            for path in paths
            if any(needle in path.lower().replace("\\", "/") for needle in needles)
        ]

    return {
        "qt_charts": matching("qt6charts."),
        "pango": matching("libpango-1.0"),
        "ortools": matching("ortools.dll", "libortools.so", "ortools.so"),
        "zlib1": [
            path
            for path in paths
            if path.lower().replace("\\", "/").rsplit("/", 1)[-1] == "zlib1.dll"
        ],
    }


def native_module_failures(paths: list[str], *, require_solver: bool) -> list[str]:
    evidence = native_module_evidence(paths)
    failures = []
    if not evidence["qt_charts"]:
        failures.append("QtCharts のネイティブ DLL を検出できませんでした")
    if not evidence["pango"]:
        failures.append("Pango のネイティブ DLL を検出できませんでした")
    if require_solver and not evidence["ortools"]:
        failures.append("OR-Tools のネイティブ DLL を検出できませんでした")
    if os.name == "nt" and require_solver and not evidence["zlib1"]:
        failures.append("OR-Tools と同名になる zlib1.dll の読込パスを検出できませんでした")
    return failures


def load_components(order: str, output: Path) -> dict[str, object]:
    for component in order.split(","):
        if component == "qt":
            from PySide6 import QtCharts, QtCore, QtWidgets  # noqa: F401
        elif component == "weasyprint":
            from weasyprint import HTML
        elif component == "solver":
            if __package__:
                from .solver_spike import solve
            else:
                from solver_spike import solve
        else:
            raise ValueError(f"不明な読込対象: {component}")
    problem = build_small_scenario()
    summary = solve(problem, workers=1, time_limit_seconds=5)
    report = evaluate(problem, summary.assignments)
    output.parent.mkdir(parents=True, exist_ok=True)
    pdf = output.with_suffix(".pdf")
    HTML(string="<p>架空試料の共存確認</p>").write_pdf(pdf)
    native_modules = loaded_native_modules()
    native_failures = native_module_failures(native_modules, require_solver=True)
    if native_failures:
        raise RuntimeError(
            "共存時のネイティブ DLL 検出に失敗しました: " + "、".join(native_failures)
        )
    result = {
        "order": order.split(","),
        "qt_version": QtCore.qVersion(),
        "solver_status": summary.status,
        "mandatory_checks_passed": report.is_valid,
        "pdf_bytes": pdf.stat().st_size,
        "loaded_native_modules": native_modules,
        "native_module_evidence": native_module_evidence(native_modules),
    }
    output.write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return result


def result_failures(result: dict[str, Any]) -> list[str]:
    failures = []
    if result.get("solver_status") not in {"OPTIMAL", "FEASIBLE"}:
        failures.append("求解が実行可能な状態になりませんでした")
    if not result.get("mandatory_checks_passed"):
        failures.append("独立評価の必須条件に失敗しました")
    if not isinstance(result.get("pdf_bytes"), int) or result["pdf_bytes"] <= 0:
        failures.append("PDF が生成されませんでした")
    paths = result.get("loaded_native_modules")
    if not isinstance(paths, list) or not all(isinstance(path, str) for path in paths):
        failures.append("読込済みネイティブモジュールの形式が不正です")
    else:
        failures.extend(native_module_failures(paths, require_solver=True))
    return failures


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--order",
        choices=("qt,weasyprint,solver", "solver,weasyprint,qt"),
        default="qt,weasyprint,solver",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("prototypes/sh_phase0/out/coexistence.json"),
    )
    args = parser.parse_args()
    result = load_components(args.order, args.output)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
