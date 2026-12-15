from __future__ import annotations

import hashlib
import sqlite3
import uuid
from contextlib import closing
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path

import pytest

import shift_mini.public_api as public_api
import shift_mini.public_api.reader as public_reader
from shift_mini.core.month_snapshot import (
    MonthSnapshot,
    parse_month_snapshot,
    snapshot_json,
    snapshot_sha256,
)
from shift_mini.db.migrations import SCHEMA_VERSION, open_database
from shift_mini.public_api.contracts import (
    ShiftPublicApiError,
    ShiftPublicApiErrorCode,
    ShiftPublicDayStatus,
    ShiftPublicUnconfirmedReason,
)
from shift_mini.public_api.reader import create_reader
from shift_mini.public_api.roster import (
    RosterAssignment,
    build_daily_roster,
    normalized_day,
)
from tests.shift_mini.test_database import (
    _confirm_valid_month,
    _insert_second_version_with_assignment_change,
    _insert_valid_month,
)


def _create_month(path: Path, *, status: str = "preparing") -> tuple[str, str]:
    with closing(open_database(path)) as connection:
        staff_id = str(uuid.uuid4())
        month_id = _insert_valid_month(connection, staff_id)
        if status == "drafting":
            connection.execute(
                """
                UPDATE shift_months
                SET status = 'drafting', drafting_started_at = '2027-04-01T00:00:00Z'
                WHERE shift_month_id = ?
                """,
                (month_id,),
            )
        elif status == "confirmed":
            _confirm_valid_month(connection, month_id, staff_id)
    return month_id, staff_id


def _snapshot(path: Path) -> tuple[str, MonthSnapshot]:
    with closing(open_database(path)) as connection:
        row = connection.execute(
            "SELECT shift_month_id, snapshot_json FROM shift_months WHERE target_month = '2027-04'"
        ).fetchone()
    assert row is not None
    return str(row[0]), parse_month_snapshot(str(row[1]))


def test_describe_and_unconfirmed_month_states(tmp_path: Path) -> None:
    path = tmp_path / "shift.db"
    _create_month(path)
    reader = create_reader(path)

    description = reader.describe()
    assert description.schema_version == SCHEMA_VERSION
    assert description.api_version == 1

    response = reader.read_days(date(2027, 3, 31), date(2027, 4, 2))
    missing, preparing, _ = response.days
    assert missing.status is ShiftPublicDayStatus.UNCONFIRMED
    assert missing.shift_types == ()
    assert missing.supplement.unconfirmed_reason is ShiftPublicUnconfirmedReason.MONTH_MISSING
    assert preparing.supplement.unconfirmed_reason is ShiftPublicUnconfirmedReason.PREPARING
    assert preparing.supplement.month_status == "preparing"
    assert response.days[2].content_sha256 != preparing.content_sha256
    unconfirmed_json, _ = normalized_day(date(2027, 4, 1), ShiftPublicDayStatus.UNCONFIRMED, ())
    assert unconfirmed_json == (
        '{"business_date":"2027-04-01","format_version":1,"shift_types":[],"status":"unconfirmed"}'
    )

    with closing(open_database(path)) as connection:
        connection.execute(
            """
            UPDATE shift_months
            SET status = 'drafting', drafting_started_at = '2027-04-01T00:00:00Z'
            WHERE target_month = '2027-04'
            """
        )
    drafting = reader.read_days(date(2027, 4, 1), date(2027, 4, 1)).days[0]
    assert drafting.supplement.unconfirmed_reason is ShiftPublicUnconfirmedReason.DRAFTING


def test_public_package_lazily_exports_only_the_reader_factory() -> None:
    assert public_api.create_reader is create_reader
    with pytest.raises(AttributeError):
        _ = public_api.unknown_export


