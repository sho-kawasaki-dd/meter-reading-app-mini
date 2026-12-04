from __future__ import annotations

import hashlib
import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from functools import partial
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from building_manager_mini.db.migrations import create_database as create_common_database
from meter_reading_mini.core.assignment_calculation_settings import (
    AssignmentCalculationCorrectionInput,
    AssignmentCalculationSettingsService,
)
from meter_reading_mini.core.contract_models import (
    CalculationMethod,
    Category,
    MeterReadingSyncRequest,
    MeterReplacementSubmission,
    Purpose,
    ReadingCycle,
    ReadingSession,
    ResultStatus,
    ValueSchema,
)
from meter_reading_mini.core.errors import ValidationError
from meter_reading_mini.core.meter_reading_sync_repositories import (
    DailySchedule,
    EveryTwoMonthsSchedule,
    ManualReadingInput,
    MeasurementDefinitionCreateRequest,
    MeasurementDefinitionLinkRecord,
    MeterMasterCreateRequest,
    MonthlySchedule,
    MonthlyScheduleSelectorType,
    MonthParity,
    ScheduleItem,
    WeeklySchedule,
)
from meter_reading_mini.core.schedule_settings import serialize_schedule
from meter_reading_mini.db.backup import copy_database
from meter_reading_mini.db.connection import connect, connect_memory, connect_readonly, transaction
from meter_reading_mini.db.integrity import (
    check_business_integrity,
    list_business_integrity_warnings,
)
from meter_reading_mini.db.migrations import create_schema
from meter_reading_mini.db.repositories import SQLiteRepository
from meter_reading_mini.runtime import (
    validate_meter_backup_against_common,
    validate_meter_backup_candidate,
)

from .conftest import build_test_staff_repository
from .reading_service_helpers import (
    DEFINITION_ID,
    LOCATION_ID,
    METER_ID,
    STAFF_ID,
    build_services,
    confirmation_context,
    create_plan,
)


def _at(hour: int) -> datetime:
    return datetime(2026, 2, 4, hour, tzinfo=UTC)


def test_link_repository_is_append_only_and_restore_fails_closed(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    build_services(conn, repository)
    conn.execute(
        "INSERT INTO measurement_definitions "
        "SELECT 'linked', location_id, meter_id, display_name, category, unit, value_schema, "
        "multiplier, decimal_places, warning_threshold, rollover_value, calculation_method, "
        "reading_cycle, purpose, generation_start_date, is_active FROM measurement_definitions "
        "WHERE measurement_definition_id = ?",
        (DEFINITION_ID,),
    )
    link = MeasurementDefinitionLinkRecord(
        "linked",
        date(2026, 2, 4),
        DEFINITION_ID,
        STAFF_ID,
        "担当者",
        None,
        _at(4),
    )
    repository.append_measurement_definition_link(link)
    assert repository.list_measurement_definition_link_history("linked") == [link]
    with pytest.raises(ValidationError, match="データベース制約"):
        repository.append_measurement_definition_link(link)
    with pytest.raises(ValidationError, match="データベース制約"):
        repository.append_measurement_definition_link(
            replace(link, effective_from_date=date(2026, 2, 5), source_definition_id="linked")
        )
    release = replace(link, effective_from_date=date(2026, 2, 6), source_definition_id=None)
    repository.append_measurement_definition_link(release)
    assert repository.list_measurement_definition_link_history("linked") == [link, release]
    assert any(
        "共通 DB の業務タイムゾーンが必要" in reason for reason in check_business_integrity(conn)
    )


@pytest.mark.parametrize(
    ("statement", "expected"),
    [
        (
            "UPDATE measurement_definition_links SET effective_from_date = '2026-02-30'",
            "適用開始日",
        ),
        (
            "UPDATE measurement_definition_links SET recorded_at = '2026-02-04 04:00:00.1'",
            "記録日時",
        ),
        (
            "UPDATE measurement_definitions SET reading_cycle = 'weekly' "
            "WHERE measurement_definition_id = 'test-definition'",
            "主定義の周期",
        ),
        (
            "UPDATE measurement_definitions SET reading_cycle = 'daily_2x' "
            "WHERE measurement_definition_id = 'linked'",
            "連動定義の周期",
        ),
        (
            "UPDATE measurement_definitions SET calculation_method = 'raw_only' "
            "WHERE measurement_definition_id = 'linked'",
            "計算方式",
        ),
        (
            "UPDATE measurement_definitions SET location_id = 'other-location' "
            "WHERE measurement_definition_id = 'linked'",
            "場所・値形式・計算方式",
        ),
        (
            "UPDATE measurement_definitions SET value_schema = 'power_factor_percent_phase' "
            "WHERE measurement_definition_id = 'linked'",
            "場所・値形式・計算方式",
        ),
        (
            "UPDATE measurement_definitions SET category = 'gas' "
            "WHERE measurement_definition_id = 'linked'",
            "カテゴリ",
        ),
        (
            "UPDATE measurement_definitions SET decimal_places = 1 "
            "WHERE measurement_definition_id = 'linked'",
            "小数桁数",
        ),
    ],
)
def test_link_history_integrity_rejects_invalid_data(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    statement: str,
    expected: str,
) -> None:
    conn, repository = file_database_repository
    build_services(conn, repository)
    conn.execute(
        "INSERT INTO measurement_definitions "
        "SELECT 'linked', location_id, meter_id, display_name, category, unit, value_schema, "
        "multiplier, decimal_places, warning_threshold, rollover_value, calculation_method, "
        "reading_cycle, purpose, generation_start_date, is_active FROM measurement_definitions "
        "WHERE measurement_definition_id = ?",
        (DEFINITION_ID,),
    )
    repository.append_measurement_definition_link(
        MeasurementDefinitionLinkRecord(
            "linked", date(2026, 2, 4), DEFINITION_ID, STAFF_ID, "担当者", None, _at(4)
        )
    )
    conn.execute(statement)
    assert any(expected in reason for reason in check_business_integrity(conn))


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE measurement_definition_links SET staff_id = 'invalid'",
        "UPDATE measurement_definition_links SET staff_name = '  '",
        "UPDATE measurement_definition_links SET reason = '  '",
        "UPDATE measurement_definition_links SET source_definition_id = linked_definition_id",
    ],
)
def test_link_history_integrity_rejects_corrupted_check_values(
    linked_reading_database: sqlite3.Connection, statement: str
) -> None:
    conn = linked_reading_database
    conn.execute("PRAGMA ignore_check_constraints = ON")
    try:
        conn.execute(statement)
    finally:
        conn.execute("PRAGMA ignore_check_constraints = OFF")
    assert any(
        "SQLite 整合性検査に失敗" in reason and "measurement_definition_links" in reason
        for reason in check_business_integrity(conn, business_timezone=UTC)
    )


