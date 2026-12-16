from __future__ import annotations

from collections.abc import Generator
from contextlib import closing, contextmanager
from datetime import date, datetime
from pathlib import Path

import pytest

from work_log_mini.core.content_hash import is_content_hash
from work_log_mini.core.contracts import (
    ClientRecord,
    HandoverNoteRecord,
    IncidentPhotoRecord,
    IncidentStaffRecord,
    JournalFieldRecord,
    JournalListRecord,
    JournalMeterItemRecord,
    JournalMeterItemReviewRecord,
    JournalRecord,
    JournalSearchIncidentRecord,
    JournalSearchSourceText,
    StaffRecord,
    StoredIncidentRecord,
    TemplateFieldRecord,
)
from work_log_mini.core.errors import WorkLogError
from work_log_mini.core.jma_daily_parser import WeatherField
from work_log_mini.core.service import WorkLogService
from work_log_mini.core.shift_contracts import JournalShiftReviewRecord
from work_log_mini.core.weather_contracts import (
    JournalWeatherFetchAttempt,
    JournalWeatherFetchedItem,
    JournalWeatherItemRecord,
    JournalWeatherItemReviewRecord,
)
from work_log_mini.db.connection import connect
from work_log_mini.db.integrity import validate_database
from work_log_mini.db.migrations import create_database
from work_log_mini.db.repositories import SQLiteJournalRepository


class CommonSettings:
    def __init__(self) -> None:
        self.staff = [StaffRecord("staff", "担当", True)]

    def list_clients(self, *, include_inactive: bool = False) -> list[ClientRecord]:
        del include_inactive
        return [
            ClientRecord("b", "無効", 0, False),
            ClientRecord("z", "乙", 2, True),
            ClientRecord("a", "甲", 1, True),
        ]

    def get_timezone(self) -> str:
        return "Asia/Tokyo"

    def list_staff(self, *, include_inactive: bool = False) -> list[StaffRecord]:
        return [staff for staff in self.staff if include_inactive or staff.is_active]


