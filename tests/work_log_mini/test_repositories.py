from __future__ import annotations

import hashlib
import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Literal
from uuid import uuid4

import pytest

from work_log_mini.core.contracts import IncidentPhotoRecord, ProcessedPhoto
from work_log_mini.core.errors import WorkLogError
from work_log_mini.core.output_contracts import (
    JournalExportEntry,
    JournalExportPhoto,
    JournalExportRecord,
)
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


def test_incident_photo_repository_reorders_without_unique_conflicts(tmp_path: Path) -> None:
    path = tmp_path / "work_log.db"
    create_database(path)
    with closing(connect(path)) as connection:
        connection.execute(
            "INSERT INTO incidents VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "incident",
                "client",
                "2026-03-31 00:00:00",
                "2026-03-31 01:00:00",
                "対応",
                1,
                "staff",
                "担当",
                "2026-03-31 00:00:00",
                "2026-03-31 00:00:00",
            ),
        )
        repository = SQLiteJournalRepository(connection)

        def photo(photo_id: str, data: bytes, order: int) -> IncidentPhotoRecord:
            return IncidentPhotoRecord(
                photo_id=photo_id,
                processed_photo=ProcessedPhoto(
                    data, 10, 8, hashlib.sha256(data).hexdigest(), f"{photo_id}.jpg", None
                ),
                description=photo_id,
                include_in_submission=True,
                display_order=order,
            )

        first = photo("first", b"first", 0)
        second = photo("second", b"second", 1)
        repository.add_incident_photo("incident", first)
        repository.add_incident_photo("incident", second)
        repository.reorder_incident_photos("incident", ("second", "first"))

        reordered = repository.list_incident_photos("incident")
        assert [(item.photo_id, item.display_order) for item in reordered] == [
            ("second", 0),
            ("first", 1),
        ]

        repository.update_incident_photo(
            "incident",
            IncidentPhotoRecord(
                "second",
                second.processed_photo,
                "更新後",
                False,
                0,
            ),
        )
        assert repository.list_incident_photos("incident")[0].description == "更新後"
        repository.delete_incident_photo("incident", "first")
        assert [item.photo_id for item in repository.list_incident_photos("incident")] == ["second"]
        with pytest.raises(WorkLogError, match="写真"):
            repository.reorder_incident_photos("incident", ("missing",))
        with pytest.raises(WorkLogError, match="保存できません"):
            repository.add_incident_photo("incident", second)


def test_work_log_settings_repository_updates_photo_limit_and_database_checks_range(
    tmp_path: Path,
) -> None:
    path = tmp_path / "work_log.db"
    create_database(path)
    with closing(connect(path)) as connection:
        repository = SQLiteJournalRepository(connection)

        assert repository.get_max_photo_count() == 10
        repository.set_max_photo_count(50)
        assert repository.get_max_photo_count() == 50
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "UPDATE work_log_settings SET max_photo_count = 0 WHERE singleton = 1"
            )
        assert repository.get_max_photo_count() == 50


def _insert_export_journal(
    connection: sqlite3.Connection, journal_id: str, business_date: date, revision: int
) -> str:
    digest = str(revision) * 64
    connection.execute(
        "INSERT INTO journals VALUES (?, 'client', ?, ?, ?, 1, ?, ?, 'staff', '担当')",
        (
            journal_id,
            business_date.isoformat(),
            revision,
            digest,
            f"{business_date.isoformat()} 00:00:00",
            f"{business_date.isoformat()} 00:00:00",
        ),
    )
    for version in range(1, revision + 1):
        connection.execute(
            "INSERT INTO journal_revisions VALUES (?, ?, ?, 'staff', '担当', ?, 1, "
            "'journal_saved')",
            (
                journal_id,
                version,
                f"{business_date.isoformat()} 00:00:00",
                str(version) * 64,
            ),
        )
    return digest


def _export_record(
    export_type: Literal["daily_html", "daily_pdf", "monthly_pdf"],
    export_time: str,
    entries: tuple[JournalExportEntry, ...],
    period_start: date,
    period_end: date,
) -> JournalExportRecord:
    return JournalExportRecord(
        export_id=str(uuid4()),
        client_id="client",
        export_type=export_type,
        period_start_date=period_start,
        period_end_date=period_end,
        exported_at=export_time,
        exported_by_staff_id="staff",
        exported_by_name="担当",
        file_name="report.html" if export_type == "daily_html" else "report.pdf",
        byte_count=100,
        sha256="a" * 64,
        page_count=None if export_type == "daily_html" else 1,
        warnings_json="[]",
        entries=entries,
    )


