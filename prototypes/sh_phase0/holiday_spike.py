"""`jpholiday` のオフライン生成と内閣府公表値の照合を行う。"""

from __future__ import annotations

import argparse
import importlib
import io
import json
import sys
from datetime import date
from importlib.metadata import version
from pathlib import Path
from typing import Any

PERIOD_START = date(2026, 4, 1)
PERIOD_END = date(2029, 3, 31)
OFFICIAL_SOURCE_URL = "https://www8.cao.go.jp/chosei/shukujitsu/gaiyou.html"
OFFICIAL_CHECKED_ON = "2026-12-12"
PUBLISHED_YEARS = (2026, 2027)

PUBLISHED_HOLIDAYS: dict[int, tuple[tuple[date, str], ...]] = {
    2026: (
        (date(2026, 1, 1), "元日"),
        (date(2026, 1, 12), "成人の日"),
        (date(2026, 2, 11), "建国記念の日"),
        (date(2026, 2, 23), "天皇誕生日"),
        (date(2026, 3, 20), "春分の日"),
        (date(2026, 4, 29), "昭和の日"),
        (date(2026, 5, 3), "憲法記念日"),
        (date(2026, 5, 4), "みどりの日"),
        (date(2026, 5, 5), "こどもの日"),
        (date(2026, 5, 6), "振替休日"),
        (date(2026, 7, 20), "海の日"),
        (date(2026, 8, 11), "山の日"),
        (date(2026, 9, 21), "敬老の日"),
        (date(2026, 9, 22), "国民の休日"),
        (date(2026, 9, 23), "秋分の日"),
        (date(2026, 10, 12), "スポーツの日"),
        (date(2026, 11, 3), "文化の日"),
        (date(2026, 11, 23), "勤労感謝の日"),
    ),
    2027: (
        (date(2027, 1, 1), "元日"),
        (date(2027, 1, 11), "成人の日"),
        (date(2027, 2, 11), "建国記念の日"),
        (date(2027, 2, 23), "天皇誕生日"),
        (date(2027, 3, 21), "春分の日"),
        (date(2027, 3, 22), "振替休日"),
        (date(2027, 4, 29), "昭和の日"),
        (date(2027, 5, 3), "憲法記念日"),
        (date(2027, 5, 4), "みどりの日"),
        (date(2027, 5, 5), "こどもの日"),
        (date(2027, 7, 19), "海の日"),
        (date(2027, 8, 11), "山の日"),
        (date(2027, 9, 20), "敬老の日"),
        (date(2027, 9, 23), "秋分の日"),
        (date(2027, 10, 11), "スポーツの日"),
        (date(2027, 11, 3), "文化の日"),
        (date(2027, 11, 23), "勤労感謝の日"),
    ),
}

_NETWORK_AUDIT_EVENTS = (
    "socket.bind",
    "socket.connect",
    "socket.getaddrinfo",
    "socket.gethostbyaddr",
    "socket.gethostbyname",
    "socket.sendto",
)
_network_guard_installed = False


def _reject_network(event: str, args: tuple[object, ...]) -> None:
    del args
    if event in _NETWORK_AUDIT_EVENTS:
        raise RuntimeError(f"jpholiday 検証中の外部通信を拒否しました: {event}")


def _install_network_guard() -> None:
    global _network_guard_installed
    if not _network_guard_installed:
        sys.addaudithook(_reject_network)
        _network_guard_installed = True


def _comparison_name(name: str) -> str:
    suffix = " 振替休日"
    if name.endswith(suffix):
        return "振替休日"
    return name


def _compare_published_year(
    year: int,
    generated: tuple[tuple[date, str], ...],
) -> dict[str, object]:
    expected = dict(PUBLISHED_HOLIDAYS[year])
    actual = {
        holiday_date: _comparison_name(name)
        for holiday_date, name in generated
        if holiday_date.year == year
    }
    missing_dates = sorted(expected.keys() - actual.keys())
    unexpected_dates = sorted(actual.keys() - expected.keys())
    name_mismatches = [
        {
            "date": holiday_date.isoformat(),
            "expected": expected[holiday_date],
            "actual": actual[holiday_date],
        }
        for holiday_date in sorted(expected.keys() & actual.keys())
        if expected[holiday_date] != actual[holiday_date]
    ]
    return {
        "year": year,
        "published_count": len(expected),
        "generated_count": len(actual),
        "missing_dates": [item.isoformat() for item in missing_dates],
        "unexpected_dates": [item.isoformat() for item in unexpected_dates],
        "name_mismatches": name_mismatches,
        "passed": not missing_dates and not unexpected_dates and not name_mismatches,
    }


def _build_report(
    jpholiday_module: Any,
    *,
    jpholiday_version: str,
    offline_guard_installed: bool,
) -> dict[str, object]:
    generated = tuple(jpholiday_module.between(date(2026, 1, 1), PERIOD_END))
    comparisons = tuple(_compare_published_year(year, generated) for year in PUBLISHED_YEARS)
    period_holidays = tuple(
        (holiday_date, name)
        for holiday_date, name in generated
        if PERIOD_START <= holiday_date <= PERIOD_END
    )
    counts_by_year = {
        str(year): sum(holiday_date.year == year for holiday_date, _ in period_holidays)
        for year in range(PERIOD_START.year, PERIOD_END.year + 1)
    }
    passed = (
        all(comparison["passed"] for comparison in comparisons)
        and len(period_holidays) == 52
        and counts_by_year == {"2026": 13, "2027": 17, "2028": 16, "2029": 6}
    )
    return {
        "passed": passed,
        "jpholiday_version": jpholiday_version,
        "period": {"start": PERIOD_START.isoformat(), "end": PERIOD_END.isoformat()},
        "holiday_count": len(period_holidays),
        "counts_by_year": counts_by_year,
        "holidays": [
            {
                "date": holiday_date.isoformat(),
                "name": name,
                "officially_published": holiday_date.year in PUBLISHED_YEARS,
                "provisional": holiday_date.year not in PUBLISHED_YEARS,
            }
            for holiday_date, name in period_holidays
        ],
        "published_year_comparisons": comparisons,
        "official_source": {
            "url": OFFICIAL_SOURCE_URL,
            "checked_on": OFFICIAL_CHECKED_ON,
            "published_years": list(PUBLISHED_YEARS),
        },
        "unpublished_year_handling": {
            "years": [2028, 2029],
            "calculation_status": "参考値",
            "equinox_note": (
                "春分の日・秋分の日は国立天文台の官報公表前の年について、"
                "jpholiday の算出値を初期値として使い、利用者の祝日編集 (S7) で"
                "追加・削除・日付変更できる前提とする。"
            ),
        },
        "offline": {
            "network_guard_installed": offline_guard_installed,
            "observed_network_attempts": 0,
        },
    }


def generate_holiday_report() -> dict[str, object]:
    _install_network_guard()
    module = importlib.import_module("jpholiday")
    return _build_report(
        module,
        jpholiday_version=version("jpholiday"),
        offline_guard_installed=True,
    )


def _write_json(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(f"{path.suffix}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("prototypes/sh_phase0/out/holiday-spike.json"),
    )
    parser.add_argument("--require-pass", action="store_true")
    args = parser.parse_args()

    report = generate_holiday_report()
    _write_json(args.output, report)
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.require_pass and not report["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
