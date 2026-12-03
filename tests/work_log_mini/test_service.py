from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from datetime import date

import pytest

from work_log_mini.core.content_hash import is_content_hash
from work_log_mini.core.contracts import (
    ClientRecord,
    IncidentPhotoRecord,
    IncidentStaffRecord,
    JournalFieldRecord,
    JournalListRecord,
    JournalRecord,
    StaffRecord,
    StoredIncidentRecord,
    TemplateFieldRecord,
)
from work_log_mini.core.errors import WorkLogError
from work_log_mini.core.service import WorkLogService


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
    def list_journals(self, client_id: str) -> list[JournalListRecord]:
        return (
            [JournalListRecord("journal", date(2026, 4, 1), 2, "2026-04-01 01:00:00", "担当")]
            if client_id == "a"
            else []
        )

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
    ) -> None:
        del journal_id, client_id, business_date, saved_at, staff_id
        del staff_name, content_hash, fields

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
        del journal_id, saved_at, staff_id, staff_name, content_hash, fields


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


def test_last_saved_staff_selection_is_validated_and_cleared_when_inactive() -> None:
    common = CommonSettings()
    saved: list[str] = []
    service = WorkLogService(
        common,
        Journals(),
        save_last_staff_id=saved.append,
    )

    assert service.get_last_saved_staff_id() is None
    service.set_last_saved_staff_id("staff")
    assert service.get_last_saved_staff_id() == "staff"
    assert saved == ["staff"]
    common.staff[0] = StaffRecord("staff", "担当", False)
    assert service.get_last_saved_staff_id() is None
    with pytest.raises(WorkLogError, match="無効"):
        service.set_last_saved_staff_id("staff")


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