def test_link_history_rejects_overlapping_chains_and_direct_reassignment(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    build_services(conn, repository)
    for definition_id in ("linked", "other"):
        conn.execute(
            "INSERT INTO measurement_definitions "
            "SELECT ?, location_id, meter_id, display_name, category, unit, value_schema, "
            "multiplier, decimal_places, warning_threshold, rollover_value, calculation_method, "
            "reading_cycle, purpose, generation_start_date, is_active FROM measurement_definitions "
            "WHERE measurement_definition_id = ?",
            (definition_id, DEFINITION_ID),
        )
    for linked, start, source in (
        ("linked", date(2026, 2, 4), DEFINITION_ID),
        ("linked", date(2026, 2, 5), "other"),
        (DEFINITION_ID, date(2026, 2, 4), "other"),
    ):
        repository.append_measurement_definition_link(
            MeasurementDefinitionLinkRecord(linked, start, source, STAFF_ID, "担当者", None, _at(4))
        )
    reasons = check_business_integrity(conn)
    assert any("解除せずに再設定" in reason for reason in reasons)
    assert any("１段ではありません" in reason for reason in reasons)
    conn.execute(
        "DELETE FROM measurement_definition_links "
        "WHERE linked_definition_id = 'linked' AND effective_from_date = '2026-02-05'"
    )
    conn.execute(
        "UPDATE measurement_definition_links SET source_definition_id = NULL "
        "WHERE linked_definition_id = 'test-definition' AND effective_from_date = '2026-02-04'"
    )
    conn.execute(
        "UPDATE measurement_definitions SET category = 'gas' "
        "WHERE measurement_definition_id = 'test-definition'"
    )
    repository.append_measurement_definition_link(
        MeasurementDefinitionLinkRecord(
            "linked", date(2026, 2, 6), None, STAFF_ID, "担当者", None, _at(4)
        )
    )
    reasons = check_business_integrity(conn)
    assert not any("１段ではありません" in reason or "カテゴリ" in reason for reason in reasons)


def test_link_history_allows_relink_and_non_overlapping_chain(
    linked_reading_database: sqlite3.Connection,
) -> None:
    conn = linked_reading_database
    for linked, effective, source in (
        ("linked", "2026-02-05", None),
        (DEFINITION_ID, "2026-02-05", "linked"),
        (DEFINITION_ID, "2026-02-06", None),
        ("linked", "2026-02-06", DEFINITION_ID),
    ):
        conn.execute(
            "INSERT INTO measurement_definition_links VALUES (?, ?, ?, ?, '担当者', NULL, ?)",
            (linked, effective, source, STAFF_ID, "2026-02-04 04:00:00"),
        )
    reasons = check_business_integrity(conn, business_timezone=ZoneInfo("Asia/Tokyo"))
    assert not any(
        "解除せずに再設定" in reason or "１段ではありません" in reason for reason in reasons
    )


@pytest.mark.parametrize(
    ("source_cycle", "linked_cycle", "linked_schedule"),
    [
        ("daily_2x", "weekly", WeeklySchedule(2, ReadingSession.SESSION_0800)),
        (
            "daily_3x",
            "monthly",
            MonthlySchedule(MonthlyScheduleSelectorType.DAY_OF_MONTH, day_of_month=4),
        ),
        (
            "daily_2x",
            "every_two_months",
            EveryTwoMonthsSchedule(
                MonthlyScheduleSelectorType.DAY_OF_MONTH, MonthParity.EVEN, day_of_month=4
            ),
        ),
    ],
)
def test_link_integrity_accepts_supported_cycle_combinations(
    linked_reading_database: sqlite3.Connection,
    source_cycle: str,
    linked_cycle: str,
    linked_schedule: WeeklySchedule | MonthlySchedule | EveryTwoMonthsSchedule,
) -> None:
    conn = linked_reading_database
    sessions = [ReadingSession.SESSION_0800, ReadingSession.SESSION_1400]
    if source_cycle == "daily_3x":
        sessions.append(ReadingSession.SESSION_2200)
    conn.execute(
        "UPDATE measurement_definitions SET reading_cycle = ? WHERE measurement_definition_id = ?",
        (source_cycle, DEFINITION_ID),
    )
    conn.execute(
        "UPDATE measurement_definitions SET reading_cycle = ? "
        "WHERE measurement_definition_id = 'linked'",
        (linked_cycle,),
    )
    for definition_id, schedule in (
        (
            DEFINITION_ID,
            serialize_schedule(DailySchedule(tuple(ScheduleItem(s) for s in sessions))),
        ),
        ("linked", serialize_schedule(linked_schedule)),
    ):
        conn.execute(
            "UPDATE measurement_definition_schedules SET schedule_json = ? "
            "WHERE measurement_definition_id = ?",
            (schedule, definition_id),
        )
    assert check_business_integrity(conn, business_timezone=ZoneInfo("Asia/Tokyo")) == []


@pytest.fixture
def linked_reading_database(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> sqlite3.Connection:
    conn, repository = file_database_repository
    writer, _ = build_services(conn, repository)
    conn.execute(
        "INSERT INTO measurement_definitions "
        "SELECT 'linked', location_id, meter_id, display_name, category, unit, value_schema, "
        "multiplier, decimal_places, warning_threshold, rollover_value, calculation_method, "
        "reading_cycle, purpose, generation_start_date, is_active FROM measurement_definitions "
        "WHERE measurement_definition_id = ?",
        (DEFINITION_ID,),
    )
    conn.execute(
        "INSERT INTO meter_assignments "
        "SELECT 'linked', meter_id, effective_from, effective_to, multiplier, rollover_value, "
        "initial_reading FROM meter_assignments WHERE measurement_definition_id = ?",
        (DEFINITION_ID,),
    )
    schedule = serialize_schedule(DailySchedule((ScheduleItem(ReadingSession.SESSION_0800),)))
    for definition_id in (DEFINITION_ID, "linked"):
        conn.execute(
            "INSERT OR REPLACE INTO measurement_definition_schedules VALUES (?, ?, ?, ?)",
            (definition_id, "2026-02-01", schedule, "2026-02-01 00:00:00"),
        )
    repository.append_measurement_definition_link(
        MeasurementDefinitionLinkRecord(
            "linked", date(2026, 2, 4), DEFINITION_ID, STAFF_ID, "担当者", None, _at(4)
        )
    )
    for plan_id, definition_id in (("source-plan", DEFINITION_ID), ("linked-plan", "linked")):
        create_plan(repository, plan_id, _at(4), measurement_definition_id=definition_id)
        writer.save_manual_reading(
            ManualReadingInput(plan_id, ResultStatus.MEASURED, _at(4), Decimal("12"), None),
            staff_id=STAFF_ID,
        )
    conn.execute(
        "UPDATE reading_transactions SET linked_source_planned_reading_id = 'source-plan', "
        "recorded_at = '2026-02-04 05:00:00', raw_reading = '12.00' "
        "WHERE planned_reading_id = 'linked-plan'"
    )
    return conn


def test_link_readings_accept_equal_values_with_different_recorded_at(
    linked_reading_database: sqlite3.Connection,
) -> None:
    reasons = check_business_integrity(linked_reading_database)
    assert reasons == ["連動データの復元検査には共通 DB の業務タイムゾーンが必要です。"]
    assert (
        check_business_integrity(linked_reading_database, business_timezone=ZoneInfo("Asia/Tokyo"))
        == []
    )


def test_link_checks_leave_readonly_backup_unchanged(
    linked_reading_database: sqlite3.Connection, tmp_path: Path
) -> None:
    backup_path = tmp_path / "linked.db"
    copy_database(linked_reading_database, backup_path)
    original_hash = hashlib.sha256(backup_path.read_bytes()).digest()
    with closing(connect_readonly(backup_path)) as readonly:
        assert check_business_integrity(readonly) == [
            "連動データの復元検査には共通 DB の業務タイムゾーンが必要です。"
        ]
        assert readonly.total_changes == 0
    assert hashlib.sha256(backup_path.read_bytes()).digest() == original_hash


def test_linked_result_backup_pair_is_validated_against_common(
    linked_reading_database: sqlite3.Connection, tmp_path: Path
) -> None:
    meter_path = tmp_path / "meter.db"
    common_path = tmp_path / "common.db"
    copy_database(linked_reading_database, meter_path)
    create_common_database(common_path)
    with closing(sqlite3.connect(common_path, autocommit=True)) as common:
        common.execute("INSERT INTO staff VALUES (?, '担当者', 1, '')", (STAFF_ID,))
    validate_meter_backup_candidate(meter_path)
    validate_meter_backup_against_common(meter_path, common_path)
    with closing(sqlite3.connect(meter_path, autocommit=True)) as meter:
        meter.execute(
            "UPDATE meter_assignments SET effective_from = '2026-02-03 18:00:00' "
            "WHERE measurement_definition_id = 'linked'"
        )
    with pytest.raises(ValueError, match="開始時点の割当が一致しません"):
        validate_meter_backup_against_common(meter_path, common_path)
    with closing(sqlite3.connect(common_path, autocommit=True)) as common:
        common.execute("UPDATE common_settings SET timezone = 'UTC'")
    validate_meter_backup_against_common(meter_path, common_path)
    with closing(sqlite3.connect(common_path, autocommit=True)) as common:
        common.execute("UPDATE common_settings SET timezone = 'invalid-timezone'")
    with pytest.raises(ValueError, match="業務タイムゾーンが不正"):
        validate_meter_backup_against_common(meter_path, common_path)
    with closing(sqlite3.connect(common_path, autocommit=True)) as common:
        common.execute("UPDATE common_settings SET timezone = 'UTC'")
    with closing(sqlite3.connect(meter_path, autocommit=True)) as meter:
        meter.execute(
            "UPDATE reading_transactions SET raw_reading = '13' "
            "WHERE planned_reading_id = 'linked-plan'"
        )
    with pytest.raises(ValueError, match="結果または連動元"):
        validate_meter_backup_against_common(meter_path, common_path)


@pytest.mark.parametrize(
    ("statement", "expected"),
    [
        (
            "UPDATE reading_transactions SET raw_reading = '13' "
            "WHERE planned_reading_id = 'linked-plan'",
            "結果または連動元",
        ),
        (
            "UPDATE reading_transactions SET linked_source_planned_reading_id = NULL "
            "WHERE planned_reading_id = 'linked-plan'",
            "結果または連動元",
        ),
        (
            "UPDATE planned_readings SET scheduled_at = '2026-02-04 06:00:00' "
            "WHERE planned_reading_id = 'source-plan'",
            "対応する主定義",
        ),
    ],
)
def test_link_reading_integrity_rejects_mismatch(
    linked_reading_database: sqlite3.Connection, statement: str, expected: str
) -> None:
    linked_reading_database.execute(statement)
    assert any(expected in reason for reason in check_business_integrity(linked_reading_database))


@pytest.mark.parametrize(
    "invalid_reference", ["other-definition", "other-day", "other-session", "other-time"]
)
def test_link_reading_rejects_wrong_source_reference(
    linked_reading_database: sqlite3.Connection, invalid_reference: str
) -> None:
    conn = linked_reading_database
    if invalid_reference == "other-definition":
        definition_id = "linked"
        scheduled = _at(4)
    elif invalid_reference == "other-day":
        definition_id = DEFINITION_ID
        scheduled = datetime(2026, 2, 5, 4, tzinfo=UTC)
    else:
        definition_id = DEFINITION_ID
        scheduled = _at(5) if invalid_reference == "other-time" else _at(4)
    create_plan(
        SQLiteRepository(conn), "wrong-source", scheduled, measurement_definition_id=definition_id
    )
    if invalid_reference == "other-session":
        conn.execute(
            "UPDATE planned_readings SET reading_session = '14:00' "
            "WHERE planned_reading_id = 'wrong-source'"
        )
    conn.execute(
        "UPDATE reading_transactions SET linked_source_planned_reading_id = 'wrong-source' "
        "WHERE planned_reading_id = 'linked-plan'"
    )
    reasons = check_business_integrity(conn, business_timezone=UTC)
    assert any("連動元が履歴・予定枠と一致しません" in reason for reason in reasons)


def test_link_reference_is_rejected_outside_link_interval(
    linked_reading_database: sqlite3.Connection,
) -> None:
    conn = linked_reading_database
    conn.execute("UPDATE measurement_definition_links SET effective_from_date = '2026-02-05'")
    reasons = check_business_integrity(conn, business_timezone=UTC)
    assert any("連動元が履歴・予定枠と一致しません" in reason for reason in reasons)


@pytest.mark.parametrize("state", ["skipped", "unreachable", "meter_fault"])
def test_link_readings_accept_equal_non_measured_results(
    linked_reading_database: sqlite3.Connection, state: str
) -> None:
    conn = linked_reading_database
    conn.execute(
        "UPDATE reading_transactions SET result_status = ?, raw_reading = NULL, "
        "last_reading = NULL, usage_delta = NULL",
        (state,),
    )
    assert check_business_integrity(conn, business_timezone=ZoneInfo("Asia/Tokyo")) == []
    conn.execute(
        "UPDATE reading_transactions SET result_status = 'skipped' "
        "WHERE planned_reading_id = 'linked-plan'"
    )
    if state != "skipped":
        assert any(
            "結果または連動元" in reason
            for reason in check_business_integrity(conn, business_timezone=ZoneInfo("Asia/Tokyo"))
        )


@pytest.mark.parametrize("superseded", ["source-plan", "linked-plan"])
def test_link_reading_ignores_superseded_slots(
    linked_reading_database: sqlite3.Connection, superseded: str
) -> None:
    conn = linked_reading_database
    conn.execute(
        "UPDATE planned_readings SET task_state = 'superseded' WHERE planned_reading_id = ?",
        (superseded,),
    )
    reasons = check_business_integrity(conn, business_timezone=UTC)
    if superseded == "source-plan":
        assert any("対応する主定義の予定枠がありません" in reason for reason in reasons)
    else:
        assert not any("連動予定枠 linked-plan" in reason for reason in reasons)


def test_link_reading_rejects_ambiguous_source_slots(
    linked_reading_database: sqlite3.Connection,
) -> None:
    create_plan(SQLiteRepository(linked_reading_database), "second-source", _at(5))
    reasons = check_business_integrity(linked_reading_database, business_timezone=UTC)
    assert any("対応する主定義の予定枠がありません" in reason for reason in reasons)


def test_link_reading_rejects_different_result_status(
    linked_reading_database: sqlite3.Connection,
) -> None:
    conn = linked_reading_database
    conn.execute(
        "UPDATE reading_transactions SET result_status = 'skipped', raw_reading = NULL, "
        "last_reading = NULL, usage_delta = NULL WHERE planned_reading_id = 'linked-plan'"
    )
    assert any(
        "結果または連動元" in reason
        for reason in check_business_integrity(conn, business_timezone=UTC)
    )


def test_link_schedule_integrity_checks_future_history(
    linked_reading_database: sqlite3.Connection,
) -> None:
    schedule = serialize_schedule(DailySchedule((ScheduleItem(ReadingSession.SESSION_1400),)))
    linked_reading_database.execute(
        "INSERT INTO measurement_definition_schedules VALUES ('linked', ?, ?, ?)",
        ("2026-02-10", schedule, "2026-02-01 00:00:00"),
    )
    assert any(
        "スケジュールが包含されません" in reason
        for reason in check_business_integrity(linked_reading_database)
    )


def test_link_schedule_rejects_invalid_monthly_selector_without_long_search(
    linked_reading_database: sqlite3.Connection,
) -> None:
    conn = linked_reading_database
    conn.execute(
        "UPDATE measurement_definitions SET reading_cycle = 'monthly' "
        "WHERE measurement_definition_id = 'linked'"
    )
    conn.execute(
        "UPDATE measurement_definition_schedules SET schedule_json = ? "
        "WHERE measurement_definition_id = 'linked'",
        (
            '{"selector_type":"nth_weekday","nth":99,"nth_weekday":0,'
            '"reading_session":"08:00","day_offset":-999999}',
        ),
    )
    reasons = check_business_integrity(conn, business_timezone=ZoneInfo("Asia/Tokyo"))
    assert any("スケジュール" in reason for reason in reasons)


def test_link_assignment_check_uses_common_business_timezone(
    linked_reading_database: sqlite3.Connection,
) -> None:
    conn = linked_reading_database
    conn.execute(
        "UPDATE meter_assignments SET effective_from = '2026-02-03 18:00:00' "
        "WHERE measurement_definition_id = 'linked'"
    )
    assert any(
        "開始時点の割当が一致しません" in reason
        for reason in check_business_integrity(conn, business_timezone=ZoneInfo("Asia/Tokyo"))
    )
    assert not any(
        "開始時点の割当が一致しません" in reason
        for reason in check_business_integrity(conn, business_timezone=UTC)
    )


def test_link_assignment_start_accounts_for_negative_day_offset(
    linked_reading_database: sqlite3.Connection,
) -> None:
    conn = linked_reading_database
    schedule = serialize_schedule(DailySchedule((ScheduleItem(ReadingSession.SESSION_0800, -1),)))
    conn.execute(
        "UPDATE measurement_definition_schedules SET schedule_json = ?",
        (schedule,),
    )
    conn.execute(
        "UPDATE meter_assignments SET effective_from = '2026-02-03 00:00:00' "
        "WHERE measurement_definition_id = 'linked'"
    )
    assert any(
        "開始時点の割当が一致しません" in reason
        for reason in check_business_integrity(conn, business_timezone=ZoneInfo("Asia/Tokyo"))
    )


def test_link_assignment_start_follows_weekly_schedule_history(
    linked_reading_database: sqlite3.Connection,
) -> None:
    conn = linked_reading_database
    conn.execute(
        "UPDATE measurement_definitions SET reading_cycle = 'weekly' "
        "WHERE measurement_definition_id = 'linked'"
    )
    conn.execute(
        "UPDATE measurement_definition_schedules SET schedule_json = ? "
        "WHERE measurement_definition_id = ?",
        (
            serialize_schedule(DailySchedule((ScheduleItem(ReadingSession.SESSION_0800, -3),))),
            DEFINITION_ID,
        ),
    )
    conn.execute(
        "UPDATE measurement_definition_schedules SET schedule_json = ? "
        "WHERE measurement_definition_id = 'linked'",
        (serialize_schedule(WeeklySchedule(0, ReadingSession.SESSION_0800, -3)),),
    )
    conn.execute(
        "UPDATE meter_assignments SET effective_from = '2026-02-03 12:00:00' "
        "WHERE measurement_definition_id = 'linked'"
    )
    assert not any(
        "開始時点の割当が一致しません" in reason
        for reason in check_business_integrity(conn, business_timezone=UTC)
    )
    conn.execute(
        "INSERT INTO measurement_definition_schedules VALUES ('linked', ?, ?, ?)",
        (
            "2026-02-05",
            serialize_schedule(WeeklySchedule(4, ReadingSession.SESSION_0800, -3)),
            "2026-02-04 04:00:00",
        ),
    )
    assert any(
        "開始時点の割当が一致しません" in reason
        for reason in check_business_integrity(conn, business_timezone=UTC)
    )


def test_link_assignment_allows_different_start_and_multiplier(
    linked_reading_database: sqlite3.Connection,
) -> None:
    conn = linked_reading_database
    conn.execute(
        "UPDATE meter_assignments SET effective_from = '2026-01-30 15:00:00', multiplier = '2' "
        "WHERE measurement_definition_id = 'linked'"
    )
    assert check_business_integrity(conn, business_timezone=ZoneInfo("Asia/Tokyo")) == []


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE meter_assignments SET rollover_value = '1000' "
        "WHERE measurement_definition_id = 'linked'",
        "UPDATE meter_assignments SET effective_to = '2026-02-05 00:00:00' "
        "WHERE measurement_definition_id = 'linked'",
        "DELETE FROM meter_assignments",
    ],
)
def test_link_assignment_requires_matching_existing_assignments(
    linked_reading_database: sqlite3.Connection, statement: str
) -> None:
    conn = linked_reading_database
    conn.execute(statement)
    assert any(
        "開始時点の割当が一致しません" in reason
        for reason in check_business_integrity(conn, business_timezone=ZoneInfo("Asia/Tokyo"))
    )


