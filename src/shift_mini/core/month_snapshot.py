from __future__ import annotations

import re
from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation

from shift_mini.core.calendar_contracts import CalendarMonthValue
from shift_mini.core.master_contracts import MonthlyConditions, TargetMonthlyConditionOverrides

_PLAIN_DECIMAL = re.compile(r"(?:0|[1-9][0-9]*)(?:\.[0-9]+)?\Z")


class MissingMonthValueError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class ResolvedMonthlyConditions:
    conditions: MonthlyConditions
    prescribed_days_off: int | None
    prescribed_work_hours: str | None
    effective_days_off: int | None
    effective_work_hours: str | None


def resolve_monthly_conditions(
    defaults: MonthlyConditions,
    overrides: TargetMonthlyConditionOverrides,
    month_value: CalendarMonthValue | None,
) -> ResolvedMonthlyConditions:
    if defaults.condition_type != overrides.condition_type:
        raise ValueError("雇用区分と対象者の月間条件の型が一致しません。")

    changes: dict[str, object] = {}
    for flag, fields in (
        ("regular_hours_range_enabled", ("regular_hours_min", "regular_hours_max")),
        ("regular_hours_target_enabled", ("regular_hours_target", "regular_hours_tolerance")),
        ("regular_days_range_enabled", ("regular_days_min", "regular_days_max")),
        ("fixed_days_off_enabled", ("fixed_days_off",)),
    ):
        value = getattr(overrides, flag)
        if value is not None:
            changes[flag] = value
            for field in fields:
                changes[field] = getattr(overrides, field)
    for field in (
        "days_off_source",
        "hours_target_source",
        "condition_strength",
        "public_work_auto_assignment",
        "part_method",
        "part_monthly_hours_limit",
        "part_weekly_hours_limit",
    ):
        value = getattr(overrides, field)
        if value is not None:
            changes[field] = value
    if overrides.monthly_public_work_limit_mode == "fixed":
        if (
            type(overrides.monthly_public_work_limit) is not int
            or overrides.monthly_public_work_limit < 0
        ):
            raise ValueError("個人の月間公出上限は 0 以上の整数にしてください。")
        changes["monthly_public_work_limit"] = overrides.monthly_public_work_limit
    elif overrides.monthly_public_work_limit_mode == "unlimited":
        changes["monthly_public_work_limit"] = None
    elif overrides.monthly_public_work_limit_mode not in (None, "inherit"):
        raise ValueError("月間公出上限の上書き方法が不正です。")

    values = replace(defaults, **changes)
    prescribed_days_off = None if month_value is None else month_value.prescribed_days_off
    prescribed_work_hours = None if month_value is None else month_value.prescribed_work_hours
    if month_value is not None:
        if type(prescribed_days_off) is not int or prescribed_days_off < 0:
            raise ValueError("月別の所定公休数が不正です。")
        _validate_hours(prescribed_work_hours, "月別の所定労働時間")

    effective_days_off: int | None = None
    effective_work_hours: str | None = None
    if values.condition_type == "regular":
        if values.fixed_days_off_enabled:
            if values.days_off_source == "calendar":
                if prescribed_days_off is None:
                    raise MissingMonthValueError(
                        "カレンダーの所定公休数の月別値を設定してください。"
                    )
                effective_days_off = prescribed_days_off
            elif values.days_off_source == "fixed":
                if type(values.fixed_days_off) is not int or values.fixed_days_off < 0:
                    raise ValueError("固定公休数を設定してください。")
                effective_days_off = values.fixed_days_off
            else:
                raise ValueError("公休数の参照方法が不正です。")
        if values.regular_hours_target_enabled:
            _validate_hours(values.regular_hours_tolerance, "就業時間の許容幅")
            if values.hours_target_source == "calendar":
                if prescribed_work_hours is None:
                    raise MissingMonthValueError(
                        "カレンダーの所定労働時間の月別値を設定してください。"
                    )
                effective_work_hours = prescribed_work_hours
            elif values.hours_target_source == "fixed":
                _validate_hours(values.regular_hours_target, "就業時間の目標")
                effective_work_hours = values.regular_hours_target
            else:
                raise ValueError("就業時間目標の参照方法が不正です。")
    elif values.condition_type != "part":
        raise ValueError("月間条件の型が不正です。")
    return ResolvedMonthlyConditions(
        values,
        prescribed_days_off,
        prescribed_work_hours,
        effective_days_off,
        effective_work_hours,
    )


def _validate_hours(value: str | None, label: str) -> None:
    if not isinstance(value, str) or _PLAIN_DECIMAL.fullmatch(value) is None:
        raise ValueError(f"{label}は通常の十進数表記で入力してください。")
    try:
        minutes = Decimal(value) * 60
    except InvalidOperation as error:
        raise ValueError(f"{label}が不正です。") from error
    if not minutes.is_finite() or minutes != minutes.to_integral_value():
        raise ValueError(f"{label}は分単位に割り切れる数値にしてください。")
