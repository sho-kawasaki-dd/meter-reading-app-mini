from __future__ import annotations

from contextlib import closing
from datetime import date
from pathlib import Path

from work_log_mini.db.connection import connect
from work_log_mini.db.migrations import create_database
from work_log_mini.db.repositories import SQLiteJournalRepository


def test_search_repository_uses_constant_selects_and_never_reads_photo_blob(
    tmp_path: Path,
) -> None:
    path = tmp_path / "work_log.db"
    create_database(path)
    with closing(connect(path)) as connection:
        connection.execute(
            "INSERT INTO journals VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "journal",
                "client",
                "2026-04-01",
                2,
                "a" * 64,
                1,
                "2026-04-01 00:00:00",
                "2026-04-01 01:00:00",
                "staff",
                "担当",
            ),
        )
        connection.execute(
            "INSERT INTO journal_fields VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("journal", "field", "設備", "text", 0, "漏水", "確認済み"),
        )
        connection.execute(
            "INSERT INTO incidents VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "incident",
                "client",
                "2026-04-01 01:00:00",
                "2026-04-01 02:00:00",
                "点検",
                1,
                "staff",
                "担当",
                "2026-04-01 00:00:00",
                "2026-04-01 00:00:00",
            ),
        )
        connection.execute(
            "INSERT INTO incident_photos VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "photo",
                "incident",
                b"large image payload",
                "jpeg",
                8,
                8,
                19,
                "b" * 64,
                "original.jpg",
                None,
                "写真説明",
                0,
                0,
            ),
        )

        statements: list[str] = []
        connection.set_trace_callback(statements.append)
        repository = SQLiteJournalRepository(connection)
        journals, field_sources = repository.list_journal_search_data(
            "client", date(2026, 4, 1), date(2026, 4, 1)
        )
        incidents = repository.list_journal_search_incidents(
            "client", "2026-04-01 00:00:00", "2026-04-02 00:00:00"
        )
        connection.set_trace_callback(None)

        selects = [
            statement for statement in statements if statement.lstrip().upper().startswith("SELECT")
        ]
        assert len(selects) == 2
        assert all("image_data" not in statement.lower() for statement in selects)
        assert [journal.journal_id for journal in journals] == ["journal"]
        assert [(source.source_type, source.order_key) for source in field_sources] == [
            ("template_value", (0, 0, 0)),
            ("template_note", (0, 0, 1)),
        ]
        assert len(incidents) == 1
        assert [
            (photo.description, photo.include_in_submission) for photo in incidents[0].photos
        ] == [("写真説明", False)]


def test_search_repository_periods_are_inclusive_for_journals_and_half_open_for_incidents(
    tmp_path: Path,
) -> None:
    path = tmp_path / "work_log.db"
    create_database(path)
    with closing(connect(path)) as connection:
        for journal_id, business_date in (
            ("before", "2026-03-31"),
            ("within", "2026-04-01"),
            ("after", "2026-04-02"),
        ):
            connection.execute(
                "INSERT INTO journals VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    journal_id,
                    "client",
                    business_date,
                    1,
                    "c" * 64,
                    1,
                    "2026-04-01 00:00:00",
                    "2026-04-01 00:00:00",
                    "staff",
                    "担当",
                ),
            )
        for created_order, (incident_id, starts_at, ends_at) in enumerate(
            (
                ("overlap-before", "2026-03-31 23:00:00", "2026-04-01 00:30:00"),
                ("overlap-after", "2026-04-01 23:30:00", "2026-04-02 00:30:00"),
                ("touch-end", "2026-04-02 00:00:00", "2026-04-02 01:00:00"),
            ),
            start=1,
        ):
            connection.execute(
                "INSERT INTO incidents VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    incident_id,
                    "client",
                    starts_at,
                    ends_at,
                    "内容",
                    created_order,
                    "staff",
                    "担当",
                    "2026-04-01 00:00:00",
                    "2026-04-01 00:00:00",
                ),
            )

        repository = SQLiteJournalRepository(connection)
        journals, _ = repository.list_journal_search_data(
            "client", date(2026, 4, 1), date(2026, 4, 1)
        )
        incidents = repository.list_journal_search_incidents(
            "client", "2026-04-01 00:00:00", "2026-04-02 00:00:00"
        )

        assert [journal.journal_id for journal in journals] == ["within"]
        assert [incident.incident_id for incident in incidents] == [
            "overlap-before",
            "overlap-after",
        ]
