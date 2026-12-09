from __future__ import annotations

import json
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal
from typing import TypeGuard
from zoneinfo import ZoneInfo

from meter_reading_mini.public_api.contracts import (
    MeterPublicInformation,
    MeterPublicMissingReasonCode,
    MeterPublicReadingStatus,
    MeterPublicReplacementRole,
    MeterPublicValue,
    MeterPublicValueKind,
    MeterPublicValueStatus,
    MeterPublicWarningCode,
)
from work_log_mini.core.content_hash import calculate_meter_comparison_hash
from work_log_mini.core.contracts import JournalMeterSource

_DECIMAL = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?\Z")
METER_VALUE_KIND_LABELS = {
    "period_total": "期間使用量合計",
    "daily_usage": "当日使用量",
    "day_readings": "当日の実測値",
    "period_max": "月初〜対象業務日の最大値",
    "period_min": "月初〜対象業務日の最小値",
}
_VALUE_KEYS = {
    "status",
    "value",
    "unit",
    "decimal_places",
    "missing_reasons",
    "warnings",
    "occurrence_date",
    "occurrence_at",
    "excluded_day_count",
    "day_readings",
}
_READING_KEYS = {
    "reading_session",
    "scheduled_at",
    "status",
    "decimal_value",
    "display_value",
    "replacement_role",
}
_MISSING_LABELS = {
    "MISSING_UNMEASURED": "未検針",
    "MISSING_NON_MEASURED": "実測できず",
    "MISSING_PARTIAL_ITEMS": "構成項目の一部が欠測",
    "MISSING_GAP_BETWEEN_BASELINE": "前回値との間に欠測",
    "MISSING_NO_BASELINE": "前回値なし",
    "MISSING_REPLACEMENT_READING": "交換時の値が欠測",
    "MISSING_ASSIGNMENT_PENDING": "計器の割当待ち",
    "MISSING_PLANNED_READING_NOT_GENERATED": "予定枠未生成",
}
_WARNING_LABELS = {
    "WARN_NEGATIVE": "負の値",
    "WARN_PERIOD_MISMATCH": "集計期間の不一致",
    "WARN_STARTUP_PROCESS_NOT_RUN": "検針アプリの起動時処理が未実行の可能性",
}
_INFORMATION_LABELS = {
    "INFO_CARRYOVER": "繰越",
    "INFO_REPLACEMENT": "メーター交換",
    "INFO_DISABLED_DEFINITION": "無効化された測定定義を含む",
    "INFO_RETROACTIVE_FORMULA": "遡及した集計式",
    "INFO_VERSION_SWITCH": "集計式の版切替",
    "INFO_MULTI_LOCATION": "複数場所を含む",
}
_READING_LABELS = {
    "measured": "実測",
    "skipped": "検針せず",
    "unreachable": "到達不可",
    "meter_fault": "計器故障",
    "replaced": "計器交換",
    "unmeasured": "未検針",
    "auto_closed": "自動締切・未検針",
    "not_generated": "予定枠未生成",
}


def _is_object(value: object) -> TypeGuard[dict[str, object]]:
    return isinstance(value, dict)


def _is_list(value: object) -> TypeGuard[list[object]]:
    return isinstance(value, list)


def _valid_decimal(value: object) -> bool:
    return (
        isinstance(value, str)
        and _DECIMAL.fullmatch(value) is not None
        and not (value.startswith("-") and Decimal(value).is_zero())
    )


def _validate_date_or_time(value: object, fmt: str) -> None:
    if value is None:
        return
    if not isinstance(value, str):
        raise ValueError("検針値の日付・日時が不正です。")
    try:
        parsed = datetime.strptime(value, fmt)
    except ValueError as error:
        raise ValueError("検針値の日付・日時が不正です。") from error
    if parsed.strftime(fmt) != value:
        raise ValueError("検針値の日付・日時が不正です。")


