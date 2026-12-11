import csv
from pathlib import Path

import pytest

from prototypes.sh_phase0.xlsx_spike import (
    METHODS,
    VALUES,
    inspect_workbook,
    validate_libreoffice_csv,
    write_workbook,
)


@pytest.fixture
def workbooks(tmp_path: Path) -> dict[str, Path]:
    paths = {method: tmp_path / f"formula-{method}.xlsx" for method in METHODS}
    for method, path in paths.items():
        write_workbook(path, method)
    return paths


def test_inspect_baseline_detects_openpyxl_formula_assignment(
    workbooks: dict[str, Path],
) -> None:
    result = inspect_workbook(workbooks["baseline"])

    assert result["formula_cells"] == ("A2", "A3")
    assert result["data_types"][:2] == ("f", "f")
    assert result["data_types"][2:] == ("s",) * (len(VALUES) - 2)
    assert result["valid"] is True


@pytest.mark.parametrize("method", ["prefixed", "string", "quote-prefix"])
def test_safe_methods_store_no_formulas(workbooks: dict[str, Path], method: str) -> None:
    result = inspect_workbook(workbooks[method])

    assert result["formula_cells"] == ()
    assert result["data_types"] == ("s",) * len(VALUES)
    assert result["number_values"] == tuple(range(1, 1 + len(VALUES)))
    assert result["number_types"] == ("n",) * len(VALUES)
    assert result["valid"] is True


def test_quote_prefix_preserves_values_and_marks_cells_as_prefixed(
    workbooks: dict[str, Path],
) -> None:
    result = inspect_workbook(workbooks["quote-prefix"])

    assert result["values"][:6] == VALUES[:6]
    assert result["values"][6] == "\n先頭復帰"
    assert result["quote_prefixes"] == (True,) * len(VALUES)


def test_prefixed_method_changes_values_but_other_safe_methods_do_not(
    workbooks: dict[str, Path],
) -> None:
    prefixed = inspect_workbook(workbooks["prefixed"])
    string = inspect_workbook(workbooks["string"])

    assert prefixed["values"][0] == f"'{VALUES[0]}"
    assert string["values"][0] == VALUES[0]


@pytest.mark.parametrize("method", ["prefixed", "string", "quote-prefix"])
def test_validate_libreoffice_csv_accepts_only_newline_normalization(
    tmp_path: Path, method: str
) -> None:
    path = tmp_path / f"formula-{method}.csv"
    expected = tuple(f"'{value}" for value in VALUES) if method == "prefixed" else VALUES
    converted = expected[:-1] + (expected[-1].replace("\r", "\n"),)
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(("表示値", "種類", "数値"))
        for row, value in enumerate(converted, start=1):
            writer.writerow((value, "文字列", row))

    result = validate_libreoffice_csv(path, method)

    assert result["matches_input"] is True
    assert result["exact_matches_input"] is False
    assert result["newline_normalizations"] == (
        {"row": 8, "input": "'\r先頭復帰", "output": "'\n先頭復帰"}
        if method == "prefixed"
        else {"row": 8, "input": "\r先頭復帰", "output": "\n先頭復帰"},
    )


def test_validate_libreoffice_csv_rejects_evaluated_formula(tmp_path: Path) -> None:
    path = tmp_path / "formula-quote-prefix.csv"
    converted = ("#VALUE!",) + VALUES[1:-1] + ("\n先頭復帰",)
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(("表示値", "種類", "数値"))
        for row, value in enumerate(converted, start=1):
            writer.writerow((value, "文字列", row))

    result = validate_libreoffice_csv(path, "quote-prefix")

    assert result["matches_input"] is False


def test_unknown_method_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "formula-unknown.xlsx"

    with pytest.raises(ValueError, match="不明な方式"):
        inspect_workbook(path)
