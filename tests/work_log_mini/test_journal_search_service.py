from __future__ import annotations

import hashlib
import sqlite3
from datetime import date, datetime
from pathlib import Path

import pytest

from work_log_mini.core.contracts import (
    ClientRecord,
    IncidentInput,
    IncidentPhotoInput,
    JournalFieldInput,
    JournalSearchQuery,
    ProcessedPhoto,
    StaffRecord,
    TemplateFieldRecord,
)
from work_log_mini.core.errors import WorkLogError
from work_log_mini.core.service import WorkLogService
from work_log_mini.db.connection import connect
from work_log_mini.db.migrations import create_database
from work_log_mini.db.repositories import SQLiteJournalRepository

CLIENT_ID = "client-a"
OTHER_CLIENT_ID = "client-b"
INACTIVE_CLIENT_ID = "client-inactive"
STAFF_ID = "staff"


class CommonSettings:
    def __init__(self, timezone: str = "Asia/Tokyo") -> None:
        self.timezone = timezone
        self.clients = [
            ClientRecord(CLIENT_ID, "建物 A", 0, True),
            ClientRecord(OTHER_CLIENT_ID, "建物 B", 1, True),
            ClientRecord(INACTIVE_CLIENT_ID, "旧建物", 2, False),
        ]
        self.staff = [StaffRecord(STAFF_ID, "担当者", True)]

    def list_clients(self, *, include_inactive: bool = False) -> list[ClientRecord]:
        return [client for client in self.clients if include_inactive or client.is_active]

    def list_staff(self, *, include_inactive: bool = False) -> list[StaffRecord]:
        return [staff for staff in self.staff if include_inactive or staff.is_active]

    def get_timezone(self) -> str:
        return self.timezone


def _create_service(
    path: Path, timezone: str = "Asia/Tokyo"
) -> tuple[WorkLogService, sqlite3.Connection]:
    create_database(path)
    connection = connect(path)
    return WorkLogService(CommonSettings(timezone), SQLiteJournalRepository(connection)), connection


def _photo(
    photo_id: str,
    description: str,
    display_order: int,
    include_in_submission: bool,
) -> IncidentPhotoInput:
    image = photo_id.encode()
    return IncidentPhotoInput(
        processed_photo=ProcessedPhoto(
            image_data=image,
            width=8,
            height=8,
            sha256=hashlib.sha256(image).hexdigest(),
            original_filename="filename-only.jpg",
            captured_at=None,
        ),
        description=description,
        include_in_submission=include_in_submission,
        display_order=display_order,
    )


def test_search_matches_template_values_and_notes_within_client_and_period(
    tmp_path: Path,
) -> None:
    service, connection = _create_service(tmp_path / "work_log.db")
    try:
        fields = [
            TemplateFieldRecord("first", "欄ラベル", "text", 0),
            TemplateFieldRecord("second", "別欄", "text", 1),
        ]
        other_fields = [
            TemplateFieldRecord("other-first", "欄ラベル", "text", 0),
            TemplateFieldRecord("other-second", "別欄", "text", 1),
        ]
        service.replace_template_fields(CLIENT_ID, fields)
        service.replace_template_fields(OTHER_CLIENT_ID, other_fields)

        older = service.create_journal(CLIENT_ID, date(2026, 3, 31), STAFF_ID)
        newer = service.create_journal(CLIENT_ID, date(2026, 4, 1), STAFF_ID)
        other_client = service.create_journal(OTHER_CLIENT_ID, date(2026, 4, 1), STAFF_ID)
        inactive_client = service.create_journal(OTHER_CLIENT_ID, date(2026, 4, 2), STAFF_ID)
        service.save_journal(
            older.journal_id,
            [JournalFieldInput("first", "テンケン", None), JournalFieldInput("second", None, None)],
            STAFF_ID,
        )
        service.save_journal(
            newer.journal_id,
            [
                JournalFieldInput("first", "テンケン", None),
                JournalFieldInput("second", None, "漏水"),
            ],
            STAFF_ID,
        )
        service.save_journal(
            other_client.journal_id,
            [
                JournalFieldInput("other-first", "テンケン", None),
                JournalFieldInput("other-second", None, "漏水"),
            ],
            STAFF_ID,
        )
        service.save_journal(
            inactive_client.journal_id,
            [
                JournalFieldInput("other-first", "テンケン", None),
                JournalFieldInput("other-second", None, "漏水"),
            ],
            STAFF_ID,
        )
        connection.execute(
            "UPDATE journals SET client_id = ? WHERE journal_id = ?",
            (INACTIVE_CLIENT_ID, inactive_client.journal_id),
        )

        results = service.search_journals(
            JournalSearchQuery(CLIENT_ID, date(2026, 4, 1), date(2026, 4, 1), "テンケン 漏水")
        )
        assert [result.journal_id for result in results] == [newer.journal_id]
        assert [(match.source_type, match.display_name) for match in results[0].matches] == [
            ("template_value", "テンプレート『欄ラベル』の値"),
            ("template_note", "テンプレート『別欄』の備考"),
        ]

        inactive_results = service.search_journals(
            JournalSearchQuery(INACTIVE_CLIENT_ID, None, None, "てんけん 漏水")
        )
        assert [result.journal_id for result in inactive_results] == [inactive_client.journal_id]

        empty_query_results = service.search_journals(
            JournalSearchQuery(CLIENT_ID, date(2026, 3, 31), date(2026, 4, 1), " \u3000")
        )
        assert [result.journal_id for result in empty_query_results] == [
            newer.journal_id,
            older.journal_id,
        ]
        assert all(not result.matches for result in empty_query_results)
    finally:
        connection.close()


