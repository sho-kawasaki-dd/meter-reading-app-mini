from __future__ import annotations

import sqlite3
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import astuple

from shift_mini.core.errors import ShiftConflictError
from shift_mini.core.month_contracts import (
    ShiftAssignment,
    ShiftMonth,
    ShiftMonthTarget,
    ShiftRequest,
)
from shift_mini.db.connection import transaction


class SQLiteMonthRepository:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    @contextmanager
    def transaction(self) -> Generator[None]:
        try:
            with transaction(self._connection):
                yield
        except sqlite3.IntegrityError as error:
            raise ShiftConflictError("月間シフトの重複または参照制約に違反しています。") from error

    def list_months(self) -> tuple[ShiftMonth, ...]:
        return tuple(
            ShiftMonth(*row)
            for row in self._connection.execute(
                "SELECT * FROM shift_months ORDER BY target_month DESC"
            )
        )

    def save_month(self, month: ShiftMonth) -> None:
        self._connection.execute(
            """
            INSERT INTO shift_months VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(shift_month_id) DO UPDATE SET
                target_month=excluded.target_month, status=excluded.status,
                snapshot_json=excluded.snapshot_json,
                snapshot_format_version=excluded.snapshot_format_version,
                snapshot_sha256=excluded.snapshot_sha256, snapshot_at=excluded.snapshot_at,
                created_at=excluded.created_at, updated_at=excluded.updated_at,
                drafting_started_at=excluded.drafting_started_at,
                revision_started_at=excluded.revision_started_at
            """,
            astuple(month),
        )

    def delete_month(self, shift_month_id: str) -> None:
        self._connection.execute(
            "DELETE FROM shift_months WHERE shift_month_id = ?", (shift_month_id,)
        )

    def list_targets(self, shift_month_id: str) -> tuple[ShiftMonthTarget, ...]:
        return tuple(
            ShiftMonthTarget(*row)
            for row in self._connection.execute(
                "SELECT * FROM shift_month_targets WHERE shift_month_id = ? "
                "ORDER BY display_order, shift_month_target_id",
                (shift_month_id,),
            )
        )

    def save_target(self, target: ShiftMonthTarget) -> None:
        self._connection.execute(
            """
            INSERT INTO shift_month_targets VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(shift_month_target_id) DO UPDATE SET
                shift_month_id=excluded.shift_month_id, shift_target_id=excluded.shift_target_id,
                staff_id=excluded.staff_id, staff_name_snapshot=excluded.staff_name_snapshot,
                display_order=excluded.display_order, notes=excluded.notes,
                added_at=excluded.added_at
            """,
            astuple(target),
        )

    def delete_target(self, shift_month_target_id: str) -> None:
        self._connection.execute(
            "DELETE FROM shift_month_targets WHERE shift_month_target_id = ?",
            (shift_month_target_id,),
        )

    def list_requests(self, shift_month_target_id: str) -> tuple[ShiftRequest, ...]:
        return tuple(
            ShiftRequest(
                row[0],
                row[1],
                row[2],
                row[3],
                row[4],
                row[5],
                row[6],
                bool(row[7]),
                row[8],
                row[9],
                row[10],
                row[11],
            )
            for row in self._connection.execute(
                "SELECT * FROM shift_requests WHERE shift_month_target_id = ? "
                "ORDER BY request_date, shift_request_id",
                (shift_month_target_id,),
            )
        )

    def save_request(self, request: ShiftRequest) -> None:
        self._connection.execute(
            """
            INSERT INTO shift_requests VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(shift_request_id) DO UPDATE SET
                shift_month_target_id=excluded.shift_month_target_id,
                request_date=excluded.request_date, request_type=excluded.request_type,
                shift_type_id=excluded.shift_type_id, start_time=excluded.start_time,
                end_time=excluded.end_time, ends_next_day=excluded.ends_next_day,
                priority=excluded.priority, entered_by_staff_id=excluded.entered_by_staff_id,
                entered_by_name_snapshot=excluded.entered_by_name_snapshot,
                entered_at=excluded.entered_at
            """,
            astuple(request),
        )

    def delete_request(self, shift_request_id: str) -> None:
        self._connection.execute(
            "DELETE FROM shift_requests WHERE shift_request_id = ?", (shift_request_id,)
        )

    def list_assignments(self, shift_month_target_id: str) -> tuple[ShiftAssignment, ...]:
        return tuple(
            ShiftAssignment(row[0], row[1], row[2], bool(row[3]), row[4])
            for row in self._connection.execute(
                "SELECT * FROM shift_assignments WHERE shift_month_target_id = ? "
                "ORDER BY assignment_date",
                (shift_month_target_id,),
            )
        )

    def save_assignment(self, assignment: ShiftAssignment) -> None:
        self._connection.execute(
            """
            INSERT INTO shift_assignments VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(shift_month_target_id, assignment_date) DO UPDATE SET
                shift_type_id=excluded.shift_type_id, is_fixed=excluded.is_fixed,
                updated_at=excluded.updated_at
            """,
            astuple(assignment),
        )

    def delete_assignment(self, shift_month_target_id: str, assignment_date: str) -> None:
        self._connection.execute(
            "DELETE FROM shift_assignments WHERE shift_month_target_id = ? AND assignment_date = ?",
            (shift_month_target_id, assignment_date),
        )
