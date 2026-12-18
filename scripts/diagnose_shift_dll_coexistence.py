"""同一プロセス内でシフト依存と既存 DLL 利用機能を検査する。"""

from __future__ import annotations

import argparse
import importlib
import subprocess
import sys
from datetime import UTC, date, datetime

from shift_mini.core.export_contracts import ExportDocument


def _probe(order: str) -> None:
    components = {}
    for name in order.split(","):
        if name == "solver":
            components[name] = importlib.import_module("shift_mini.solver._cp_sat")
        elif name == "qt":
            components[name] = importlib.import_module("PySide6.QtCharts")
        else:
            components[name] = importlib.import_module("weasyprint")

    solver = components["solver"]
    model = solver.create_model()
    assigned = model.new_bool_var("assigned")
    model.add(assigned == 1)
    cp_solver = solver.create_solver()
    status = solver.solve(model, cp_solver)
    if solver.status_name(cp_solver, status) != "OPTIMAL":
        raise RuntimeError("CP-SAT の診断求解に失敗しました。")

    from shift_mini.core.holiday_source import holidays_between

    if holidays_between(date(2027, 1, 1), date(2027, 1, 1)) != {date(2027, 1, 1): "元日"}:
        raise RuntimeError("祝日生成の診断に失敗しました。")

    document = ExportDocument(
        shift_month_id="diagnostic",
        target_month="2027-01",
        export_kind="draft",
        version=None,
        confirmed_at=None,
        exported_at=datetime(2027, 1, 1, tzinfo=UTC),
        exported_by_name="診断",
        snapshot_sha256="0" * 64,
        content_sha256="0" * 64,
        title="DLL 読込順診断",
        day_headers=("日付",),
        roster_rows=(("担当者", "2027-01-01"),),
        staffing_rows=(),
        detail_rows=(),
        support_rows=(),
    )
    from shift_mini.runtime import _render_pdf
    from shift_mini.xlsx_export.writer import render_xlsx

    if not render_xlsx(document):
        raise RuntimeError("xlsx 出力の診断に失敗しました。")
    pdf, page_count = _render_pdf(document)
    if not pdf or page_count < 1:
        raise RuntimeError("PDF 出力の診断に失敗しました。")
    print(f"成功: {order} / CP-SAT・祝日・xlsx・PDF")


def _run_order(order: str) -> None:
    result = subprocess.run(
        [sys.executable, __file__, "--probe-order", order],
        capture_output=True,
        check=False,
        text=True,
        timeout=180,
    )
    if result.returncode:
        raise RuntimeError(f"{order} の検査に失敗しました:\n{result.stdout}\n{result.stderr}")
    print(result.stdout.strip())


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--probe-order", choices=("solver,qt,pdf", "pdf,qt,solver"))
    args = parser.parse_args()
    if args.probe_order is not None:
        _probe(args.probe_order)
        return 0

    _run_order("solver,qt,pdf")
    _run_order("pdf,qt,solver")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