def test_link_assignment_requires_same_physical_meter(
    linked_reading_database: sqlite3.Connection,
) -> None:
    conn = linked_reading_database
    conn.execute(
        "INSERT INTO physical_meters (meter_id, location_id, location_name, meter_name, category) "
        "VALUES ('other-meter', ?, '試験場所', '別の計器', 'water')",
        (LOCATION_ID,),
    )
    conn.execute(
        "UPDATE meter_assignments SET meter_id = 'other-meter' "
        "WHERE measurement_definition_id = 'linked'"
    )
    assert any(
        "開始時点の割当が一致しません" in reason
        for reason in check_business_integrity(conn, business_timezone=ZoneInfo("Asia/Tokyo"))
    )


def test_link_assignment_checks_later_changes_only_during_link(
    linked_reading_database: sqlite3.Connection,
) -> None:
    conn = linked_reading_database
    conn.execute(
        "INSERT INTO measurement_definition_links VALUES "
        "('linked', '2026-02-06', NULL, ?, '担当者', NULL, '2026-02-04 04:00:00')",
        (STAFF_ID,),
    )
    conn.execute(
        "UPDATE meter_assignments SET effective_to = '2026-02-10 00:00:00' "
        "WHERE measurement_definition_id IN (?, 'linked')",
        (DEFINITION_ID,),
    )
    for definition_id, rollover in ((DEFINITION_ID, "1000"), ("linked", "2000")):
        conn.execute(
            "INSERT INTO meter_assignments "
            "(measurement_definition_id, meter_id, effective_from, multiplier, rollover_value) "
            "VALUES (?, ?, '2026-02-10 00:00:00', '1', ?)",
            (definition_id, METER_ID, rollover),
        )
    reasons = check_business_integrity(conn, business_timezone=ZoneInfo("Asia/Tokyo"))
    assert not any("連動期間中の割当履歴が一致しません" in reason for reason in reasons)
    conn.execute(
        "UPDATE meter_assignments SET effective_to = '2026-02-05 00:00:00' "
        "WHERE effective_to = '2026-02-10 00:00:00'"
    )
    conn.execute(
        "UPDATE meter_assignments SET effective_from = '2026-02-05 00:00:00' "
        "WHERE effective_from = '2026-02-10 00:00:00'"
    )
    reasons = check_business_integrity(conn, business_timezone=ZoneInfo("Asia/Tokyo"))
    assert any("連動期間中の割当履歴が一致しません" in reason for reason in reasons)