def test_confirmed_latest_version_and_dates_are_read_from_one_month_range(
    tmp_path: Path,
) -> None:
    path = tmp_path / "shift.db"
    month_id, staff_id = _create_month(path, status="confirmed")
    with closing(open_database(path)) as connection:
        raw_snapshot = connection.execute(
            "SELECT snapshot_json FROM shift_months WHERE shift_month_id = ?", (month_id,)
        ).fetchone()[0]
        snapshot = parse_month_snapshot(raw_snapshot)
        additional_type = replace(
            snapshot.shift_types[0],
            shift_type_id=str(uuid.uuid4()),
            name="別の勤務種類",
            display_order=snapshot.shift_types[0].display_order + 1,
        )
        snapshot = replace(snapshot, shift_types=(*snapshot.shift_types, additional_type))
        raw_snapshot = snapshot_json(snapshot)
        snapshot_hash = snapshot_sha256(raw_snapshot)
        connection.execute(
            """
            UPDATE shift_months SET snapshot_json = ?, snapshot_sha256 = ?
            WHERE shift_month_id = ?
            """,
            (raw_snapshot, snapshot_hash, month_id),
        )
        connection.execute(
            "UPDATE shift_month_versions SET snapshot_sha256 = ? WHERE shift_month_id = ?",
            (snapshot_hash, month_id),
        )
    reader = create_reader(path)

    initial = reader.read_days(date(2027, 3, 31), date(2027, 4, 2))
    missing, first_day, second_day = initial.days
    assert missing.status is ShiftPublicDayStatus.UNCONFIRMED
    assert first_day.status is ShiftPublicDayStatus.CONFIRMED
    assert first_day.supplement.shift_month_id == month_id
    assert first_day.supplement.month_status == "confirmed"
    assert first_day.supplement.version == 1
    assert first_day.supplement.confirmed_at is not None
    assert first_day.supplement.confirmed_at.endswith("Z")
    assert first_day.shift_types
    assert first_day.shift_types[0].staff[0].staff_id == staff_id
    assert first_day.shift_types[0].staff[0].name == "担当者"
    assert second_day.shift_types == ()

    with closing(open_database(path)) as connection:
        _insert_second_version_with_assignment_change(connection, month_id)
        connection.execute(
            """
            UPDATE shift_months
            SET status = 'revising', revision_started_at = '2027-04-02T00:00:00Z'
            WHERE shift_month_id = ?
            """,
            (month_id,),
        )
        second_type = additional_type.shift_type_id
        connection.execute(
            """
            UPDATE shift_version_assignments SET shift_type_id = ?
            WHERE shift_month_id = ? AND version = 2 AND assignment_date = '2027-04-01'
            """,
            (second_type, month_id),
        )
        alternate_type = next(
            item.shift_type_id for item in snapshot.shift_types if item.shift_type_id != second_type
        )
        connection.execute(
            """
            UPDATE shift_assignments SET shift_type_id = ?
            WHERE shift_month_target_id IN (
                SELECT shift_month_target_id FROM shift_month_targets
                WHERE shift_month_id = ?
            ) AND assignment_date = '2027-04-01'
            """,
            (alternate_type, month_id),
        )

    revised = reader.read_days(date(2027, 4, 1), date(2027, 4, 2))
    assert revised.days[0].supplement.month_status == "revising"
    assert revised.days[0].supplement.version == 2
    assert revised.days[0].shift_types[0].shift_type_id == second_type
    assert revised.days[0].content_sha256 != first_day.content_sha256
    assert revised.days[1].content_sha256 == second_day.content_sha256


def test_public_roster_sorting_filtering_and_normalized_hash(tmp_path: Path) -> None:
    path = tmp_path / "shift.db"
    _create_month(path)
    _month_id, snapshot = _snapshot(path)
    report_type = next(item for item in snapshot.shift_types if item.show_in_daily_report)
    base_target = snapshot.targets[0]
    targets = tuple(
        replace(base_target, shift_target_id=identifier)
        for identifier in ("target-z", "target-a", "target-b", "target-y")
    )
    shift_types = (
        replace(report_type, shift_type_id="type-b", name="勤務 B", display_order=1),
        replace(
            report_type,
            shift_type_id="hidden",
            name="非表示",
            display_order=0,
            show_in_daily_report=False,
        ),
        replace(report_type, shift_type_id="type-a", name="勤務 A", display_order=1),
    )
    snapshot = replace(snapshot, targets=targets, shift_types=shift_types)

    roster = build_daily_roster(
        snapshot,
        (
            RosterAssignment("target-y", "type-a", "staff-y", "氏名 Y", 0),
            RosterAssignment("target-b", "hidden", "staff-b", "非表示", 0),
            RosterAssignment("target-z", "type-b", "staff-z", "氏名 Z", 0),
            RosterAssignment("target-a", "type-b", "staff-a", "氏名 A", 0),
        ),
    )
    assert [item.shift_type_id for item in roster] == ["type-a", "type-b"]
    assert [item.staff[0].staff_id for item in roster] == ["staff-y", "staff-a"]
    assert [item.staff_id for item in roster[1].staff] == ["staff-a", "staff-z"]

    normalized_json, content_sha256 = normalized_day(
        date(2027, 4, 1), ShiftPublicDayStatus.CONFIRMED, roster
    )
    assert '"非表示"' not in normalized_json
    assert content_sha256 == hashlib.sha256(normalized_json.encode("utf-8")).hexdigest()
    assert normalized_day(date(2027, 4, 1), ShiftPublicDayStatus.CONFIRMED, roster) == (
        normalized_json,
        content_sha256,
    )
    assert normalized_day(date(2027, 4, 1), ShiftPublicDayStatus.UNCONFIRMED, ())[1] != (
        content_sha256
    )


