"""必須条件の矛盾を 2 段階方式で抽出して JSON へ保存する。"""

from __future__ import annotations

import argparse
import json
import platform
import sys
from dataclasses import asdict
from importlib.metadata import version
from pathlib import Path
from typing import Any

if __package__:
    from .scenario import build_conflict_cases
    from .solver_spike import AssumptionGranularity, diagnose_infeasibility
else:
    from scenario import build_conflict_cases
    from solver_spike import AssumptionGranularity, diagnose_infeasibility

GRANULARITIES: tuple[AssumptionGranularity, ...] = ("rule", "rule_staff_day")


def diagnose(
    *,
    workers: int = 1,
    time_limit_seconds: float = 10.0,
    output: Path,
) -> dict[str, Any]:
    if workers <= 0:
        raise ValueError("ワーカー数は 1 以上でなければなりません")
    if time_limit_seconds <= 0:
        raise ValueError("求解時間上限は 0 より大きくなければなりません")
    records: list[dict[str, Any]] = []
    for case in build_conflict_cases():
        diagnoses: dict[str, Any] = {}
        for granularity in GRANULARITIES:
            result = diagnose_infeasibility(
                case.problem,
                expected_rules=case.expected_rules,
                granularity=granularity,
                workers=workers,
                time_limit_seconds=time_limit_seconds,
            )
            diagnoses[granularity] = asdict(result)
        passed = all(
            diagnosis["first_status"] == "INFEASIBLE"
            and diagnosis["assumption_status"] == "INFEASIBLE"
            and diagnosis["expected_rules_found"]
            for diagnosis in diagnoses.values()
        )
        records.append(
            {
                "id": case.id,
                "description": case.description,
                "expected_rules": list(case.expected_rules),
                "passed": passed,
                "diagnoses": diagnoses,
            }
        )
    result: dict[str, Any] = {
        "workers": workers,
        "time_limit_seconds": time_limit_seconds,
        "solver_parameters": {
            "cp_model_presolve": True,
            "random_seed": "problem.seed",
            "assumption_model": "cp_sat_assumptions",
        },
        "environment": {
            "platform": platform.platform(),
            "python": platform.python_version(),
            "ortools": version("ortools"),
        },
        "passed_cases": sum(record["passed"] for record in records),
        "passed": len(records) >= 3 and all(record["passed"] for record in records),
        "cases": records,
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--time-limit", type=float, default=10.0)
    parser.add_argument("--require-pass", action="store_true")
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("prototypes/sh_phase0/out/infeasibility.json"),
    )
    args = parser.parse_args()
    result = diagnose(
        workers=args.workers,
        time_limit_seconds=args.time_limit,
        output=args.output,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if args.require_pass and not result["passed"]:
        print("2 段階方式の矛盾候補抽出に失敗しました。", file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
