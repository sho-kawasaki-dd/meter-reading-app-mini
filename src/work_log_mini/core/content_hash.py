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


def build_journal_content(
    business_date: str,
    fields: Sequence[Mapping[str, object]],
    incidents: Sequence[Mapping[str, object]],
) -> dict[str, object]:
    return {
        "business_date": business_date,
        "fields": [dict(field) for field in fields],
        "incidents": [dict(incident) for incident in incidents],
    }


def is_content_hash(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None
