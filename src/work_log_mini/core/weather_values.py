from __future__ import annotations

import json
import re
import unicodedata
from decimal import Decimal

from work_log_mini.core.errors import WorkLogError
from work_log_mini.core.jma_daily_parser import WeatherField

_DECIMAL = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?\Z")
_SUMMARY_FIELDS = frozenset({WeatherField.WEATHER_DAY, WeatherField.WEATHER_NIGHT})
_TEMPERATURE_FIELDS = frozenset({WeatherField.TEMPERATURE_MAX, WeatherField.TEMPERATURE_MIN})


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
            raise WorkLogError("気温・湿度は通常の十進数で入力してください。")
        number = Decimal(value)
        lower, upper = (
            (Decimal("-99.9"), Decimal("99.9"))
            if field in _TEMPERATURE_FIELDS
            else (Decimal("0"), Decimal("100"))
        )
        if not lower <= number <= upper:
            raise WorkLogError(f"気温・湿度は {lower}〜{upper} の範囲で入力してください。")
        if number.is_zero():
            value = format(abs(number), "f")
    return json.dumps(
        {"status": "value", "value": value, "quality": None, "raw": value},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
