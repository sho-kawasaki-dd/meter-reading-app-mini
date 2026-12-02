from __future__ import annotations

import sqlite3
from datetime import date

from work_log_mini.core.contracts import JournalListRecord


class SQLiteJournalRepository:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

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
