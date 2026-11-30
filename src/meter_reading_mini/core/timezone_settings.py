"""検針業務で使うタイムゾーン計算補助。"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from zoneinfo import ZoneInfo

from meter_reading_mini.core.errors import InvalidTimezoneError
from meter_reading_mini.core.timeutil import utc_now

DEFAULT_APP_TIMEZONE_NAME = "Asia/Tokyo"
DEFAULT_APP_TIMEZONE = ZoneInfo(DEFAULT_APP_TIMEZONE_NAME)


def build_current_datetime_provider(
    timezone_provider: Callable[[], tzinfo] | None = None,
) -> Callable[[], datetime]:
    """timezone-aware な現在時刻 provider を組み立てる。"""

    resolved_timezone_provider = timezone_provider or (lambda: DEFAULT_APP_TIMEZONE)
    return lambda: utc_now().astimezone(resolved_timezone_provider())


def build_business_date_provider(
    timezone_provider: Callable[[], tzinfo] | None = None,
) -> Callable[[], date]:
    """timezone-aware な business_date provider を組み立てる。"""

    resolved_timezone_provider = timezone_provider or (lambda: DEFAULT_APP_TIMEZONE)
    return lambda: utc_now().astimezone(resolved_timezone_provider()).date()


def normalize_to_utc(value: datetime) -> datetime:
    """タイムゾーン付き日時を UTC へ正規化する。"""

    if value.tzinfo is None or value.utcoffset() is None:
        raise InvalidTimezoneError("日時はタイムゾーン付きで指定してください。")
    return value.astimezone(UTC)


def wall_datetime_to_utc(
    value: datetime,
    business_timezone: tzinfo,
    *,
    now: datetime | None = None,
) -> datetime:
    """壁時計日時を検証し、存在・一意性と未来日時を確認して UTC 秒単位にする。"""

    if value.tzinfo is not None:
        raise InvalidTimezoneError("壁時計日時はタイムゾーンを付けずに指定してください。")
    candidates: set[datetime] = set()
    for fold in (0, 1):
        candidate = value.replace(tzinfo=business_timezone, fold=fold).astimezone(UTC)
        if candidate.astimezone(business_timezone).replace(tzinfo=None) == value:
            candidates.add(candidate)
    if not candidates:
        raise InvalidTimezoneError("指定した日時は業務タイムゾーンに存在しません。")
    if len(candidates) != 1:
        raise InvalidTimezoneError("指定した日時は業務タイムゾーンで重複しています。")
    result = candidates.pop()
    if result > normalize_to_utc(now if now is not None else utc_now()):
        raise InvalidTimezoneError("未来の日時は指定できません。")
    return result.replace(microsecond=0)


def build_scheduled_at(
    business_date: date,
    reading_session: str,
    *,
    day_offset: int = 0,
    tzinfo: tzinfo | None = None,
) -> datetime:
    """業務日と検針時間から UTC の予定日時を構築する。"""

    effective_timezone = tzinfo or DEFAULT_APP_TIMEZONE
    local_datetime = datetime.combine(
        business_date + timedelta(days=day_offset),
        time.fromisoformat(reading_session),
        tzinfo=effective_timezone,
    )
    return normalize_to_utc(local_datetime)


__all__ = [
    "DEFAULT_APP_TIMEZONE",
    "DEFAULT_APP_TIMEZONE_NAME",
    "build_scheduled_at",
    "build_business_date_provider",
    "build_current_datetime_provider",
    "normalize_to_utc",
    "wall_datetime_to_utc",
]
