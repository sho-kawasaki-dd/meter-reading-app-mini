from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from typing import Any

CONTENT_HASH_VERSION = 1


def calculate_content_hash(content: Any) -> str:
    """提出内容を決定的な JSON 表現に正規化して SHA-256 を計算する。"""
    encoded = json.dumps(
        content,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def calculate_meter_comparison_hash(
    value: Mapping[str, object],
    sources: Sequence[Mapping[str, object]],
) -> str:
    """検針の提出値と取得に使用した測定定義・適用版から比較用 SHA-256 を計算する。"""
    normalized_sources = sorted(
        (dict(source) for source in sources),
        key=lambda source: (
            str(source["measurement_definition_id"]),
            str(source.get("formula_effective_from_date") or ""),
        ),
    )
    return calculate_content_hash({"sources": normalized_sources, "value": dict(value)})


def calculate_weather_comparison_hash(
    station_kind: str,
    prec_no: str,
    block_no: str,
    item_id: str,
    value: Mapping[str, object],
) -> str:
    """地点識別・項目・正規化した天気値から比較用 SHA-256 を計算する。"""
    return calculate_content_hash(
        {
            "station": {
                "station_kind": station_kind,
                "prec_no": prec_no,
                "block_no": block_no,
            },
            "item_id": item_id,
            "value": dict(value),
        }
    )


def build_journal_content(
    business_date: str,
    fields: Sequence[Mapping[str, object]],
    incidents: Sequence[Mapping[str, object]],
    meter_items: Sequence[Mapping[str, object]] = (),
    weather_items: Sequence[Mapping[str, object]] = (),
    shift_roster: Mapping[str, object] | None = None,
) -> dict[str, object]:
    content: dict[str, object] = {
        "business_date": business_date,
        "fields": [dict(field) for field in fields],
        "incidents": [dict(incident) for incident in incidents],
    }
    if meter_items:
        content["meter_items"] = [dict(item) for item in meter_items]
    if weather_items:
        content["weather_items"] = [dict(item) for item in weather_items]
    if shift_roster is not None:
        content["shift_roster"] = dict(shift_roster)
    return content


def build_incident_content(
    starts_at: str,
    ends_at: str,
    content: str,
    staff_names: Sequence[str],
    submitted_photos: Sequence[Mapping[str, object]] = (),
) -> dict[str, object]:
    incident: dict[str, object] = {
        "starts_at": starts_at,
        "ends_at": ends_at,
        "content": content,
        "staff_names": list(staff_names),
    }
    if submitted_photos:
        incident["photos"] = [dict(photo) for photo in submitted_photos]
    return incident


def is_content_hash(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None
