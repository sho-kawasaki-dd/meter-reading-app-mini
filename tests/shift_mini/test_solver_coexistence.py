from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "src"


@pytest.mark.parametrize("order", ["qt,weasyprint,solver", "solver,weasyprint,qt"])
def test_qt_weasyprint_and_solver_work_in_either_import_order(order: str) -> None:
    script = (
        "import importlib, sys, tempfile\n"
        "from pathlib import Path\n"
        f"order = {order!r}\n"
        "components = {}\n"
        "for name in order.split(','):\n"
        "    if name == 'qt':\n"
        "        components[name] = importlib.import_module('PySide6.QtCharts')\n"
        "    elif name == 'weasyprint':\n"
        "        components[name] = importlib.import_module('weasyprint')\n"
        "    elif name == 'solver':\n"
        "        components[name] = importlib.import_module('shift_mini.solver._cp_sat')\n"
        "solver = components['solver']\n"
        "model = solver.create_model()\n"
        "assigned = model.new_bool_var('assigned')\n"
        "model.add(assigned == 1)\n"
        "cp_solver = solver.create_solver()\n"
        "status = solver.solve(model, cp_solver)\n"
        "assert solver.status_name(cp_solver, status) == 'OPTIMAL'\n"
        "with tempfile.TemporaryDirectory() as directory:\n"
        "    output = Path(directory) / 'coexistence.pdf'\n"
        "    components['weasyprint'].HTML(string='<p>coexistence check</p>').write_pdf(output)\n"
        "    assert output.stat().st_size > 0\n"
        "assert 'ortools' in sys.modules\n"
    )
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join((str(SOURCE), environment.get("PYTHONPATH", "")))
    if os.name == "nt" and not environment.get("WEASYPRINT_DLL_DIRECTORIES"):
        default_pango_directory = Path(r"C:\msys64\ucrt64\bin")
        if default_pango_directory.is_dir():
            environment["WEASYPRINT_DLL_DIRECTORIES"] = str(default_pango_directory)

    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        check=False,
        text=True,
        timeout=120,
    )

    assert result.returncode == 0, result.stderr
