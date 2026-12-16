from __future__ import annotations

import hashlib
import io
import json
import re
import sqlite3
import unicodedata
import uuid
import warnings
from contextlib import closing
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import TypeGuard
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from PIL import Image

from building_manager_mini.core.timeutil import local_date_utc_range
from work_log_mini.core.content_hash import (
    build_incident_content,
    build_journal_content,
    calculate_content_hash,
    calculate_meter_comparison_hash,
    calculate_weather_comparison_hash,
    is_content_hash,
)
from work_log_mini.core.errors import WorkLogError
from work_log_mini.core.jma_daily_parser import (
    JmaWeatherValue,
    WeatherField,
    WeatherQuality,
    WeatherValueStatus,
    normalize_weather_value,
)
from work_log_mini.core.mail_template import normalize_template
from work_log_mini.core.mail_validation import (
    validate_address,
    validate_display_name,
    validate_message,
)
from work_log_mini.core.meter_values import validate_meter_value
from work_log_mini.core.shift_values import normalize_shift_value_json
from work_log_mini.db.connection import connect_readonly
from work_log_mini.db.migrations import SCHEMA_SPECS, validate_schema_version
from work_log_mini.db.repositories import list_meter_content, list_weather_content

_DECIMAL = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?\Z")
_TIME = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]\Z")
_PHOTO_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_UTC_FORMAT = "%Y-%m-%d %H:%M:%S"
_METER_HASH = re.compile(r"[0-9a-f]{64}\Z")
_WEATHER_HASH = re.compile(r"[0-9a-f]{64}\Z")
_WEATHER_TIME = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]\Z")
_WEATHER_REASON = re.compile(r"[a-z][a-z0-9_-]*\Z")
_WEATHER_NUMERIC_FIELDS = frozenset(
    {
        WeatherField.PRECIPITATION_TOTAL,
        WeatherField.PRECIPITATION_MAX_1H,
        WeatherField.TEMPERATURE_MAX,
        WeatherField.TEMPERATURE_AVERAGE,
        WeatherField.TEMPERATURE_MIN,
        WeatherField.HUMIDITY_AVERAGE,
        WeatherField.HUMIDITY_MINIMUM,
    }
)
_WEATHER_PRECIPITATION_FIELDS = frozenset(
    {WeatherField.PRECIPITATION_TOTAL, WeatherField.PRECIPITATION_MAX_1H}
)
_METER_DECIMAL_KEYS = frozenset(
    {
        "decimal",
        "decimal_value",
        "max_value",
        "maximum",
        "measured_value",
        "min_value",
        "minimum",
        "raw_value",
        "usage",
        "usage_delta",
        "value",
    }
)
type _JsonValue = str | int | float | bool | None | list[_JsonValue] | dict[str, _JsonValue]


def _is_json_object(value: _JsonValue) -> TypeGuard[dict[str, _JsonValue]]:
    return isinstance(value, dict)


def _is_json_array(value: _JsonValue) -> TypeGuard[list[_JsonValue]]:
    return isinstance(value, list)


def _read_schema_version(connection: sqlite3.Connection) -> int:
    row = connection.execute("PRAGMA user_version").fetchone()
    if row is None or type(row[0]) is not int:
        raise ValueError(f"業務日誌 DB のスキーマ版が不正です: {row}")
    return row[0]


def _parse_utc(value: object, label: str) -> datetime:
    if not isinstance(value, str):
        raise ValueError(f"{label} が不正です。")
    try:
        parsed = datetime.strptime(value, _UTC_FORMAT)
    except ValueError as error:
        raise ValueError(f"{label} が UTC 形式ではありません。") from error
    if parsed.strftime(_UTC_FORMAT) != value:
        raise ValueError(f"{label} が UTC 形式ではありません。")
    return parsed


def _validate_date(value: object, label: str) -> date:
    if not isinstance(value, str):
        raise ValueError(f"{label} が不正です。")
    try:
        parsed = date.fromisoformat(value)
    except ValueError as error:
        raise ValueError(f"{label} が YYYY-MM-DD 形式ではありません。") from error
    if parsed.isoformat() != value:
        raise ValueError(f"{label} が YYYY-MM-DD 形式ではありません。")
    return parsed


def _validate_field_value(input_type: str, value: object, field_id: str) -> None:
    if value is None:
        return
    if not isinstance(value, str):
        raise ValueError(f"日誌欄の値が文字列ではありません: {field_id}")
    if input_type == "time" and _TIME.fullmatch(value) is None:
        raise ValueError(f"日誌の時刻欄が不正です: {field_id}")
    if input_type == "number":
        if _DECIMAL.fullmatch(value) is None:
            raise ValueError(f"日誌の数値欄が plain decimal ではありません: {field_id}")
        if value.startswith("-") and value[1:].replace(".", "").strip("0") == "":
            raise ValueError(f"日誌の数値欄に負のゼロがあります: {field_id}")


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"検針値 JSON に有限でない数値があります: {value}")


def _validate_meter_json_value(value: _JsonValue, key: str | None = None) -> None:
    if isinstance(value, float):
        raise ValueError("検針値 JSON に浮動小数点数があります。")
    if _is_json_object(value):
        for child_key, child_value in value.items():
            _validate_meter_json_value(child_value, child_key)
    elif _is_json_array(value):
        for child_value in value:
            _validate_meter_json_value(child_value)
    elif isinstance(value, str):
        if key in _METER_DECIMAL_KEYS:
            if _DECIMAL.fullmatch(value) is None:
                raise ValueError("検針値 JSON の Decimal が plain decimal ではありません。")
            if value.startswith("-") and value[1:].replace(".", "").strip("0") == "":
                raise ValueError("検針値 JSON の Decimal に負のゼロがあります。")
        if key == "date" or (key is not None and key.endswith("_date")):
            _validate_date(value, "検針値 JSON の日付")
        if key in {"datetime", "timestamp"} or (
            key is not None and (key.endswith("_at") or key.endswith("_datetime"))
        ):
            _parse_utc(value, "検針値 JSON の日時")