def validate_meter_value(value: Mapping[str, object], value_kind: str) -> None:
    if set(value) != _VALUE_KEYS:
        raise ValueError("検針値の項目構成が不正です。")
    status = value["status"]
    if not isinstance(status, str) or status not in {item.value for item in MeterPublicValueStatus}:
        raise ValueError("検針値の状態が不正です。")
    if value_kind not in {item.value for item in MeterPublicValueKind}:
        raise ValueError("検針値の種類が不正です。")
    if not isinstance(value["unit"], str):
        raise ValueError("検針値の単位が不正です。")
    places = value["decimal_places"]
    if places is not None and (type(places) is not int or not 0 <= places <= 10):
        raise ValueError("検針値の小数桁が不正です。")
    excluded = value["excluded_day_count"]
    if type(excluded) is not int or excluded < 0:
        raise ValueError("検針値の除外日数が不正です。")
    for key, codes in (
        ("missing_reasons", {item.value for item in MeterPublicMissingReasonCode}),
        ("warnings", {item.value for item in MeterPublicWarningCode}),
    ):
        entries = value[key]
        if not _is_list(entries):
            raise ValueError("検針値の注記が不正です。")
        seen: set[str] = set()
        for entry in entries:
            if (
                not _is_object(entry)
                or set(entry) != {"code", "count"}
                or not isinstance(entry["code"], str)
                or entry["code"] not in codes
                or entry["code"] in seen
                or type(entry["count"]) is not int
                or entry["count"] < 1
            ):
                raise ValueError("検針値の注記が不正です。")
            seen.add(entry["code"])
    _validate_date_or_time(value["occurrence_date"], "%Y-%m-%d")
    _validate_date_or_time(value["occurrence_at"], "%Y-%m-%d %H:%M:%S")
    readings = value["day_readings"]
    if not _is_list(readings):
        raise ValueError("当日の検針値一覧が不正です。")
    has_reading_value = False
    for reading in readings:
        if not _is_object(reading) or set(reading) != _READING_KEYS:
            raise ValueError("当日の検針値の項目構成が不正です。")
        if (
            not isinstance(reading["reading_session"], str)
            or not isinstance(reading["status"], str)
            or reading["status"] not in {item.value for item in MeterPublicReadingStatus}
            or (
                reading["replacement_role"] is not None
                and (
                    not isinstance(reading["replacement_role"], str)
                    or reading["replacement_role"]
                    not in {item.value for item in MeterPublicReplacementRole}
                )
            )
        ):
            raise ValueError("当日の検針値の状態が不正です。")
        _validate_date_or_time(reading["scheduled_at"], "%Y-%m-%d %H:%M:%S")
        decimal_value, display_value = reading["decimal_value"], reading["display_value"]
        has_reading_value |= decimal_value is not None or display_value is not None
        if (
            (decimal_value is not None and not _valid_decimal(decimal_value))
            or (
                display_value is not None
                and (not isinstance(display_value, str) or not display_value)
            )
            or (decimal_value is not None and display_value is not None)
            or (
                reading["status"] == MeterPublicReadingStatus.MEASURED
                and decimal_value is None
                and display_value is None
            )
            or (
                reading["status"]
                not in {MeterPublicReadingStatus.MEASURED, MeterPublicReadingStatus.REPLACED}
                and (decimal_value is not None or display_value is not None)
            )
            or (
                reading["replacement_role"] is not None
                and reading["status"] != MeterPublicReadingStatus.REPLACED
            )
        ):
            raise ValueError("当日の検針値と状態の対応が不正です。")
    amount = value["value"]
    if amount is not None and not _valid_decimal(amount):
        raise ValueError("検針値の Decimal が不正です。")
    is_day = value_kind == MeterPublicValueKind.DAY_READINGS
    is_extreme = value_kind in {MeterPublicValueKind.PERIOD_MAX, MeterPublicValueKind.PERIOD_MIN}
    has_value = status in {
        MeterPublicValueStatus.CONFIRMED,
        MeterPublicValueStatus.REFERENCE_WITH_MISSING,
    }
    if (
        (is_day and amount is not None)
        or (is_day and has_value != has_reading_value)
        or (is_day and status == MeterPublicValueStatus.NOT_APPLICABLE and bool(readings))
        or (not is_day and bool(readings))
        or (not is_day and has_value != (amount is not None))
        or (
            not is_extreme
            and (
                value["occurrence_date"] is not None
                or value["occurrence_at"] is not None
                or excluded != 0
            )
        )
        or (is_extreme and has_value != (value["occurrence_date"] is not None))
        or (value["occurrence_at"] is not None and value["occurrence_date"] is None)
        or (
            status == MeterPublicValueStatus.NOT_READING_DAY
            and (readings or value["missing_reasons"])
        )
        or (
            status == MeterPublicValueStatus.REFERENCE_WITH_MISSING and not value["missing_reasons"]
        )
        or (
            status in {MeterPublicValueStatus.CONFIRMED, MeterPublicValueStatus.NOT_APPLICABLE}
            and bool(value["missing_reasons"])
        )
        or (
            status == MeterPublicValueStatus.UNAVAILABLE
            and not value["missing_reasons"]
            and not excluded
        )
    ):
        raise ValueError("検針値と状態の対応が不正です。")


def _decimal(value: Decimal | None) -> str | None:
    if value is None:
        return None
    if not value.is_finite():
        raise ValueError("検針値は有限の数値である必要があります。")
    return format(value.copy_abs() if value.is_zero() else value, "f")