class Journals:
    def list_journal_search_shift_snapshots(
        self, client_id: str, start_date: date | None, end_date: date | None
    ) -> list[tuple[str, str]]:
        del client_id, start_date, end_date
        return []

    def list_client_shift_settings(self) -> dict[str, bool]:
        return {}

    def save_client_shift_setting(self, client_id: str, enabled: bool, updated_at: str) -> None:
        del client_id, enabled, updated_at

    def get_journal_shift_snapshot(self, journal_id: str):
        del journal_id
        return None

    def save_journal_shift_snapshot(self, snapshot) -> None:
        del snapshot

    def delete_journal_shift_snapshot(self, journal_id: str) -> None:
        del journal_id

    def is_journal_shift_auto_import_opted_out(self, journal_id: str) -> bool:
        del journal_id
        return False

    def set_journal_shift_auto_import_opt_out(self, journal_id: str, recorded_at: str) -> None:
        del journal_id, recorded_at

    def clear_journal_shift_auto_import_opt_out(self, journal_id: str) -> None:
        del journal_id

    def get_latest_journal_shift_review(self, journal_id: str) -> JournalShiftReviewRecord | None:
        del journal_id
        return None

    def create_journal_shift_review(
        self,
        journal_id: str,
        *,
        selection: str,
        comparison_state: str,
        reviewed_snapshot_hash: str,
        reviewed_latest_hash: str,
        staff_id: str,
        staff_name: str,
        reviewed_at: str,
    ) -> None:
        del (
            journal_id,
            selection,
            comparison_state,
            reviewed_snapshot_hash,
            reviewed_latest_hash,
            staff_id,
            staff_name,
            reviewed_at,
        )

    def list_journal_search_weather_items(
        self, client_id: str, start_date: date | None, end_date: date | None
    ) -> list[tuple[str, str, str]]:
        del client_id, start_date, end_date
        return []

    def list_journal_search_meter_items(
        self, client_id: str, start_date: date | None, end_date: date | None
    ) -> list[tuple[str, int, str, str, str]]:
        del client_id, start_date, end_date
        return []

    def list_meter_content(self, journal_id: str) -> list[dict[str, object]]:
        del journal_id
        return []

    def list_weather_content(self, journal_id: str) -> list[dict[str, object]]:
        del journal_id
        return []

    def list_journal_weather_items(self, journal_id: str) -> list[JournalWeatherItemRecord]:
        del journal_id
        return []

    def list_journal_weather_hidden_items(self, journal_id: str) -> frozenset[WeatherField]:
        del journal_id
        return frozenset()

    def get_client_weather_hidden_items(self, client_id: str) -> frozenset[WeatherField]:
        del client_id
        return frozenset()

    def set_manual_weather_item(
        self, journal_id: str, item_id: WeatherField, value_json: str | None
    ) -> None:
        del journal_id, item_id, value_json

    def set_fetched_weather_item(
        self, journal_id: str, item: JournalWeatherFetchedItem, value_json: str, digest: str
    ) -> None:
        raise NotImplementedError

    def list_weather_fetch_attempts(self, journal_id: str) -> list[JournalWeatherFetchAttempt]:
        raise NotImplementedError

    def set_weather_fetch_attempt(
        self, journal_id: str, attempt: JournalWeatherFetchAttempt
    ) -> None:
        raise NotImplementedError

    def clear_weather_fetch_attempt(self, journal_id: str, role: str) -> None:
        raise NotImplementedError

    def get_latest_journal_weather_item_review(
        self, journal_id: str, item_id: WeatherField
    ) -> JournalWeatherItemReviewRecord | None:
        del journal_id, item_id
        return None

    def create_journal_weather_item_review(
        self,
        journal_id: str,
        item_id: WeatherField,
        *,
        selection: str,
        comparison_state: str,
        reviewed_snapshot_hash: str,
        reviewed_latest_hash: str,
        staff_id: str,
        staff_name: str,
        reviewed_at: str,
    ) -> None:
        del (
            journal_id,
            item_id,
            selection,
            comparison_state,
            reviewed_snapshot_hash,
            reviewed_latest_hash,
            staff_id,
            staff_name,
            reviewed_at,
        )

    def list_journal_meter_items(self, journal_id: str) -> list[JournalMeterItemRecord]:
        del journal_id
        return []

    def replace_journal_meter_items(
        self, journal_id: str, items: list[JournalMeterItemRecord]
    ) -> None:
        del journal_id, items

    def get_latest_journal_meter_item_review(
        self, journal_meter_item_id: str
    ) -> JournalMeterItemReviewRecord | None:
        del journal_meter_item_id
        return None

    def create_journal_meter_item_review(
        self,
        journal_meter_item_id: str,
        *,
        selection: str,
        comparison_state: str,
        reviewed_latest_hash: str | None,
        staff_id: str,
        staff_name: str,
        reviewed_at: str,
    ) -> None:
        del (
            journal_meter_item_id,
            selection,
            comparison_state,
            reviewed_latest_hash,
            staff_id,
            staff_name,
            reviewed_at,
        )

    def list_journals(self, client_id: str) -> list[JournalListRecord]:
        return (
            [JournalListRecord("journal", date(2026, 4, 1), 2, "2026-04-01 01:00:00", "担当")]
            if client_id == "a"
            else []
        )

    def list_journal_search_data(
        self, client_id: str, start_date: date | None, end_date: date | None
    ) -> tuple[list[JournalListRecord], list[JournalSearchSourceText]]:
        raise NotImplementedError

    def list_journal_search_incidents(
        self, client_id: str, start_utc: str | None, end_utc: str | None
    ) -> list[JournalSearchIncidentRecord]:
        raise NotImplementedError

    @contextmanager
    def transaction(self) -> Generator[None]:
        yield

    def list_template_fields(self, client_id: str) -> list[TemplateFieldRecord]:
        del client_id
        return []

    def replace_template_fields(self, client_id: str, fields: list[TemplateFieldRecord]) -> None:
        del client_id, fields

    def get_journal(self, client_id: str, business_date: date) -> JournalRecord | None:
        del client_id, business_date
        return None

    def get_journal_by_id(self, journal_id: str) -> JournalRecord | None:
        del journal_id
        return None

    def list_content_incidents(
        self, client_id: str, start_utc: str, end_utc: str
    ) -> list[dict[str, object]]:
        del client_id, start_utc, end_utc
        return []

    def list_incidents(
        self, client_id: str, start_utc: str, end_utc: str
    ) -> list[StoredIncidentRecord]:
        del client_id, start_utc, end_utc
        return []

    def get_incident_by_id(self, incident_id: str) -> StoredIncidentRecord | None:
        del incident_id
        return None

    def get_max_photo_count(self) -> int:
        return 10

    def set_max_photo_count(self, count: int) -> None:
        del count

    def list_handover_notes(
        self,
        staff_id: str | None,
        *,
        include_completed: bool,
        search_text: str,
    ) -> list[HandoverNoteRecord]:
        del staff_id, include_completed, search_text
        return []

    def count_unread_handover_notes(self, staff_id: str) -> int:
        del staff_id
        return 0

    def get_handover_note(
        self, note_id: str, staff_id: str | None = None
    ) -> HandoverNoteRecord | None:
        del note_id, staff_id
        return None

    def create_handover_note(
        self,
        *,
        note_id: str,
        content: str,
        due_date: date | None,
        staff_id: str,
        staff_name: str,
        changed_at: str,
    ) -> None:
        del note_id, content, due_date, staff_id, staff_name, changed_at

    def update_handover_note(
        self,
        *,
        note_id: str,
        content: str,
        due_date: date | None,
        staff_id: str,
        staff_name: str,
        changed_at: str,
    ) -> None:
        del note_id, content, due_date, staff_id, staff_name, changed_at

    def complete_handover_note(
        self, note_id: str, staff_id: str, staff_name: str, changed_at: str
    ) -> None:
        del note_id, staff_id, staff_name, changed_at

    def reopen_handover_note(
        self, note_id: str, staff_id: str, staff_name: str, changed_at: str
    ) -> None:
        del note_id, staff_id, staff_name, changed_at

    def delete_handover_note(
        self, note_id: str, staff_id: str, staff_name: str, changed_at: str
    ) -> None:
        del note_id, staff_id, staff_name, changed_at

    def mark_handover_note_read(self, note_id: str, staff_id: str, read_at: str) -> None:
        del note_id, staff_id, read_at

    def list_incident_photos(self, incident_id: str) -> tuple[IncidentPhotoRecord, ...]:
        del incident_id
        return ()

    def add_incident_photo(self, incident_id: str, photo: IncidentPhotoRecord) -> None:
        del incident_id, photo

    def update_incident_photo(self, incident_id: str, photo: IncidentPhotoRecord) -> None:
        del incident_id, photo

    def delete_incident_photo(self, incident_id: str, photo_id: str) -> None:
        del incident_id, photo_id

    def reorder_incident_photos(self, incident_id: str, photo_ids: tuple[str, ...]) -> None:
        del incident_id, photo_ids

    def create_incident(
        self,
        *,
        incident_id: str,
        client_id: str,
        starts_at: str,
        ends_at: str,
        content: str,
        saved_by_staff_id: str,
        saved_by_name: str,
        saved_at: str,
        staff: tuple[IncidentStaffRecord, ...],
    ) -> None:
        del (
            incident_id,
            client_id,
            starts_at,
            ends_at,
            content,
            saved_by_staff_id,
            saved_by_name,
            saved_at,
            staff,
        )

    def update_incident(
        self,
        *,
        incident_id: str,
        starts_at: str,
        ends_at: str,
        content: str,
        saved_by_staff_id: str,
        saved_by_name: str,
        saved_at: str,
        staff: tuple[IncidentStaffRecord, ...],
    ) -> None:
        del (
            incident_id,
            starts_at,
            ends_at,
            content,
            saved_by_staff_id,
            saved_by_name,
            saved_at,
            staff,
        )

    def delete_incident(self, incident_id: str) -> None:
        del incident_id

    def update_journal_for_incident(
        self,
        *,
        journal_id: str,
        saved_at: str,
        staff_id: str,
        staff_name: str,
        content_hash: str,
    ) -> None:
        del journal_id, saved_at, staff_id, staff_name, content_hash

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
        hidden_weather_items: frozenset[WeatherField],
    ) -> None:
        del journal_id, client_id, business_date, saved_at, staff_id
        del staff_name, content_hash, fields, hidden_weather_items

    def update_journal(
        self,
        *,
        journal_id: str,
        saved_at: str,
        staff_id: str,
        staff_name: str,
        content_hash: str,
        fields: list[JournalFieldRecord],
        reason: str = "journal_saved",
    ) -> None:
        del journal_id, saved_at, staff_id, staff_name, content_hash, fields, reason


