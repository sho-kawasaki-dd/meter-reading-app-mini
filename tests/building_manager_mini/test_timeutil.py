from __future__ import annotations

from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

import pytest

from building_manager_mini.core.timeutil import (
    local_date_utc_range,
    wall_datetime_to_utc,
    wall_datetime_to_utc_or_next_valid,
)


def test_wall_datetime_to_utc_converts_a_valid_wall_time() -> None:
    assert wall_datetime_to_utc(
        datetime(2026, 4, 1, 8),
        ZoneInfo("Asia/Tokyo"),
    ) == datetime(2026, 3, 31, 23, tzinfo=UTC)


@pytest.mark.parametrize(
    ("value", "message"),
    [
        (datetime(2026, 3, 8, 2, 30), "存在しません"),
        (datetime(2026, 11, 1, 1, 30), "重複しています"),
    ],
)
def test_wall_datetime_to_utc_rejects_nonexistent_and_ambiguous_times(
    value: datetime, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        wall_datetime_to_utc(value, ZoneInfo("America/New_York"))


def test_wall_datetime_to_utc_rejects_an_aware_datetime() -> None:
    with pytest.raises(ValueError, match="タイムゾーンを付けず"):
        wall_datetime_to_utc(datetime(2026, 4, 1, tzinfo=UTC), ZoneInfo("UTC"))


def test_wall_datetime_to_utc_or_next_valid_uses_fold_one_for_ambiguous_time() -> None:
    result = wall_datetime_to_utc_or_next_valid(
        datetime(2026, 11, 1, 1, 30),
        ZoneInfo("America/New_York"),
    )

    assert result == datetime(2026, 11, 1, 6, 30, tzinfo=UTC)


def test_wall_datetime_to_utc_or_next_valid_advances_through_dst_gap() -> None:
    result = wall_datetime_to_utc_or_next_valid(
        datetime(2026, 3, 8, 2, 30),
        ZoneInfo("America/New_York"),
    )

    assert result == datetime(2026, 3, 8, 7, tzinfo=UTC)


def test_wall_datetime_to_utc_or_next_valid_rejects_an_aware_datetime() -> None:
    with pytest.raises(ValueError, match="タイムゾーンを付けず"):
        wall_datetime_to_utc_or_next_valid(
            datetime(2026, 4, 1, tzinfo=UTC),
            ZoneInfo("UTC"),
        )


def test_local_date_utc_range_uses_each_local_midnight_across_dst() -> None:
    start, end = local_date_utc_range(date(2026, 3, 8), ZoneInfo("America/New_York"))

    assert start == datetime(2026, 3, 8, 5, tzinfo=UTC)
    assert end == datetime(2026, 3, 9, 4, tzinfo=UTC)
