from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import date
from pathlib import Path

import pytest

from building_manager_mini.core.settings_contracts import Client, Staff
from building_manager_mini.db.migrations import open_database as open_common_database
from building_manager_mini.db.settings_repository import SQLiteSettingsRepository, transaction
from work_log_mini.core.contracts import (
    ClientRecord,
    JournalFieldInput,
    StaffRecord,
    TemplateFieldRecord,
)
from work_log_mini.core.errors import WorkLogError
from work_log_mini.core.service import WorkLogService
from work_log_mini.db.connection import connect
from work_log_mini.db.integrity import validate_against_common, validate_database
from work_log_mini.db.migrations import create_database
from work_log_mini.db.repositories import SQLiteJournalRepository

CLIENT_ID = "00000000-0000-4000-8000-000000000001"
INACTIVE_CLIENT_ID = "00000000-0000-4000-8000-000000000003"
STAFF_ID = "00000000-0000-4000-8000-000000000002"


class CommonSettings:
    def __init__(self, timezone: str = "Asia/Tokyo") -> None:
        self.timezone = timezone
        self.clients = [
            ClientRecord(CLIENT_ID, "建物", 0, True),
            ClientRecord(INACTIVE_CLIENT_ID, "旧建物", 1, False),
        ]
        self.staff = [StaffRecord(STAFF_ID, "担当", True)]

    def list_clients(self, *, include_inactive: bool = False) -> list[ClientRecord]:
        return [client for client in self.clients if include_inactive or client.is_active]

    def list_staff(self, *, include_inactive: bool = False) -> list[StaffRecord]:
        return [staff for staff in self.staff if include_inactive or staff.is_active]

    def get_timezone(self) -> str:
        return self.timezone


class RecordingRepository(SQLiteJournalRepository):
    def __init__(self, connection: sqlite3.Connection) -> None:
        super().__init__(connection)
        self.incident_periods: list[tuple[str, str]] = []

    def list_content_incidents(
        self, client_id: str, start_utc: str, end_utc: str
    ) -> list[dict[str, object]]:
        self.incident_periods.append((start_utc, end_utc))
        return super().list_content_incidents(client_id, start_utc, end_utc)


def _create_service(
    path: Path,
    common: CommonSettings | None = None,
    repository_type: type[SQLiteJournalRepository] = SQLiteJournalRepository,
) -> tuple[WorkLogService, sqlite3.Connection, CommonSettings]:
    create_database(path)
    connection = connect(path)
    common_settings = common or CommonSettings()
    service = WorkLogService(common_settings, repository_type(connection))
    return service, connection, common_settings


def _template() -> list[TemplateFieldRecord]:
    return [
        TemplateFieldRecord("time-field", "開始時刻", "time", 0),
        TemplateFieldRecord("text-field", "作業内容", "text", 1),
        TemplateFieldRecord("number-field", "数量", "number", 2),
    ]


def test_template_snapshot_does_not_change_existing_journal(tmp_path: Path) -> None:
    service, connection, _ = _create_service(tmp_path / "work_log.db")
    try:
        service.replace_template_fields(CLIENT_ID, _template())
        original = service.create_journal(CLIENT_ID, date(2026, 4, 1), STAFF_ID)
        service.replace_template_fields(
            CLIENT_ID,
            [TemplateFieldRecord("new-field", "新しい欄", "text", 0)],
        )

        assert [(field.field_id, field.label) for field in original.fields] == [
            ("time-field", "開始時刻"),
            ("text-field", "作業内容"),
            ("number-field", "数量"),
        ]
        unchanged = service.get_journal(CLIENT_ID, date(2026, 4, 1))
        assert unchanged is not None
        assert unchanged.revision == 1
        assert unchanged.fields == original.fields
        next_day = service.create_journal(CLIENT_ID, date(2026, 4, 2), STAFF_ID)
        assert [(field.field_id, field.label) for field in next_day.fields] == [
            ("new-field", "新しい欄")
        ]
        assert connection.execute(
            "SELECT count(*) FROM journal_revisions WHERE journal_id = ?",
            (original.journal_id,),
        ).fetchone() == (1,)
    finally:
        connection.close()


def test_journal_versions_change_only_when_content_hash_changes(tmp_path: Path) -> None:
    service, connection, common = _create_service(tmp_path / "work_log.db")
    try:
        service.replace_template_fields(CLIENT_ID, _template())
        journal = service.create_journal(CLIENT_ID, date(2026, 4, 1), STAFF_ID)
        common.staff[0] = StaffRecord(STAFF_ID, "改名後", True)
        saved = service.save_journal(
            journal.journal_id,
            [
                JournalFieldInput("time-field", "09:05", None),
                JournalFieldInput("text-field", "巡回・点検", "記録"),
                JournalFieldInput("number-field", "1.25", None),
            ],
            STAFF_ID,
        )
        assert saved.revision == 2
        assert saved.fields[1].value == "巡回・点検"
        assert saved.fields[1].note == "記録"
        no_change = service.save_journal(
            journal.journal_id,
            [
                JournalFieldInput("time-field", "09:05", None),
                JournalFieldInput("text-field", "巡回・点検", "記録"),
                JournalFieldInput("number-field", "1.25", None),
            ],
            STAFF_ID,
        )
        assert no_change.revision == 2
        assert no_change.updated_at == saved.updated_at
        assert connection.execute(
            "SELECT revision, saved_by_name FROM journal_revisions "
            "WHERE journal_id = ? ORDER BY revision",
            (journal.journal_id,),
        ).fetchall() == [(1, "担当"), (2, "改名後")]
        assert no_change.updated_by_name == "改名後"
        validate_database(tmp_path / "work_log.db")
    finally:
        connection.close()


