from __future__ import annotations

import json
import sqlite3
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import replace
from datetime import date

from shift_mini.core.confirmation_contracts import (
    VersionAssignmentChange,
    VersionDraft,
    VersionEvaluationInputs,
    VersionHistoryEntry,
    VersionReference,
    VersionSupportChange,
    VersionSupportSlot,
    VersionTarget,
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

    def start_revision(self, shift_month_id: str, started_at: str) -> None:
        cursor = self._connection.execute(
            """
            UPDATE shift_months
            SET status = 'revising', revision_started_at = ?, updated_at = ?
            WHERE shift_month_id = ? AND status = 'confirmed'
            """,
            (started_at, started_at, shift_month_id),
        )
        if cursor.rowcount != 1:
            raise ValueError("確定済みの対象月だけ変更編集を開始できます。")

    def latest_version(self, shift_month_id: str) -> int:
        row = self._connection.execute(
            "SELECT MAX(version) FROM shift_month_versions WHERE shift_month_id = ?",
            (shift_month_id,),
        ).fetchone()
        return 0 if row is None or row[0] is None else int(row[0])

    def version_history(self, shift_month_id: str) -> tuple[VersionHistoryEntry, ...]:
        rows = self._connection.execute(
            """
            SELECT version, confirmed_at, confirmed_by_staff_id, confirmed_by_name_snapshot,
                   change_reason, required_violation_reason, unconfirmed_support_reason,
                   snapshot_sha256, content_sha256, evaluation_json,
                   required_violation_count, warning_count, shortage_interval_count,
                   previous_month_id, previous_version, next_month_id, next_version
            FROM shift_month_versions
            WHERE shift_month_id = ?
            ORDER BY version DESC
            """,
            (shift_month_id,),
        ).fetchall()
        history: list[VersionHistoryEntry] = []
        for row in rows:
            version = int(row[0])
            assignment_changes = tuple(
                VersionAssignmentChange(
                    str(target_id),
                    str(staff_name),
                    str(assignment_date),
                    None if before_shift is None else str(before_shift),
                    None if after_shift is None else str(after_shift),
                )
                for (
                    target_id,
                    staff_name,
                    assignment_date,
                    before_shift,
                    after_shift,
                ) in self._connection.execute(
                    """
                    SELECT changes.shift_month_target_id, target.staff_name_snapshot,
                           changes.assignment_date, changes.before_shift_type_id,
                           changes.after_shift_type_id
                    FROM shift_version_assignment_changes AS changes
                    JOIN shift_version_targets AS target
                      USING (shift_month_id, version, shift_month_target_id)
                    WHERE changes.shift_month_id = ? AND changes.version = ?
                    ORDER BY changes.assignment_date, target.display_order,
                             changes.shift_month_target_id
                    """,
                    (shift_month_id, version),
                )
            )
            support_changes = tuple(
                VersionSupportChange(
                    str(slot_id),
                    str(change_type),
                    None if before_json is None else str(before_json),
                    str(after_json),
                )
                for slot_id, change_type, before_json, after_json in self._connection.execute(
                    """
                    SELECT support_slot_id, change_type, before_json, after_json
                    FROM shift_version_support_changes
                    WHERE shift_month_id = ? AND version = ?
                    ORDER BY support_slot_id
                    """,
                    (shift_month_id, version),
                )
            )
            previous = None if row[13] is None else VersionReference(str(row[13]), int(row[14]))
            following = None if row[15] is None else VersionReference(str(row[15]), int(row[16]))
            history.append(
                VersionHistoryEntry(
                    shift_month_id,
                    version,
                    str(row[1]),
                    str(row[2]),
                    str(row[3]),
                    None if row[4] is None else str(row[4]),
                    None if row[5] is None else str(row[5]),
                    None if row[6] is None else str(row[6]),
                    str(row[7]),
                    str(row[8]),
                    str(row[9]),
                    int(row[10]),
                    int(row[11]),
                    int(row[12]),
                    previous,
                    following,
                    assignment_changes,
                    support_changes,
                )
            )
        return tuple(history)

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

    def version_targets(self, shift_month_id: str, version: int) -> tuple[VersionTarget, ...]:
        return tuple(
            VersionTarget(
                str(target_id),
                str(shift_target_id),
                str(staff_id),
                str(name),
                int(display_order),
            )
            for target_id, shift_target_id, staff_id, name, display_order in (
                self._connection.execute(
                    """
                SELECT shift_month_target_id, shift_target_id, staff_id,
                       staff_name_snapshot, display_order
                FROM shift_version_targets
                WHERE shift_month_id = ? AND version = ?
                ORDER BY display_order, shift_month_target_id
                """,
                    (shift_month_id, version),
                )
            )
        )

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

    def version_support_slots(
        self, shift_month_id: str, version: int
    ) -> tuple[VersionSupportSlot, ...]:
        rows = self._connection.execute(
            """
            SELECT slot.support_slot_id, slot.slot_date, slot.start_time, slot.end_time,
                   slot.staff_count, slot.source_name, slot.staff_name, slot.notes,
                   slot.status, slot.attributes_json, version.confirmed_at
            FROM shift_version_support_slots AS slot
            JOIN shift_month_versions AS version
              USING (shift_month_id, version)
            WHERE slot.shift_month_id = ? AND slot.version = ?
            ORDER BY slot.slot_date, slot.support_slot_id
            """,
            (shift_month_id, version),
        )
        return tuple(
            VersionSupportSlot(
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
                    str(confirmed_at),
                    str(confirmed_at),
                ),
                tuple(
                    (str(attribute_id), str(attribute_name))
                    for attribute_id, attribute_name in json.loads(str(attributes))
                ),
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
                confirmed_at,
            ) in rows
        )

    def save_revision_changes(
        self,
        shift_month_id: str,
        version: int,
        assignment_changes: tuple[dict[str, object], ...],
        support_changes: tuple[dict[str, object], ...],
    ) -> None:
        self._connection.executemany(
            """
            INSERT INTO shift_version_assignment_changes (
                shift_month_id, version, shift_month_target_id, assignment_date,
                before_shift_type_id, after_shift_type_id
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                (
                    shift_month_id,
                    version,
                    item["shift_month_target_id"],
                    item["assignment_date"],
                    item["before_shift_type_id"],
                    item["after_shift_type_id"],
                )
                for item in assignment_changes
            ),
        )
        self._connection.executemany(
            """
            INSERT INTO shift_version_support_changes (
                shift_month_id, version, support_slot_id, change_type, before_json, after_json
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                (
                    shift_month_id,
                    version,
                    item["support_slot_id"],
                    item["change_type"],
                    None if item["before"] is None else canonical_json(item["before"]),
                    canonical_json(item["after"]),
                )
                for item in support_changes
            ),
        )

    def restore_revision(
        self,
        shift_month_id: str,
        assignments: tuple[ShiftAssignment, ...],
        support_slots: tuple[SupportSlot, ...],
        updated_at: str,
    ) -> None:
        self._connection.execute(
            """
            DELETE FROM shift_assignments
            WHERE shift_month_target_id IN (
                SELECT shift_month_target_id FROM shift_month_targets WHERE shift_month_id = ?
            )
            """,
            (shift_month_id,),
        )
        self._connection.executemany(
            "INSERT INTO shift_assignments VALUES (?, ?, ?, ?, ?)",
            (
                (
                    item.shift_month_target_id,
                    item.assignment_date,
                    item.shift_type_id,
                    int(item.is_fixed),
                    updated_at,
                )
                for item in assignments
            ),
        )

        month_row = self._connection.execute(
            "SELECT target_month FROM shift_months WHERE shift_month_id = ?",
            (shift_month_id,),
        ).fetchone()
        if month_row is None:
            raise ValueError("対象月が見つかりません。")
        restored = {item.support_slot_id: item for item in support_slots}
        current = self._masters.list_support_slots(
            f"{month_row[0]}-01", _next_month_first_day(str(month_row[0]))
        )
        for item in current:
            if item.support_slot_id not in restored:
                if self.support_slot_in_any_version(item.support_slot_id):
                    raise ValueError("確定版に記録された応援枠を削除できません。")
                self._masters.delete_support_slot(item.support_slot_id)
        for item in support_slots:
            existing = self._masters.get_support_slot(item.support_slot_id)
            restored_item = replace(
                item,
                created_at=item.created_at if existing is None else existing.created_at,
                updated_at=updated_at,
            )
            self._masters.save_support_slot(restored_item, is_new=existing is None)

        self.set_month_status(shift_month_id, "confirmed", updated_at)

    def support_slot_in_any_version(self, support_slot_id: str) -> bool:
        return self._connection.execute(
            """
            SELECT EXISTS(
                SELECT 1 FROM shift_version_support_slots
                WHERE support_slot_id = ?
            )
            """,
            (support_slot_id,),
        ).fetchone() == (1,)


def _next_month_first_day(target_month: str) -> str:
    year, month = (int(value) for value in target_month.split("-"))
    next_year = year + int(month == 12)
    next_month = 1 if month == 12 else month + 1
    return f"{next_year:04d}-{next_month:02d}-01"
