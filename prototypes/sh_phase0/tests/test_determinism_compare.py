"""決定性レポートの環境間比較をテストする。"""

import json
from pathlib import Path

import pytest

from prototypes.sh_phase0.determinism_compare import compare_reports


def _write_report(path: Path, digest: str, status: str = "OPTIMAL") -> None:
    path.write_text(
        json.dumps(
            {
                "environment": {"platform": path.stem},
                "determinism": {
                    "passed": True,
                    "workers": 1,
                    "random_seed": 202701,
                    "max_deterministic_time": 10.0,
                    "max_wall_time_seconds": 20.0,
                    "trials": [
                        {
                            "assignment_digest": digest,
                            "status": status,
                            "mandatory_checks_passed": True,
                            "score_consistent": True,
                        }
                    ],
                },
            }
        ),
        encoding="utf-8",
    )


def test_compare_reports_records_matching_environments(tmp_path: Path) -> None:
    windows = tmp_path / "windows.json"
    ubuntu = tmp_path / "ubuntu.json"
    _write_report(windows, "digest-a")
    _write_report(ubuntu, "digest-a")

    result = compare_reports([f"windows={windows}", f"ubuntu={ubuntu}"])

    assert result["same_assignment_across_environments"] is True
    assert result["same_status_across_environments"] is True
    assert result["assignment_digests"] == ["digest-a"]


def test_compare_reports_records_os_mismatch_without_failing(tmp_path: Path) -> None:
    windows = tmp_path / "windows.json"
    ubuntu = tmp_path / "ubuntu.json"
    _write_report(windows, "digest-a")
    _write_report(ubuntu, "digest-b", "FEASIBLE")

    result = compare_reports([f"windows={windows}", f"ubuntu={ubuntu}"])

    assert result["same_assignment_across_environments"] is False
    assert result["same_status_across_environments"] is False
    assert result["assignment_digests"] == ["digest-a", "digest-b"]


def test_compare_reports_rejects_failed_within_environment_result(tmp_path: Path) -> None:
    report = tmp_path / "failed.json"
    _write_report(report, "digest-a")
    payload = json.loads(report.read_text(encoding="utf-8"))
    payload["determinism"]["passed"] = False
    report.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ValueError, match="環境内の決定性試験"):
        compare_reports([f"failed={report}", f"other={report}"])
