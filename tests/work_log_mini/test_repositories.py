from __future__ import annotations

from contextlib import closing
from datetime import date
from pathlib import Path

from work_log_mini.db.connection import connect
from work_log_mini.db.migrations import create_database
from work_log_mini.db.repositories import SQLiteJournalRepository


def test_journal_repository_returns_client_rows_in_business_date_order(tmp_path: Path) -> None:
    path = tmp_path / "work_log.db"
    create_database(path)
    with closing(connect(path)) as connection:
        connection.execute(
            "INSERT INTO journals VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "older",
                "client",
                "2026-03-31",
                1,
                "a" * 64,
                1,
                "2026-03-31 00:00:00",
                "2026-03-31 00:00:00",
                "staff",
                "担当者",
            ),
        )
        connection.execute(
            "INSERT INTO journals VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "newer",
                "client",
                "2026-04-01",
                2,
                "b" * 64,
                1,
                "2026-04-01 00:00:00",
                "2026-04-01 01:00:00",
                "staff",
                "担当者",
            ),
        )

        journals = SQLiteJournalRepository(connection).list_journals("client")

    assert [journal.journal_id for journal in journals] == ["newer", "older"]
    assert journals[0].business_date == date(2026, 4, 1)
    assert journals[0].revision == 2
    assert journals[0].updated_by_name == "担当者"