def test_link_assignment_accepts_matching_subsequent_assignments(
    linked_reading_database: sqlite3.Connection,
) -> None:
    conn = linked_reading_database
    conn.execute("UPDATE meter_assignments SET effective_to = '2026-02-05 00:00:00'")
    for definition_id in (DEFINITION_ID, "linked"):
        conn.execute(
            "INSERT INTO meter_assignments "
            "(measurement_definition_id, meter_id, effective_from, multiplier, rollover_value) "
            "VALUES (?, ?, '2026-02-05 00:00:00', '1', '1000')",
            (definition_id, METER_ID),
        )
    assert check_business_integrity(conn, business_timezone=ZoneInfo("Asia/Tokyo")) == []


def test_link_assignment_end_accounts_for_positive_day_offset(
    linked_reading_database: sqlite3.Connection,
) -> None:
    conn = linked_reading_database
    schedule = serialize_schedule(DailySchedule((ScheduleItem(ReadingSession.SESSION_0800, 1),)))
    conn.execute("UPDATE measurement_definition_schedules SET schedule_json = ?", (schedule,))
    conn.execute(
        "INSERT INTO measurement_definition_links VALUES "
        "('linked', '2026-02-06', NULL, ?, '担当者', NULL, '2026-02-04 04:00:00')",
        (STAFF_ID,),
    )
    conn.execute("UPDATE meter_assignments SET effective_to = '2026-02-06 12:00:00'")
    for definition_id, rollover in ((DEFINITION_ID, "1000"), ("linked", "2000")):
        conn.execute(
            "INSERT INTO meter_assignments "
            "(measurement_definition_id, meter_id, effective_from, multiplier, rollover_value) "
            "VALUES (?, ?, '2026-02-06 12:00:00', '1', ?)",
            (definition_id, METER_ID, rollover),
        )
    reasons = check_business_integrity(conn, business_timezone=ZoneInfo("Asia/Tokyo"))
    assert any("連動期間中の割当履歴が一致しません" in reason for reason in reasons)
    conn.execute(
        "UPDATE meter_assignments SET effective_to = '2026-02-06 15:00:00' "
        "WHERE effective_to = '2026-02-06 12:00:00'"
    )
    conn.execute(
        "UPDATE meter_assignments SET effective_from = '2026-02-06 15:00:00' "
        "WHERE effective_from = '2026-02-06 12:00:00'"
    )
    reasons = check_business_integrity(conn, business_timezone=ZoneInfo("Asia/Tokyo"))
    assert not any("連動期間中の割当履歴が一致しません" in reason for reason in reasons)


