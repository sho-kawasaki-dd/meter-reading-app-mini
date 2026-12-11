"""PySide6・WeasyPrint・CP-SAT を同一プロセスで読む共存試作。"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
from pathlib import Path

if __package__:
    from .checker import evaluate
    from .scenario import build_small_scenario
else:
    from checker import evaluate
    from scenario import build_small_scenario


def loaded_native_modules() -> list[str]:
    keywords = ("zlib1", "pango", "glib-", "gobject-", "ortools", "protobuf", "highs", "scip")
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
    result = {
        "order": order.split(","),
        "qt_version": QtCore.qVersion(),
        "solver_status": summary.status,
        "mandatory_checks_passed": report.is_valid,
        "pdf_bytes": pdf.stat().st_size,
        "loaded_native_modules": loaded_native_modules(),
    }
    output.write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return result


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