def _parse_canonical_meter_value(value_json: object, item_id: str) -> dict[str, _JsonValue]:
    if not isinstance(value_json, str):
        raise ValueError(f"検針値 JSON が文字列ではありません: {item_id}")
    try:
        value: _JsonValue = json.loads(value_json, parse_constant=_reject_json_constant)
    except (json.JSONDecodeError, ValueError) as error:
        raise ValueError(f"検針値 JSON の形式が不正です: {item_id}") from error
    if not _is_json_object(value):
        raise ValueError(f"検針値 JSON がオブジェクトではありません: {item_id}")
    _validate_meter_json_value(value)
    try:
        normalized = json.dumps(
            value,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    except (TypeError, ValueError) as error:
        raise ValueError(f"検針値 JSON を正規化できません: {item_id}") from error
    if normalized != value_json:
        raise ValueError(f"検針値 JSON が正規化形式ではありません: {item_id}")
    return value


def _parse_canonical_weather_value(
    value_json: object, item_id: str, source: str
) -> dict[str, _JsonValue]:
    if not isinstance(value_json, str):
        raise ValueError(f"天気値 JSON が文字列ではありません: {item_id}")
    try:
        value: _JsonValue = json.loads(value_json, parse_constant=_reject_json_constant)
    except (json.JSONDecodeError, ValueError) as error:
        raise ValueError(f"天気値 JSON の形式が不正です: {item_id}") from error
    if (
        not _is_json_object(value)
        or set(value) != {"status", "value", "quality", "raw"}
        or not isinstance(value["status"], str)
        or not isinstance(value["raw"], str)
    ):
        raise ValueError(f"天気値 JSON の項目が不正です: {item_id}")

    try:
        field = WeatherField(item_id)
        status = WeatherValueStatus(value["status"])
    except ValueError as error:
        raise ValueError(f"天気値 JSON の識別子または status が不正です: {item_id}") from error
    quality_value = value["quality"]
    try:
        quality = None if quality_value is None else WeatherQuality(quality_value)
    except (TypeError, ValueError) as error:
        raise ValueError(f"天気値 JSON の quality が不正です: {item_id}") from error
    field_value = value["value"]
    raw = value["raw"]

    if status is WeatherValueStatus.VALUE:
        if not isinstance(field_value, str) or not field_value:
            raise ValueError(f"天気値 JSON の value が不正です: {item_id}")
        if field in _WEATHER_NUMERIC_FIELDS:
            if _DECIMAL.fullmatch(field_value) is None:
                raise ValueError(
                    f"天気値 JSON の Decimal が plain decimal ではありません: {item_id}"
                )
            if field_value.startswith("-") and field_value[1:].replace(".", "").strip("0") == "":
                raise ValueError(f"天気値 JSON の Decimal に負のゼロがあります: {item_id}")
            if field in _WEATHER_PRECIPITATION_FIELDS and Decimal(field_value) < 0:
                raise ValueError(f"天気値 JSON の降水量が負数です: {item_id}")
        elif not field_value.strip() or any(ord(char) < 32 for char in field_value):
            raise ValueError(f"天気値 JSON の天気概況が不正です: {item_id}")
    elif field_value is not None:
        raise ValueError(f"天気値 JSON の status と value が一致しません: {item_id}")

    if status is WeatherValueStatus.SYMBOL_ONLY:
        if quality is None or raw.strip() not in {"×", "///", "#", "--"}:
            raise ValueError(f"天気値 JSON の品質記号が不正です: {item_id}")
    elif (
        status
        in {
            WeatherValueStatus.BLANK,
            WeatherValueStatus.NOT_OBSERVED,
            WeatherValueStatus.UNRECOGNIZED,
        }
        and quality is not None
    ):
        raise ValueError(f"天気値 JSON の status と quality が一致しません: {item_id}")

    if source == "manual":
        if status is not WeatherValueStatus.VALUE or quality is not None:
            raise ValueError(f"手入力天気 JSON の出所が不正です: {item_id}")
    elif status is WeatherValueStatus.NOT_OBSERVED and raw:
        raise ValueError(f"未観測天気 JSON の raw が不正です: {item_id}")
    elif source == "fetched" and status is not WeatherValueStatus.NOT_OBSERVED:
        parsed: JmaWeatherValue = normalize_weather_value(raw, field)
        if (parsed.status, parsed.value, parsed.quality) != (status, field_value, quality):
            raise ValueError(f"天気値 JSON の再正規化結果が一致しません: {item_id}")

    normalized = json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    if normalized != value_json:
        raise ValueError(f"天気値 JSON が正規化形式ではありません: {item_id}")
    return value


def _parse_canonical_shift_value(value_json: object, journal_id: str) -> dict[str, _JsonValue]:
    if not isinstance(value_json, str):
        raise ValueError(f"シフト写し JSON が文字列ではありません: {journal_id}")
    try:
        value: _JsonValue = json.loads(value_json, parse_constant=_reject_json_constant)
    except (json.JSONDecodeError, ValueError) as error:
        raise ValueError(f"シフト写し JSON の形式が不正です: {journal_id}") from error
    if (
        not _is_json_object(value)
        or set(value) != {"format_version", "business_date", "status", "shift_types"}
        or type(value["format_version"]) is not int
        or value["format_version"] != 1
        or not isinstance(value["business_date"], str)
        or not isinstance(value["status"], str)
        or value["status"] not in {"confirmed", "unconfirmed"}
        or not _is_json_array(value["shift_types"])
    ):
        raise ValueError(f"シフト写し JSON の項目が不正です: {journal_id}")
    _validate_date(value["business_date"], "シフト写しの業務日")
    previous_order: tuple[int, str] | None = None
    shift_type_ids: set[str] = set()
    for shift_type in value["shift_types"]:
        if (
            not _is_json_object(shift_type)
            or set(shift_type) != {"shift_type_id", "name", "display_order", "staff"}
            or not isinstance(shift_type["shift_type_id"], str)
            or not isinstance(shift_type["name"], str)
            or not shift_type["name"].strip()
            or type(shift_type["display_order"]) is not int
            or shift_type["display_order"] < 0
            or not _is_json_array(shift_type["staff"])
            or not shift_type["staff"]
        ):
            raise ValueError(f"シフト写しの勤務種類が不正です: {journal_id}")
        shift_type_id = shift_type["shift_type_id"]
        try:
            if str(uuid.UUID(shift_type_id)) != shift_type_id:
                raise ValueError
        except ValueError as error:
            raise ValueError(f"シフト写しの勤務種類 ID が不正です: {journal_id}") from error
        if shift_type_id in shift_type_ids:
            raise ValueError(f"シフト写しの勤務種類が重複しています: {journal_id}")
        shift_type_ids.add(shift_type_id)
        order = (shift_type["display_order"], shift_type_id)
        if previous_order is not None and order < previous_order:
            raise ValueError(f"シフト写しの勤務種類順が不正です: {journal_id}")
        previous_order = order
        for staff in shift_type["staff"]:
            if (
                not _is_json_object(staff)
                or set(staff) != {"staff_id", "name"}
                or not isinstance(staff["staff_id"], str)
                or not isinstance(staff["name"], str)
                or not staff["name"].strip()
            ):
                raise ValueError(f"シフト写しの勤務者が不正です: {journal_id}")
            try:
                if str(uuid.UUID(staff["staff_id"])) != staff["staff_id"]:
                    raise ValueError
            except ValueError as error:
                raise ValueError(f"シフト写しの勤務者 ID が不正です: {journal_id}") from error

    try:
        normalize_shift_value_json(value_json)
    except WorkLogError as error:
        raise ValueError(f"シフト写し JSON を正規化できません: {journal_id}") from error
    return value


def _validate_shift_confirmed_at(value: object, journal_id: str) -> None:
    if not isinstance(value, str) or not value.endswith("Z"):
        raise ValueError(f"シフトの確定日時が UTC 形式ではありません: {journal_id}")
    try:
        parsed = datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError as error:
        raise ValueError(f"シフトの確定日時が UTC 形式ではありません: {journal_id}") from error
    if parsed.utcoffset() != timedelta(0):
        raise ValueError(f"シフトの確定日時が UTC 形式ではありません: {journal_id}")


def _validate_meter_tables(connection: sqlite3.Connection) -> None:
    valid_value_kinds = {
        "period_total",
        "daily_usage",
        "day_readings",
        "period_max",
        "period_min",
    }
    valid_target_types = {"definition", "formula"}

    for row in connection.execute(
        "SELECT client_id, source_series_id, measurement_definition_id, created_at "
        "FROM client_meter_permissions"
    ):
        if not all(isinstance(value, str) and value for value in row[:3]):
            raise ValueError("検針の提出許可に空の識別子があります。")
        _parse_utc(row[3], "検針の提出許可の登録日時")

    for row in connection.execute(
        "SELECT item_id, client_id, source_series_id, target_type, target_id, value_kind, "
        "show_on_reading_days_only, label, display_order FROM client_meter_items"
    ):
        item_id = str(row[0])
        if (
            not all(isinstance(value, str) and value for value in (row[0], row[1], row[2], row[4]))
            or row[3] not in valid_target_types
            or row[5] not in valid_value_kinds
            or (row[3] == "formula" and row[5] not in {"period_total", "daily_usage"})
            or type(row[6]) is not int
            or row[6] not in (0, 1)
            or not isinstance(row[7], str)
            or not row[7].strip()
            or type(row[8]) is not int
            or row[8] < 0
        ):
            raise ValueError(f"検針の記載項目が不正です: {item_id}")

    item_orders: dict[str, list[int]] = {}
    items: set[str] = set()
    item_rows = connection.execute(
        "SELECT journal_meter_item_id, journal_id, client_meter_item_id, value_kind, target_type, "
        "target_id, purpose, show_on_reading_days_only, source_application, source_series_id, "
        "source_schema_version, source_api_version, period_start_date, period_end_date, "
        "retrieved_at, value_json, comparison_hash, display_order, label "
        "FROM journal_meter_items"
    )
    for row in item_rows:
        item_id = str(row[0])
        if (
            not all(
                isinstance(value, str) and value
                for value in (row[0], row[1], row[2], row[5], row[9])
            )
            or row[3] not in valid_value_kinds
            or row[4] not in valid_target_types
            or (row[4] == "formula" and row[3] not in {"period_total", "daily_usage"})
            or row[6] not in {"operational", "billing", "audit"}
            or type(row[7]) is not int
            or row[7] not in (0, 1)
            or row[8] != "meter-reading"
            or type(row[10]) is not int
            or row[10] < 1
            or type(row[11]) is not int
            or row[11] < 1
            or type(row[17]) is not int
            or row[17] < 0
            or not isinstance(row[18], str)
            or not row[18].strip()
        ):
            raise ValueError(f"検針データの写しが不正です: {item_id}")
        period_start = _validate_date(row[12], "検針データの期間開始日")
        period_end = _validate_date(row[13], "検針データの期間終了日")
        if period_start >= period_end:
            raise ValueError(f"検針データの期間が不正です: {item_id}")
        _parse_utc(row[14], "検針データの取得日時")
        value = _parse_canonical_meter_value(row[15], item_id)
        validate_meter_value(value, str(row[3]))
        if not isinstance(row[16], str) or _METER_HASH.fullmatch(row[16]) is None:
            raise ValueError(f"検針データの比較用ハッシュが不正です: {item_id}")
        items.add(item_id)
        item_orders.setdefault(str(row[1]), []).append(row[17])
        sources = [
            {
                "measurement_definition_id": str(source[0]),
                "formula_effective_from_date": source[1],
            }
            for source in connection.execute(
                "SELECT measurement_definition_id, formula_effective_from_date "
                "FROM journal_meter_item_sources WHERE journal_meter_item_id = ?",
                (item_id,),
            )
        ]
        if not sources:
            raise ValueError(f"検針データの使用元測定定義がありません: {item_id}")
        for source in sources:
            if not source["measurement_definition_id"]:
                raise ValueError(f"検針データの使用元測定定義が不正です: {item_id}")
            effective_date = source["formula_effective_from_date"]
            if effective_date is not None:
                _validate_date(effective_date, "集計式の適用開始日")
        if calculate_meter_comparison_hash(value, sources) != row[16]:
            raise ValueError(f"検針データの比較用ハッシュが一致しません: {item_id}")
    for journal_id, orders in item_orders.items():
        if sorted(orders) != list(range(len(orders))):
            raise ValueError(f"検針データの表示順が連続していません: {journal_id}")

    reviews_by_item: dict[str, list[int]] = {}
    for row in connection.execute(
        "SELECT journal_meter_item_id, review_number, selection, comparison_state, "
        "reviewed_latest_hash, staff_id, staff_name, reviewed_at "
        "FROM journal_meter_item_reviews"
    ):
        item_id = str(row[0])
        if (
            item_id not in items
            or type(row[1]) is not int
            or row[1] < 1
            or row[2] not in {"kept", "updated"}
            or not isinstance(row[3], str)
            or not row[3]
            or (
                row[4] is not None
                and (not isinstance(row[4], str) or _METER_HASH.fullmatch(row[4]) is None)
            )
            or not isinstance(row[5], str)
            or not row[5]
            or not isinstance(row[6], str)
            or not row[6].strip()
        ):
            raise ValueError(f"検針データの確認記録が不正です: {item_id}")
        _parse_utc(row[7], "検針データの確認日時")
        reviews_by_item.setdefault(item_id, []).append(row[1])
    for item_id, review_numbers in reviews_by_item.items():
        if sorted(review_numbers) != list(range(1, len(review_numbers) + 1)):
            raise ValueError(f"検針データの確認記録番号が連続していません: {item_id}")


def _validate_weather_tables(connection: sqlite3.Connection, version: int) -> None:
    settings = connection.execute(
        "SELECT singleton, available_time FROM weather_settings"
    ).fetchall()
    if (
        len(settings) != 1
        or settings[0][0] != 1
        or not isinstance(settings[0][1], str)
        or _WEATHER_TIME.fullmatch(settings[0][1]) is None
    ):
        raise ValueError("天気の設定 singleton または取得可能時刻が不正です。")

    station_columns = (
        "station_id, station_kind, prec_no, block_no, jma_station_name, display_name, "
        "observes_weather_day, observes_weather_night, observes_temperature_max, "
        "observes_temperature_min, observes_humidity_average, observes_humidity_minimum"
    )
    if version >= 5:
        station_columns += (
            ", observes_precipitation_total, observes_precipitation_max_1h, "
            "observes_temperature_average"
        )
    station_columns += ", confirmed_at, is_active, created_at"
    flag_end = 15 if version >= 5 else 12
    active_index = flag_end + 1
    created_index = flag_end + 2
    stations: dict[str, tuple[str, str, str]] = {}
    for row in connection.execute(f"SELECT {station_columns} FROM weather_stations"):
        station_id = row[0]
        try:
            if not isinstance(station_id, str) or str(uuid.UUID(station_id)) != station_id:
                raise ValueError
        except ValueError as error:
            raise ValueError("観測地点 ID が UUID ではありません。") from error
        if (
            row[1] not in {"s1", "a1"}
            or not isinstance(row[2], str)
            or re.fullmatch(r"[0-9]{2}", row[2]) is None
            or not isinstance(row[3], str)
            or re.fullmatch(r"[0-9]{4,5}", row[3]) is None
            or not isinstance(row[4], str)
            or not row[4].strip()
            or not isinstance(row[5], str)
            or not row[5].strip()
            or any(type(flag) is not int or flag not in (0, 1) for flag in row[6:flag_end])
            or (row[1] == "a1" and (row[6] != 0 or row[7] != 0))
            or type(row[active_index]) is not int
            or row[active_index] not in (0, 1)
        ):
            raise ValueError(f"観測地点の登録内容が不正です: {station_id}")
        _parse_utc(row[flag_end], "観測地点の確認日時")
        _parse_utc(row[created_index], "観測地点の作成日時")
        stations[station_id] = (str(row[1]), str(row[2]), str(row[3]))

    for row in connection.execute(
        "SELECT client_id, summary_station_id, measurement_station_id, updated_at "
        "FROM client_weather_stations"
    ):
        _parse_utc(row[3], "クライアント天気地点の更新日時")
        if row[1] is not None:
            station = stations.get(str(row[1]))
            if station is None or station[0] != "s1":
                raise ValueError(f"天気概況の地点割当が不正です: {row[0]}")
        if row[2] is not None and str(row[2]) not in stations:
            raise ValueError(f"気温・湿度・降水量の地点割当が不正です: {row[0]}")

    journals = {
        str(row[0]): str(row[1])
        for row in connection.execute("SELECT journal_id, business_date FROM journals")
    }
    item_keys: set[tuple[str, str]] = set()
    for row in connection.execute(
        "SELECT journal_id, item_id, source, value_json, station_id, station_kind, prec_no, "
        "block_no, jma_station_name, observed_date, retrieved_at, comparison_hash "
        "FROM journal_weather_items"
    ):
        journal_id, item_id, source = str(row[0]), str(row[1]), str(row[2])
        if journal_id not in journals or item_id not in {item.value for item in WeatherField}:
            raise ValueError(f"日誌の天気項目識別子が不正です: {journal_id}/{item_id}")
        if source not in {"fetched", "manual"}:
            raise ValueError(f"日誌の天気項目の出所が不正です: {journal_id}/{item_id}")
        value = _parse_canonical_weather_value(row[3], item_id, source)
        item_keys.add((journal_id, item_id))

        if source == "manual":
            if any(value is not None for value in row[4:]):
                raise ValueError(f"手入力天気に取得情報があります: {journal_id}/{item_id}")
            continue

        station_id = str(row[4])
        station = stations.get(station_id)
        identity = (row[5], row[6], row[7])
        is_summary = item_id in {
            WeatherField.WEATHER_DAY.value,
            WeatherField.WEATHER_NIGHT.value,
        }
        if (
            station is None
            or identity != station
            or not isinstance(row[8], str)
            or not row[8].strip()
            or row[9] != journals[journal_id]
            or (is_summary and row[5] != "s1")
            or not isinstance(row[11], str)
            or _WEATHER_HASH.fullmatch(row[11]) is None
        ):
            raise ValueError(f"取得天気の地点写しまたは対象日が不正です: {journal_id}/{item_id}")
        _parse_utc(row[10], "天気の取得日時")
        if (
            calculate_weather_comparison_hash(str(row[5]), str(row[6]), str(row[7]), item_id, value)
            != row[11]
        ):
            raise ValueError(f"天気の比較用ハッシュが一致しません: {journal_id}/{item_id}")

    review_numbers: dict[tuple[str, str], list[int]] = {}
    for row in connection.execute(
        "SELECT journal_id, item_id, review_number, selection, comparison_state, "
        "reviewed_snapshot_hash, reviewed_latest_hash, staff_id, staff_name, reviewed_at "
        "FROM journal_weather_item_reviews"
    ):
        key = (str(row[0]), str(row[1]))
        if (
            key not in item_keys
            or type(row[2]) is not int
            or row[2] < 1
            or row[3] not in {"kept", "updated"}
            or row[4] not in {"match", "changed"}
            or (row[3] == "updated" and row[4] != "changed")
            or not isinstance(row[5], str)
            or _WEATHER_HASH.fullmatch(row[5]) is None
            or not isinstance(row[6], str)
            or _WEATHER_HASH.fullmatch(row[6]) is None
            or not isinstance(row[7], str)
            or not row[7]
            or not isinstance(row[8], str)
            or not row[8].strip()
        ):
            raise ValueError(f"天気の確認記録が不正です: {key[0]}/{key[1]}")
        _parse_utc(row[9], "天気の確認日時")
        review_numbers.setdefault(key, []).append(row[2])
    for key, numbers in review_numbers.items():
        if sorted(numbers) != list(range(1, len(numbers) + 1)):
            raise ValueError(f"天気の確認記録番号が連続していません: {key[0]}/{key[1]}")

    for row in connection.execute(
        "SELECT journal_id, station_role, result, reason_code, attempted_at "
        "FROM journal_weather_fetch_attempts"
    ):
        if (
            row[0] not in journals
            or row[1] not in {"summary", "measurement"}
            or row[2] not in {"pending_unpublished", "failed"}
            or not isinstance(row[3], str)
            or _WEATHER_REASON.fullmatch(row[3]) is None
        ):
            raise ValueError(f"天気の取得試行結果が不正です: {row[0]}/{row[1]}")
        _parse_utc(row[4], "天気の取得試行日時")


def _validate_photos(connection: sqlite3.Connection) -> None:
    incident_id: str | None = None
    expected_order = 0
    for row in connection.execute(
        "SELECT photo_id, incident_id, image_data, image_format, width, height, byte_count, "
        "sha256, captured_at, display_order FROM incident_photos "
        "ORDER BY incident_id, display_order"
    ):
        photo_id = str(row[0])
        current_incident_id = str(row[1])
        if current_incident_id != incident_id:
            incident_id = current_incident_id
            expected_order = 0
        if type(row[9]) is not int or row[9] != expected_order:
            raise ValueError(f"写真の表示順が連続していません: {photo_id}")
        expected_order += 1

        image_data = row[2]
        if not isinstance(image_data, bytes):
            raise ValueError(f"写真の画像データが不正です: {photo_id}")
        if type(row[6]) is not int or row[6] != len(image_data):
            raise ValueError(f"写真のバイト数が一致しません: {photo_id}")
        if (
            not isinstance(row[7], str)
            or _PHOTO_SHA256.fullmatch(row[7]) is None
            or hashlib.sha256(image_data).hexdigest() != row[7]
        ):
            raise ValueError(f"写真の SHA-256 が一致しません: {photo_id}")
        if row[3] != "jpeg":
            raise ValueError(f"写真の形式が不正です: {photo_id}")
        if type(row[4]) is not int or type(row[5]) is not int:
            raise ValueError(f"写真の寸法が不正です: {photo_id}")
        if row[4] <= 0 or row[5] <= 0 or max(row[4], row[5]) > 1600:
            raise ValueError(f"写真の寸法が上限を超えているか不正です: {photo_id}")
        if row[8] is not None:
            _parse_utc(row[8], f"写真の撮影日時 ({photo_id})")

        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", Image.DecompressionBombWarning)
                with Image.open(io.BytesIO(image_data)) as image:
                    if image.format != "JPEG":
                        raise ValueError(f"写真の実データが JPEG ではありません: {photo_id}")
                    if image.size != (row[4], row[5]):
                        raise ValueError(f"写真の寸法が実データと一致しません: {photo_id}")
                    image.load()
        except (Image.DecompressionBombError, Image.DecompressionBombWarning) as error:
            raise ValueError(f"写真の画素数が上限を超えています: {photo_id}") from error
        except (OSError, SyntaxError) as error:
            raise ValueError(f"写真の JPEG を読み込めません: {photo_id}") from error


def _validate_rows(connection: sqlite3.Connection, version: int) -> None:
    journals = {
        str(row[0]): row
        for row in connection.execute(
            "SELECT journal_id, business_date, revision, content_hash, content_hash_version "
            "FROM journals"
        )
    }
    for journal_id, row in journals.items():
        _validate_date(row[1], "日誌の業務日")
        if not is_content_hash(row[3]) or row[4] != 1:
            raise ValueError(f"日誌の内容ハッシュが不正です: {journal_id}")
        revisions = connection.execute(
            "SELECT revision, content_hash, content_hash_version FROM journal_revisions "
            "WHERE journal_id = ? ORDER BY revision",
            (journal_id,),
        ).fetchall()
        if [item[0] for item in revisions] != list(range(1, int(row[2]) + 1)):
            raise ValueError(f"日誌の版履歴が連続していません: {journal_id}")
        if not revisions or (revisions[-1][1], revisions[-1][2]) != (row[3], row[4]):
            raise ValueError(f"日誌の最新版と履歴が一致しません: {journal_id}")
        for revision in revisions:
            if not is_content_hash(revision[1]) or revision[2] != 1:
                raise ValueError(f"日誌の版履歴ハッシュが不正です: {journal_id}")

    for row in connection.execute(
        "SELECT journal_id, field_id, input_type, value FROM journal_fields"
    ):
        _validate_field_value(str(row[2]), row[3], str(row[1]))

    for row in connection.execute("SELECT incident_id, starts_at, ends_at FROM incidents"):
        start = _parse_utc(row[1], "個別対応事項の開始日時")
        end = _parse_utc(row[2], "個別対応事項の終了日時")
        if start >= end or end - start > timedelta(days=31):
            raise ValueError(f"個別対応事項の期間が不正です: {row[0]}")
        if (
            connection.execute(
                "SELECT 1 FROM incident_staff WHERE incident_id = ? LIMIT 1", (row[0],)
            ).fetchone()
            is None
        ):
            raise ValueError(f"個別対応事項の担当者がありません: {row[0]}")

    for row in connection.execute(
        "SELECT note_id, due_date, state, content_version FROM handover_notes"
    ):
        if row[1] is not None:
            _validate_date(row[1], "申し送り期限")
        if (
            connection.execute(
                "SELECT 1 FROM handover_note_reads "
                "WHERE note_id = ? AND read_content_version > ? LIMIT 1",
                (row[0], row[3]),
            ).fetchone()
            is not None
        ):
            raise ValueError(f"申し送りの既読版が不正です: {row[0]}")
        history = connection.execute(
            "SELECT revision FROM handover_note_history WHERE note_id = ? ORDER BY revision",
            (row[0],),
        ).fetchall()
        if not history or [item[0] for item in history] != list(range(1, len(history) + 1)):
            raise ValueError(f"申し送りの変更履歴が連続していません: {row[0]}")

    _validate_photos(connection)
    if version >= 2:
        _validate_meter_tables(connection)
    if version >= 3:
        _validate_weather_tables(connection, version)
    if version >= 6:
        _validate_export_tables(connection)
    if version >= 7:
        _validate_mail_tables(connection)
    if version >= 8:
        _validate_shift_tables(connection)


def _validate_mail_tables(connection: sqlite3.Connection) -> None:
    for recipient_id, address, name, created_at, updated_at in connection.execute(
        "SELECT recipient_id, address, display_name, created_at, updated_at "
        "FROM client_mail_recipients"
    ):
        try:
            validate_address(address)
            validate_display_name(name)
            _parse_utc(created_at, "宛先の作成日時")
            _parse_utc(updated_at, "宛先の更新日時")
        except (TypeError, ValueError) as error:
            raise ValueError(f"宛先が不正です: {recipient_id}") from error

    for client_id, subject, body, updated_at in connection.execute(
        "SELECT client_id, subject_template, body_template, updated_at FROM client_mail_templates"
    ):
        try:
            normalized_subject, _ = normalize_template(subject, subject=True)
            normalized_body, _ = normalize_template(body, subject=False)
            if normalized_subject != subject or normalized_body != body:
                raise ValueError("テンプレートが正規化されていません。")
            _parse_utc(updated_at, "テンプレートの更新日時")
        except (TypeError, ValueError) as error:
            raise ValueError(f"メールテンプレートが不正です: {client_id}") from error

    for row in connection.execute(
        "SELECT d.dispatch_id, d.sender_address, d.subject, d.body, d.created_at, "
        "d.launch_requested_at, d.confirmed_at, d.files_deleted_at, "
        "d.client_id, d.revision, d.content_hash, d.pdf_sha256, d.pdf_byte_count, "
        "d.attachment_name, e.client_id, e.export_type, e.sha256, e.byte_count, e.file_name, "
        "i.revision, i.content_hash "
        "FROM mail_dispatches d JOIN journal_exports e ON e.export_id = d.export_id "
        "JOIN journal_export_entries i ON i.export_id = d.export_id AND i.journal_id = d.journal_id"
    ):
        (
            dispatch_id,
            sender,
            subject,
            body,
            created,
            requested,
            confirmed,
            deleted,
            client_id,
            revision,
            content_hash,
            pdf_hash,
            pdf_size,
            name,
            export_client,
            export_type,
            export_hash,
            export_size,
            export_name,
            entry_revision,
            entry_hash,
        ) = row
        try:
            validate_address(sender)
            validate_message(subject, body)
            _parse_utc(created, "送付記録の作成日時")
            for value in (requested, confirmed, deleted):
                if value is not None:
                    _parse_utc(value, "送付記録の日時")
            if (
                client_id != export_client
                or export_type != "daily_pdf"
                or (revision, content_hash) != (entry_revision, entry_hash)
                or (pdf_hash, pdf_size, name) != (export_hash, export_size, export_name)
            ):
                raise ValueError("出力履歴との内容が一致しません。")
            if (
                connection.execute(
                    "SELECT 1 FROM mail_dispatch_recipients "
                    "WHERE dispatch_id = ? AND recipient_type = 'to' LIMIT 1",
                    (dispatch_id,),
                ).fetchone()
                is None
            ):
                raise ValueError("To 宛先がありません。")
        except (TypeError, ValueError) as error:
            raise ValueError(f"メール送付記録が不正です: {dispatch_id}") from error

    for dispatch_id, address, name, master_address in connection.execute(
        "SELECT d.dispatch_id, d.address, d.display_name, r.address "
        "FROM mail_dispatch_recipients d "
        "JOIN client_mail_recipients r ON r.recipient_id = d.recipient_id"
    ):
        try:
            validate_address(address)
            validate_display_name(name)
            if address != master_address:
                raise ValueError("宛先アドレスが一致しません。")
        except (TypeError, ValueError) as error:
            raise ValueError(f"送付記録の宛先が不正です: {dispatch_id}") from error


def _validate_shift_tables(connection: sqlite3.Connection) -> None:
    for client_id, updated_at in connection.execute(
        "SELECT client_id, updated_at FROM client_shift_settings"
    ):
        try:
            uuid_value = str(uuid.UUID(client_id))
            _parse_utc(updated_at, "シフト設定の更新日時")
        except (AttributeError, TypeError, ValueError) as error:
            raise ValueError(f"シフト設定が不正です: {client_id}") from error
        if uuid_value != client_id:
            raise ValueError(f"シフト設定のクライアント ID が不正です: {client_id}")

    journal_dates = {
        str(journal_id): str(business_date)
        for journal_id, business_date in connection.execute(
            "SELECT journal_id, business_date FROM journals"
        )
    }
    for row in connection.execute(
        "SELECT journal_id, source_application, source_schema_version, source_api_version, "
        "status, target_month, shift_month_id, version, confirmed_at, unconfirmed_reason, "
        "value_json, daily_content_hash, retrieved_at FROM journal_shift_snapshots"
    ):
        (
            journal_id,
            source_application,
            source_schema_version,
            source_api_version,
            status,
            target_month,
            shift_month_id,
            version,
            confirmed_at,
            unconfirmed_reason,
            value_json,
            daily_content_hash,
            retrieved_at,
        ) = row
        journal_id = str(journal_id)
        if (
            source_application != "shift"
            or type(source_schema_version) is not int
            or source_schema_version < 1
            or type(source_api_version) is not int
            or source_api_version < 1
            or status not in {"confirmed", "unconfirmed"}
        ):
            raise ValueError(f"シフト写しの取得元情報が不正です: {journal_id}")
        try:
            target_month_date = date.fromisoformat(f"{target_month}-01")
            journal_date = _validate_date(journal_dates.get(journal_id), "シフト写しの業務日")
        except (TypeError, ValueError) as error:
            raise ValueError(f"シフト写しの対象月が不正です: {journal_id}") from error
        if target_month_date.strftime(
            "%Y-%m"
        ) != target_month or target_month != journal_date.strftime("%Y-%m"):
            raise ValueError(f"シフト写しの対象月が日誌と一致しません: {journal_id}")

        value = _parse_canonical_shift_value(value_json, journal_id)
        if value["business_date"] != journal_date.isoformat() or value["status"] != status:
            raise ValueError(f"シフト写しの内容と属性が一致しません: {journal_id}")
        if status == "unconfirmed" and value["shift_types"]:
            raise ValueError(f"未確定のシフト写しに勤務者が含まれています: {journal_id}")
        if (
            not isinstance(daily_content_hash, str)
            or _PHOTO_SHA256.fullmatch(daily_content_hash) is None
            or hashlib.sha256(value_json.encode("utf-8")).hexdigest() != daily_content_hash
        ):
            raise ValueError(f"シフト写しの日別内容ハッシュが不正です: {journal_id}")
        _parse_utc(retrieved_at, "シフト写しの取得日時")

        if status == "confirmed":
            if (
                not isinstance(shift_month_id, str)
                or type(version) is not int
                or version < 1
                or unconfirmed_reason is not None
            ):
                raise ValueError(f"確定シフト写しの属性が不正です: {journal_id}")
            try:
                if str(uuid.UUID(shift_month_id)) != shift_month_id:
                    raise ValueError
            except ValueError as error:
                raise ValueError(f"確定シフト写しの月 ID が不正です: {journal_id}") from error
            _validate_shift_confirmed_at(confirmed_at, journal_id)
        elif (
            version is not None
            or confirmed_at is not None
            or unconfirmed_reason not in {"no_month", "preparing", "drafting"}
            or (unconfirmed_reason == "no_month" and shift_month_id is not None)
            or (unconfirmed_reason in {"preparing", "drafting"} and shift_month_id is None)
        ):
            raise ValueError(f"未確定シフト写しの属性が不正です: {journal_id}")
        elif shift_month_id is not None:
            try:
                if str(uuid.UUID(shift_month_id)) != shift_month_id:
                    raise ValueError
            except ValueError as error:
                raise ValueError(f"未確定シフト写しの月 ID が不正です: {journal_id}") from error

    review_numbers: dict[str, list[int]] = {}
    for row in connection.execute(
        "SELECT journal_id, review_number, selection, comparison_state, "
        "reviewed_snapshot_hash, reviewed_latest_hash, staff_id, staff_name, reviewed_at "
        "FROM journal_shift_reviews"
    ):
        (
            journal_id,
            review_number,
            selection,
            comparison_state,
            snapshot_hash,
            latest_hash,
            staff_id,
            staff_name,
            reviewed_at,
        ) = row
        journal_id = str(journal_id)
        if (
            type(review_number) is not int
            or review_number < 1
            or selection not in {"kept", "updated"}
            or comparison_state not in {"match", "changed"}
            or not isinstance(snapshot_hash, str)
            or _PHOTO_SHA256.fullmatch(snapshot_hash) is None
            or not isinstance(latest_hash, str)
            or _PHOTO_SHA256.fullmatch(latest_hash) is None
            or (comparison_state == "match") != (snapshot_hash == latest_hash)
            or not isinstance(staff_name, str)
            or not staff_name.strip()
        ):
            raise ValueError(f"シフト確認記録が不正です: {journal_id}")
        try:
            if str(uuid.UUID(staff_id)) != staff_id:
                raise ValueError
            _parse_utc(reviewed_at, "シフト確認日時")
        except (AttributeError, TypeError, ValueError) as error:
            raise ValueError(f"シフト確認記録が不正です: {journal_id}") from error
        review_numbers.setdefault(journal_id, []).append(review_number)

    for journal_id, numbers in review_numbers.items():
        if sorted(numbers) != list(range(1, len(numbers) + 1)):
            raise ValueError(f"シフト確認記録番号が連続していません: {journal_id}")

    for journal_id, recorded_at in connection.execute(
        "SELECT journal_id, recorded_at FROM journal_shift_auto_import_opt_outs"
    ):
        try:
            _parse_utc(recorded_at, "シフト自動取込停止日時")
        except (TypeError, ValueError) as error:
            raise ValueError(f"シフト自動取込停止記録が不正です: {journal_id}") from error


def _validate_export_tables(connection: sqlite3.Connection) -> None:
    exports: dict[str, tuple[str, str, date, date]] = {}
    for row in connection.execute(
        "SELECT export_id, client_id, export_type, period_start_date, period_end_date, "
        "exported_at, exported_by_staff_id, exported_by_name, file_name, byte_count, "
        "sha256, page_count, warnings_json FROM journal_exports"
    ):
        (
            export_id,
            client_id,
            export_type,
            start_text,
            end_text,
            exported_at,
            staff_id,
            staff_name,
            file_name,
            byte_count,
            digest,
            page_count,
            warnings_json,
        ) = row
        export_id = str(export_id)
        if not isinstance(client_id, str) or not client_id:
            raise ValueError(f"出力履歴のクライアント ID が不正です: {export_id}")
        if export_type not in {"daily_html", "daily_pdf", "monthly_pdf"}:
            raise ValueError(f"出力履歴の種別が不正です: {export_id}")
        start = _validate_date(start_text, "出力履歴の開始日")
        end = _validate_date(end_text, "出力履歴の終了日")
        if start > end:
            raise ValueError(f"出力履歴の期間が逆転しています: {export_id}")
        if export_type in {"daily_html", "daily_pdf"} and start != end:
            raise ValueError(f"日次出力履歴の期間が不正です: {export_id}")
        if export_type == "monthly_pdf" and (
            start.day != 1 or (start.year, start.month) != (end.year, end.month)
        ):
            raise ValueError(f"月次出力履歴の期間が不正です: {export_id}")
        _parse_utc(exported_at, "出力履歴の出力日時")
        if not isinstance(staff_id, str) or not staff_id:
            raise ValueError(f"出力履歴の担当者 ID が不正です: {export_id}")
        if not isinstance(staff_name, str) or not staff_name.strip():
            raise ValueError(f"出力履歴の担当者名が不正です: {export_id}")
        if (
            not isinstance(file_name, str)
            or not file_name
            or "/" in file_name
            or "\\" in file_name
            or any(unicodedata.category(char) == "Cc" for char in file_name)
        ):
            raise ValueError(f"出力履歴のファイル名が不正です: {export_id}")
        if type(byte_count) is not int or byte_count <= 0:
            raise ValueError(f"出力履歴のバイト数が不正です: {export_id}")
        if not isinstance(digest, str) or _PHOTO_SHA256.fullmatch(digest) is None:
            raise ValueError(f"出力履歴の SHA-256 が不正です: {export_id}")
        is_pdf = export_type in {"daily_pdf", "monthly_pdf"}
        if is_pdf:
            if type(page_count) is not int or page_count < 1:
                raise ValueError(f"PDF 出力履歴のページ数が不正です: {export_id}")
        elif page_count is not None:
            raise ValueError(f"HTML 出力履歴のページ数が不正です: {export_id}")
        if not isinstance(warnings_json, str):
            raise ValueError(f"出力履歴の警告 JSON が不正です: {export_id}")
        try:
            warning_values = json.loads(warnings_json, parse_constant=_reject_json_constant)
            normalized_warnings = json.dumps(
                warning_values,
                ensure_ascii=False,
                allow_nan=False,
                sort_keys=True,
                separators=(",", ":"),
            )
        except (json.JSONDecodeError, TypeError, ValueError) as error:
            raise ValueError(f"出力履歴の警告 JSON が不正です: {export_id}") from error
        if not isinstance(warning_values, list) or normalized_warnings != warnings_json:
            raise ValueError(f"出力履歴の警告 JSON が正規化されていません: {export_id}")
        exports[export_id] = (str(export_type), client_id, start, end)

    entry_counts: dict[str, int] = {}
    entry_keys: set[tuple[str, str]] = set()
    entry_rows = connection.execute(
        "SELECT entries.export_id, entries.journal_id, entries.business_date, "
        "entries.revision, entries.content_hash, journals.client_id, journals.business_date, "
        "revisions.content_hash FROM journal_export_entries AS entries "
        "LEFT JOIN journals ON journals.journal_id = entries.journal_id "
        "LEFT JOIN journal_revisions AS revisions "
        "ON revisions.journal_id = entries.journal_id "
        "AND revisions.revision = entries.revision"
    )
    for row in entry_rows:
        (
            export_id,
            journal_id,
            date_text,
            revision,
            digest,
            client_id,
            journal_date,
            revision_hash,
        ) = row
        export_id = str(export_id)
        journal_id = str(journal_id)
        export = exports.get(export_id)
        if export is None:
            raise ValueError(f"出力履歴項目の親履歴がありません: {export_id}")
        export_type, export_client_id, start, end = export
        business_date = _validate_date(date_text, "出力履歴の日誌業務日")
        if (
            journal_id == ""
            or client_id is None
            or journal_date != date_text
            or revision_hash is None
            or revision_hash != digest
            or not isinstance(digest, str)
            or _PHOTO_SHA256.fullmatch(digest) is None
            or type(revision) is not int
            or revision < 1
        ):
            raise ValueError(f"出力履歴の日誌版または内容ハッシュが不正です: {journal_id}")
        if client_id != export_client_id:
            raise ValueError(f"出力履歴の日誌が別のクライアントです: {journal_id}")
        if not start <= business_date <= end:
            raise ValueError(f"出力履歴の日誌が対象期間外です: {journal_id}")
        if export_type in {"daily_html", "daily_pdf"} and business_date != start:
            raise ValueError(f"日次出力履歴の日付が一致しません: {journal_id}")
        entry_counts[export_id] = entry_counts.get(export_id, 0) + 1
        entry_keys.add((export_id, journal_id))

    for export_id, (export_type, _client_id, _start, _end) in exports.items():
        count = entry_counts.get(export_id, 0)
        if count == 0:
            raise ValueError(f"出力履歴に日誌がありません: {export_id}")
        if export_type in {"daily_html", "daily_pdf"} and count != 1:
            raise ValueError(f"日次出力履歴に複数の日誌があります: {export_id}")

    photo_orders: dict[tuple[str, str, str], list[int]] = {}
    for row in connection.execute(
        "SELECT export_id, journal_id, incident_id, photo_id, display_order, "
        "source_sha256, output_sha256 FROM journal_export_photos"
    ):
        export_id, journal_id, incident_id, photo_id, display_order, source_hash, output_hash = row
        export_id = str(export_id)
        journal_id = str(journal_id)
        if (export_id, journal_id) not in entry_keys:
            raise ValueError(f"出力写真の親履歴項目がありません: {export_id}")
        if (
            not isinstance(incident_id, str)
            or not incident_id
            or not isinstance(photo_id, str)
            or not photo_id
            or type(display_order) is not int
            or display_order < 0
        ):
            raise ValueError(f"出力写真の表示順または ID が不正です: {export_id}")
        if (
            not isinstance(source_hash, str)
            or _PHOTO_SHA256.fullmatch(source_hash) is None
            or not isinstance(output_hash, str)
            or _PHOTO_SHA256.fullmatch(output_hash) is None
        ):
            raise ValueError(f"出力写真の SHA-256 が不正です: {export_id}")
        key = (export_id, journal_id, incident_id)
        photo_orders.setdefault(key, []).append(display_order)

    for (export_id, _journal_id, _incident_id), orders in photo_orders.items():
        if sorted(orders) != list(range(len(orders))):
            raise ValueError(f"出力写真の表示順が連続していません: {export_id}")


def validate_database_version(path: Path, version: int) -> None:
    with closing(connect_readonly(path)) as connection:
        if version not in SCHEMA_SPECS:
            raise ValueError(f"業務日誌 DB のスキーマ版が未対応です: {version}")
        actual_version = _read_schema_version(connection)
        if actual_version != version:
            raise ValueError(
                "業務日誌 DB のスキーマ版が一致しません: "
                f"expected={version}, actual={actual_version}"
            )
        validate_schema_version(connection, version)
        _validate_rows(connection, version)


def validate_database(path: Path) -> None:
    with closing(connect_readonly(path)) as connection:
        version = _read_schema_version(connection)
        if version not in SCHEMA_SPECS:
            raise ValueError(f"業務日誌 DB のスキーマ版が未対応です: {version}")
        validate_schema_version(connection, version)
        _validate_rows(connection, version)


def _common_reference_values(common_path: Path) -> tuple[set[str], set[str], ZoneInfo]:
    uri = f"{common_path.resolve().as_uri()}?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, autocommit=True)) as connection:
        connection.execute("PRAGMA query_only = ON")
        staff_ids = {str(row[0]) for row in connection.execute("SELECT staff_id FROM staff")}
        client_ids = {str(row[0]) for row in connection.execute("SELECT client_id FROM clients")}
        timezone_row = connection.execute(
            "SELECT timezone FROM common_settings WHERE singleton = 1"
        ).fetchone()
    if timezone_row is None:
        raise ValueError("共通 DB の業務タイムゾーンがありません。")
    try:
        timezone = ZoneInfo(str(timezone_row[0]))
    except (ValueError, ZoneInfoNotFoundError) as error:
        raise ValueError("共通 DB の業務タイムゾーンが不正です。") from error
    return staff_ids, client_ids, timezone


def _used_ids(connection: sqlite3.Connection, query: str) -> set[str]:
    return {str(row[0]) for row in connection.execute(query) if row[0] is not None}


def _journal_content(
    connection: sqlite3.Connection, journal_id: str, business_date: date, timezone: ZoneInfo
) -> dict[str, object]:
    schema_version = _read_schema_version(connection)
    start, end = local_date_utc_range(business_date, timezone)
    start_text, end_text = start.strftime(_UTC_FORMAT), end.strftime(_UTC_FORMAT)
    fields = [
        {
            "label": str(row[0]),
            "input_type": str(row[1]),
            "display_order": int(row[2]),
            "value": row[3],
            "note": row[4],
        }
        for row in connection.execute(
            "SELECT label, input_type, display_order, value, note FROM journal_fields "
            "WHERE journal_id = ? ORDER BY display_order",
            (journal_id,),
        )
    ]
    client_row = connection.execute(
        "SELECT client_id FROM journals WHERE journal_id = ?", (journal_id,)
    ).fetchone()
    if client_row is None:
        raise ValueError(f"日誌が見つかりません: {journal_id}")
    incidents: list[dict[str, object]] = []
    for row in connection.execute(
        "SELECT incident_id, starts_at, ends_at, content, created_order FROM incidents "
        "WHERE client_id = ? AND starts_at < ? AND ends_at > ? "
        "ORDER BY starts_at, created_order",
        (client_row[0], end_text, start_text),
    ):
        staff = [
            str(staff_row[0])
            for staff_row in connection.execute(
                "SELECT staff_name FROM incident_staff WHERE incident_id = ? "
                "ORDER BY display_order",
                (row[0],),
            )
        ]
        submitted_photos = [
            {
                "sha256": str(photo_row[0]),
                "description": str(photo_row[1]),
                "display_order": order,
            }
            for order, photo_row in enumerate(
                connection.execute(
                    "SELECT sha256, description FROM incident_photos "
                    "WHERE incident_id = ? AND include_in_submission = 1 "
                    "ORDER BY display_order",
                    (row[0],),
                )
            )
        ]
        incidents.append(
            build_incident_content(str(row[1]), str(row[2]), str(row[3]), staff, submitted_photos)
        )
    meter_items = list_meter_content(connection, journal_id) if schema_version >= 2 else ()
    weather_items = list_weather_content(connection, journal_id) if schema_version >= 3 else ()
    shift_roster: dict[str, _JsonValue] | None = None
    if schema_version >= 9:
        shift_row = connection.execute(
            "SELECT value_json FROM journal_shift_snapshots WHERE journal_id = ?",
            (journal_id,),
        ).fetchone()
        if shift_row is not None:
            shift_roster = _parse_canonical_shift_value(shift_row[0], journal_id)
    return build_journal_content(
        business_date.isoformat(),
        fields,
        incidents,
        meter_items,
        weather_items,
        shift_roster,
    )


def validate_against_common(
    work_log_path: Path, common_path: Path, *, expected_version: int | None = None
) -> None:
    if expected_version is None:
        validate_database(work_log_path)
    else:
        validate_database_version(work_log_path, expected_version)
    staff_ids, client_ids, timezone = _common_reference_values(common_path)
    with closing(connect_readonly(work_log_path)) as connection:
        work_log_version = _read_schema_version(connection)
        client_queries = (
            "SELECT client_id FROM client_template_fields",
            "SELECT client_id FROM journals",
            "SELECT client_id FROM incidents",
        )
        if work_log_version >= 2:
            client_queries += (
                "SELECT client_id FROM client_meter_permissions",
                "SELECT client_id FROM client_meter_items",
            )
        if work_log_version >= 3:
            client_queries += ("SELECT client_id FROM client_weather_stations",)
        if work_log_version >= 4:
            client_queries += ("SELECT client_id FROM client_weather_hidden_items",)
        if work_log_version >= 6:
            client_queries += ("SELECT client_id FROM journal_exports",)
        if work_log_version >= 7:
            client_queries += (
                "SELECT client_id FROM client_mail_recipients",
                "SELECT client_id FROM client_mail_templates",
                "SELECT client_id FROM mail_dispatches",
            )
        if work_log_version >= 8:
            client_queries += ("SELECT client_id FROM client_shift_settings",)
        referenced_clients: set[str] = set()
        for query in client_queries:
            referenced_clients.update(_used_ids(connection, query))
        if missing := referenced_clients - client_ids:
            raise ValueError(
                f"業務日誌が存在しないクライアントを参照しています: {sorted(missing)[0]}"
            )

        staff_queries = (
            "SELECT updated_by_staff_id FROM journals",
            "SELECT saved_by_staff_id FROM journal_revisions",
            "SELECT saved_by_staff_id FROM incidents",
            "SELECT staff_id FROM incident_staff",
            "SELECT created_by_staff_id FROM handover_notes",
            "SELECT completed_by_staff_id FROM handover_notes",
            "SELECT deleted_by_staff_id FROM handover_notes",
            "SELECT changed_by_staff_id FROM handover_note_history",
            "SELECT staff_id FROM handover_note_reads",
        )
        if work_log_version >= 2:
            staff_queries += ("SELECT staff_id FROM journal_meter_item_reviews",)
        if work_log_version >= 3:
            staff_queries += ("SELECT staff_id FROM journal_weather_item_reviews",)
        if work_log_version >= 6:
            staff_queries += ("SELECT exported_by_staff_id FROM journal_exports",)
        if work_log_version >= 7:
            staff_queries += (
                "SELECT updated_by_staff_id FROM client_mail_templates",
                "SELECT dispatched_by_staff_id FROM mail_dispatches",
                "SELECT confirmed_by_staff_id FROM mail_dispatches",
            )
        if work_log_version >= 8:
            staff_queries += ("SELECT staff_id FROM journal_shift_reviews",)
        referenced_staff: set[str] = set()
        for query in staff_queries:
            referenced_staff.update(_used_ids(connection, query))
        if missing := referenced_staff - staff_ids:
            raise ValueError(f"業務日誌が存在しない担当者を参照しています: {sorted(missing)[0]}")

        for journal_id, date_text, content_hash in connection.execute(
            "SELECT journal_id, business_date, content_hash FROM journals"
        ):
            business_date = _validate_date(date_text, "日誌の業務日")
            content = _journal_content(connection, str(journal_id), business_date, timezone)
            if calculate_content_hash(content) != content_hash:
                raise ValueError(f"日誌の内容ハッシュを再計算できません: {journal_id}")