def test_service_lists_all_clients_in_display_order() -> None:
    service = WorkLogService(CommonSettings(), Journals())

    assert [client.client_id for client in service.list_clients()] == ["b", "a", "z"]


def test_service_requires_a_client_before_listing_journals() -> None:
    service = WorkLogService(CommonSettings(), Journals())

    with pytest.raises(WorkLogError, match="クライアントを選択"):
        service.list_journals("")
    with pytest.raises(WorkLogError, match="クライアントを選択"):
        service.list_template_fields("")
    with pytest.raises(WorkLogError, match="クライアントを選択"):
        service.get_journal("", date(2026, 4, 1))
    assert service.list_journals("a")[0].revision == 2


def test_get_max_photo_count_rejects_invalid_persisted_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    journals = Journals()
    monkeypatch.setattr(journals, "get_max_photo_count", lambda: True)
    service = WorkLogService(CommonSettings(), journals)

    with pytest.raises(WorkLogError, match="上限枚数設定が不正"):
        service.get_max_photo_count()


def test_last_saved_staff_selection_is_validated_and_cleared_when_inactive() -> None:
    common = CommonSettings()
    saved: list[str | None] = []
    viewed: list[str | None] = []
    service = WorkLogService(
        common,
        Journals(),
        save_last_staff_id=saved.append,
        last_viewed_staff_id="staff",
        save_last_viewed_staff_id=viewed.append,
    )

    assert service.get_last_saved_staff_id() is None
    service.set_last_saved_staff_id("staff")
    assert service.get_last_saved_staff_id() == "staff"
    assert saved == ["staff"]
    assert service.get_last_viewed_staff_id() == "staff"
    service.set_last_viewed_staff_id("staff")
    assert viewed == ["staff"]
    assert service.get_last_saved_staff_id() == "staff"
    common.staff[0] = StaffRecord("staff", "担当", False)
    assert service.get_last_saved_staff_id() is None
    assert saved == ["staff", None]
    assert service.get_last_viewed_staff_id() is None
    assert viewed == ["staff", None]
    with pytest.raises(WorkLogError, match="無効"):
        service.set_last_saved_staff_id("staff")


