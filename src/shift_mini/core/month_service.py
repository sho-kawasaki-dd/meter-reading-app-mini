from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import date, timedelta

from shift_mini.core.calendar_contracts import CalendarDay
from shift_mini.core.common_settings import CommonSettingsReader, CommonStaff
from shift_mini.core.master_contracts import (
    ShiftMasterRepository,
    ShiftTarget,
    ShiftType,
    is_shift_type_configured,
)
from shift_mini.core.month_contracts import MonthRepository, ShiftMonth, ShiftMonthTarget
from shift_mini.core.month_snapshot import (
    MissingMonthValueError,
    ResolvedMonthlyConditions,
    resolve_monthly_conditions,
)

_TARGET_MONTH = re.compile(r"[0-9]{4}-(?:0[1-9]|1[0-2])\Z")


def eligible_month_targets(
    target_month: str,
    targets: tuple[ShiftTarget, ...],
    staff: tuple[CommonStaff, ...],
) -> tuple[ShiftTarget, ...]:
    first, last = _month_bounds(target_month)
    active_staff = {item.staff_id for item in staff if item.is_active}
    return tuple(
        target
        for target in targets
        if target.is_active
        and target.staff_id in active_staff
        and (
            target.employment_start_date is None or target.employment_start_date <= last.isoformat()
        )
        and (target.employment_end_date is None or target.employment_end_date >= first.isoformat())
    )


def _month_bounds(target_month: str) -> tuple[date, date]:
    if _TARGET_MONTH.fullmatch(target_month) is None:
        raise ValueError("対象月は YYYY-MM 形式で指定してください。")
    year, month = (int(value) for value in target_month.split("-"))
    try:
        first = date(year, month, 1)
        last = date(year, month, calendar.monthrange(year, month)[1])
    except ValueError as error:
        raise ValueError("対象月は実在する年月を指定してください。") from error
    return first, last


class MonthPreparationError(ValueError):
    def __init__(self, tab: str, message: str) -> None:
        super().__init__(message)
        self.tab = tab


@dataclass(frozen=True, slots=True)
class PreparedMonthTarget:
    target: ShiftTarget
    conditions: ResolvedMonthlyConditions


@dataclass(frozen=True, slots=True)
class MonthPreparation:
    target_month: str
    days: tuple[CalendarDay, ...]
    shift_types: tuple[ShiftType, ...]
    unconfigured_shift_types: tuple[ShiftType, ...]
    targets: tuple[PreparedMonthTarget, ...]


def prepare_month(
    masters: ShiftMasterRepository,
    common: CommonSettingsReader,
    target_month: str,
    target_ids: tuple[str, ...],
) -> MonthPreparation:
    first, last = _month_bounds(target_month)
    if masters.get_settings().accounting_method is None:
        raise MonthPreparationError("設定", "日付またぎ勤務の計上方式を設定してください。")

    years = tuple(
        year
        for year in masters.list_fiscal_years()
        if year.start_date <= last.isoformat() and year.end_date >= first.isoformat()
    )
    days = tuple(
        day
        for year in years
        for day in masters.list_calendar_days(year.fiscal_year_id)
        if first.isoformat() <= day.calendar_date <= last.isoformat()
    )
    expected_dates = {
        (first + timedelta(days=index)).isoformat() for index in range((last - first).days + 1)
    }
    if (
        len(days) != len(expected_dates)
        or {day.calendar_date for day in days} != expected_dates
        or len({day.fiscal_year_id for day in days}) != 1
    ):
        raise MonthPreparationError(
            "カレンダー", "対象月の全日を年度カレンダーに設定してください。"
        )
    days = tuple(sorted(days, key=lambda day: day.calendar_date))

    all_types = tuple(item for item in masters.list_shift_types() if item.is_active)
    configured = tuple(item for item in all_types if is_shift_type_configured(item))
    if not any(item.is_default_holiday for item in configured):
        raise MonthPreparationError("勤務種類", "設定完了の既定の休日種別が必要です。")

    if not target_ids or len(set(target_ids)) != len(target_ids):
        raise MonthPreparationError("対象者", "対象者を重複なく 1 人以上選択してください。")
    candidates = {
        target.shift_target_id: target
        for target in eligible_month_targets(
            target_month, masters.list_shift_targets(), common.list_staff(include_inactive=True)
        )
    }
    if not set(target_ids) <= candidates.keys():
        raise MonthPreparationError("対象者", "無効または在籍期間外の対象者は選択できません。")
    month_values = {
        value.employment_category_id: value
        for value in masters.list_calendar_month_values(days[0].fiscal_year_id)
        if value.month == first.month
    }
    prepared: list[PreparedMonthTarget] = []
    for identifier in target_ids:
        target = candidates[identifier]
        try:
            conditions = resolve_monthly_conditions(
                masters.get_monthly_conditions(target.employment_category_id),
                masters.get_target_monthly_overrides(identifier),
                month_values.get(target.employment_category_id),
            )
        except MissingMonthValueError as error:
            raise MonthPreparationError("カレンダー", str(error)) from error
        except ValueError as error:
            raise MonthPreparationError("対象者", str(error)) from error
        prepared.append(PreparedMonthTarget(target, conditions))
    return MonthPreparation(
        target_month,
        days,
        configured,
        tuple(item for item in all_types if not is_shift_type_configured(item)),
        tuple(prepared),
    )


@dataclass(frozen=True, slots=True)
class MonthDeletionPreview:
    month: ShiftMonth
    target_count: int
    request_count: int
    assignment_count: int


class ShiftMonthService:
    def __init__(self, repository: MonthRepository) -> None:
        self._repository = repository

    def deletion_preview(self, shift_month_id: str) -> MonthDeletionPreview:
        month = self._require_editable_month(shift_month_id)
        targets = self._repository.list_targets(shift_month_id)
        return MonthDeletionPreview(
            month=month,
            target_count=len(targets),
            request_count=sum(
                len(self._repository.list_requests(target.shift_month_target_id))
                for target in targets
            ),
            assignment_count=sum(
                len(self._repository.list_assignments(target.shift_month_target_id))
                for target in targets
            ),
        )

    def inactive_staff_targets(
        self, shift_month_id: str, staff: tuple[CommonStaff, ...]
    ) -> tuple[ShiftMonthTarget, ...]:
        self._require_editable_month(shift_month_id)
        staff_by_id = {item.staff_id: item for item in staff}
        targets = self._repository.list_targets(shift_month_id)
        if any(target.staff_id not in staff_by_id for target in targets):
            raise ValueError("月の対象者に対応する共通担当者が見つかりません。")
        return tuple(target for target in targets if not staff_by_id[target.staff_id].is_active)

    def delete_month(self, shift_month_id: str) -> None:
        with self._repository.transaction():
            self._require_editable_month(shift_month_id)
            self._repository.delete_month(shift_month_id)

    def _require_editable_month(self, shift_month_id: str) -> ShiftMonth:
        month = next(
            (
                item
                for item in self._repository.list_months()
                if item.shift_month_id == shift_month_id
            ),
            None,
        )
        if month is None:
            raise ValueError("対象月が見つかりません。")
        if month.status not in {"preparing", "drafting"}:
            raise ValueError("準備中・作成中の対象月だけを削除できます。")
        return month
