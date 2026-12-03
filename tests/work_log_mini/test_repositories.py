from __future__ import annotations

import hashlib
import sqlite3
from contextlib import closing
from datetime import date
from pathlib import Path

import pytest

from work_log_mini.core.contracts import IncidentPhotoRecord, ProcessedPhoto
from work_log_mini.core.errors import WorkLogError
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
