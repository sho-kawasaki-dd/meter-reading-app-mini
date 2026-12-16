from __future__ import annotations

import json
from contextlib import closing
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

import shift_mini.public_api as shift_public_api
from shift_mini.db.migrations import open_database as open_shift_database
from shift_mini.public_api.contracts import (
    ShiftPublicApiDescription,
    ShiftPublicApiError,
    ShiftPublicApiErrorCode,
    ShiftPublicReadResponse,
)
from shift_mini.public_api.reader import create_reader as create_public_reader
from tests.shift_mini.test_database import (
    _confirm_valid_month,
    _insert_second_version_with_assignment_change,
)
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
    JournalShiftComparisonState,
    JournalShiftReviewInput,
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


def _service(path: Path, reader, request: pytest.FixtureRequest) -> WorkLogService:
    create_database(path)
    connection = connect(path)
    request.addfinalizer(connection.close)
    return WorkLogService(
        _CommonSettings(),
        SQLiteJournalRepository(connection),
        shift_reader=reader,
        clock=lambda: datetime(2027, 4, 2, tzinfo=UTC),
    )


def test_shift_import_persists_snapshot_removal_opt_out_and_search(
    tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    shift_path = tmp_path / "shift.db"
    _create_month(shift_path, status="confirmed")
    work_log_path = tmp_path / "work-log.db"
    service = _service(work_log_path, create_shift_reader(shift_path), request)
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


def test_service_rejects_inconsistent_public_api_hash(
    tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    work_log_path = tmp_path / "work-log.db"
    service = _service(work_log_path, _InvalidReader(), request)
    journal = service.create_journal(CLIENT_ID, date(2027, 4, 1), STAFF_ID)
    with pytest.raises(WorkLogError, match="ハッシュ"):
        service.fetch_journal_shift_snapshot(journal.journal_id)


def test_unconfirmed_shift_snapshot_differs_after_month_confirmation(
    tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    shift_path = tmp_path / "shift.db"
    month_id, shift_staff_id = _create_month(shift_path)
    work_log_path = tmp_path / "work-log.db"
    service = _service(work_log_path, create_shift_reader(shift_path), request)
    journal = service.create_journal(CLIENT_ID, date(2027, 4, 1), STAFF_ID)
    original_snapshot = service.fetch_journal_shift_snapshot(journal.journal_id)
    assert original_snapshot.status == "unconfirmed"
    service.save_journal(journal.journal_id, [], STAFF_ID, shift_snapshot=original_snapshot)

    with closing(open_shift_database(shift_path)) as connection:
        _confirm_valid_month(connection, month_id, shift_staff_id)

    comparison = service.recompare_journal_shift_snapshot(journal.journal_id)
    assert comparison.state is JournalShiftComparisonState.CHANGED
    assert comparison.latest_snapshot is not None
    assert comparison.latest_snapshot.status == "confirmed"
    assert comparison.latest_snapshot.daily_content_hash != original_snapshot.daily_content_hash


def test_shift_recomparison_is_read_only_and_update_review_is_saved_with_journal(
    tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    shift_path = tmp_path / "shift.db"
    month_id, _staff_id = _create_month(shift_path, status="confirmed")
    work_log_path = tmp_path / "work-log.db"
    service = _service(work_log_path, create_shift_reader(shift_path), request)
    journal = service.create_journal(CLIENT_ID, date(2027, 4, 1), STAFF_ID)
    other_day_journal = service.create_journal(CLIENT_ID, date(2027, 4, 2), STAFF_ID)
    original_snapshot = service.fetch_journal_shift_snapshot(journal.journal_id)
    other_day_snapshot = service.fetch_journal_shift_snapshot(other_day_journal.journal_id)
    service.save_journal(journal.journal_id, [], STAFF_ID, shift_snapshot=original_snapshot)
    service.save_journal(
        other_day_journal.journal_id, [], STAFF_ID, shift_snapshot=other_day_snapshot
    )

    before = service.get_journal(CLIENT_ID, journal.business_date)
    assert before is not None
    with closing(connect(work_log_path)) as connection:
        original_review_count = connection.execute(
            "SELECT COUNT(*) FROM journal_shift_reviews WHERE journal_id = ?",
            (journal.journal_id,),
        ).fetchone()[0]

    matching = service.recompare_journal_shift_snapshot(journal.journal_id)
    assert matching.state is JournalShiftComparisonState.MATCH
    with closing(connect(work_log_path)) as connection:
        assert (
            connection.execute(
                "SELECT COUNT(*) FROM journal_shift_reviews WHERE journal_id = ?",
                (journal.journal_id,),
            ).fetchone()[0]
            == original_review_count
        )
        assert connection.execute(
            "SELECT revision, content_hash, updated_at FROM journals WHERE journal_id = ?",
            (journal.journal_id,),
        ).fetchone() == (before.revision, before.content_hash, before.updated_at)

    with closing(open_shift_database(shift_path)) as connection:
        _insert_second_version_with_assignment_change(connection, month_id)
        connection.execute(
            "UPDATE shift_months SET status = 'revising', "
            "revision_started_at = '2027-04-02T00:00:00Z' WHERE shift_month_id = ?",
            (month_id,),
        )

    other_day_comparison = service.recompare_journal_shift_snapshot(other_day_journal.journal_id)
    assert other_day_comparison.state is JournalShiftComparisonState.MATCH
    changed = service.recompare_journal_shift_snapshot(journal.journal_id)
    assert changed.state is JournalShiftComparisonState.CHANGED
    assert changed.latest_snapshot is not None
    assert changed.latest_snapshot.daily_content_hash != original_snapshot.daily_content_hash
    latest, review = service.stage_latest_shift_snapshot(journal.journal_id, changed)
    assert review.selection == "updated"
    assert service.get_journal_shift_snapshot(journal.journal_id) == original_snapshot

    saved = service.save_journal(
        journal.journal_id,
        [],
        STAFF_ID,
        shift_snapshot=latest,
        shift_reviews=(review,),
    )
    assert saved.revision == before.revision + 1
    assert saved.content_hash != before.content_hash
    with closing(connect(work_log_path)) as connection:
        assert connection.execute(
            "SELECT reason FROM journal_revisions WHERE journal_id = ? "
            "ORDER BY revision DESC LIMIT 1",
            (journal.journal_id,),
        ).fetchone() == ("shift_imported",)
        assert connection.execute(
            "SELECT selection, comparison_state, reviewed_snapshot_hash, reviewed_latest_hash "
            "FROM journal_shift_reviews WHERE journal_id = ?",
            (journal.journal_id,),
        ).fetchone() == (
            "updated",
            "changed",
            original_snapshot.daily_content_hash,
            latest.daily_content_hash,
        )
    assert service.recompare_journal_shift_snapshot(journal.journal_id).state is (
        JournalShiftComparisonState.MATCH
    )
    validate_database(work_log_path)


def test_shift_keep_review_does_not_change_journal_and_expires_when_latest_changes(
    tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    shift_path = tmp_path / "shift.db"
    month_id, _staff_id = _create_month(shift_path, status="confirmed")
    work_log_path = tmp_path / "work-log.db"
    service = _service(work_log_path, create_shift_reader(shift_path), request)
    journal = service.create_journal(CLIENT_ID, date(2027, 4, 1), STAFF_ID)
    snapshot = service.fetch_journal_shift_snapshot(journal.journal_id)
    service.save_journal(journal.journal_id, [], STAFF_ID, shift_snapshot=snapshot)
    before = service.get_journal(CLIENT_ID, journal.business_date)
    assert before is not None

    with closing(open_shift_database(shift_path)) as connection:
        _insert_second_version_with_assignment_change(connection, month_id)
        connection.execute(
            "UPDATE shift_months SET status = 'revising', "
            "revision_started_at = '2027-04-02T00:00:00Z' WHERE shift_month_id = ?",
            (month_id,),
        )
    comparison = service.recompare_journal_shift_snapshot(journal.journal_id)
    assert comparison.state is JournalShiftComparisonState.CHANGED
    service.keep_journal_shift_snapshot(journal.journal_id, comparison, STAFF_ID)

    kept = service.get_journal(CLIENT_ID, journal.business_date)
    assert kept is not None
    assert (kept.revision, kept.content_hash, kept.updated_at) == (
        before.revision,
        before.content_hash,
        before.updated_at,
    )
    confirmed = service.recompare_journal_shift_snapshot(journal.journal_id)
    assert confirmed.confirmed

    latest_value = json.loads(snapshot.value_json)
    assert isinstance(latest_value, dict)
    shift_types = latest_value["shift_types"]
    assert isinstance(shift_types, list) and shift_types
    staff = shift_types[0]["staff"]
    assert isinstance(staff, list) and staff
    person = staff[0]
    assert isinstance(person, dict) and isinstance(person.get("name"), str)
    person["name"] += " (復元後の写し)"
    changed_value_json = json.dumps(
        latest_value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
    )
    changed_snapshot = replace(
        snapshot,
        value_json=changed_value_json,
        daily_content_hash=calculate_content_hash(latest_value),
    )
    service.save_journal(
        journal.journal_id,
        [],
        STAFF_ID,
        shift_snapshot=changed_snapshot,
        shift_reviews=(
            JournalShiftReviewInput(
                "updated",
                "changed",
                snapshot.daily_content_hash,
                changed_snapshot.daily_content_hash,
            ),
        ),
    )
    with closing(connect(work_log_path)) as connection:
        connection.execute(
            "DELETE FROM journal_shift_reviews WHERE journal_id = ? AND selection = 'updated'",
            (journal.journal_id,),
        )
    snapshot_changed = service.recompare_journal_shift_snapshot(journal.journal_id)
    assert snapshot_changed.state is JournalShiftComparisonState.CHANGED
    assert not snapshot_changed.confirmed

    shift_path.unlink()
    with closing(open_shift_database(shift_path)):
        pass
    changed_again = service.recompare_journal_shift_snapshot(journal.journal_id)
    assert changed_again.state is JournalShiftComparisonState.CHANGED
    assert not changed_again.confirmed
    assert changed_again.latest_snapshot is not None
    assert changed_again.latest_snapshot.status == "unconfirmed"

    shift_path.unlink()
    failed = service.recompare_journal_shift_snapshot(journal.journal_id)
    assert failed.state is JournalShiftComparisonState.RETRIEVAL_FAILED
    assert failed.latest_snapshot is None
