"""openpyxl の数式解釈を調べる試料 xlsx を生成・検査する。"""

from __future__ import annotations

import argparse
import csv
import json
import zipfile
from pathlib import Path
from xml.etree import ElementTree

from openpyxl import Workbook, load_workbook

METHODS = ("baseline", "prefixed", "string", "quote-prefix")
VALUES = (
    "=cmd|' /C calc'!A0",
    '=HYPERLINK("https://example.invalid","架空")',
    "+81-00-0000-0000",
    "-1+2",
    "@SUM(A1:A2)",
    "\t先頭タブ",
    "\r先頭復帰",
)
SPREADSHEET_NAMESPACE = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"


def method_from_path(path: Path) -> str:
    prefix = "formula-"
    if not path.stem.startswith(prefix):
        raise ValueError(f"方式を判定できないファイル名です: {path.name}")
    method = path.stem[len(prefix) :]
    if method not in METHODS:
        raise ValueError(f"不明な方式: {method}")
    return method


def expected_values(method: str) -> tuple[str, ...]:
    if method == "prefixed":
        return tuple(f"'{value}" for value in VALUES)
    if method in METHODS:
        return VALUES
    raise ValueError(f"不明な方式: {method}")


def normalize_spreadsheet_newlines(value: str) -> str:
    return value.replace("\r\n", "\n").replace("\r", "\n")


def write_workbook(path: Path, method: str) -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "試料"
    sheet.append(["表示値", "種類", "数値"])
    for row, value in enumerate(VALUES, start=2):
        sheet.cell(row=row, column=1, value=value)
        if method == "prefixed":
            sheet.cell(row=row, column=1, value=f"'{value}")
        elif method == "string":
            cell = sheet.cell(row=row, column=1)
            cell.data_type = "s"
        elif method == "quote-prefix":
            cell = sheet.cell(row=row, column=1)
            cell.data_type = "s"
            cell.quotePrefix = True
        elif method != "baseline":
            raise ValueError(f"不明な方式: {method}")
        sheet.cell(row=row, column=2, value="文字列")
        sheet.cell(row=row, column=3, value=row - 1)
    path.parent.mkdir(parents=True, exist_ok=True)
    workbook.save(path)


def inspect_workbook(path: Path) -> dict[str, object]:
    method = method_from_path(path)
    workbook = load_workbook(path, data_only=False)
    sheet = workbook["試料"]
    cells = tuple(sheet.cell(row=row, column=1) for row in range(2, 2 + len(VALUES)))
    number_cells = tuple(sheet.cell(row=row, column=3) for row in range(2, 2 + len(VALUES)))
    with zipfile.ZipFile(path) as archive:
        worksheet = ElementTree.fromstring(archive.read("xl/worksheets/sheet1.xml"))
    formula_cells = tuple(
        cell.get("r")
        for cell in worksheet.findall(f".//{{{SPREADSHEET_NAMESPACE}}}c")
        if cell.find(f"{{{SPREADSHEET_NAMESPACE}}}f") is not None
    )
    values = tuple(str(cell.value) for cell in cells)
    expected = tuple(normalize_spreadsheet_newlines(value) for value in expected_values(method))
    expected_formula_cells = ("A2", "A3") if method == "baseline" else ()
    expected_quote_prefixes = method == "quote-prefix"
    expected_data_types = (
        ("f", "f") + ("s",) * (len(VALUES) - 2) if method == "baseline" else ("s",) * len(VALUES)
    )
    text_types_match = tuple(cell.data_type for cell in cells) == expected_data_types
    quote_prefixes_match = all(cell.quotePrefix is expected_quote_prefixes for cell in cells)
    number_values_match = tuple(cell.value for cell in number_cells) == tuple(
        range(1, 1 + len(VALUES))
    )
    number_types_match = all(cell.data_type == "n" for cell in number_cells)
    return {
        "file": path.name,
        "method": method,
        "values": values,
        "data_types": tuple(cell.data_type for cell in cells),
        "formula_cells": formula_cells,
        "quote_prefixes": tuple(cell.quotePrefix for cell in cells),
        "number_values": tuple(cell.value for cell in number_cells),
        "number_types": tuple(cell.data_type for cell in number_cells),
        "values_match": values == expected,
        "formula_cells_match": formula_cells == expected_formula_cells,
        "text_types_match": text_types_match,
        "quote_prefixes_match": quote_prefixes_match,
        "number_values_match": number_values_match,
        "number_types_match": number_types_match,
        "valid": all(
            (
                values == expected,
                formula_cells == expected_formula_cells,
                text_types_match,
                quote_prefixes_match,
                number_values_match,
                number_types_match,
            )
        ),
    }


def validate_libreoffice_csv(path: Path, method: str) -> dict[str, object]:
    if method not in METHODS:
        raise ValueError(f"不明な方式: {method}")
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.reader(stream))
    actual = tuple(row[0] for row in rows[1 : 1 + len(VALUES)])
    expected = expected_values(method)
    normalized_actual = tuple(normalize_spreadsheet_newlines(value) for value in actual)
    normalized_expected = tuple(normalize_spreadsheet_newlines(value) for value in expected)
    newline_normalizations = tuple(
        {"row": row, "input": input_value, "output": output_value}
        for row, (input_value, output_value) in enumerate(
            zip(expected, actual, strict=False), start=2
        )
        if input_value != output_value
        and normalize_spreadsheet_newlines(input_value)
        == normalize_spreadsheet_newlines(output_value)
    )
    row_count_matches = len(rows) == len(VALUES) + 1
    return {
        "file": path.name,
        "method": method,
        "matches_input": row_count_matches and normalized_actual == normalized_expected,
        "exact_matches_input": actual == expected,
        "row_count_matches": row_count_matches,
        "actual": actual,
        "expected": expected,
        "newline_normalizations": newline_normalizations,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    generate = commands.add_parser("generate")
    generate.add_argument("--output-dir", type=Path, required=True)
    inspect = commands.add_parser("inspect")
    inspect.add_argument("files", nargs="+", type=Path)
    validate = commands.add_parser("validate-csv")
    validate.add_argument("--method", required=True)
    validate.add_argument("file", type=Path)
    args = parser.parse_args()
    if args.command == "generate":
        for method in METHODS:
            write_workbook(args.output_dir / f"formula-{method}.xlsx", method)
        return
    if args.command == "inspect":
        result = [inspect_workbook(path) for path in args.files]
    else:
        result = validate_libreoffice_csv(args.file, args.method)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if isinstance(result, list) and not all(item["valid"] for item in result):
        raise SystemExit(1)
    if isinstance(result, dict) and not result["matches_input"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
