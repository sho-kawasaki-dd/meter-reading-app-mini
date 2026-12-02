from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta, tzinfo


def utc_now() -> datetime:
    return datetime.now(UTC)


def wall_datetime_to_utc(value: datetime, timezone: tzinfo) -> datetime:
    """タイムゾーンのない壁時計日時を検証し、一意な UTC 日時へ変換する。"""
    if value.tzinfo is not None:
        raise ValueError("壁時計日時はタイムゾーンを付けずに指定してください。")

    candidates = {
        candidate
        for fold in (0, 1)
        if (candidate := value.replace(tzinfo=timezone, fold=fold).astimezone(UTC))
        .astimezone(timezone)
        .replace(tzinfo=None)
        == value
    }
    if not candidates:
        raise ValueError("指定した日時はタイムゾーンに存在しません。")
    if len(candidates) != 1:
        raise ValueError("指定した日時はタイムゾーンで重複しています。")
    return candidates.pop()


def local_date_utc_range(value: date, timezone: tzinfo) -> tuple[datetime, datetime]:
    """ローカル暦日の半開区間 [開始, 翌日開始) を UTC へ変換する。"""
    start = wall_datetime_to_utc(datetime.combine(value, time.min), timezone)
    end = wall_datetime_to_utc(datetime.combine(value + timedelta(days=1), time.min), timezone)
    return start, end
