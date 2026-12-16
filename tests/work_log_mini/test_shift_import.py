from __future__ import annotations

import json
from contextlib import closing
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

import shift_mini.public_api as shift_public_api
from shift_mini.public_api.contracts import (
    ShiftPublicApiDescription,
    ShiftPublicApiError,
    ShiftPublicApiErrorCode,
    ShiftPublicReadResponse,
)
from shift_mini.public_api.reader import create_reader as create_public_reader
from tests.shift_mini.test_public_api import _create_month
from work_log_mini.core.content_hash import calculate_content_hash, is_content_hash
from work_log_mini.core.contracts import (
    ClientRecord,
    JournalSearchQuery,
    StaffRecord,
)
from work_log_mini.core.errors import WorkLogError
from work_log_mini.core.service import WorkLogService
from work_log_mini.core.shift_contracts import (
    ShiftApiDescription,
    ShiftReadDay,
    ShiftReadError,
    ShiftReadErrorCode,
    ShiftReadResponse,
)
from work_log_mini.core.shift_values import format_shift_snapshot, validate_shift_snapshot
from work_log_mini.db.connection import connect
from work_log_mini.db.integrity import validate_database
from work_log_mini.db.migrations import create_database
from work_log_mini.db.repositories import SQLiteJournalRepository
from work_log_mini.shift_adapter import _convert_day, _convert_error, create_shift_reader

CLIENT_ID = "00000000-0000-4000-8000-000000000001"
STAFF_ID = "00000000-0000-4000-8000-000000000002"


class _CommonSettings:
    def list_clients(self, *, include_inactive: bool = False) -> list[ClientRecord]:
        del include_inactive
        return [
            ClientRecord(CLIENT_ID, "現場", 0, True),
            ClientRecord("00000000-0000-4000-8000-000000000003", "旧現場", 1, False),
        ]

    def list_staff(self, *, include_inactive: bool = False) -> list[StaffRecord]:
        del include_inactive
        return [StaffRecord(STAFF_ID, "担当", True)]

    def get_timezone(self) -> str:
        return "Asia/Tokyo"


class _FailingPublicReader:
    def __init__(self, error: Exception) -> None:
        self._error = error

    def describe(self) -> ShiftPublicApiDescription:
        raise self._error

    def read_days(self, start: date, end: date) -> ShiftPublicReadResponse:
        del start, end
        raise self._error


def _service(path: Path, reader=None) -> WorkLogService:
    create_database(path)
    connection = connect(path)
    return WorkLogService(
        _CommonSettings(),
        SQLiteJournalRepository(connection),
        shift_reader=reader,
        clock=lambda: datetime(2027, 4, 2, tzinfo=UTC),
    )


def test_shift_import_persists_snapshot_removal_opt_out_and_search(tmp_path: Path) -> None:
    shift_path = tmp_path / "shift.db"
    _create_month(shift_path, status="confirmed")
    work_log_path = tmp_path / "work-log.db"
    service = _service(work_log_path, create_shift_reader(shift_path))
    journal = service.create_journal(CLIENT_ID, date(2027, 4, 1), STAFF_ID)
    original_hash = journal.content_hash

    assert not service.get_client_shift_setting(CLIENT_ID)
    initial_journal = service.get_journal(CLIENT_ID, journal.business_date)
    assert initial_journal is not None
    assert initial_journal.revision == 1
    settings = list(service.list_client_shift_settings())
    settings[0] = replace(settings[0], include_in_daily_report=True)
    service.save_client_shift_settings(settings)
    assert service.get_client_shift_setting(CLIENT_ID)
    configured_journal = service.get_journal(CLIENT_ID, journal.business_date)
    assert configured_journal is not None
    assert configured_journal.revision == 1
    assert not settings[1].is_active

    snapshot = service.fetch_journal_shift_snapshot(journal.journal_id)
    assert snapshot.status == "confirmed"
    assert is_content_hash(snapshot.daily_content_hash)
    formatted_snapshot = format_shift_snapshot(snapshot.value_json)
    assert ": " in formatted_snapshot
    assert "担当者" in formatted_snapshot
    saved = service.save_journal(journal.journal_id, [], STAFF_ID, shift_snapshot=snapshot)
    assert saved.revision == 2
    assert saved.content_hash != original_hash

    with closing(connect(work_log_path)) as connection:
        assert connection.execute(
            "SELECT reason FROM journal_revisions WHERE journal_id = ? ORDER BY revision DESC",
            (journal.journal_id,),
        ).fetchone() == ("shift_imported",)
    hits = service.search_journals(
        JournalSearchQuery(
            CLIENT_ID,
            date(2027, 4, 1),
            date(2027, 4, 1),
            "担当者",
        )
    )
    assert [hit.journal_id for hit in hits] == [journal.journal_id]
    assert hits[0].matches[0].source_type == "shift"

    removed = service.save_journal(journal.journal_id, [], STAFF_ID, remove_shift_snapshot=True)
    assert removed.revision == 3
    assert removed.content_hash == original_hash
    assert service.get_journal_shift_snapshot(journal.journal_id) is None
    assert service.is_journal_shift_auto_import_opted_out(journal.journal_id)
    reimported = service.fetch_journal_shift_snapshot(journal.journal_id)
    saved_again = service.save_journal(journal.journal_id, [], STAFF_ID, shift_snapshot=reimported)
    assert saved_again.revision == 4
    assert not service.is_journal_shift_auto_import_opted_out(journal.journal_id)
    validate_database(work_log_path)