def test_search_rejects_missing_client_and_invalid_periods(tmp_path: Path) -> None:
    service, connection = _create_service(tmp_path / "work_log.db")
    try:
        invalid_queries = [
            JournalSearchQuery("missing", None, None, "語句"),
            JournalSearchQuery(CLIENT_ID, date(2026, 4, 1), None, "語句"),
            JournalSearchQuery(CLIENT_ID, None, date(2026, 4, 1), "語句"),
            JournalSearchQuery(CLIENT_ID, date(2026, 4, 2), date(2026, 4, 1), "語句"),
        ]
        for query in invalid_queries:
            with pytest.raises(WorkLogError):
                service.search_journals(query)
    finally:
        connection.close()


def test_search_sources_exclude_labels_staff_and_photo_filenames_and_keep_source_order(
    tmp_path: Path,
) -> None:
    service, connection = _create_service(tmp_path / "work_log.db")
    try:
        service.replace_template_fields(
            CLIENT_ID,
            [TemplateFieldRecord("field", "除外ラベル", "text", 0)],
        )
        journal = service.create_journal(CLIENT_ID, date(2026, 4, 1), STAFF_ID)
        service.save_journal(
            journal.journal_id,
            [JournalFieldInput("field", "本文語", "備考語")],
            STAFF_ID,
        )
        service.create_handover_note("申し送り対象語", None, STAFF_ID)
        service.create_incident(
            CLIENT_ID,
            IncidentInput(
                datetime(2026, 4, 1, 9),
                datetime(2026, 4, 1, 9, 30),
                "早い事項語",
                (STAFF_ID,),
            ),
            STAFF_ID,
        )
        service.create_incident(
            CLIENT_ID,
            IncidentInput(
                datetime(2026, 4, 1, 10),
                datetime(2026, 4, 1, 11),
                "事項語",
                (STAFF_ID,),
                (
                    _photo("submitted", "写真語", 0, True),
                    _photo("not-submitted", "写真語", 1, False),
                ),
            ),
            STAFF_ID,
        )

        hit = service.search_journals(
            JournalSearchQuery(CLIENT_ID, None, None, "本文語 備考語 事項語 早い事項語 写真語")
        )[0]
        assert [match.source_type for match in hit.matches] == [
            "template_value",
            "template_note",
            "incident",
            "incident",
            "incident_photo",
            "incident_photo",
        ]
        assert [match.display_name for match in hit.matches] == [
            "テンプレート『除外ラベル』の値",
            "テンプレート『除外ラベル』の備考",
            "個別対応事項 2026-04-01 09:00 ～ 2026-04-01 09:30",
            "個別対応事項 2026-04-01 10:00 ～ 2026-04-01 11:00",
            "個別対応事項 2026-04-01 10:00 ～ 2026-04-01 11:00 の写真 1 (提出)",
            "個別対応事項 2026-04-01 10:00 ～ 2026-04-01 11:00 の写真 2 (非提出)",
        ]
        for excluded_text in (
            "除外ラベル",
            "担当者",
            "filename-only",
            "申し送り対象語",
        ):
            assert (
                service.search_journals(JournalSearchQuery(CLIENT_ID, None, None, excluded_text))
                == []
            )
    finally:
        connection.close()


def test_search_maps_incident_periods_to_created_business_days_across_dst(
    tmp_path: Path,
) -> None:
    service, connection = _create_service(tmp_path / "work_log.db", "America/New_York")
    try:
        for day in (7, 8):
            service.create_journal(CLIENT_ID, date(2026, 3, day), STAFF_ID)

        service.create_incident(
            CLIENT_ID,
            IncidentInput(
                datetime(2026, 3, 7, 23, 30),
                datetime(2026, 3, 8, 0, 0),
                "境界語",
                (STAFF_ID,),
            ),
            STAFF_ID,
        )
        service.create_incident(
            CLIENT_ID,
            IncidentInput(
                datetime(2026, 3, 8, 23, 30),
                datetime(2026, 3, 9, 0, 0),
                "夏時間語",
                (STAFF_ID,),
            ),
            STAFF_ID,
        )

        boundary_hits = service.search_journals(JournalSearchQuery(CLIENT_ID, None, None, "境界語"))
        assert [hit.business_date for hit in boundary_hits] == [date(2026, 3, 7)]

        dst_hits = service.search_journals(
            JournalSearchQuery(CLIENT_ID, date(2026, 3, 8), date(2026, 3, 9), "夏時間語")
        )
        assert [hit.business_date for hit in dst_hits] == [date(2026, 3, 8)]
        assert [journal.business_date for journal in service.list_journals(CLIENT_ID)] == [
            date(2026, 3, 8),
            date(2026, 3, 7),
        ]
    finally:
        connection.close()


def test_search_reflects_saved_latest_content(tmp_path: Path) -> None:
    service, connection = _create_service(tmp_path / "work_log.db")
    try:
        service.replace_template_fields(
            CLIENT_ID, [TemplateFieldRecord("field", "内容", "text", 0)]
        )
        journal = service.create_journal(CLIENT_ID, date(2026, 4, 1), STAFF_ID)
        service.save_journal(
            journal.journal_id, [JournalFieldInput("field", "旧語", None)], STAFF_ID
        )

        assert service.search_journals(JournalSearchQuery(CLIENT_ID, None, None, "旧語"))
        service.save_journal(
            journal.journal_id, [JournalFieldInput("field", "新語", None)], STAFF_ID
        )
        assert service.search_journals(JournalSearchQuery(CLIENT_ID, None, None, "旧語")) == []
        assert service.search_journals(JournalSearchQuery(CLIENT_ID, None, None, "新語"))
    finally:
        connection.close()
