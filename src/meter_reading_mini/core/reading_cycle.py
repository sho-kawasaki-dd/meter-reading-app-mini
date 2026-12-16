"""検針周期の共通分類と交換割当期間の純粋判定。"""

from __future__ import annotations

from collections.abc import Collection
from datetime import datetime
from enum import StrEnum

from meter_reading_mini.core.contract_models import ReadingCycle
from meter_reading_mini.core.errors import ValidationError


class ReadingCycleGroup(StrEnum):
    DAILY = "daily"
    WEEKLY = "weekly"
    MONTHLY = "monthly"
    EVERY_TWO_MONTHS = "every_two_months"


def resolve_reading_cycle_group(reading_cycle: ReadingCycle | str | None) -> ReadingCycleGroup:
    try:
        cycle = ReadingCycle(reading_cycle)
    except (TypeError, ValueError) as exc:
        raise ValidationError("測定定義の検針周期が不正です。") from exc
    if cycle in {ReadingCycle.DAILY_1X, ReadingCycle.DAILY_2X, ReadingCycle.DAILY_3X}:
        return ReadingCycleGroup.DAILY
    if cycle is ReadingCycle.WEEKLY:
        return ReadingCycleGroup.WEEKLY
    if cycle is ReadingCycle.MONTHLY:
        return ReadingCycleGroup.MONTHLY
    return ReadingCycleGroup.EVERY_TWO_MONTHS


def replacement_assignment_period_overlaps(
    replacement_from: datetime,
    existing_effective_to: datetime | None,
) -> bool:
    """新しい交換割当 [replacement_from, infinity) と既存割当の重複を判定する。"""

    return existing_effective_to is None or existing_effective_to > replacement_from


def reading_cycle_conflicts(
    target_cycles: Collection[ReadingCycle],
    existing_cycle: ReadingCycle,
) -> bool:
    existing_group = resolve_reading_cycle_group(existing_cycle)
    return any(
        resolve_reading_cycle_group(target_cycle) is existing_group
        for target_cycle in target_cycles
    )
