"""連動期間におけるスケジュール包含の純粋な検査。"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date

from meter_reading_mini.core.contract_models import ReadingCycle
from meter_reading_mini.core.errors import ScheduleHistoryResolutionError, ScheduleValidationError
from meter_reading_mini.core.meter_reading_sync_repositories import (
    DailySchedule,
    EveryTwoMonthsSchedule,
    MeasurementDefinitionScheduleRecord,
    MonthlySchedule,
    MonthlyScheduleSelectorType,
    ReadingCycleScheduleDefaultRecord,
    ScheduleItem,
    ScheduleSettings,
    WeeklySchedule,
)

_DAILY_CYCLE_RE = re.compile(r"^daily_(\d+)x$")
_DAILY_CYCLES = frozenset({cycle for cycle in ReadingCycle if _DAILY_CYCLE_RE.match(cycle.value)})


def expected_daily_count(reading_cycle: ReadingCycle) -> int:
    """指定された周期の日次期待件数を返す。"""
    match = _DAILY_CYCLE_RE.match(reading_cycle.value)
    return int(match.group(1)) if match else 0


def validate_expected_daily_count(reading_cycle: ReadingCycle, schedule: ScheduleSettings) -> None:
    """日次スケジュールの件数不足・超過・重複を検証する。"""
    if reading_cycle not in _DAILY_CYCLES or not isinstance(schedule, DailySchedule):
        return
    errors: list[str] = []
    expected = expected_daily_count(reading_cycle)
    current = len(schedule.reading_items)
    if current < expected:
        errors.append(
            f"{reading_cycle.value} は {expected} 件の検針時刻を選択する必要があります"
            f"（現在 {current} 件）。"
        )
    if current > expected:
        errors.append(
            f"{reading_cycle.value} は {expected} 件の検針時刻のみ許可されています"
            f"（現在 {current} 件）。"
        )
    sessions = [item.reading_session for item in schedule.reading_items]
    duplicates = sorted({s for s in sessions if sessions.count(s) > 1})
    if duplicates:
        errors.append(
            "同一の検針時刻が重複しています: " + ", ".join(s.value for s in duplicates) + "。"
        )
    if errors:
        raise ScheduleValidationError(errors)


def validate_schedule_type_for_reading_cycle(
    reading_cycle: ReadingCycle, schedule: ScheduleSettings
) -> None:
    """reading_cycle と schedule 型・日付指定の対応を検証する。"""
    if reading_cycle in _DAILY_CYCLES and not isinstance(schedule, DailySchedule):
        raise ScheduleValidationError([f"{reading_cycle.value} には日次スケジュールが必要です。"])
    if reading_cycle is ReadingCycle.WEEKLY and not isinstance(schedule, WeeklySchedule):
        raise ScheduleValidationError(["weekly には週次スケジュールが必要です。"])
    if reading_cycle is ReadingCycle.MONTHLY and not isinstance(schedule, MonthlySchedule):
        raise ScheduleValidationError(["monthly には月次スケジュールが必要です。"])
    if reading_cycle is ReadingCycle.EVERY_TWO_MONTHS and not isinstance(
        schedule, EveryTwoMonthsSchedule
    ):
        raise ScheduleValidationError(["every_two_months には隔月スケジュールが必要です。"])
    if isinstance(schedule, (MonthlySchedule, EveryTwoMonthsSchedule)):
        if schedule.selector_type is MonthlyScheduleSelectorType.DAY_OF_MONTH and (
            schedule.day_of_month is None or not 1 <= schedule.day_of_month <= 31
        ):
            raise ScheduleValidationError(["検針日は 1〜31 で指定してください。"])
        if schedule.selector_type is MonthlyScheduleSelectorType.NTH_WEEKDAY and (
            schedule.nth is None or not 1 <= schedule.nth <= 5
        ):
            raise ScheduleValidationError(["第何曜日は 1〜5 で指定してください。"])
        if schedule.selector_type is MonthlyScheduleSelectorType.NTH_WEEKDAY and (
            schedule.nth_weekday is None or not 0 <= schedule.nth_weekday <= 6
        ):
            raise ScheduleValidationError(["曜日は 0〜6 で指定してください。"])
        if (
            schedule.selector_type is MonthlyScheduleSelectorType.MONTH_EDGE
            and schedule.edge not in ("first", "last")
        ):
            raise ScheduleValidationError(["月初・月末は first または last で指定してください。"])


@dataclass(frozen=True, slots=True)
class ScheduleHistory:
    measurement_definition_id: str
    reading_cycle: ReadingCycle
    definition_history: tuple[MeasurementDefinitionScheduleRecord, ...]
    default_history: tuple[ReadingCycleScheduleDefaultRecord, ...]


@dataclass(frozen=True, slots=True)
class ScheduleContainmentViolation:
    from_date: date
    until_date: date | None
    missing_items: frozenset[ScheduleItem]


def resolve_schedule_history(
    history: ScheduleHistory,
    business_date: date,
    deserialize: Callable[[ReadingCycle, str], ScheduleSettings],
) -> ScheduleSettings:
    definitions = [
        item for item in history.definition_history if item.effective_from_date <= business_date
    ]
    definition = max(definitions, key=lambda item: item.effective_from_date, default=None)
    raw = definition.schedule_json if definition is not None else None
    if raw is None:
        defaults = [
            item for item in history.default_history if item.effective_from_date <= business_date
        ]
        default = max(defaults, key=lambda item: item.effective_from_date, default=None)
        raw = default.schedule_json if default is not None else None
    if raw is None:
        raise ScheduleHistoryResolutionError(
            history.measurement_definition_id,
            business_date.isoformat(),
            business_date.isoformat(),
            "適用可能なスケジュール履歴がありません",
        )
    try:
        schedule = deserialize(history.reading_cycle, raw)
        validate_schedule_type_for_reading_cycle(history.reading_cycle, schedule)
        validate_expected_daily_count(history.reading_cycle, schedule)
        return schedule
    except (TypeError, ValueError, ScheduleValidationError) as error:
        raise ScheduleHistoryResolutionError(
            history.measurement_definition_id,
            business_date.isoformat(),
            business_date.isoformat(),
            f"スケジュール履歴が不正です: {error}",
        ) from error


def schedule_containment_violations(
    source: ScheduleHistory,
    linked: ScheduleHistory,
    from_date: date,
    until_date: date | None,
    deserialize: Callable[[ReadingCycle, str], ScheduleSettings],
) -> list[ScheduleContainmentViolation]:
    """連動期間を履歴の境界で区切り、検針時間・日付オフセットの包含を検査する。"""
    if until_date is not None and until_date <= from_date:
        raise ValueError("連動期間の終了日は開始日より後にしてください。")
    for history in (source, linked):
        if any(
            item.measurement_definition_id != history.measurement_definition_id
            for item in history.definition_history
        ) or any(item.reading_cycle != history.reading_cycle for item in history.default_history):
            raise ValueError("別の測定定義または周期のスケジュール履歴が含まれています。")

    boundaries = {from_date}
    for history in (source, linked):
        for item in (*history.definition_history, *history.default_history):
            if item.effective_from_date > from_date and (
                until_date is None or item.effective_from_date < until_date
            ):
                boundaries.add(item.effective_from_date)
    starts = sorted(boundaries)
    violations: list[ScheduleContainmentViolation] = []
    for index, start in enumerate(starts):
        end = starts[index + 1] if index + 1 < len(starts) else until_date
        source_schedule = resolve_schedule_history(source, start, deserialize)
        linked_schedule = resolve_schedule_history(linked, start, deserialize)
        source_items = (
            frozenset(source_schedule.reading_items)
            if isinstance(source_schedule, DailySchedule)
            else frozenset(
                {ScheduleItem(source_schedule.reading_session, source_schedule.day_offset)}
            )
        )
        linked_items = (
            frozenset(linked_schedule.reading_items)
            if isinstance(linked_schedule, DailySchedule)
            else frozenset(
                {ScheduleItem(linked_schedule.reading_session, linked_schedule.day_offset)}
            )
        )
        missing = linked_items - source_items
        if missing:
            violations.append(ScheduleContainmentViolation(start, end, missing))
    return violations