def test_handover_lifecycle_tracks_versions_reads_and_history(tmp_path: Path) -> None:
    path = tmp_path / "work_log.db"
    create_database(path)
    common = CommonSettings()
    common.staff.append(StaffRecord("staff-2", "担当二", True))

    with closing(connect(path)) as connection:
        connection.execute(
            "INSERT INTO journals VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "journal",
                "client",
                "2026-04-01",
                1,
                "a" * 64,
                1,
                "2026-04-01 00:00:00",
                "2026-04-01 00:00:00",
                "staff",
                "担当",
            ),
        )
        connection.execute(
            "INSERT INTO journal_revisions VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "journal",
                1,
                "2026-04-01 00:00:00",
                "staff",
                "担当",
                "a" * 64,
                1,
                "journal_saved",
            ),
        )
        service = WorkLogService(common, SQLiteJournalRepository(connection))
        created = service.create_handover_note("  点検を引き継ぐ  ", date(2026, 4, 2), "staff")

        assert created.content == "点検を引き継ぐ"
        assert created.history[0].content == created.content
        assert created.read_at is not None
        assert service.count_unread_handover_notes("staff") == 0
        assert service.count_unread_handover_notes("staff-2") == 1
        assert service.list_handover_notes("staff-2", search_text="点検")[0].read_at is None
        assert service.list_handover_notes("staff-2", search_text="別件") == []
        unchanged = service.update_handover_note(
            created.note_id, created.content, created.due_date, "staff"
        )
        assert unchanged.content_version == 1
        assert len(unchanged.history) == 1

        service.mark_handover_note_read(created.note_id, "staff-2")
        read_at = service.list_handover_notes("staff-2")[0].read_at
        assert read_at is not None
        assert service.count_unread_handover_notes("staff-2") == 0
        service.mark_handover_note_read(created.note_id, "staff-2")
        assert service.list_handover_notes("staff-2")[0].read_at == read_at

        edited = service.update_handover_note(
            created.note_id, "点検完了後に報告", date(2026, 4, 3), "staff-2"
        )
        assert edited.content_version == 2
        assert edited.history[-1].content == "点検を引き継ぐ"
        assert edited.history[-1].changed_by_name == "担当二"
        assert edited.read_at is None
        assert service.count_unread_handover_notes("staff-2") == 1
        assert service.count_unread_handover_notes("staff") == 1

        service.mark_handover_note_read(created.note_id, "staff-2")
        due_only = service.update_handover_note(
            created.note_id, "点検完了後に報告", date(2026, 4, 4), "staff-2"
        )
        assert due_only.content_version == 2
        assert due_only.due_date == date(2026, 4, 4)
        assert due_only.read_at is not None

        service.complete_handover_note(created.note_id, "staff-2")
        completed = service.list_handover_notes(
            "staff-2", include_completed=True, search_text="報告"
        )[0]
        assert completed.state == "completed"
        assert completed.completed_by_name == "担当二"
        assert completed.completed_at is not None
        assert service.list_handover_notes("staff-2") == []
        assert service.count_unread_handover_notes("staff-2") == 0
        with pytest.raises(WorkLogError, match="状態が変更"):
            service.complete_handover_note(created.note_id, "staff-2")

        service.reopen_handover_note(created.note_id, "staff")
        assert service.list_handover_notes("staff-2")[0].state == "open"
        service.delete_handover_note(created.note_id, "staff-2")
        assert service.list_handover_notes("staff-2", include_completed=True) == []
        deleted = SQLiteJournalRepository(connection).get_handover_note(created.note_id, "staff-2")
        assert deleted is not None
        assert deleted.state == "deleted"
        assert deleted.deleted_by_name == "担当二"
        assert deleted.deleted_at is not None
        assert len(deleted.history) == 6
        assert deleted.history[-1].state == "open"
        assert connection.execute(
            "SELECT revision, content_hash FROM journals WHERE journal_id = 'journal'"
        ).fetchone() == (1, "a" * 64)
        validate_database(path)