def test_link_reading_rejects_missing_result_and_reverse_reference(
    linked_reading_database: sqlite3.Connection,
) -> None:
    conn = linked_reading_database
    conn.execute("DELETE FROM reading_transactions WHERE planned_reading_id = 'linked-plan'")
    conn.execute(
        "UPDATE planned_readings SET task_state = 'open' WHERE planned_reading_id = 'linked-plan'"
    )
    assert any("結果または連動元" in reason for reason in check_business_integrity(conn))

    conn.execute(
        "UPDATE reading_transactions SET linked_source_planned_reading_id = 'linked-plan' "
        "WHERE planned_reading_id = 'source-plan'"
    )
    assert any(
        "連動元が履歴・予定枠と一致しません" in reason for reason in check_business_integrity(conn)
    )


def test_link_reading_rejects_missing_source_result(
    linked_reading_database: sqlite3.Connection,
) -> None:
    conn = linked_reading_database
    conn.execute("DELETE FROM reading_transactions WHERE planned_reading_id = 'source-plan'")
    conn.execute(
        "UPDATE planned_readings SET task_state = 'auto_closed' "
        "WHERE planned_reading_id = 'source-plan'"
    )
    assert any("結果または連動元" in reason for reason in check_business_integrity(conn))


def test_link_reading_compares_structured_business_values(
    linked_reading_database: sqlite3.Connection,
) -> None:
    conn = linked_reading_database
    conn.execute(
        "UPDATE measurement_definitions "
        "SET value_schema = 'power_factor_percent_phase', calculation_method = 'raw_only'"
    )
    conn.execute(
        "UPDATE reading_transactions SET raw_reading = NULL, last_reading = NULL, "
        "usage_delta = NULL, structured_payload_json = ? WHERE planned_reading_id = 'source-plan'",
        ('{"percent":"95.5","phase":"lag"}',),
    )
    conn.execute(
        "UPDATE reading_transactions SET raw_reading = NULL, last_reading = NULL, "
        "usage_delta = NULL, structured_payload_json = ? WHERE planned_reading_id = 'linked-plan'",
        ('{"phase":"lag","percent":"95.50"}',),
    )
    assert check_business_integrity(conn, business_timezone=ZoneInfo("Asia/Tokyo")) == []
    conn.execute(
        "UPDATE reading_transactions SET structured_payload_json = ? "
        "WHERE planned_reading_id = 'linked-plan'",
        ('{"percent":"95.5","phase":"lead"}',),
    )
    assert any(
        "結果または連動元" in reason
        for reason in check_business_integrity(conn, business_timezone=ZoneInfo("Asia/Tokyo"))
    )


def test_link_rejects_invalid_planned_business_date(
    linked_reading_database: sqlite3.Connection,
) -> None:
    linked_reading_database.execute(
        "UPDATE planned_readings SET business_date = '2026-02-30' "
        "WHERE planned_reading_id = 'linked-plan'"
    )
    assert any(
        "連動予定枠 linked-plan の業務日" in reason
        for reason in check_business_integrity(linked_reading_database)
    )


