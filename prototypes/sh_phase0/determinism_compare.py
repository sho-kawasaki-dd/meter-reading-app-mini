"""SH-Phase 0 の決定性レポートを環境間で比較する。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


def _load_determinism_report(label: str, path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"{label}: レポートの形式が不正です: {path}")
    determinism = payload.get("determinism")
    if not isinstance(determinism, dict):
        raise ValueError(f"{label}: determinism 結果がありません: {path}")
    if not determinism.get("passed"):
        raise ValueError(f"{label}: 環境内の決定性試験に失敗しています: {path}")
    trials = determinism.get("trials")
    if not isinstance(trials, list) or not trials:
        raise ValueError(f"{label}: 決定性試験の試行結果がありません: {path}")
    digests = {trial.get("assignment_digest") for trial in trials if isinstance(trial, dict)}
    statuses = {trial.get("status") for trial in trials if isinstance(trial, dict)}
    if len(digests) != 1 or None in digests:
        raise ValueError(f"{label}: 環境内の割当 SHA-256 が一意ではありません")
    if len(statuses) != 1 or None in statuses:
        raise ValueError(f"{label}: 環境内の求解状態が一意ではありません")
    return {
        "environment": payload.get("environment"),
        "path": str(path),
        "workers": determinism.get("workers"),
        "random_seed": determinism.get("random_seed"),
        "max_deterministic_time": determinism.get("max_deterministic_time"),
        "max_wall_time_seconds": determinism.get("max_wall_time_seconds"),
        "trial_count": len(trials),
        "assignment_digest": next(iter(digests)),
        "status": next(iter(statuses)),
    }


def compare_reports(report_specs: list[str]) -> dict[str, object]:
    if len(report_specs) < 2:
        raise ValueError("比較には 2 個以上の決定性レポートが必要です")
    reports: dict[str, dict[str, Any]] = {}
    for spec in report_specs:
        try:
            label, raw_path = spec.split("=", 1)
        except ValueError as exc:
            raise ValueError(f"比較レポートは LABEL=PATH 形式です: {spec}") from exc
        if not label or not raw_path:
            raise ValueError(f"比較レポートは LABEL=PATH 形式です: {spec}")
        if label in reports:
            raise ValueError(f"比較ラベルが重複しています: {label}")
        reports[label] = _load_determinism_report(label, Path(raw_path))
    digests = {str(report["assignment_digest"]) for report in reports.values()}
    statuses = {str(report["status"]) for report in reports.values()}
    return {
        "reports": reports,
        "same_assignment_across_environments": len(digests) == 1,
        "same_status_across_environments": len(statuses) == 1,
        "assignment_digests": sorted(digests),
        "statuses": sorted(statuses),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--report",
        action="append",
        required=True,
        metavar="LABEL=PATH",
        help="比較する additional.json のラベルとパス",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("prototypes/sh_phase0/out/determinism-comparison.json"),
    )
    args = parser.parse_args()
    result = compare_reports(args.report)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
