"""シフト公開読取 API の日別名簿正規化。"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date

from shift_mini.core.month_snapshot import MonthSnapshot
from shift_mini.public_api.contracts import (
    SHIFT_PUBLIC_DAY_FORMAT_VERSION,
    ShiftPublicDayStatus,
    ShiftPublicShiftType,
    ShiftPublicStaff,
)


@dataclass(frozen=True, slots=True)
class RosterAssignment:
    shift_target_id: str
    shift_type_id: str
    staff_id: str
    staff_name: str
    display_order: int


def build_daily_roster(
    snapshot: MonthSnapshot,
    assignments: tuple[RosterAssignment, ...],
) -> tuple[ShiftPublicShiftType, ...]:
    targets_by_id = {target.shift_target_id for target in snapshot.targets}
    shift_types_by_id = {item.shift_type_id: item for item in snapshot.shift_types}
    grouped_staff: dict[str, list[tuple[int, str, ShiftPublicStaff]]] = {}
    seen_targets: set[str] = set()

    for assignment in assignments:
        if assignment.shift_target_id not in targets_by_id:
            raise ValueError("確定版の対象者が月の写しにありません。")
        shift_type = shift_types_by_id.get(assignment.shift_type_id)
        if shift_type is None:
            raise ValueError("確定版の勤務種類が月の写しにありません。")
        if assignment.shift_target_id in seen_targets:
            raise ValueError("確定版に同日の対象者割当が重複しています。")
        seen_targets.add(assignment.shift_target_id)
        if not shift_type.show_in_daily_report:
            continue
        grouped_staff.setdefault(assignment.shift_type_id, []).append(
            (
                assignment.display_order,
                assignment.shift_target_id,
                ShiftPublicStaff(assignment.staff_id, assignment.staff_name),
            )
        )

    output: list[ShiftPublicShiftType] = []
    for shift_type in sorted(
        snapshot.shift_types, key=lambda item: (item.display_order, item.shift_type_id)
    ):
        members = grouped_staff.get(shift_type.shift_type_id)
        if not shift_type.show_in_daily_report or not members:
            continue
        output.append(
            ShiftPublicShiftType(
                shift_type_id=shift_type.shift_type_id,
                name=shift_type.name,
                display_order=shift_type.display_order,
                staff=tuple(
                    item[2] for item in sorted(members, key=lambda item: (item[0], item[1]))
                ),
            )
        )
    return tuple(output)


def normalized_day(
    business_date: date,
    status: ShiftPublicDayStatus,
    shift_types: tuple[ShiftPublicShiftType, ...],
) -> tuple[str, str]:
    data = {
        "format_version": SHIFT_PUBLIC_DAY_FORMAT_VERSION,
        "business_date": business_date.isoformat(),
        "status": status.value,
        "shift_types": [
            {
                "shift_type_id": shift_type.shift_type_id,
                "name": shift_type.name,
                "display_order": shift_type.display_order,
                "staff": [
                    {"staff_id": staff.staff_id, "name": staff.name} for staff in shift_type.staff
                ],
            }
            for shift_type in shift_types
        ],
    }
    normalized_json = json.dumps(
        data,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    return normalized_json, hashlib.sha256(normalized_json.encode("utf-8")).hexdigest()
