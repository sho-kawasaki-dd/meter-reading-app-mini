from __future__ import annotations

import hashlib
import json
from dataclasses import fields, is_dataclass
from datetime import date
from decimal import Decimal
from typing import cast

from shift_mini.core.confirmation_contracts import VersionSupportSlot
from shift_mini.core.evaluator import EvaluationResult
from shift_mini.core.month_contracts import ShiftAssignment
from shift_mini.core.support_contracts import SupportSlot


def canonical_json(value: object) -> str:
    return json.dumps(
        _normalize(value),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def version_content_sha256(
    *,
    snapshot_sha256: str,
    targets: tuple[object, ...],
    assignments: tuple[object, ...],
    requests: tuple[object, ...],
    support_slots: tuple[object, ...],
    previous_reference: tuple[str, int] | None,
    next_reference: tuple[str, int] | None,
) -> str:
    content = {
        "snapshot_sha256": snapshot_sha256,
        "targets": _ordered(targets),
        "assignments": _ordered(assignments),
        "requests": _ordered(requests),
        "support_slots": _ordered(support_slots),
        "previous_reference": previous_reference,
        "next_reference": next_reference,
    }
    return hashlib.sha256(canonical_json(content).encode("utf-8")).hexdigest()


def assignment_changes(
    previous: tuple[ShiftAssignment, ...],
    current: tuple[ShiftAssignment, ...],
) -> tuple[dict[str, object], ...]:
    before = {
        (item.shift_month_target_id, item.assignment_date): item.shift_type_id for item in previous
    }
    after = {
        (item.shift_month_target_id, item.assignment_date): item.shift_type_id for item in current
    }
    changes: list[dict[str, object]] = []
    for target_id, assignment_date in sorted(before.keys() | after.keys()):
        before_type = before.get((target_id, assignment_date))
        after_type = after.get((target_id, assignment_date))
        if before_type == after_type:
            continue
        changes.append(
            {
                "shift_month_target_id": target_id,
                "assignment_date": assignment_date,
                "before_shift_type_id": before_type,
                "after_shift_type_id": after_type,
            }
        )
    return tuple(changes)


def support_slot_changes(
    previous: tuple[VersionSupportSlot, ...],
    current: tuple[VersionSupportSlot, ...],
) -> tuple[dict[str, object], ...]:
    before = {item.slot.support_slot_id: item for item in previous}
    after = {item.slot.support_slot_id: item for item in current}
    changes: list[dict[str, object]] = []
    for slot_id in sorted(before.keys() | after.keys()):
        old = before.get(slot_id)
        new = after.get(slot_id)
        if old is not None and new is not None and canonical_json(old) == canonical_json(new):
            continue
        kind = (
            "added"
            if old is None
            else "cancelled"
            if new is not None and new.slot.status == "cancelled"
            else "updated"
        )
        changes.append(
            {
                "support_slot_id": slot_id,
                "change_type": kind,
                "before": None if old is None else _normalize(old),
                "after": None if new is None else _normalize(new),
            }
        )
    return tuple(changes)


def evaluation_json(result: EvaluationResult) -> str:
    issue_groups: dict[str, list[object]] = {
        "required": [],
        "preferred": [],
        "warning": [],
    }
    for issue in result.issues:
        group = "preferred" if issue.category in {"preferred", "effort"} else issue.category
        if group in issue_groups:
            issue_groups[group].append(_normalize(issue))
    for issues in issue_groups.values():
        issues.sort(key=lambda item: canonical_json(item))
    staffing = sorted(
        (_normalize(item) for item in result.staffing),
        key=lambda item: canonical_json(item),
    )
    individuals = sorted(
        (_normalize(item) for item in result.individuals),
        key=lambda item: canonical_json(item),
    )
    balances = sorted(
        (_normalize(item) for item in result.balances),
        key=lambda item: canonical_json(item),
    )
    return canonical_json(
        {
            "format_version": 1,
            "issues": issue_groups,
            "staffing": staffing,
            "individuals": individuals,
            "balances": balances,
        }
    )


def _ordered(values: tuple[object, ...]) -> list[object]:
    normalized = [_normalize(value) for value in values]
    return sorted(normalized, key=lambda value: canonical_json(value))


def _normalize(value: object) -> object:
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError("版の内容に有限でない Decimal は保存できません。")
        return format(value, "f")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float):
        raise TypeError("版の内容に浮動小数点数は保存できません。")
    if is_dataclass(value) and not isinstance(value, type):
        excluded_fields: set[str] = set()
        if isinstance(value, ShiftAssignment):
            excluded_fields.add("updated_at")
        elif isinstance(value, SupportSlot):
            excluded_fields.update({"created_at", "updated_at"})
        return {
            item.name: _normalize(getattr(value, item.name))
            for item in fields(value)
            if item.name not in excluded_fields
        }
    if isinstance(value, dict):
        mapping = cast(dict[object, object], value)
        if any(not isinstance(key, str) for key in mapping):
            raise TypeError("正規化 JSON のキーは文字列でなければなりません。")
        return {
            key: _normalize(item)
            for key, item in sorted(mapping.items(), key=lambda pair: str(pair[0]))
        }
    if isinstance(value, (tuple, list)):
        items = cast(tuple[object, ...] | list[object], value)
        return [_normalize(item) for item in items]
    if isinstance(value, (set, frozenset)):
        items = cast(set[object] | frozenset[object], value)
        return sorted((_normalize(item) for item in items), key=canonical_json)
    raise TypeError(f"版の内容に未対応の値があります: {type(value).__name__}")
