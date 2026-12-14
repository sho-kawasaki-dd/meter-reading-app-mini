from __future__ import annotations

import json
import sqlite3
from collections.abc import Generator
from contextlib import contextmanager
from datetime import date

from shift_mini.core.confirmation_contracts import (
    VersionDraft,
    VersionEvaluationInputs,
    VersionReference,
)
from shift_mini.core.month_contracts import ShiftAssignment, ShiftRequest
from shift_mini.core.support_contracts import SupportSlot
from shift_mini.core.version_content import canonical_json
from shift_mini.db.connection import transaction
from shift_mini.db.repositories import SQLiteShiftMasterRepository


class SQLiteConfirmationRepository:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection
        self._masters = SQLiteShiftMasterRepository(connection)

    @contextmanager
    def transaction(self) -> Generator[None]:
        with transaction(self._connection):
            yield

    def list_support_slots(self, target_month: str) -> tuple[SupportSlot, ...]:
        year, month = (int(value) for value in target_month.split("-"))
        start = date(year, month, 1)
        next_month = date(year + int(month == 12), 1 if month == 12 else month + 1, 1)
        return self._masters.list_support_slots(start.isoformat(), next_month.isoformat())

    def list_support_attribute_names(self, support_slot_id: str) -> tuple[tuple[str, str], ...]:
        return tuple(
            (str(attribute_id), str(name))
            for attribute_id, name in self._connection.execute(
                """
                SELECT slot_attribute.attribute_id, attribute.name
                FROM support_slot_attributes AS slot_attribute
                JOIN attributes AS attribute USING (attribute_id)
                WHERE slot_attribute.support_slot_id = ?
                ORDER BY slot_attribute.attribute_id
                """,
                (support_slot_id,),
            )
        )

    def adjacent_references(
        self, target_month: str
    ) -> tuple[VersionReference | None, VersionReference | None]:
        year, month = (int(value) for value in target_month.split("-"))
        previous = date(year - (month == 1), month - 1 if month > 1 else 12, 1)
        following = date(year + (month == 12), month + 1 if month < 12 else 1, 1)
        return (
            self._latest_reference(previous.strftime("%Y-%m")),
            self._latest_reference(following.strftime("%Y-%m")),
        )

    def _latest_reference(self, target_month: str) -> VersionReference | None:
        row = self._connection.execute(
            """
            SELECT month.shift_month_id, MAX(version.version)
            FROM shift_months AS month
            JOIN shift_month_versions AS version
              ON version.shift_month_id = month.shift_month_id
            WHERE month.target_month = ? AND month.status IN ('confirmed', 'revising')
            GROUP BY month.shift_month_id
            """,
            (target_month,),
        ).fetchone()
        if row is None:
            return None
        return VersionReference(str(row[0]), int(row[1]))

    def save_version(self, version: VersionDraft) -> None:
        previous = version.previous_reference
        following = version.next_reference
        self._connection.execute(
            """
            INSERT INTO shift_month_versions (
                shift_month_id, version, confirmed_at, confirmed_by_staff_id,
                confirmed_by_name_snapshot, change_reason, required_violation_reason,
                unconfirmed_support_reason, snapshot_sha256, content_sha256,
                evaluation_json, required_violation_count, warning_count,
                shortage_interval_count, previous_month_id, previous_version,
                next_month_id, next_version
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                version.shift_month_id,
                version.version,
                version.confirmed_at,
                version.confirmed_by_staff_id,
                version.confirmed_by_name_snapshot,
                version.change_reason,
                version.required_violation_reason,
                version.unconfirmed_support_reason,
                version.snapshot_sha256,
                version.content_sha256,
                version.evaluation_json,
                version.required_violation_count,
                version.warning_count,
                version.shortage_interval_count,
                None if previous is None else previous.shift_month_id,
                None if previous is None else previous.version,
                None if following is None else following.shift_month_id,
                None if following is None else following.version,
            ),
        )
        self._connection.executemany(
            """
            INSERT INTO shift_version_targets (
                shift_month_id, version, shift_month_target_id, shift_target_id,
                staff_id, staff_name_snapshot, display_order
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                (
                    version.shift_month_id,
                    version.version,
                    item.shift_month_target_id,
                    item.shift_target_id,
                    item.staff_id,
                    item.staff_name_snapshot,
                    item.display_order,
                )
                for item in version.targets
            ),
        )
        self._connection.executemany(
            """
            INSERT INTO shift_version_assignments (
                shift_month_id, version, shift_month_target_id, assignment_date,
                shift_type_id, is_fixed
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                (
                    version.shift_month_id,
                    version.version,
                    item.shift_month_target_id,
                    item.assignment_date,
                    item.shift_type_id,
                    int(item.is_fixed),
                )
                for item in version.assignments
            ),
        )
        self._connection.executemany(
            """
            INSERT INTO shift_version_requests (
                shift_month_id, version, shift_request_id, shift_month_target_id,
                request_date, request_type, shift_type_id, start_time, end_time,
                ends_next_day, priority, entered_by_staff_id, entered_by_name_snapshot,
                entered_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                (
                    version.shift_month_id,
                    version.version,
                    item.shift_request_id,
                    item.shift_month_target_id,
                    item.request_date,
                    item.request_type,
                    item.shift_type_id,
                    item.start_time,
                    item.end_time,
                    int(item.ends_next_day),
                    item.priority,
                    item.entered_by_staff_id,
                    item.entered_by_name_snapshot,
                    item.entered_at,
                )
                for item in version.requests
            ),
        )
        self._connection.executemany(
            """
            INSERT INTO shift_version_support_slots (
                shift_month_id, version, support_slot_id, slot_date, start_time,
                end_time, staff_count, source_name, staff_name, notes, status,
                attributes_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                (
                    version.shift_month_id,
                    version.version,
                    item.slot.support_slot_id,
                    item.slot.slot_date,
                    item.slot.start_time,
                    item.slot.end_time,
                    item.slot.staff_count,
                    item.slot.source_name,
                    item.slot.staff_name,
                    item.slot.notes,
                    item.slot.status,
                    canonical_json(item.attributes),
                )
                for item in version.support_slots
            ),
        )

    def set_month_status(self, shift_month_id: str, status: str, updated_at: str) -> None:
        cursor = self._connection.execute(
            """
            UPDATE shift_months
            SET status = ?, updated_at = ?, revision_started_at = NULL
            WHERE shift_month_id = ?
            """,
            (status, updated_at, shift_month_id),
        )
        if cursor.rowcount != 1:
            raise ValueError("対象月が見つかりません。")

    def latest_version(self, shift_month_id: str) -> int:
        row = self._connection.execute(
            "SELECT MAX(version) FROM shift_month_versions WHERE shift_month_id = ?",
            (shift_month_id,),
        ).fetchone()
        return 0 if row is None or row[0] is None else int(row[0])

    def version_references(
        self, shift_month_id: str, version: int
    ) -> tuple[VersionReference | None, VersionReference | None]:
        row = self._connection.execute(
            """
            SELECT previous_month_id, previous_version, next_month_id, next_version
            FROM shift_month_versions
            WHERE shift_month_id = ? AND version = ?
            """,
            (shift_month_id, version),
        ).fetchone()
        if row is None:
            raise ValueError("確定版が見つかりません。")
        previous = None if row[0] is None else VersionReference(str(row[0]), int(row[1]))
        following = None if row[2] is None else VersionReference(str(row[2]), int(row[3]))
        return previous, following

    def version_evaluation_inputs(
        self, shift_month_id: str, version: int
    ) -> VersionEvaluationInputs:
        row = self._connection.execute(
            "SELECT confirmed_at FROM shift_month_versions "
            "WHERE shift_month_id = ? AND version = ?",
            (shift_month_id, version),
        ).fetchone()
        if row is None:
            raise ValueError("確定版が見つかりません。")
        confirmed_at = str(row[0])
        assignments = tuple(
            ShiftAssignment(str(target), str(day), str(shift), bool(fixed), confirmed_at)
            for target, day, shift, fixed in self._connection.execute(
                """
                SELECT shift_month_target_id, assignment_date, shift_type_id, is_fixed
                FROM shift_version_assignments
                WHERE shift_month_id = ? AND version = ?
                ORDER BY shift_month_target_id, assignment_date
                """,
                (shift_month_id, version),
            )
        )
        request_rows = self._connection.execute(
            """
            SELECT shift_request_id, shift_month_target_id, request_date, request_type,
                   shift_type_id, start_time, end_time, ends_next_day, priority,
                   entered_by_staff_id, entered_by_name_snapshot, entered_at
            FROM shift_version_requests
            WHERE shift_month_id = ? AND version = ?
            ORDER BY shift_month_target_id, request_date, shift_request_id
            """,
            (shift_month_id, version),
        )
        requests = tuple(
            ShiftRequest(
                str(request_id),
                str(target),
                str(day),
                str(kind),
                None if shift is None else str(shift),
                None if start is None else str(start),
                None if end is None else str(end),
                bool(next_day),
                None if priority is None else str(priority),
                str(staff),
                str(name),
                str(entered_at),
            )
            for (
                request_id,
                target,
                day,
                kind,
                shift,
                start,
                end,
                next_day,
                priority,
                staff,
                name,
                entered_at,
            ) in request_rows
        )
        slot_rows = self._connection.execute(
            """
            SELECT support_slot_id, slot_date, start_time, end_time, staff_count,
                   source_name, staff_name, notes, status, attributes_json
            FROM shift_version_support_slots
            WHERE shift_month_id = ? AND version = ?
            ORDER BY slot_date, support_slot_id
            """,
            (shift_month_id, version),
        )
        slots = tuple(
            SupportSlot(
                str(slot_id),
                str(day),
                str(start),
                str(end),
                int(count),
                str(source),
                None if name is None else str(name),
                str(notes),
                str(status),
                tuple(str(attribute[0]) for attribute in json.loads(str(attributes))),
                confirmed_at,
                confirmed_at,
            )
            for (
                slot_id,
                day,
                start,
                end,
                count,
                source,
                name,
                notes,
                status,
                attributes,
            ) in slot_rows
        )
        return VersionEvaluationInputs(assignments, requests, slots)