@pytest.mark.parametrize(
    ("field_id", "value"),
    [
        ("time-field", "24:00"),
        ("number-field", "1e2"),
        ("number-field", "-0.00"),
        ("number-field", "NaN"),
    ],
)
def test_invalid_values_are_rejected_without_changing_the_journal(
    tmp_path: Path, field_id: str, value: str
) -> None:
    service, connection, _ = _create_service(tmp_path / "work_log.db")
    try:
        service.replace_template_fields(CLIENT_ID, _template())
        journal = service.create_journal(CLIENT_ID, date(2026, 4, 1), STAFF_ID)
        inputs = [JournalFieldInput(field.field_id, None, None) for field in journal.fields]
        inputs = [
            JournalFieldInput(
                item.field_id, value if item.field_id == field_id else item.value, None
            )
            for item in inputs
        ]
        with pytest.raises(WorkLogError):
            service.save_journal(journal.journal_id, inputs, STAFF_ID)
        assert service.get_journal(CLIENT_ID, date(2026, 4, 1)) == journal
        assert connection.execute(
            "SELECT revision FROM journals WHERE journal_id = ?", (journal.journal_id,)
        ).fetchone() == (1,)
    finally:
        connection.close()


def test_duplicate_journal_is_rejected_by_service_and_unique_constraint(tmp_path: Path) -> None:
    service, connection, _ = _create_service(tmp_path / "work_log.db")
    try:
        journal = service.create_journal(CLIENT_ID, date(2026, 4, 1), STAFF_ID)
        with pytest.raises(WorkLogError, match="既にあります"):
            service.create_journal(CLIENT_ID, date(2026, 4, 1), STAFF_ID)
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "INSERT INTO journals "
                "(journal_id, client_id, business_date, revision, content_hash, "
                "content_hash_version, created_at, updated_at, updated_by_staff_id, "
                "updated_by_name) VALUES (?, ?, ?, 1, ?, 1, ?, ?, ?, ?)",
                (
                    "duplicate",
                    CLIENT_ID,
                    "2026-04-01",
                    journal.content_hash,
                    "2026-04-01 00:00:00",
                    "2026-04-01 00:00:00",
                    STAFF_ID,
                    "担当",
                ),
            )
    finally:
        connection.close()


def test_inactive_client_and_staff_cannot_be_used_for_changes(tmp_path: Path) -> None:
    service, connection, common = _create_service(tmp_path / "work_log.db")
    try:
        with pytest.raises(WorkLogError, match="閲覧専用"):
            service.replace_template_fields(INACTIVE_CLIENT_ID, _template())
        with pytest.raises(WorkLogError, match="閲覧専用"):
            service.create_journal(INACTIVE_CLIENT_ID, date(2026, 4, 1), STAFF_ID)

        journal = service.create_journal(CLIENT_ID, date(2026, 4, 1), STAFF_ID)
        common.staff[0] = StaffRecord(STAFF_ID, "担当", False)
        with pytest.raises(WorkLogError, match="担当者が無効"):
            service.save_journal(
                journal.journal_id,
                [JournalFieldInput(field.field_id, "値", None) for field in journal.fields],
                STAFF_ID,
            )
    finally:
        connection.close()


def test_service_hash_matches_database_integrity_and_uses_local_dst_boundaries(
    tmp_path: Path,
) -> None:
    common = CommonSettings("America/New_York")
    work_log_path = tmp_path / "work_log.db"
    create_database(work_log_path)
    connection = connect(work_log_path)
    recording_repository = RecordingRepository(connection)
    service = WorkLogService(common, recording_repository)
    common_path = tmp_path / "common.db"
    with closing(open_common_database(common_path)) as common_connection:
        repository = SQLiteSettingsRepository(common_connection)
        with transaction(common_connection):
            repository.insert_client(Client(CLIENT_ID, "建物", 0, True))
            repository.insert_staff(Staff(STAFF_ID, "担当", True, ""))
            repository.set_timezone("America/New_York")
    try:
        service.replace_template_fields(CLIENT_ID, _template())
        journal = service.create_journal(CLIENT_ID, date(2026, 3, 8), STAFF_ID)
        assert recording_repository.incident_periods == [
            ("2026-03-08 05:00:00", "2026-03-09 04:00:00")
        ]
        validate_against_common(tmp_path / "work_log.db", common_path)
        assert connection.execute(
            "SELECT business_date FROM journals WHERE journal_id = ?", (journal.journal_id,)
        ).fetchone() == ("2026-03-08",)
    finally:
        connection.close()


def test_service_reads_timezone_once_when_creating_journal(tmp_path: Path) -> None:
    class ChangingTimezoneSettings(CommonSettings):
        timezone_reads = 0

        def get_timezone(self) -> str:
            self.timezone_reads += 1
            return "UTC" if self.timezone_reads == 1 else "America/New_York"

    common = ChangingTimezoneSettings()
    path = tmp_path / "work_log.db"
    create_database(path)
    connection = connect(path)
    repository = RecordingRepository(connection)
    service = WorkLogService(common, repository)
    try:
        service.create_journal(CLIENT_ID, date(2026, 3, 8), STAFF_ID)
        assert common.timezone_reads == 1
        assert repository.incident_periods == [("2026-03-08 00:00:00", "2026-03-09 00:00:00")]
        assert connection.execute("SELECT count(*) FROM journals").fetchone() == (1,)
    finally:
        connection.close()
