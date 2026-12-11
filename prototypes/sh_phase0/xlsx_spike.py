"""openpyxl の数式解釈を調べる試料 xlsx を生成・検査する。"""

from __future__ import annotations

import argparse
import csv
import json
import zipfile
from pathlib import Path

from openpyxl import Workbook, load_workbook

VALUES = (
    "=cmd|' /C calc'!A0",
    '=HYPERLINK("https://example.invalid","架空")',
    "+81-00-0000-0000",
    "-1+2",
    "@SUM(A1:A2)",
    "\t先頭タブ",
    "\r先頭復帰",
)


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
    workbook = load_workbook(path, data_only=False)
    sheet = workbook["試料"]
    values = tuple(sheet.cell(row=row, column=1).value for row in range(2, 2 + len(VALUES)))
    types = tuple(sheet.cell(row=row, column=1).data_type for row in range(2, 2 + len(VALUES)))
    with zipfile.ZipFile(path) as archive:
        contains_formula = b"<f>" in archive.read("xl/worksheets/sheet1.xml")
    return {
        "file": path.name,
        "values": values,
        "data_types": types,
        "contains_formula": contains_formula,
    }


def validate_libreoffice_csv(path: Path, method: str) -> dict[str, object]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.reader(stream))
    actual = tuple(row[0] for row in rows[1 : 1 + len(VALUES)])
    expected = tuple(f"'{value}" for value in VALUES) if method == "prefixed" else VALUES
    return {
        "file": path.name,
        "method": method,
        "matches_input": actual == expected,
        "actual": actual,
        "expected": expected,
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
        for method in ("baseline", "prefixed", "string", "quote-prefix"):
            write_workbook(args.output_dir / f"formula-{method}.xlsx", method)
        return
    if args.command == "inspect":
        result = [inspect_workbook(path) for path in args.files]
    else:
        result = validate_libreoffice_csv(args.file, args.method)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if isinstance(result, dict) and not result["matches_input"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