def test_export_history_records_monthly_entries_and_returns_latest_pdf_only(
    tmp_path: Path,
) -> None:
    path = tmp_path / "work_log.db"
    create_database(path)
    with closing(connect(path)) as connection:
        first_hash = _insert_export_journal(connection, "journal-1", date(2026, 4, 1), 2)
        second_hash = _insert_export_journal(connection, "journal-2", date(2026, 4, 2), 1)
        repository = SQLiteJournalRepository(connection)
        photo = JournalExportPhoto("incident", "photo", 0, "b" * 64, "c" * 64)
        repository.record_export(
            _export_record(
                "daily_pdf",
                "2026-04-03 00:00:00",
                (JournalExportEntry("journal-1", date(2026, 4, 1), 1, "1" * 64),),
                date(2026, 4, 1),
                date(2026, 4, 1),
            )
        )
        repository.record_export(
            _export_record(
                "monthly_pdf",
                "2026-05-01 00:00:00",
                (
                    JournalExportEntry("journal-1", date(2026, 4, 1), 2, first_hash, (photo,)),
                    JournalExportEntry("journal-2", date(2026, 4, 2), 1, second_hash, (photo,)),
                ),
                date(2026, 4, 1),
                date(2026, 4, 30),
            )
        )
        repository.record_export(
            _export_record(
                "daily_html",
                "2026-06-01 00:00:00",
                (JournalExportEntry("journal-1", date(2026, 4, 1), 2, first_hash),),
                date(2026, 4, 1),
                date(2026, 4, 1),
            )
        )

        latest = repository.get_latest_pdf_export("journal-1")
        assert latest is not None
        assert latest.export_type == "monthly_pdf"
        assert latest.revision == 2
        assert latest.exported_at == "2026-05-01 00:00:00"
        second_latest = repository.get_latest_pdf_export("journal-2")
        assert second_latest is not None
        assert second_latest.export_id == latest.export_id
        assert second_latest.revision == 1
        assert repository.get_latest_pdf_export("missing") is None
        assert connection.execute("SELECT COUNT(*) FROM journal_exports").fetchone() == (3,)
        assert connection.execute("SELECT COUNT(*) FROM journal_export_entries").fetchone() == (4,)
        assert connection.execute("SELECT COUNT(*) FROM journal_export_photos").fetchone() == (2,)


def test_latest_pdf_uses_record_order_when_export_times_are_equal(tmp_path: Path) -> None:
    path = tmp_path / "work_log.db"
    create_database(path)
    with closing(connect(path)) as connection:
        digest = _insert_export_journal(connection, "journal", date(2026, 4, 1), 2)
        repository = SQLiteJournalRepository(connection)
        first = replace(
            _export_record(
                "daily_pdf",
                "2026-04-03 00:00:00",
                (JournalExportEntry("journal", date(2026, 4, 1), 1, "1" * 64),),
                date(2026, 4, 1),
                date(2026, 4, 1),
            ),
            export_id="ffffffff-ffff-4fff-8fff-ffffffffffff",
        )
        second = replace(
            first,
            export_id="00000000-0000-4000-8000-000000000001",
            entries=(JournalExportEntry("journal", date(2026, 4, 1), 2, digest),),
        )
        repository.record_export(first)
        repository.record_export(second)
        latest = repository.get_latest_pdf_export("journal")
        assert latest is not None
        assert (latest.export_id, latest.revision) == (second.export_id, 2)


def test_export_history_rolls_back_all_rows_and_converts_database_errors(
    tmp_path: Path,
) -> None:
    path = tmp_path / "work_log.db"
    create_database(path)
    with closing(connect(path)) as connection:
        digest = _insert_export_journal(connection, "journal", date(2026, 4, 1), 1)
        repository = SQLiteJournalRepository(connection)
        duplicate_photo = JournalExportPhoto("incident", "photo", 0, "b" * 64, "c" * 64)
        export = _export_record(
            "daily_pdf",
            "2026-04-02 00:00:00",
            (
                JournalExportEntry(
                    "journal",
                    date(2026, 4, 1),
                    1,
                    digest,
                    (duplicate_photo, duplicate_photo),
                ),
            ),
            date(2026, 4, 1),
            date(2026, 4, 1),
        )

        with pytest.raises(WorkLogError):
            repository.record_export(export)
        for table in (
            "journal_exports",
            "journal_export_entries",
            "journal_export_photos",
        ):
            assert connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone() == (0,)

        connection.close()
        with pytest.raises(WorkLogError):
            repository.record_export(export)


def test_export_history_can_participate_in_caller_transaction(tmp_path: Path) -> None:
    path = tmp_path / "work_log.db"
    create_database(path)
    with closing(connect(path)) as connection:
        digest = _insert_export_journal(connection, "journal", date(2026, 4, 1), 1)
        repository = SQLiteJournalRepository(connection)
        export = _export_record(
            "daily_pdf",
            "2026-04-02 00:00:00",
            (JournalExportEntry("journal", date(2026, 4, 1), 1, digest),),
            date(2026, 4, 1),
            date(2026, 4, 1),
        )

        with pytest.raises(WorkLogError, match="トランザクション"):
            repository.record_export_in_transaction(export)
        with pytest.raises(RuntimeError, match="失敗"), repository.transaction():
            repository.record_export_in_transaction(export)
            assert connection.execute("SELECT COUNT(*) FROM journal_exports").fetchone() == (1,)
            raise RuntimeError("失敗")
        assert connection.execute("SELECT COUNT(*) FROM journal_exports").fetchone() == (0,)
        assert connection.execute("SELECT COUNT(*) FROM journal_export_entries").fetchone() == (0,)
        with repository.transaction():
            repository.record_export_in_transaction(export)
        assert repository.get_latest_pdf_export("journal") is not None
