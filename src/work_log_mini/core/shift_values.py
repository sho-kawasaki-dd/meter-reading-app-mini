from __future__ import annotations

import json
import re
import uuid
from datetime import date, datetime
from typing import TypeGuard

from work_log_mini.core.content_hash import calculate_content_hash
from work_log_mini.core.errors import WorkLogError

type _JsonValue = str | int | float | bool | None | list[_JsonValue] | dict[str, _JsonValue]

_SHA256 = re.compile(r"[0-9a-f]{64}\Z")


def _is_json_object(value: _JsonValue) -> TypeGuard[dict[str, _JsonValue]]:
    return isinstance(value, dict)


def _is_json_array(value: _JsonValue) -> TypeGuard[list[_JsonValue]]:
    return isinstance(value, list)


def normalize_shift_value_json(value_json: str) -> dict[str, _JsonValue]:
    try:
        value: _JsonValue = json.loads(value_json, parse_constant=_reject_json_constant)
    except (TypeError, json.JSONDecodeError, ValueError) as error:
        raise WorkLogError("シフト写しの JSON が不正です。") from error
    if not _is_json_object(value) or set(value) != {
        "format_version",
        "business_date",
        "status",
        "shift_types",
    }:
        raise WorkLogError("シフト写しの項目が不正です。")
    if (
        type(value["format_version"]) is not int
        or value["format_version"] != 1
        or not isinstance(value["business_date"], str)
        or not isinstance(value["status"], str)
        or value["status"] not in {"confirmed", "unconfirmed"}
        or not _is_json_array(value["shift_types"])
    ):
        raise WorkLogError("シフト写しの形式が不正です。")
    try:
        date.fromisoformat(value["business_date"])
    except ValueError as error:
        raise WorkLogError("シフト写しの業務日が不正です。") from error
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
            raise WorkLogError("シフト写しの勤務種類が不正です。")
        shift_type_id = shift_type["shift_type_id"]
        try:
            if str(uuid.UUID(shift_type_id)) != shift_type_id:
                raise ValueError
        except ValueError as error:
            raise WorkLogError("シフト写しの勤務種類 ID が不正です。") from error
        if shift_type_id in shift_type_ids:
            raise WorkLogError("シフト写しの勤務種類が重複しています。")
        shift_type_ids.add(shift_type_id)
        order = (shift_type["display_order"], shift_type_id)
        if previous_order is not None and order < previous_order:
            raise WorkLogError("シフト写しの勤務種類順が不正です。")
        previous_order = order
        for person in shift_type["staff"]:
            if (
                not _is_json_object(person)
                or set(person) != {"staff_id", "name"}
                or not isinstance(person["staff_id"], str)
                or not isinstance(person["name"], str)
                or not person["name"].strip()
            ):
                raise WorkLogError("シフト写しの勤務者が不正です。")
            try:
                if str(uuid.UUID(person["staff_id"])) != person["staff_id"]:
                    raise ValueError
            except ValueError as error:
                raise WorkLogError("シフト写しの担当者 ID が不正です。") from error
    try:
        if (
            json.dumps(
                value,
                ensure_ascii=False,
                allow_nan=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            != value_json
        ):
            raise ValueError("JSON が正規化されていません。")
    except (TypeError, ValueError) as error:
        raise WorkLogError("シフト写しの JSON が正規化されていません。") from error
    return value


def validate_shift_snapshot(
    *,
    business_date: str,
    status: str,
    target_month: str,
    shift_month_id: str | None,
    version: int | None,
    confirmed_at: str | None,
    unconfirmed_reason: str | None,
    value_json: str,
    daily_content_hash: str,
) -> dict[str, _JsonValue]:
    value = normalize_shift_value_json(value_json)
    if value["business_date"] != business_date or value["status"] != status:
        raise WorkLogError("シフト写しの業務日または状態が一致しません。")
    if not _SHA256.fullmatch(daily_content_hash):
        raise WorkLogError("シフト写しの日別内容ハッシュが不正です。")
    if status == "unconfirmed":
        if value["shift_types"] or version is not None or confirmed_at is not None:
            raise WorkLogError("未確定シフト写しの値が不正です。")
        if unconfirmed_reason not in {"no_month", "preparing", "drafting"}:
            raise WorkLogError("未確定シフト写しの理由が不正です。")
        if (unconfirmed_reason == "no_month") != (shift_month_id is None):
            raise WorkLogError("未確定シフト写しの月情報が不正です。")
    elif status == "confirmed":
        if (
            shift_month_id is None
            or type(version) is not int
            or version < 1
            or confirmed_at is None
            or unconfirmed_reason is not None
        ):
            raise WorkLogError("確定シフト写しの属性が不正です。")
    try:
        if target_month != date.fromisoformat(business_date).strftime("%Y-%m"):
            raise ValueError
        if shift_month_id is not None and str(uuid.UUID(shift_month_id)) != shift_month_id:
            raise ValueError
        if confirmed_at is not None:
            if not confirmed_at.endswith("Z"):
                raise ValueError
            parsed = datetime.fromisoformat(confirmed_at.replace("Z", "+00:00"))
            offset = parsed.utcoffset()
            if offset is None or offset.total_seconds() != 0:
                raise ValueError
    except (AttributeError, TypeError, ValueError) as error:
        raise WorkLogError("シフト写しの対象月または月情報が不正です。") from error
    if calculate_content_hash(value) != daily_content_hash:
        raise WorkLogError("シフト写しの日別内容ハッシュが一致しません。")
    return value


def format_shift_snapshot(value_json: str) -> str:
    value = normalize_shift_value_json(value_json)
    if value["status"] == "unconfirmed":
        return "シフト未確定"
    shift_types = value["shift_types"]
    if not _is_json_array(shift_types):
        raise WorkLogError("シフト写しの勤務種類が不正です。")
    lines: list[str] = []
    for shift_type in shift_types:
        if not _is_json_object(shift_type):
            raise WorkLogError("シフト写しの勤務種類が不正です。")
        staff = shift_type.get("staff")
        name = shift_type.get("name")
        if not isinstance(name, str) or not _is_json_array(staff):
            raise WorkLogError("シフト写しの勤務者が不正です。")
        names: list[str] = []
        for person in staff:
            if not _is_json_object(person):
                raise WorkLogError("シフト写しの氏名が不正です。")
            person_name = person.get("name")
            if not isinstance(person_name, str):
                raise WorkLogError("シフト写しの氏名が不正です。")
            names.append(person_name)
        lines.append(f"{name}: {'・'.join(names)}")
    return "\n".join(lines) if lines else "（該当なし）"


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"許可されていない JSON 定数です: {value}")