def test_handover_service_rejects_empty_content_invalid_dates_and_inactive_staff(
    tmp_path: Path,
) -> None:
    path = tmp_path / "work_log.db"
    create_database(path)
    common = CommonSettings()
    common.staff.append(StaffRecord("inactive", "無効担当", False))
    with closing(connect(path)) as connection:
        service = WorkLogService(common, SQLiteJournalRepository(connection))

        with pytest.raises(WorkLogError, match="内容"):
            service.create_handover_note("  ", None, "staff")
        with pytest.raises(WorkLogError, match="期限"):
            service.create_handover_note("内容", datetime(2026, 4, 1), "staff")
        with pytest.raises(WorkLogError, match="担当者"):
            service.create_handover_note("内容", None, "inactive")


@pytest.mark.parametrize(
    ("field", "message"),
    [
        (TemplateFieldRecord("", "欄", "text", 0), "識別子"),
        (TemplateFieldRecord("id", " ", "text", 0), "ラベル"),
        (TemplateFieldRecord("id", "欄", "unknown", 0), "入力型"),
    ],
)
def test_template_validation_rejects_invalid_fields(
    field: TemplateFieldRecord, message: str
) -> None:
    service = WorkLogService(CommonSettings(), Journals())

    with pytest.raises(WorkLogError, match=message):
        service.replace_template_fields("a", [field])


def test_hash_validation_requires_exactly_64_lowercase_hex_digits() -> None:
    assert is_content_hash("a" * 64)
    assert not is_content_hash("A" * 64)
    assert not is_content_hash("a" * 62 + "  ")