def test_public_roster_rejects_assignments_missing_from_snapshot(tmp_path: Path) -> None:
    path = tmp_path / "shift.db"
    _create_month(path)
    _month_id, snapshot = _snapshot(path)
    report_type = next(item for item in snapshot.shift_types if item.show_in_daily_report)
    target_id = snapshot.targets[0].shift_target_id
    assignment = RosterAssignment(target_id, report_type.shift_type_id, "staff", "担当", 0)

    with pytest.raises(ValueError, match="対象者"):
        build_daily_roster(snapshot, (replace(assignment, shift_target_id="unknown"),))
    with pytest.raises(ValueError, match="勤務種類"):
        build_daily_roster(snapshot, (replace(assignment, shift_type_id="unknown"),))
    with pytest.raises(ValueError, match="重複"):
        build_daily_roster(snapshot, (assignment, assignment))


@pytest.mark.parametrize(
    ("version", "code"),
    [
        (SCHEMA_VERSION - 1, ShiftPublicApiErrorCode.MIGRATION_REQUIRED),
        (SCHEMA_VERSION + 1, ShiftPublicApiErrorCode.UNSUPPORTED_SCHEMA_VERSION),
        (0, ShiftPublicApiErrorCode.UNSUPPORTED_SCHEMA_VERSION),
    ],
)
def test_reader_rejects_database_versions_without_migrating(
    tmp_path: Path,
    version: int,
    code: ShiftPublicApiErrorCode,
) -> None:
    path = tmp_path / "shift.db"
    with closing(sqlite3.connect(path)) as connection:
        connection.execute(f"PRAGMA user_version = {version}")
    with pytest.raises(ShiftPublicApiError) as error:
        create_reader(path).describe()
    assert error.value.code is code
    with closing(sqlite3.connect(path)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (version,)


def test_reader_reports_missing_and_unreadable_databases(tmp_path: Path) -> None:
    with pytest.raises(ShiftPublicApiError) as missing:
        create_reader(tmp_path / "missing.db").describe()
    assert missing.value.code is ShiftPublicApiErrorCode.DATABASE_NOT_FOUND

    path = tmp_path / "corrupt.db"
    path.write_bytes(b"not a sqlite database")
    with pytest.raises(ShiftPublicApiError) as unreadable:
        create_reader(path).describe()
    assert unreadable.value.code is ShiftPublicApiErrorCode.DATABASE_UNREADABLE


def test_reader_handles_a_database_removed_after_the_path_check(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "shift.db"
    path.touch()

    def missing_database(_path: Path) -> sqlite3.Connection:
        raise FileNotFoundError("database removed")

    monkeypatch.setattr(public_reader, "connect_readonly", missing_database)
    with pytest.raises(ShiftPublicApiError) as error:
        create_reader(path).describe()
    assert error.value.code is ShiftPublicApiErrorCode.DATABASE_NOT_FOUND


@pytest.mark.parametrize(
    ("start", "end"),
    [
        (date(2027, 4, 2), date(2027, 4, 1)),
        (date(2027, 4, 1), date(2027, 5, 2)),
        (datetime(2027, 4, 1), date(2027, 4, 1)),
    ],
)
def test_reader_rejects_invalid_date_ranges(tmp_path: Path, start: date, end: date) -> None:
    with pytest.raises(ShiftPublicApiError) as error:
        create_reader(tmp_path / "unused.db").read_days(start, end)
    assert error.value.code is ShiftPublicApiErrorCode.INVALID_REQUEST


def test_reader_accepts_a_31_day_range_and_does_not_change_the_database(
    tmp_path: Path,
) -> None:
    path = tmp_path / "shift.db"
    _create_month(path, status="confirmed")
    with closing(open_database(path)) as connection:
        before = (
            connection.execute("PRAGMA user_version").fetchone(),
            connection.execute("SELECT COUNT(*) FROM shift_month_versions").fetchone(),
        )

    response = create_reader(path).read_days(date(2027, 4, 1), date(2027, 5, 1))
    assert len(response.days) == 31
    assert create_reader(path).read_days(date.max, date.max).days[0].business_date == date.max

    with closing(open_database(path)) as connection:
        after = (
            connection.execute("PRAGMA user_version").fetchone(),
            connection.execute("SELECT COUNT(*) FROM shift_month_versions").fetchone(),
        )
    assert after == before


def test_reader_rejects_snapshot_hash_and_assignment_inconsistency(tmp_path: Path) -> None:
    path = tmp_path / "shift.db"
    month_id, _staff_id = _create_month(path, status="confirmed")
    with closing(open_database(path)) as connection:
        connection.execute(
            "UPDATE shift_month_versions SET snapshot_sha256 = ? WHERE shift_month_id = ?",
            ("0" * 64, month_id),
        )
    with pytest.raises(ShiftPublicApiError) as hash_error:
        create_reader(path).read_days(date(2027, 4, 1), date(2027, 4, 1))
    assert hash_error.value.code is ShiftPublicApiErrorCode.DATA_INTEGRITY_ERROR

    with closing(open_database(path)) as connection:
        month_snapshot = connection.execute(
            "SELECT snapshot_json FROM shift_months WHERE shift_month_id = ?", (month_id,)
        ).fetchone()[0]
        month_hash = hashlib.sha256(month_snapshot.encode("utf-8")).hexdigest()
        connection.execute(
            "UPDATE shift_months SET snapshot_sha256 = ? WHERE shift_month_id = ?",
            (month_hash, month_id),
        )
        connection.execute(
            "UPDATE shift_month_versions SET snapshot_sha256 = ? WHERE shift_month_id = ?",
            ("0" * 64, month_id),
        )
    with pytest.raises(ShiftPublicApiError) as version_hash_error:
        create_reader(path).read_days(date(2027, 4, 1), date(2027, 4, 1))
    assert version_hash_error.value.code is ShiftPublicApiErrorCode.DATA_INTEGRITY_ERROR

    with closing(open_database(path)) as connection:
        snapshot_hash = hashlib.sha256(b"{}").hexdigest()
        connection.execute(
            """
            UPDATE shift_months
            SET snapshot_json = '{}', snapshot_sha256 = ?
            WHERE shift_month_id = ?
            """,
            (snapshot_hash, month_id),
        )
        connection.execute(
            "UPDATE shift_month_versions SET snapshot_sha256 = ? WHERE shift_month_id = ?",
            (snapshot_hash, month_id),
        )
    with pytest.raises(ShiftPublicApiError) as parse_error:
        create_reader(path).read_days(date(2027, 4, 1), date(2027, 4, 1))
    assert parse_error.value.code is ShiftPublicApiErrorCode.DATA_INTEGRITY_ERROR


def test_reader_rejects_invalid_month_state_and_missing_latest_version(tmp_path: Path) -> None:
    path = tmp_path / "shift.db"
    month_id, _staff_id = _create_month(path)
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("PRAGMA ignore_check_constraints = ON")
        connection.execute(
            "UPDATE shift_months SET status = ? WHERE shift_month_id = ?",
            ("broken", month_id),
        )
        connection.commit()
    with pytest.raises(ShiftPublicApiError) as state_error:
        create_reader(path).read_days(date(2027, 4, 1), date(2027, 4, 1))
    assert state_error.value.code is ShiftPublicApiErrorCode.DATA_INTEGRITY_ERROR

    with closing(sqlite3.connect(path)) as connection:
        connection.execute(
            """
            UPDATE shift_months
            SET status = 'confirmed', drafting_started_at = '2027-04-01T00:00:00Z'
            WHERE shift_month_id = ?
            """,
            (month_id,),
        )
        connection.commit()
    with pytest.raises(ShiftPublicApiError) as version_error:
        create_reader(path).read_days(date(2027, 4, 1), date(2027, 4, 1))
    assert version_error.value.code is ShiftPublicApiErrorCode.DATA_INTEGRITY_ERROR


def test_reader_sees_committed_snapshot_during_another_connection_write(
    tmp_path: Path,
) -> None:
    path = tmp_path / "shift.db"
    month_id, _staff_id = _create_month(path, status="confirmed")
    reader = create_reader(path)
    before = reader.read_days(date(2027, 4, 1), date(2027, 4, 1)).days[0]
    with closing(open_database(path)) as writer:
        writer.execute("BEGIN IMMEDIATE")
        original_type = writer.execute(
            """
            SELECT shift_type_id FROM shift_version_assignments
            WHERE shift_month_id = ? AND version = 1
            """,
            (month_id,),
        ).fetchone()[0]
        snapshot = writer.execute(
            "SELECT snapshot_json FROM shift_months WHERE shift_month_id = ?", (month_id,)
        ).fetchone()[0]
        alternate_type = next(
            item.shift_type_id
            for item in parse_month_snapshot(snapshot).shift_types
            if item.shift_type_id != original_type
        )
        writer.execute(
            """
            UPDATE shift_version_assignments SET shift_type_id = ?
            WHERE shift_month_id = ? AND version = 1
            """,
            (alternate_type, month_id),
        )
        during_write = reader.read_days(date(2027, 4, 1), date(2027, 4, 1)).days[0]
        assert during_write.content_sha256 == before.content_sha256
        writer.execute("ROLLBACK")

    after = reader.read_days(date(2027, 4, 1), date(2027, 4, 1)).days[0]
    assert after.content_sha256 == before.content_sha256
