from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta, tzinfo


def utc_now() -> datetime:
    return datetime.now(UTC)


def format_local_utc(value: str, timezone: tzinfo) -> str:
    return (
        datetime.strptime(value, "%Y-%m-%d %H:%M:%S")
        .replace(tzinfo=UTC)
        .astimezone(timezone)
        .strftime("%Y-%m-%d %H:%M:%S")
    )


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


def wall_datetime_to_utc_or_next_valid(value: datetime, timezone: tzinfo) -> datetime:
    """存在しない壁時計時刻を最初の実在時刻へ進め、重複時刻は遅い方を返す。"""
    if value.tzinfo is not None:
        raise ValueError("壁時計日時はタイムゾーンを付けずに指定してください。")

    candidate_time = value
    for _ in range(24 * 60 + 1):
        candidates = {
            candidate
            for fold in (0, 1)
            if (candidate := candidate_time.replace(tzinfo=timezone, fold=fold).astimezone(UTC))
            .astimezone(timezone)
            .replace(tzinfo=None)
            == candidate_time
        }
        if candidates:
            return max(candidates)
        candidate_time += timedelta(minutes=1)
    raise ValueError("タイムゾーンの遷移後に実在する時刻を特定できません。")


def local_date_utc_range(value: date, timezone: tzinfo) -> tuple[datetime, datetime]:
    """ローカル暦日の半開区間 [開始, 翌日開始) を UTC へ変換する。"""
    start = wall_datetime_to_utc(datetime.combine(value, time.min), timezone)
    end = wall_datetime_to_utc(datetime.combine(value + timedelta(days=1), time.min), timezone)
    return start, end
