from __future__ import annotations

from datetime import date

import jpholiday


def holidays_between(start_date: date, end_date: date) -> dict[date, str]:
    if start_date > end_date:
        raise ValueError("祝日を取得する期間が不正です。")
    holidays: dict[date, str] = {}
    for year in range(start_date.year, end_date.year + 1):
        for holiday_date, name in jpholiday.year_holidays(year):
            if start_date <= holiday_date <= end_date:
                holidays[holiday_date] = name
    return holidays


def has_unannounced_equinox(start_date: date, end_date: date, *, as_of: date) -> bool:
    return any(
        holiday_date.year > as_of.year
        and start_date <= holiday_date <= end_date
        and name in {"春分の日", "秋分の日"}
        for holiday_date, name in holidays_between(start_date, end_date).items()
    )
