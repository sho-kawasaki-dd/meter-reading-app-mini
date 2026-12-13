from __future__ import annotations

from shift_mini.core.master_contracts import ShiftType


def shift_type_staffing_intervals(
    shift_type: ShiftType,
) -> tuple[tuple[bool, ...], tuple[bool, ...]]:
    empty = (False,) * 48
    if (
        not shift_type.has_working_hours
        or not shift_type.counts_for_staffing
        or shift_type.start_time is None
        or shift_type.end_time is None
    ):
        return empty, empty
    work_start = _minutes(shift_type.start_time)
    work_end = _minutes(shift_type.end_time) + (1440 if shift_type.ends_next_day else 0)
    excluded = tuple(
        (
            _minutes(item.start_time) + (1440 if item.start_next_day else 0),
            _minutes(item.end_time) + (1440 if item.end_next_day else 0),
        )
        for item in shift_type.breaks
        if not item.counts_for_staffing
    )
    days: list[tuple[bool, ...]] = []
    for day in range(2):
        covered: list[bool] = []
        for index in range(48):
            start = day * 1440 + index * 30
            end = start + 30
            covered.append(
                work_start <= start
                and end <= work_end
                and not any(
                    break_start < end and start < break_end for break_start, break_end in excluded
                )
            )
        days.append(tuple(covered))
    return days[0], days[1]


def _minutes(value: str) -> int:
    hours, minutes = value.split(":")
    return int(hours) * 60 + int(minutes)
