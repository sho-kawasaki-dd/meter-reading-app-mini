"""5.9 のビルド計測契約を検査する。"""

from pathlib import Path

import pytest

from prototypes.sh_phase0.pyinstaller_spike import (
    _bundle_path,
    _directory_size,
    _package_breakdown,
    _print_json,
    _timing_summary,
    run_all,
)


def _file(path: Path, size: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)


def test_bundle_size_and_package_breakdown(tmp_path: Path) -> None:
    _file(tmp_path / "app.exe", 3)
    _file(tmp_path / "_internal" / "ortools" / "solver.py", 5)
    _file(tmp_path / "_internal" / "ortools" / ".libs" / "ortools.dll", 7)
    _file(tmp_path / "_internal" / "numpy" / "core.pyd", 11)

    assert _directory_size(tmp_path) == 26
    assert _package_breakdown(tmp_path) == {"numpy": 11, "ortools": 12, "root": 3}


def test_bundle_path_and_timing_summary_contract(tmp_path: Path) -> None:
    assert _bundle_path(tmp_path, "B") == tmp_path / "B" / "dist-B" / "sh-phase0-B"
    records = {}
    for variant in ("A", "B", "C"):
        records[variant] = [
            {
                "startup_to_import_seconds": 2.0 + index,
                "startup_to_first_solution_seconds": (None if variant == "A" else 3.0 + index),
                "process_wall_seconds": 5.0 + index,
                "result": {
                    "ortools_import_seconds_inside_process": None if variant == "A" else 1.0
                },
            }
            for index in range(5)
        ]

    summary = _timing_summary(records)

    assert summary["B"]["first_run"]["startup_to_import_seconds"] == 2.0
    assert summary["B"]["runs_2_to_5"]["count"] == 4
    assert summary["B"]["runs_2_to_5"]["startup_to_import_average_seconds"] == 4.5
    assert summary["B"]["runs_2_to_5"]["startup_to_first_solution_average_seconds"] == 5.5


def test_pyinstaller_spec_is_onedir_without_upx() -> None:
    spec = (Path(__file__).resolve().parents[1] / "pyinstaller_spike.spec").read_text(
        encoding="utf-8"
    )

    assert "exclude_binaries=True" in spec
    assert "COLLECT(" in spec
    assert "upx=False" in spec
    assert 'collect_all("ortools")' in spec
    assert '("jpholiday", "openpyxl")' in spec
    assert "duplicate_ortools_dll_names" in spec


def test_print_json_supports_japanese_on_cp1252_console(
    monkeypatch,
    tmp_path: Path,
) -> None:
    import io

    output_path = tmp_path / "stdout.txt"
    with output_path.open("w+b") as binary:
        console = io.TextIOWrapper(binary, encoding="cp1252")
        monkeypatch.setattr("sys.stdout", console)

        _print_json({"environment": "Windows ランナー"})

        console.flush()
        assert output_path.read_text(encoding="utf-8") == (
            '{\n  "environment": "Windows ランナー"\n}\n'
        )


@pytest.mark.parametrize("report_name", ("../report.json", "nested/report.json", "report.txt"))
def test_run_all_rejects_unsafe_or_non_json_report_name(
    monkeypatch,
    tmp_path: Path,
    report_name: str,
) -> None:
    compiler = tmp_path / "ISCC.exe"
    compiler.touch()
    monkeypatch.setattr(
        "prototypes.sh_phase0.pyinstaller_spike._inno_version",
        lambda _: "6.7.3",
    )

    with pytest.raises(ValueError, match="レポート名"):
        run_all(
            tmp_path / "out",
            compiler=compiler,
            runs=2,
            report_name=report_name,
            environment_label="test",
        )