@pytest.fixture
def prepared_database(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> tuple[sqlite3.Connection, str]:
    conn, repository = file_database_repository
    writer, sync = build_services(
        conn, repository, multiplier=Decimal("10"), rollover_value=Decimal("1000")
    )
    repository.create_meter_master(
        MeterMasterCreateRequest(
            meter_id="new-meter",
            location_id=LOCATION_ID,
            location_name="試験場所",
            meter_name="交換先",
            category=Category.WATER,
        )
    )
    create_plan(repository, "old-reading", _at(4))
    create_plan(repository, "old-slot", _at(6))
    writer.save_manual_reading(
        ManualReadingInput("old-reading", ResultStatus.MEASURED, _at(4), Decimal("100"), None),
        staff_id=STAFF_ID,
    )
    replacement = MeterReplacementSubmission.model_validate(
        {
            "replacement_event_id": "replacement",
            "location_id": LOCATION_ID,
            "old_meter_id": METER_ID,
            "new_meter_id": "new-meter",
            "replaced_at": _at(5),
            "client_updated_at": _at(5),
            "old_final_reading": "120",
            "new_initial_reading": "5",
            "updated_by": "試験担当",
        }
    )
    response = sync.sync(
        MeterReadingSyncRequest(reading_items=[], replacement_items=[replacement]),
        confirmation_context(),
    )
    assert response.accepted_replacement_items == 1
    old_slot = repository.get_planned_reading("old-slot")
    assert old_slot is not None and old_slot.superseded_by_planned_reading_id is not None
    successor = old_slot.superseded_by_planned_reading_id
    writer.save_manual_reading(
        ManualReadingInput(successor, ResultStatus.MEASURED, _at(6), Decimal("8"), None),
        staff_id=STAFF_ID,
    )
    old_assignment = next(
        item
        for item in repository.list_meter_assignments(DEFINITION_ID)
        if item.meter_id == METER_ID
    )
    correction = AssignmentCalculationSettingsService(
        repository,
        repository,
        repository,
        repository,
        repository,
        repository,
        repository,
        build_test_staff_repository(),
        transaction_factory=partial(transaction, conn),
        now_provider=lambda: datetime(2026, 2, 5, tzinfo=UTC),
        id_provider=lambda: "correction",
    )
    correction.correct_assignment(
        AssignmentCalculationCorrectionInput(
            measurement_definition_id=DEFINITION_ID,
            meter_id=METER_ID,
            effective_from=old_assignment.effective_from,
            multiplier=Decimal("12"),
            rollover_value=Decimal("1000"),
            staff_id=STAFF_ID,
            reason="倍率訂正",
        )
    )
    return conn, successor


def test_link_boundaries_require_matching_values_and_both_definitions(
    prepared_database: tuple[sqlite3.Connection, str],
) -> None:
    conn, _ = prepared_database
    conn.execute(
        "INSERT INTO measurement_definitions "
        "SELECT 'linked', location_id, meter_id, display_name, category, unit, value_schema, "
        "multiplier, decimal_places, warning_threshold, rollover_value, calculation_method, "
        "reading_cycle, purpose, generation_start_date, is_active FROM measurement_definitions "
        "WHERE measurement_definition_id = ?",
        (DEFINITION_ID,),
    )
    conn.execute(
        "INSERT INTO meter_assignments "
        "SELECT 'linked', meter_id, effective_from, effective_to, multiplier, rollover_value, "
        "initial_reading FROM meter_assignments WHERE measurement_definition_id = ?",
        (DEFINITION_ID,),
    )
    conn.execute(
        "INSERT INTO measurement_definition_links VALUES "
        "('linked', '2026-02-04', ?, ?, '担当者', NULL, '2026-02-04 04:00:00')",
        (DEFINITION_ID, STAFF_ID),
    )
    assert any("交換境界 replacement" in reason for reason in check_business_integrity(conn))
    conn.execute(
        "INSERT INTO replacement_boundaries "
        "SELECT replacement_event_id, 'linked', location_id, business_date, old_meter_id, "
        "new_meter_id, replaced_at, old_assignment_effective_from, new_assignment_effective_from, "
        "previous_measured_reading, previous_measured_planned_reading_id, old_final_reading, "
        "old_meter_usage_delta, new_initial_reading, created_at, updated_at "
        "FROM replacement_boundaries WHERE measurement_definition_id = ?",
        (DEFINITION_ID,),
    )
    assert not any(
        "最終値・初期値が一致しません" in reason for reason in check_business_integrity(conn)
    )
    conn.execute(
        "UPDATE replacement_boundaries SET new_initial_reading = '5.0', "
        "old_final_reading = '120.00' "
        "WHERE measurement_definition_id = 'linked'"
    )
    assert not any(
        "最終値・初期値が一致しません" in reason for reason in check_business_integrity(conn)
    )
    for column, value in (("new_initial_reading", "6"), ("old_final_reading", "121")):
        conn.execute(
            f"UPDATE replacement_boundaries SET {column} = ? "
            "WHERE measurement_definition_id = 'linked'",
            (value,),
        )
        assert any(
            "最終値・初期値が一致しません" in reason for reason in check_business_integrity(conn)
        )
        conn.execute(
            f"UPDATE replacement_boundaries SET {column} = "
            f"(SELECT {column} FROM replacement_boundaries WHERE measurement_definition_id = ?) "
            "WHERE measurement_definition_id = 'linked'",
            (DEFINITION_ID,),
        )
    conn.execute(
        "UPDATE replacement_boundaries SET new_initial_reading = NULL "
        "WHERE measurement_definition_id = 'linked'"
    )
    assert any(
        "最終値・初期値が一致しません" in reason for reason in check_business_integrity(conn)
    )
    conn.execute("UPDATE measurement_definition_links SET effective_from_date = '2026-02-05'")
    assert not any(
        "最終値・初期値が一致しません" in reason for reason in check_business_integrity(conn)
    )


def test_backup_business_check_accepts_real_history_without_writing(
    prepared_database: tuple[sqlite3.Connection, str], tmp_path: Path
) -> None:
    conn, _ = prepared_database
    original_changes = conn.total_changes
    assert check_business_integrity(conn) == []
    assert conn.total_changes == original_changes
    backup_path = tmp_path / "backup.db"
    copy_database(conn, backup_path)
    original_hash = hashlib.sha256(backup_path.read_bytes()).digest()
    readonly = connect_readonly(backup_path)
    try:
        assert check_business_integrity(readonly) == []
        assert readonly.total_changes == 0
    finally:
        readonly.close()
    assert hashlib.sha256(backup_path.read_bytes()).digest() == original_hash


def test_restore_rejects_source_reference_without_link_history(
    prepared_database: tuple[sqlite3.Connection, str],
) -> None:
    conn, successor = prepared_database
    conn.execute(
        "UPDATE reading_transactions SET linked_source_planned_reading_id = 'old-reading' "
        "WHERE planned_reading_id = ?",
        (successor,),
    )
    reasons = check_business_integrity(conn)
    assert any("共通 DB の業務タイムゾーンが必要" in reason for reason in reasons)
    assert any(
        "連動元が履歴・予定枠と一致しません" in reason
        for reason in check_business_integrity(conn, business_timezone=UTC)
    )


def test_legacy_location_name_conflict_is_a_warning_not_a_restore_blocker(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    build_services(conn, repository)
    repository.create_meter_master(
        MeterMasterCreateRequest(
            meter_id="second-meter",
            location_id=LOCATION_ID,
            location_name="試験場所",
            meter_name="別メーター",
            category=Category.WATER,
        )
    )
    conn.execute(
        "UPDATE physical_meters SET location_name = '旧名称' WHERE meter_id = ?",
        (METER_ID,),
    )

    assert check_business_integrity(conn) == []
    assert any(
        "場所 test-location に異なる場所名" in warning
        for warning in list_business_integrity_warnings(conn)
    )


@pytest.fixture
def signed_raw_only_database(
    prepared_database: tuple[sqlite3.Connection, str],
) -> sqlite3.Connection:
    conn, _ = prepared_database
    conn.execute("UPDATE measurement_definitions SET calculation_method = 'raw_only'")
    conn.execute(
        "UPDATE reading_transactions SET raw_reading = '-2.50', "
        "last_reading = NULL, usage_delta = NULL"
    )
    conn.execute(
        "UPDATE replacement_boundaries SET previous_measured_reading = '-2.50', "
        "old_final_reading = '-1', new_initial_reading = '-3', old_meter_usage_delta = NULL"
    )
    return conn


def test_backup_preserves_negative_raw_only_readings_across_replacement(
    signed_raw_only_database: sqlite3.Connection, tmp_path: Path
) -> None:
    conn = signed_raw_only_database
    path = tmp_path / "copy" / "meter-reading.db"
    path.parent.mkdir()
    copy_database(conn, path)
    conn.execute("UPDATE reading_transactions SET raw_reading = '50'")
    with closing(connect_readonly(path, immutable=True)) as restored:
        assert restored.execute("SELECT raw_reading FROM reading_transactions").fetchall() == [
            ("-2.50",),
            ("-2.50",),
        ]
        assert restored.execute(
            "SELECT previous_measured_reading, old_final_reading, new_initial_reading "
            "FROM replacement_boundaries"
        ).fetchall() == [("-2.50", "-1", "-3")]


@pytest.mark.parametrize(
    ("table", "column"),
    [
        ("reading_transactions", "raw_reading"),
        ("replacement_boundaries", "previous_measured_reading"),
        ("replacement_boundaries", "old_final_reading"),
        ("replacement_boundaries", "new_initial_reading"),
    ],
)
def test_restore_rejects_negative_zero_in_signed_raw_only_columns(
    signed_raw_only_database: sqlite3.Connection, tmp_path: Path, table: str, column: str
) -> None:
    backup = tmp_path / "negative-zero.db"
    copy_database(signed_raw_only_database, backup)
    with closing(connect(backup)) as candidate:
        candidate.execute(f"UPDATE {table} SET {column} = ?", ("-0.00",))
    with pytest.raises(ValueError, match=column):
        validate_meter_backup_candidate(backup)


@pytest.mark.parametrize(
    ("table", "column", "value", "superseded"),
    [
        ("reading_transactions", "raw_reading", "-1", False),
        ("reading_transactions", "raw_reading", "-1", True),
        ("reading_transactions", "last_reading", "-1", False),
        ("reading_transactions", "usage_delta", "-1", False),
        ("reading_transactions", "raw_reading", "-0.00", True),
        ("reading_transactions", "usage_delta", "-0.00", False),
        ("replacement_boundaries", "previous_measured_reading", "-1", False),
        ("replacement_boundaries", "old_final_reading", "-1", False),
        ("replacement_boundaries", "new_initial_reading", "-1", False),
        ("replacement_boundaries", "new_initial_reading", "-0.00", False),
    ],
)
def test_restore_rejects_invalid_reading_sign(
    prepared_database: tuple[sqlite3.Connection, str],
    tmp_path: Path,
    table: str,
    column: str,
    value: str,
    superseded: bool,
) -> None:
    conn, successor = prepared_database
    backup = tmp_path / "bad-sign.db"
    copy_database(conn, backup)
    with closing(connect(backup)) as candidate:
        if superseded:
            candidate.execute(
                "UPDATE planned_readings SET task_state = 'superseded', "
                "close_reason = 'schedule_recomposed' WHERE planned_reading_id = ?",
                (successor,),
            )
        if table == "reading_transactions":
            candidate.execute(
                f"UPDATE reading_transactions SET {column} = ? WHERE planned_reading_id = ?",
                (value, successor),
            )
        else:
            candidate.execute(f"UPDATE replacement_boundaries SET {column} = ?", (value,))
    with pytest.raises(ValueError, match=column):
        validate_meter_backup_candidate(backup)


@pytest.mark.parametrize(
    ("table", "column"),
    [
        ("measurement_definitions", "multiplier"),
        ("measurement_definitions", "warning_threshold"),
        ("measurement_definitions", "rollover_value"),
        ("meter_assignments", "multiplier"),
        ("meter_assignments", "rollover_value"),
        ("meter_assignments", "initial_reading"),
        ("assignment_calculation_corrections", "old_multiplier"),
        ("assignment_calculation_corrections", "old_rollover_value"),
        ("assignment_calculation_corrections", "new_multiplier"),
        ("assignment_calculation_corrections", "new_rollover_value"),
        ("reading_transactions", "raw_reading"),
        ("reading_transactions", "last_reading"),
        ("reading_transactions", "usage_delta"),
        ("replacement_events", "old_final_reading"),
        ("replacement_events", "new_initial_reading"),
        ("replacement_boundaries", "previous_measured_reading"),
        ("replacement_boundaries", "old_final_reading"),
        ("replacement_boundaries", "old_meter_usage_delta"),
        ("replacement_boundaries", "new_initial_reading"),
    ],
)
def test_every_decimal_column_rejects_nonplain_values(
    prepared_database: tuple[sqlite3.Connection, str], table: str, column: str
) -> None:
    conn, _ = prepared_database
    conn.execute(f"UPDATE {table} SET {column} = ?", ("1e2",))
    assert any(f"{table}.{column}" in reason for reason in check_business_integrity(conn))


@pytest.mark.parametrize("value", ["NaN", "Infinity", "+1", "01", ".5", "-1", "0"])
def test_assignment_multiplier_rejects_invalid_values(
    prepared_database: tuple[sqlite3.Connection, str], value: str
) -> None:
    conn, _ = prepared_database
    conn.execute(
        "UPDATE meter_assignments SET multiplier = ? WHERE meter_id = ?", (value, METER_ID)
    )
    assert any(
        "meter_assignments.multiplier" in reason for reason in check_business_integrity(conn)
    )


@pytest.mark.parametrize(
    ("meter_id", "value", "expected"),
    [
        (METER_ID, "-1", "meter_assignments.initial_reading"),
        (METER_ID, "1000", "ロールオーバー"),
        ("new-meter", "5", "最初の割当"),
    ],
)
def test_integrity_rejects_invalid_initial_readings(
    prepared_database: tuple[sqlite3.Connection, str], meter_id: str, value: str, expected: str
) -> None:
    conn, _ = prepared_database
    conn.execute(
        "UPDATE meter_assignments SET initial_reading = ? WHERE meter_id = ?", (value, meter_id)
    )
    assert any(expected in reason for reason in check_business_integrity(conn))


def test_integrity_rejects_initial_reading_for_raw_only(
    prepared_database: tuple[sqlite3.Connection, str],
) -> None:
    conn, _ = prepared_database
    conn.execute(
        "UPDATE meter_assignments SET initial_reading = '1' WHERE meter_id = ?", (METER_ID,)
    )
    conn.execute(
        "UPDATE measurement_definitions SET calculation_method = 'raw_only' "
        "WHERE measurement_definition_id = ?",
        (DEFINITION_ID,),
    )
    assert any("測定方式" in reason for reason in check_business_integrity(conn))


@pytest.mark.parametrize(
    ("statements", "message"),
    [
        (
            (
                "UPDATE reading_transactions SET raw_reading = NULL "
                "WHERE planned_reading_id = 'old-reading'",
            ),
            "数値実測結果",
        ),
        (
            (
                "UPDATE reading_transactions SET result_status = 'skipped' "
                "WHERE planned_reading_id = 'old-reading'",
            ),
            "非実測結果",
        ),
        (
            (
                "UPDATE planned_readings SET task_state = 'open' "
                "WHERE planned_reading_id = 'old-reading'",
            ),
            "未完了",
        ),
        (
            (
                "UPDATE planned_readings SET task_state = 'completed' "
                "WHERE planned_reading_id = 'old-slot'",
            ),
            "結果がありません",
        ),
        (("UPDATE measurement_definitions SET calculation_method = 'raw_only'",), "raw_only"),
        (
            (
                "UPDATE measurement_definitions SET value_schema = 'power_factor_percent_phase'",
                "UPDATE reading_transactions SET raw_reading = NULL, last_reading = NULL, "
                "usage_delta = NULL, structured_payload_json = "
                '\'{"percent":"101","phase":"lead"}\'',
            ),
            "力率データ",
        ),
        (("UPDATE replacement_boundaries SET old_final_reading = '1001'",), "ロールオーバー値"),
        (("UPDATE replacement_events SET old_final_reading = '121'",), "重複保存"),
        (
            (
                "UPDATE replacement_boundaries "
                "SET previous_measured_planned_reading_id = 'old-slot'",
            ),
            "前回実測",
        ),
        (
            ("UPDATE replacement_boundaries SET previous_measured_reading = NULL",),
            "前回実測値と参照先",
        ),
        (("UPDATE replacement_boundaries SET old_meter_usage_delta = NULL",), "旧メーター使用量"),
        (
            ("UPDATE assignment_calculation_corrections SET corrected_at = 'not-a-date'",),
            "訂正日時",
        ),
        (
            (
                "UPDATE replacement_events SET new_initial_reading = '1000'",
                "UPDATE replacement_boundaries SET new_initial_reading = '1000'",
            ),
            "ロールオーバー値",
        ),
        (
            (
                "UPDATE replacement_events SET replaced_at = '2026-02-04 05:00:01'",
                "UPDATE replacement_boundaries SET replaced_at = '2026-02-04 05:00:01'",
            ),
            "旧・新割当の期間",
        ),
    ],
)
def test_business_inconsistencies_are_reported(
    prepared_database: tuple[sqlite3.Connection, str], statements: tuple[str, ...], message: str
) -> None:
    conn, _ = prepared_database
    for sql in statements:
        conn.execute(sql)
    assert any(message in reason for reason in check_business_integrity(conn))


def test_overlapping_assignment_periods_are_rejected(
    prepared_database: tuple[sqlite3.Connection, str],
) -> None:
    conn, _ = prepared_database
    conn.execute(
        "INSERT INTO meter_assignments "
        "(measurement_definition_id, meter_id, effective_from, effective_to, multiplier) "
        "VALUES (?, ?, '2026-02-04 04:30:00', '2026-02-04 06:30:00', '1')",
        (DEFINITION_ID, METER_ID),
    )
    assert any("割当期間が重複" in reason for reason in check_business_integrity(conn))


def test_wrong_meter_for_a_live_slot_is_rejected(
    prepared_database: tuple[sqlite3.Connection, str],
) -> None:
    conn, successor = prepared_database
    conn.execute(
        "UPDATE planned_readings SET meter_id = ? WHERE planned_reading_id = ?",
        (METER_ID, successor),
    )
    assert any("割当を一意に解決" in reason for reason in check_business_integrity(conn))


def test_valid_power_factor_and_raw_only_values_are_accepted(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    writer, _ = build_services(conn, repository)
    conn.execute("UPDATE measurement_definitions SET calculation_method = 'raw_only'")
    create_plan(repository, "raw", _at(4))
    writer.save_manual_reading(
        ManualReadingInput("raw", ResultStatus.MEASURED, _at(4), Decimal("12"), None),
        staff_id=STAFF_ID,
    )
    repository.create_meter_master(
        MeterMasterCreateRequest(
            meter_id="power-meter",
            location_id=LOCATION_ID,
            location_name="試験場所",
            meter_name="力率計",
            category=Category.ELECTRICITY,
        )
    )
    repository.create_measurement_definition(
        MeasurementDefinitionCreateRequest(
            measurement_definition_id="power-definition",
            location_id=LOCATION_ID,
            display_name="力率",
            category=Category.ELECTRICITY,
            unit="%",
            value_schema=ValueSchema.POWER_FACTOR_PERCENT_PHASE,
            multiplier=Decimal("1"),
            decimal_places=2,
            warning_threshold=None,
            rollover_value=None,
            calculation_method=CalculationMethod.RAW_ONLY,
            reading_cycle=ReadingCycle.DAILY_1X,
            purpose=Purpose.OPERATIONAL,
            generation_start_date=_at(4).date(),
            initial_schedule_json=None,
            initial_meter_id="power-meter",
        )
    )
    create_plan(
        repository,
        "power",
        _at(4),
        meter_id="power-meter",
        measurement_definition_id="power-definition",
    )
    writer.save_manual_reading(
        ManualReadingInput(
            "power",
            ResultStatus.MEASURED,
            _at(4),
            None,
            {"percent": "95.5", "phase": "lag"},
        ),
        staff_id=STAFF_ID,
    )
    assert check_business_integrity(conn) == []


def test_foreign_key_corruption_is_reported_before_business_checks(
    prepared_database: tuple[sqlite3.Connection, str],
) -> None:
    conn, _ = prepared_database
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        conn.execute("DELETE FROM physical_meters WHERE meter_id = ?", (METER_ID,))
        assert any("外部キー制約" in reason for reason in check_business_integrity(conn))
    finally:
        conn.execute("PRAGMA foreign_keys = ON")


def test_event_without_boundaries_is_rejected(
    prepared_database: tuple[sqlite3.Connection, str],
) -> None:
    conn, _ = prepared_database
    conn.execute("DELETE FROM replacement_boundaries")
    assert any("交換境界がありません" in reason for reason in check_business_integrity(conn))


def test_corrupt_backup_is_rejected_after_readonly_inspection(
    prepared_database: tuple[sqlite3.Connection, str], tmp_path: Path
) -> None:
    conn, _ = prepared_database
    backup_path = tmp_path / "corrupt.db"
    copy_database(conn, backup_path)
    copy = connect(backup_path)
    try:
        copy.execute("UPDATE replacement_events SET old_final_reading = '121'")
    finally:
        copy.close()
    readonly = connect_readonly(backup_path)
    try:
        assert any("重複保存" in reason for reason in check_business_integrity(readonly))
    finally:
        readonly.close()


def test_wrong_version_and_invalid_schema_are_reported() -> None:
    conn = connect_memory()
    try:
        assert "スキーマ版" in check_business_integrity(conn)[0]
        create_schema(conn)
        conn.execute("DROP INDEX idx_physical_meters_location")
        assert any("スキーマが不正" in reason for reason in check_business_integrity(conn))
    finally:
        conn.close()
