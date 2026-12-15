from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date

from shift_mini.core.confirmation_contracts import VersionReference
from shift_mini.core.generation_contracts import (
    ConfirmedBoundaryAssignments,
)
from shift_mini.core.month_snapshot import parse_month_snapshot
from shift_mini.core.problem import ProblemAssignment, ProblemShiftType, problem_shift_type


@dataclass(frozen=True, slots=True)
class LatestConfirmedMonthVersion:
    shift_month_id: str
    target_month: str
    month_status: str
    month_snapshot_json: str
    month_snapshot_sha256: str
    version: int
    confirmed_at: str
    version_snapshot_sha256: str


def read_latest_confirmed_month_version(
    connection: sqlite3.Connection, target_month: str
) -> LatestConfirmedMonthVersion | None:
    row = connection.execute(
        """
        SELECT month.shift_month_id, month.target_month, month.status,
               month.snapshot_json, month.snapshot_sha256, version.version,
               version.confirmed_at, version.snapshot_sha256
        FROM shift_months AS month
        JOIN shift_month_versions AS version
          ON version.shift_month_id = month.shift_month_id
        WHERE month.target_month = ? AND month.status IN ('confirmed', 'revising')
        ORDER BY version.version DESC
        LIMIT 1
        """,
        (target_month,),
    ).fetchone()
    if row is None:
        return None
    return LatestConfirmedMonthVersion(
        shift_month_id=str(row[0]),
        target_month=str(row[1]),
        month_status=str(row[2]),
        month_snapshot_json=str(row[3]),
        month_snapshot_sha256=str(row[4]),
        version=int(row[5]),
        confirmed_at=str(row[6]),
        version_snapshot_sha256=str(row[7]),
    )


class SQLiteConfirmedAssignmentsReader:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def load(
        self, target_month: str, shift_target_ids: tuple[str, ...]
    ) -> ConfirmedBoundaryAssignments:
        previous_month, next_month = _adjacent_months(target_month)
        previous, previous_types = self._load_month(previous_month, shift_target_ids)
        following, following_types = self._load_month(next_month, shift_target_ids)
        types: dict[str, ProblemShiftType] = {
            item.shift_type_id: item for item in (*previous_types, *following_types)
        }
        return ConfirmedBoundaryAssignments(
            previous is not None,
            following is not None,
            () if previous is None else previous,
            () if following is None else following,
            tuple(types[key] for key in sorted(types)),
        )

    def _load_month(
        self, target_month: str, shift_target_ids: tuple[str, ...]
    ) -> tuple[tuple[ProblemAssignment, ...] | None, tuple[ProblemShiftType, ...]]:
        version = read_latest_confirmed_month_version(self._connection, target_month)
        if version is None:
            return None, ()
        boundary = self._load_version(
            version.shift_month_id,
            version.version,
            version.month_snapshot_json,
            shift_target_ids,
        )
        return (
            boundary.previous_assignments,
            boundary.boundary_shift_types,
        )

    def load_reference(
        self, reference: VersionReference | None, shift_target_ids: tuple[str, ...]
    ) -> ConfirmedBoundaryAssignments:
        if reference is None:
            return ConfirmedBoundaryAssignments(False, False)
        row = self._connection.execute(
            """
            SELECT month.snapshot_json
            FROM shift_month_versions AS version
            JOIN shift_months AS month USING (shift_month_id)
            WHERE version.shift_month_id = ? AND version.version = ?
            """,
            (reference.shift_month_id, reference.version),
        ).fetchone()
        if row is None:
            raise ValueError("隣接月の確定版参照が見つかりません。")
        return self._load_version(
            reference.shift_month_id,
            reference.version,
            str(row[0]),
            shift_target_ids,
            previous=True,
        )

    def _load_version(
        self,
        month_id: str,
        version: int,
        raw_snapshot: str,
        shift_target_ids: tuple[str, ...],
        *,
        previous: bool = True,
    ) -> ConfirmedBoundaryAssignments:
        if not shift_target_ids:
            return ConfirmedBoundaryAssignments(previous, not previous)
        placeholders = ", ".join("?" for _ in shift_target_ids)
        rows = self._connection.execute(
            f"""
            SELECT target.shift_target_id, assignment.assignment_date,
                   assignment.shift_type_id, assignment.is_fixed
            FROM shift_version_assignments AS assignment
            JOIN shift_version_targets AS target
              ON target.shift_month_id = assignment.shift_month_id
             AND target.version = assignment.version
             AND target.shift_month_target_id = assignment.shift_month_target_id
            WHERE assignment.shift_month_id = ? AND assignment.version = ?
              AND target.shift_target_id IN ({placeholders})
            ORDER BY assignment.assignment_date, target.shift_target_id
            """,
            (month_id, version, *shift_target_ids),
        )
        snapshot = parse_month_snapshot(raw_snapshot)
        conversion_unit = 1 if snapshot.settings.conversion_unit == "0.5" else 2
        definitions_by_id = {
            item.shift_type_id: problem_shift_type(item, conversion_unit)
            for item in snapshot.shift_types
        }
        assignments = tuple(
            ProblemAssignment(
                str(shift_target_id),
                str(assignment_date),
                str(shift_type_id),
                bool(is_fixed),
                True,
                definitions_by_id[str(shift_type_id)],
            )
            for shift_target_id, assignment_date, shift_type_id, is_fixed in rows
        )
        used_types = {item.shift_type_id for item in assignments}
        definitions = tuple(definitions_by_id[identifier] for identifier in sorted(used_types))
        return ConfirmedBoundaryAssignments(
            previous,
            not previous,
            assignments if previous else (),
            () if previous else assignments,
            definitions,
        )


def _adjacent_months(target_month: str) -> tuple[str, str]:
    year, month = (int(value) for value in target_month.split("-"))
    previous = date(year - int(month == 1), month - 1 if month > 1 else 12, 1)
    following = date(year + int(month == 12), month + 1 if month < 12 else 1, 1)
    return previous.strftime("%Y-%m"), following.strftime("%Y-%m")
