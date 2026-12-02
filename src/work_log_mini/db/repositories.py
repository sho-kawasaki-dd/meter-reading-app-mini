from __future__ import annotations

import sqlite3
from collections.abc import Generator
from contextlib import contextmanager
from datetime import date

from work_log_mini.core.contracts import (
    JournalFieldRecord,
    JournalListRecord,
    JournalRecord,
    TemplateFieldRecord,
)
from work_log_mini.core.errors import WorkLogError
from work_log_mini.db.connection import transaction


class SQLiteJournalRepository:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    @contextmanager
    def transaction(self) -> Generator[None]:
        with transaction(self._connection):
            yield

    def list_journals(self, client_id: str) -> list[JournalListRecord]:
        rows = self._connection.execute(
            "SELECT journal_id, business_date, revision, updated_at, updated_by_name "
            "FROM journals WHERE client_id = ? ORDER BY business_date DESC",
            (client_id,),
        )
        return [
            JournalListRecord(
                journal_id=str(row[0]),
                business_date=date.fromisoformat(str(row[1])),
                revision=int(row[2]),
                updated_at=str(row[3]),
                updated_by_name=str(row[4]),
            )
            for row in rows
        ]

    def list_template_fields(self, client_id: str) -> list[TemplateFieldRecord]:
        rows = self._connection.execute(
            "SELECT field_id, label, input_type, display_order FROM client_template_fields "
            "WHERE client_id = ? ORDER BY display_order",
            (client_id,),
        )
        return [
            TemplateFieldRecord(str(row[0]), str(row[1]), str(row[2]), int(row[3])) for row in rows
        ]

    def replace_template_fields(self, client_id: str, fields: list[TemplateFieldRecord]) -> None:
        self._execute_write("DELETE FROM client_template_fields WHERE client_id = ?", (client_id,))
        self._executemany_write(
            "INSERT INTO client_template_fields "
            "(field_id, client_id, label, input_type, display_order) VALUES (?, ?, ?, ?, ?)",
            [
                (field.field_id, client_id, field.label, field.input_type, field.display_order)
                for field in fields
            ],
        )

    def get_journal(self, client_id: str, business_date: date) -> JournalRecord | None:
        row = self._connection.execute(
            "SELECT journal_id, client_id, business_date, revision, content_hash, updated_at, "
            "updated_by_name "
            "FROM journals WHERE client_id = ? AND business_date = ?",
            (client_id, business_date.isoformat()),
        ).fetchone()
        return None if row is None else self._journal_from_row(row)

    def get_journal_by_id(self, journal_id: str) -> JournalRecord | None:
        row = self._connection.execute(
            "SELECT journal_id, client_id, business_date, revision, content_hash, updated_at, "
            "updated_by_name "
            "FROM journals WHERE journal_id = ?",
            (journal_id,),
        ).fetchone()
        return None if row is None else self._journal_from_row(row)

    def list_content_incidents(
        self, client_id: str, start_utc: str, end_utc: str
    ) -> list[dict[str, object]]:
        incidents: list[dict[str, object]] = []
        rows = self._connection.execute(
            "SELECT incident_id, starts_at, ends_at, content, created_order FROM incidents "
            "WHERE client_id = ? AND starts_at < ? AND ends_at > ? "
            "ORDER BY starts_at, created_order",
            (client_id, end_utc, start_utc),
        )
        for row in rows:
            staff_names = [
                str(staff_row[0])
                for staff_row in self._connection.execute(
                    "SELECT staff_name FROM incident_staff WHERE incident_id = ? "
                    "ORDER BY display_order",
                    (row[0],),
                )
            ]
            incidents.append(
                {
                    "starts_at": str(row[1]),
                    "ends_at": str(row[2]),
                    "content": str(row[3]),
                    "staff_names": staff_names,
                }
            )
        return incidents

    def create_journal(
        self,
        *,
        journal_id: str,
        client_id: str,
        business_date: date,
        saved_at: str,
        staff_id: str,
        staff_name: str,
        content_hash: str,
        fields: list[JournalFieldRecord],
    ) -> None:
        self._execute_write(
            "INSERT INTO journals "
            "(journal_id, client_id, business_date, revision, content_hash, "
            "content_hash_version, created_at, updated_at, updated_by_staff_id, updated_by_name) "
            "VALUES (?, ?, ?, 1, ?, 1, ?, ?, ?, ?)",
            (
                journal_id,
                client_id,
                business_date.isoformat(),
                content_hash,
                saved_at,
                saved_at,
                staff_id,
                staff_name,
            ),
        )
        self._executemany_write(
            "INSERT INTO journal_fields "
            "(journal_id, field_id, label, input_type, display_order, value, note) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    journal_id,
                    field.field_id,
                    field.label,
                    field.input_type,
                    field.display_order,
                    field.value,
                    field.note,
                )
                for field in fields
            ],
        )
        self._execute_write(
            "INSERT INTO journal_revisions "
            "(journal_id, revision, saved_at, saved_by_staff_id, saved_by_name, "
            "content_hash, content_hash_version, reason) "
            "VALUES (?, 1, ?, ?, ?, ?, 1, 'journal_saved')",
            (journal_id, saved_at, staff_id, staff_name, content_hash),
        )

    def update_journal(
        self,
        *,
        journal_id: str,
        saved_at: str,
        staff_id: str,
        staff_name: str,
        content_hash: str,
        fields: list[JournalFieldRecord],
    ) -> None:
        current = self._connection.execute(
            "SELECT revision FROM journals WHERE journal_id = ?", (journal_id,)
        ).fetchone()
        if current is None:
            raise WorkLogError("日誌が見つかりません。")
        revision = int(current[0]) + 1
        self._execute_write("DELETE FROM journal_fields WHERE journal_id = ?", (journal_id,))
        self._executemany_write(
            "INSERT INTO journal_fields "
            "(journal_id, field_id, label, input_type, display_order, value, note) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    journal_id,
                    field.field_id,
                    field.label,
                    field.input_type,
                    field.display_order,
                    field.value,
                    field.note,
                )
                for field in fields
            ],
        )
        self._execute_write(
            "UPDATE journals SET revision = ?, content_hash = ?, content_hash_version = 1, "
            "updated_at = ?, updated_by_staff_id = ?, updated_by_name = ? "
            "WHERE journal_id = ?",
            (revision, content_hash, saved_at, staff_id, staff_name, journal_id),
        )
        self._execute_write(
            "INSERT INTO journal_revisions "
            "(journal_id, revision, saved_at, saved_by_staff_id, saved_by_name, "
            "content_hash, content_hash_version, reason) "
            "VALUES (?, ?, ?, ?, ?, ?, 1, 'journal_saved')",
            (journal_id, revision, saved_at, staff_id, staff_name, content_hash),
        )

    def _journal_from_row(self, row: tuple[object, ...]) -> JournalRecord:
        journal_id = str(row[0])
        fields = tuple(
            JournalFieldRecord(
                str(field_row[0]),
                str(field_row[1]),
                str(field_row[2]),
                self._integer(field_row[3]),
                None if field_row[4] is None else str(field_row[4]),
                None if field_row[5] is None else str(field_row[5]),
            )
            for field_row in self._connection.execute(
                "SELECT field_id, label, input_type, display_order, value, note "
                "FROM journal_fields WHERE journal_id = ? ORDER BY display_order",
                (journal_id,),
            )
        )
        return JournalRecord(
            journal_id=journal_id,
            client_id=str(row[1]),
            business_date=date.fromisoformat(str(row[2])),
            revision=self._integer(row[3]),
            content_hash=str(row[4]),
            updated_at=str(row[5]),
            updated_by_name=str(row[6]),
            fields=fields,
        )

    @staticmethod
    def _integer(value: object) -> int:
        if type(value) is not int:
            raise WorkLogError("業務日誌 DB の数値が不正です。")
        return value

    def _execute_write(self, query: str, values: tuple[object, ...]) -> None:
        try:
            self._connection.execute(query, values)
        except sqlite3.IntegrityError as error:
            raise WorkLogError(
                "業務日誌を保存できません。入力内容や重複を確認してください。"
            ) from error
        except sqlite3.DatabaseError as error:
            raise WorkLogError("業務日誌 DB の操作に失敗しました。") from error

    def _executemany_write(self, query: str, values: list[tuple[object, ...]]) -> None:
        try:
            self._connection.executemany(query, values)
        except sqlite3.IntegrityError as error:
            raise WorkLogError(
                "業務日誌を保存できません。入力内容や重複を確認してください。"
            ) from error
        except sqlite3.DatabaseError as error:
            raise WorkLogError("業務日誌 DB の操作に失敗しました。") from error