def _utc(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.utcoffset() is None:
        raise ValueError("検針日時にタイムゾーンがありません。")
    return value.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S")


def serialize_meter_value(
    value: MeterPublicValue,
) -> tuple[str, str, tuple[JournalMeterSource, ...]]:
    if value.value is not None and not isinstance(value.value, Decimal):
        raise ValueError("集計値が Decimal ではありません。")
    content: dict[str, object] = {
        "status": value.status.value,
        "value": _decimal(value.value),
        "unit": value.unit,
        "decimal_places": value.decimal_places,
        "missing_reasons": [
            {"code": item.code.value, "count": item.count} for item in value.missing_reasons
        ],
        "warnings": [{"code": item.code.value, "count": item.count} for item in value.warnings],
        "occurrence_date": value.occurrence_date.isoformat() if value.occurrence_date else None,
        "occurrence_at": _utc(value.occurrence_at),
        "excluded_day_count": value.excluded_day_count,
        "day_readings": [
            {
                "reading_session": item.reading_session,
                "scheduled_at": _utc(item.scheduled_at),
                "status": item.status.value,
                "decimal_value": _decimal(item.value) if isinstance(item.value, Decimal) else None,
                "display_value": item.value if isinstance(item.value, str) else None,
                "replacement_role": (
                    item.replacement_role.value if item.replacement_role is not None else None
                ),
            }
            for item in value.day_readings
        ],
    }
    if value.used_formula_versions:
        sources = tuple(
            JournalMeterSource(definition_id, version.effective_from_date.isoformat())
            for version in value.used_formula_versions
            for definition_id in version.measurement_definition_ids
        )
    else:
        sources = tuple(
            JournalMeterSource(definition_id, None)
            for definition_id in value.used_measurement_definition_ids
        )
    sources = tuple(
        sorted(
            sources,
            key=lambda source: (
                source.measurement_definition_id,
                source.formula_effective_from_date or "",
            ),
        )
    )
    source_data = [
        {
            "measurement_definition_id": source.measurement_definition_id,
            "formula_effective_from_date": source.formula_effective_from_date,
        }
        for source in sources
    ]
    return (
        json.dumps(
            content, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
        ),
        calculate_meter_comparison_hash(content, source_data),
        sources,
    )


def format_meter_value(
    value_json: str, value_kind: str, timezone: ZoneInfo, *, for_search: bool = False
) -> str:
    value: dict[str, object] = json.loads(value_json)
    if not _is_object(value):
        raise ValueError("検針値がオブジェクトではありません。")
    validate_meter_value(value, value_kind)
    parts = [str(value["status"])]
    if value["value"] is not None:
        parts.append(f"{value['value']} {value['unit']}".strip())
    if not for_search and value["occurrence_date"] is not None:
        occurrence = str(value["occurrence_date"])
        if isinstance(value["occurrence_at"], str):
            occurrence = (
                datetime.strptime(value["occurrence_at"], "%Y-%m-%d %H:%M:%S")
                .replace(tzinfo=UTC)
                .astimezone(timezone)
                .strftime("%Y-%m-%d %H:%M:%S")
            )
        parts.append(f"発生: {occurrence}")
    if not for_search and value["excluded_day_count"]:
        parts.append(f"除外: {value['excluded_day_count']} 日")
    for key, labels in (("missing_reasons", _MISSING_LABELS), ("warnings", _WARNING_LABELS)):
        if for_search and key == "warnings":
            continue
        entries = value[key]
        if not _is_list(entries):
            raise ValueError("検針値の注記が不正です。")
        for entry in entries:
            if not _is_object(entry) or not isinstance(entry["code"], str):
                raise ValueError("検針値の注記が不正です。")
            parts.append(f"{labels[entry['code']]} ({entry['count']} 件)")
    readings = value["day_readings"]
    if not _is_list(readings):
        raise ValueError("当日の検針値一覧が不正です。")
    for reading in readings:
        if not _is_object(reading) or not isinstance(reading["status"], str):
            raise ValueError("当日の検針値が不正です。")
        amount = reading["decimal_value"] or reading["display_value"]
        details = f"{reading['reading_session']} {_READING_LABELS[reading['status']]}".strip()
        if not for_search and isinstance(reading["scheduled_at"], str):
            scheduled = (
                datetime.strptime(reading["scheduled_at"], "%Y-%m-%d %H:%M:%S")
                .replace(tzinfo=UTC)
                .astimezone(timezone)
                .strftime("%Y-%m-%d %H:%M:%S")
            )
            details = f"{scheduled} {details}"
        if reading["replacement_role"] == MeterPublicReplacementRole.OLD_METER_FINAL:
            details = f"旧メーター最終値 {details}"
        elif reading["replacement_role"] == MeterPublicReplacementRole.NEW_METER_INITIAL:
            details = f"新メーター初期値 {details}"
        if amount is not None:
            details += f" {amount} {value['unit']}"
        parts.append(details.strip())
    return " / ".join(parts)


def format_meter_information(information: tuple[MeterPublicInformation, ...]) -> str:
    return " / ".join(
        f"{_INFORMATION_LABELS[item.code.value]} ({item.count} 件)" for item in information
    )
