from __future__ import annotations

import json
import re
import unicodedata
from decimal import Decimal

from work_log_mini.core.errors import WorkLogError
from work_log_mini.core.jma_daily_parser import WeatherField

_DECIMAL = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?\Z")
_SUMMARY_FIELDS = frozenset({WeatherField.WEATHER_DAY, WeatherField.WEATHER_NIGHT})
_TEMPERATURE_FIELDS = frozenset(
    {
        WeatherField.TEMPERATURE_MAX,
        WeatherField.TEMPERATURE_AVERAGE,
        WeatherField.TEMPERATURE_MIN,
    }
)
_PRECIPITATION_FIELDS = frozenset(
    {WeatherField.PRECIPITATION_TOTAL, WeatherField.PRECIPITATION_MAX_1H}
)


def serialize_manual_weather_value(field: object, text: object) -> str:
    if not isinstance(field, WeatherField) or not isinstance(text, str):
        raise WorkLogError("天気の項目または入力値が不正です。")
    value = text.strip()
    if field in _SUMMARY_FIELDS:
        if (
            not value
            or len(value) > 100
            or any(unicodedata.category(c) in {"Cc", "Zl", "Zp"} for c in text)
        ):
            raise WorkLogError("天気概況は制御文字を含まない 100 文字以内で入力してください。")
    else:
        if _DECIMAL.fullmatch(value) is None:
            raise WorkLogError("気温・湿度・降水量は通常の十進数で入力してください。")
        number = Decimal(value)
        if field in _TEMPERATURE_FIELDS and not Decimal("-99.9") <= number <= Decimal("99.9"):
            raise WorkLogError("気温は -99.9〜99.9 の範囲で入力してください。")
        if field in _PRECIPITATION_FIELDS and number < 0:
            raise WorkLogError("降水量は 0 以上で入力してください。")
        if field not in _TEMPERATURE_FIELDS | _PRECIPITATION_FIELDS and not (
            Decimal("0") <= number <= Decimal("100")
        ):
            raise WorkLogError("湿度は 0〜100 の範囲で入力してください。")
        if number.is_zero():
            value = format(abs(number), "f")
    return json.dumps(
        {"status": "value", "value": value, "quality": None, "raw": value},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