def test_shift_adapter_maps_missing_database_error_and_month_missing_reason(
    tmp_path: Path,
) -> None:
    missing = create_shift_reader(tmp_path / "missing.db")
    with pytest.raises(ShiftReadError) as error:
        missing.read_days(date(2027, 4, 1), date(2027, 4, 1))
    assert error.value.code is ShiftReadErrorCode.DATABASE_NOT_FOUND
    assert ShiftPublicApiErrorCode.DATABASE_NOT_FOUND.value == error.value.code.value

    shift_path = tmp_path / "shift.db"
    _create_month(shift_path, status="confirmed")
    reader = create_shift_reader(shift_path)
    assert reader.describe().api_version == 1
    missing_month = reader.read_days(date(2027, 3, 31), date(2027, 3, 31)).days[0]
    assert missing_month.status == "unconfirmed"
    assert missing_month.unconfirmed_reason == "no_month"
    assert missing_month.daily_content_hash == calculate_content_hash(
        json.loads(missing_month.value_json)
    )
    assert format_shift_snapshot(missing_month.value_json) == "シフト未確定"


@pytest.mark.parametrize("operation", ["describe", "read_days"])
def test_shift_adapter_converts_public_api_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    public_error = ShiftPublicApiError(
        ShiftPublicApiErrorCode.UNSUPPORTED_SCHEMA_VERSION,
        "未対応のシフト DB です。",
    )
    reader = _FailingPublicReader(public_error)
    monkeypatch.setattr(shift_public_api, "create_reader", lambda path: reader)
    adapted = create_shift_reader(tmp_path / "shift.db")

    with pytest.raises(ShiftReadError) as error:
        if operation == "describe":
            adapted.describe()
        else:
            adapted.read_days(date(2027, 4, 1), date(2027, 4, 1))
    assert error.value.code is ShiftReadErrorCode.UNSUPPORTED_SCHEMA_VERSION


@pytest.mark.parametrize("operation", ["describe", "read_days"])
def test_shift_adapter_reraises_unexpected_public_api_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    reader = _FailingPublicReader(RuntimeError("unexpected"))
    monkeypatch.setattr(shift_public_api, "create_reader", lambda path: reader)
    adapted = create_shift_reader(tmp_path / "shift.db")

    with pytest.raises(RuntimeError, match="unexpected"):
        if operation == "describe":
            adapted.describe()
        else:
            adapted.read_days(date(2027, 4, 1), date(2027, 4, 1))


def test_shift_adapter_rejects_malformed_and_noncanonical_public_data(tmp_path: Path) -> None:
    shift_path = tmp_path / "shift.db"
    _create_month(shift_path, status="confirmed")
    response = create_public_reader(shift_path).read_days(date(2027, 4, 1), date(2027, 4, 1))
    day = response.days[0]

    with pytest.raises(ShiftReadError, match="正規化データ"):
        _convert_day(response, replace(day, normalized_json="{"))
    with pytest.raises(ShiftReadError, match="ハッシュ"):
        _convert_day(response, replace(day, content_sha256="0" * 64))
    with pytest.raises(TypeError, match="エラー型"):
        _convert_error(RuntimeError("unexpected"))


def test_shift_snapshot_validation_rejects_noncanonical_data_and_hash(tmp_path: Path) -> None:
    canonical = json.dumps(
        {
            "format_version": 1,
            "business_date": "2027-04-01",
            "status": "unconfirmed",
            "shift_types": [],
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    digest = calculate_content_hash(json.loads(canonical))
    snapshot = {
        "business_date": "2027-04-01",
        "status": "unconfirmed",
        "target_month": "2027-04",
        "shift_month_id": None,
        "version": None,
        "confirmed_at": None,
        "unconfirmed_reason": "no_month",
        "value_json": canonical,
        "daily_content_hash": digest,
    }
    assert validate_shift_snapshot(**snapshot)["status"] == "unconfirmed"

    with pytest.raises(WorkLogError, match="ハッシュ"):
        validate_shift_snapshot(**{**snapshot, "daily_content_hash": "0" * 64})
    with pytest.raises(WorkLogError, match="正規化"):
        validate_shift_snapshot(
            **{**snapshot, "value_json": json.dumps(json.loads(canonical), indent=2)}
        )


class _InvalidReader:
    def read_days(self, start: date, end: date) -> ShiftReadResponse:
        del start
        value_json = (
            '{"business_date":"2027-04-01","format_version":1,'
            '"shift_types":[],"status":"unconfirmed"}'
        )
        return ShiftReadResponse(
            ShiftApiDescription(9, 1),
            (
                ShiftReadDay(
                    business_date=end,
                    source_schema_version=9,
                    source_api_version=1,
                    status="unconfirmed",
                    target_month="2027-04",
                    shift_month_id=None,
                    version=None,
                    confirmed_at=None,
                    unconfirmed_reason="no_month",
                    value_json=value_json,
                    daily_content_hash="0" * 64,
                    retrieved_at="2027-04-02 00:00:00",
                ),
            ),
        )


def test_service_rejects_inconsistent_public_api_hash(tmp_path: Path) -> None:
    work_log_path = tmp_path / "work-log.db"
    service = _service(work_log_path, _InvalidReader())
    journal = service.create_journal(CLIENT_ID, date(2027, 4, 1), STAFF_ID)
    with pytest.raises(WorkLogError, match="ハッシュ"):
        service.fetch_journal_shift_snapshot(journal.journal_id)
