from __future__ import annotations

import sqlite3
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from meter_reading_mini.core.contract_models import (
    CalculationMethod,
    Category,
    Purpose,
    ReadingCycle,
    ReadingSession,
    ValueSchema,
)
from meter_reading_mini.core.errors import ValidationError
from meter_reading_mini.core.meter_reading_sync_repositories import (
    EveryTwoMonthsSchedule,
    MeasurementDefinitionCreateRequest,
    MeterMasterCreateRequest,
    MonthlyReadingDateRecord,
    MonthlyScheduleSelectorType,
    MonthParity,
)
from meter_reading_mini.core.monthly_reading_dates import (
    MonthlyReadingDateRequest,
    MonthlyReadingDateService,
)
from meter_reading_mini.core.schedule_settings import (
    MeasurementDefinitionScheduleService,
    ReleaseOffsetSettingsService,
    ScheduleSettingsService,
    ScheduleValidationError,
)
from meter_reading_mini.core.work_package_download import PlannedReadingGeneratorService
from meter_reading_mini.db.connection import transaction
from meter_reading_mini.db.integrity import check_business_integrity
from meter_reading_mini.db.migrations import (
    SCHEMA_SPECS,
    SCHEMA_VERSION,
    inspect_schema,
    open_database,
)
from meter_reading_mini.db.repositories import SQLiteRepository

from .conftest import build_test_staff_repository

MONTHLY_DATE = date(2026, 2, 18)
STAFF_ID = "11111111-1111-4111-8111-111111111111"
RECORDED_AT = datetime(2026, 2, 4, 3, 0, tzinfo=UTC)
BUSINESS_DATE = date(2026, 2, 4)


def _create_monthly_definition(
    conn: sqlite3.Connection,
    repository: SQLiteRepository,
    *,
    definition_id: str = "monthly-definition",
    cycle: ReadingCycle = ReadingCycle.MONTHLY,
    generation_start_date: date = date(2026, 2, 1),
    schedule_json: str = (
        '{"selector_type":"day_of_month","day_of_month":10,'
        '"reading_session":"08:00","day_offset":0}'
    ),
) -> str:
    meter_id = f"meter-{definition_id}"
    with transaction(conn):
        repository.create_meter_master(
            MeterMasterCreateRequest(
                meter_id=meter_id,
                location_id="monthly-location",
                location_name="月別検針テスト場所",
                meter_name="月別検針テスト計器",
                category=Category.ELECTRICITY,
            )
        )
        repository.create_measurement_definition(
            MeasurementDefinitionCreateRequest(
                measurement_definition_id=definition_id,
                location_id="monthly-location",
                display_name="月別検針テスト定義",
                category=Category.ELECTRICITY,
                unit="kWh",
                value_schema=ValueSchema.DECIMAL_STRING,
                multiplier=Decimal("1"),
                decimal_places=2,
                warning_threshold=None,
                rollover_value=None,
                calculation_method=CalculationMethod.DELTA,
                reading_cycle=cycle,
                purpose=Purpose.OPERATIONAL,
                generation_start_date=generation_start_date,
                initial_schedule_json=schedule_json,
                initial_meter_id=meter_id,
            )
        )
    return meter_id


def _record(
    definition_id: str,
    *,
    revision: int,
    reading_date: date | None,
) -> MonthlyReadingDateRecord:
    return MonthlyReadingDateRecord(
        measurement_definition_id=definition_id,
        target_month="2026-02",
        revision=revision,
        reading_date=reading_date,
        staff_id=STAFF_ID,
        staff_name="試験担当",
        reason="日程確定",
        recorded_at=RECORDED_AT,
    )


def _create_schema_version(conn: sqlite3.Connection, version: int) -> None:
    for table in SCHEMA_SPECS[version].tables:
        conn.execute(table.sql)
    for index in SCHEMA_SPECS[version].indexes:
        conn.execute(index.sql)
    for trigger in SCHEMA_SPECS[version].triggers:
        conn.execute(trigger.sql)
    conn.execute(f"PRAGMA user_version = {version}")


def _generate_through(
    conn: sqlite3.Connection,
    repository: SQLiteRepository,
    target: date,
) -> None:
    release_service = ReleaseOffsetSettingsService(
        repository,
        recomposition_repository=repository,
        transaction_factory=lambda: transaction(conn),
        current_business_date_provider=lambda: BUSINESS_DATE,
        clock=lambda: RECORDED_AT,
    )
    generator = PlannedReadingGeneratorService(
        repository,
        release_date_calculator=release_service,
        scheduled_timezone_provider=lambda: ZoneInfo("Asia/Tokyo"),
    )
    with transaction(conn):
        generator.ensure_generated_through(target)


def _monthly_date_service(
    conn: sqlite3.Connection,
    repository: SQLiteRepository,
) -> MonthlyReadingDateService:
    return MonthlyReadingDateService(
        repository,
        build_test_staff_repository(),
        repository,
        transaction_factory=lambda: transaction(conn),
        current_business_date_provider=lambda: BUSINESS_DATE,
        clock=lambda: RECORDED_AT,
    )


def test_v7_schema_is_frozen_and_migrates_to_v8(
    tmp_path: Path,
) -> None:
    path = tmp_path / "meter-v7.db"
    conn = sqlite3.connect(path, autocommit=True)
    try:
        _create_schema_version(conn, 7)
        assert inspect_schema(conn, 7) == []
        assert (
            conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' "
                "AND name = 'monthly_reading_dates'"
            ).fetchone()
            is None
        )
    finally:
        conn.close()

    migrated = open_database(
        path,
        tmp_path / "backups",
        backup_timestamp=lambda: "20261204_120000",
    )
    try:
        assert migrated.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)
        assert SCHEMA_VERSION == 8
        assert inspect_schema(migrated, SCHEMA_VERSION) == []
        assert migrated.execute("SELECT COUNT(*) FROM monthly_reading_dates").fetchone() == (0,)
    finally:
        migrated.close()

    assert (tmp_path / "backups" / "pre-migrate_v7_20261204_120000.db").exists()


def test_business_date_dependency_check_accepts_v7_without_monthly_date_table() -> None:
    conn = sqlite3.connect(":memory:", autocommit=True)
    try:
        _create_schema_version(conn, 7)
        assert not SQLiteRepository(conn).has_business_date_dependencies()
    finally:
        conn.close()


def test_monthly_reading_date_repository_returns_latest_revision_and_history(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _create_monthly_definition(conn, repository)
    repository.append_monthly_reading_date(
        _record("monthly-definition", revision=1, reading_date=MONTHLY_DATE)
    )
    assert repository.list_future_monthly_reading_dates("2026-02") == [
        _record("monthly-definition", revision=1, reading_date=MONTHLY_DATE)
    ]
    repository.append_monthly_reading_date(
        _record("monthly-definition", revision=2, reading_date=None)
    )

    assert repository.get_current_monthly_reading_date("monthly-definition", "2026-02") == _record(
        "monthly-definition", revision=2, reading_date=None
    )
    assert repository.list_monthly_reading_dates("2026-02") == [
        _record("monthly-definition", revision=2, reading_date=None)
    ]
    assert repository.list_future_monthly_reading_dates("2026-02") == []
    assert repository.list_monthly_reading_date_history("monthly-definition", "2026-02") == [
        _record("monthly-definition", revision=1, reading_date=MONTHLY_DATE),
        _record("monthly-definition", revision=2, reading_date=None),
    ]
    assert repository.has_business_date_dependencies()
    assert check_business_integrity(conn) == []


def test_monthly_reading_date_overrides_normal_schedule_and_uses_effective_schedule(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    meter_id = _create_monthly_definition(
        conn,
        repository,
        schedule_json=(
            '{"selector_type":"nth_weekday","nth":5,"nth_weekday":"sunday",'
            '"reading_session":"08:00","day_offset":0}'
        ),
    )
    repository.append_monthly_reading_date(
        _record("monthly-definition", revision=1, reading_date=MONTHLY_DATE)
    )
    conn.execute(
        "INSERT INTO measurement_definition_schedules "
        "(measurement_definition_id, effective_from_date, schedule_json, created_at) "
        "VALUES (?, ?, ?, ?)",
        (
            "monthly-definition",
            "2026-02-15",
            '{"selector_type":"day_of_month","day_of_month":1,'
            '"reading_session":"14:00","day_offset":1}',
            "2026-02-04 03:00:00",
        ),
    )

    _generate_through(conn, repository, date(2026, 2, 28))
    _generate_through(conn, repository, date(2026, 2, 28))
    planned_rows = conn.execute(
        "SELECT business_date, reading_session, scheduled_at, meter_id "
        "FROM planned_readings WHERE measurement_definition_id = ? ORDER BY business_date",
        ("monthly-definition",),
    ).fetchall()

    assert planned_rows == [
        ("2026-02-18", "14:00", "2026-02-19 05:00:00", meter_id),
    ]


def test_cancelling_monthly_reading_date_restores_regular_monthly_schedule(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _create_monthly_definition(conn, repository)
    repository.append_monthly_reading_date(
        _record("monthly-definition", revision=1, reading_date=MONTHLY_DATE)
    )
    repository.append_monthly_reading_date(
        _record("monthly-definition", revision=2, reading_date=None)
    )

    _generate_through(conn, repository, date(2026, 3, 10))
    _generate_through(conn, repository, date(2026, 3, 10))

    assert conn.execute(
        "SELECT business_date, reading_session FROM planned_readings "
        "WHERE measurement_definition_id = ? ORDER BY business_date",
        ("monthly-definition",),
    ).fetchall() == [
        ("2026-02-10", ReadingSession.SESSION_0800.value),
        ("2026-03-10", ReadingSession.SESSION_0800.value),
    ]


def test_business_integrity_checks_monthly_reading_date_calendar_values(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _create_monthly_definition(conn, repository)
    conn.execute(
        "INSERT INTO monthly_reading_dates "
        "(measurement_definition_id, target_month, revision, reading_date, staff_id, "
        "staff_name, reason, recorded_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "monthly-definition",
            "2026-02",
            1,
            "2026-02-30",
            STAFF_ID,
            "試験担当",
            "日程確定",
            "2026-02-04 03:00:00",
        ),
    )

    assert any("対象月内の実在する日付" in reason for reason in check_business_integrity(conn))


def test_business_integrity_rejects_nonconsecutive_monthly_date_revisions(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _create_monthly_definition(conn, repository)
    repository.append_monthly_reading_date(
        _record("monthly-definition", revision=2, reading_date=MONTHLY_DATE)
    )

    assert any("履歴版が連番ではありません" in reason for reason in check_business_integrity(conn))


def test_schedule_change_rejects_parity_conflicting_with_future_override(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _create_monthly_definition(
        conn,
        repository,
        cycle=ReadingCycle.EVERY_TWO_MONTHS,
        schedule_json=(
            '{"selector_type":"day_of_month","month_parity":"odd","day_of_month":10,'
            '"reading_session":"08:00","day_offset":0}'
        ),
    )
    repository.append_monthly_reading_date(
        MonthlyReadingDateRecord(
            measurement_definition_id="monthly-definition",
            target_month="2026-03",
            revision=1,
            reading_date=date(2026, 3, 18),
            staff_id=STAFF_ID,
            staff_name="試験担当",
            reason=None,
            recorded_at=RECORDED_AT,
        )
    )
    service = MeasurementDefinitionScheduleService(
        repository,
        schedule_defaults_repository=repository,
        recomposition_repository=repository,
        monthly_reading_date_repository=repository,
        transaction_factory=lambda: transaction(conn),
        current_business_date_provider=lambda: BUSINESS_DATE,
        clock=lambda: RECORDED_AT,
    )
    even_schedule = EveryTwoMonthsSchedule(
        selector_type=MonthlyScheduleSelectorType.DAY_OF_MONTH,
        month_parity=MonthParity.EVEN,
        day_of_month=10,
    )

    with pytest.raises(ScheduleValidationError, match="月別検針日"):
        service.save_schedule(
            "monthly-definition",
            ReadingCycle.EVERY_TWO_MONTHS,
            even_schedule,
            effective_from_date=BUSINESS_DATE,
        )
    assert [
        row.effective_from_date
        for row in repository.list_measurement_definition_schedule_history("monthly-definition")
    ] == [date(2026, 2, 1)]


def test_cycle_default_change_rejects_parity_conflicting_with_future_override(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _create_monthly_definition(
        conn,
        repository,
        cycle=ReadingCycle.EVERY_TWO_MONTHS,
        schedule_json=(
            '{"selector_type":"day_of_month","month_parity":"odd","day_of_month":10,'
            '"reading_session":"08:00","day_offset":0}'
        ),
    )
    repository.append_monthly_reading_date(
        MonthlyReadingDateRecord(
            measurement_definition_id="monthly-definition",
            target_month="2026-03",
            revision=1,
            reading_date=date(2026, 3, 18),
            staff_id=STAFF_ID,
            staff_name="試験担当",
            reason=None,
            recorded_at=RECORDED_AT,
        )
    )
    service = ScheduleSettingsService(
        repository,
        recomposition_repository=repository,
        monthly_reading_date_repository=repository,
        transaction_factory=lambda: transaction(conn),
        current_business_date_provider=lambda: BUSINESS_DATE,
        clock=lambda: RECORDED_AT,
    )
    existing_defaults = repository.list_reading_cycle_schedule_defaults(
        ReadingCycle.EVERY_TWO_MONTHS
    )
    even_schedule = EveryTwoMonthsSchedule(
        selector_type=MonthlyScheduleSelectorType.DAY_OF_MONTH,
        month_parity=MonthParity.EVEN,
        day_of_month=10,
    )

    with pytest.raises(ScheduleValidationError, match="月別検針日"):
        service.save_schedule(
            ReadingCycle.EVERY_TWO_MONTHS,
            even_schedule,
            effective_from_date=BUSINESS_DATE,
        )
    assert (
        repository.list_reading_cycle_schedule_defaults(ReadingCycle.EVERY_TWO_MONTHS)
        == existing_defaults
    )


def test_monthly_reading_date_service_registers_and_cancels_revisions(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _create_monthly_definition(conn, repository)
    service = _monthly_date_service(conn, repository)
    register = MonthlyReadingDateRequest(
        measurement_definition_ids=("monthly-definition",),
        target_month="2026-02",
        reading_date=MONTHLY_DATE,
        staff_id=STAFF_ID,
        reason="日程確定",
    )

    preview = service.preview(register)
    assert preview.can_apply
    service.apply(register, expected_preview=preview)
    assert service.list_history("monthly-definition", "2026-02") == [
        _record("monthly-definition", revision=1, reading_date=MONTHLY_DATE)
    ]

    cancel = MonthlyReadingDateRequest(
        measurement_definition_ids=("monthly-definition",),
        target_month="2026-02",
        reading_date=None,
        staff_id=STAFF_ID,
    )
    service.apply(cancel)
    assert service.list_history("monthly-definition", "2026-02") == [
        _record("monthly-definition", revision=1, reading_date=MONTHLY_DATE),
        MonthlyReadingDateRecord(
            measurement_definition_id="monthly-definition",
            target_month="2026-02",
            revision=2,
            reading_date=None,
            staff_id=STAFF_ID,
            staff_name="試験担当",
            reason=None,
            recorded_at=RECORDED_AT,
        ),
    ]


def test_monthly_reading_date_service_reopens_superseded_slot_after_cancellation(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _create_monthly_definition(
        conn,
        repository,
        schedule_json=(
            '{"selector_type":"day_of_month","day_of_month":4,'
            '"reading_session":"08:00","day_offset":0}'
        ),
    )
    _generate_through(conn, repository, BUSINESS_DATE)
    service = _monthly_date_service(conn, repository)
    slot_id = "plan-monthly-definition-2026-02-04-0800"
    assert conn.execute(
        "SELECT task_state FROM planned_readings WHERE planned_reading_id = ?",
        (slot_id,),
    ).fetchone() == ("open",)

    service.apply(
        MonthlyReadingDateRequest(("monthly-definition",), "2026-02", MONTHLY_DATE, STAFF_ID)
    )
    assert conn.execute(
        "SELECT task_state, close_reason FROM planned_readings WHERE planned_reading_id = ?",
        (slot_id,),
    ).fetchone() == ("superseded", "schedule_recomposed")

    service.apply(MonthlyReadingDateRequest(("monthly-definition",), "2026-02", None, STAFF_ID))
    assert conn.execute(
        "SELECT task_state, close_reason FROM planned_readings WHERE planned_reading_id = ?",
        (slot_id,),
    ).fetchone() == ("open", None)


def test_monthly_reading_date_service_rejects_invalid_batch_without_writes(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _create_monthly_definition(conn, repository)
    service = _monthly_date_service(conn, repository)
    request = MonthlyReadingDateRequest(
        measurement_definition_ids=("monthly-definition", "missing-definition"),
        target_month="2026-02",
        reading_date=MONTHLY_DATE,
        staff_id=STAFF_ID,
    )

    preview = service.preview(request)
    assert not preview.can_apply
    assert preview.items[1].issues == ("測定定義が存在しません。",)
    with pytest.raises(ValidationError):
        service.apply(request)
    assert repository.list_monthly_reading_date_history("monthly-definition", "2026-02") == []


def test_monthly_reading_date_service_does_not_append_noop_cancellation(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _create_monthly_definition(conn, repository)
    service = _monthly_date_service(conn, repository)
    request = MonthlyReadingDateRequest(("monthly-definition",), "2026-02", None, STAFF_ID)

    assert not service.preview(request).can_apply
    with pytest.raises(ValidationError):
        service.apply(request)
    assert service.list_history("monthly-definition", "2026-02") == []


def test_monthly_reading_date_service_applies_only_changed_items_in_batch(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _create_monthly_definition(conn, repository, definition_id="changed-definition")
    _create_monthly_definition(conn, repository, definition_id="unchanged-definition")
    repository.append_monthly_reading_date(
        _record("unchanged-definition", revision=1, reading_date=MONTHLY_DATE)
    )
    service = _monthly_date_service(conn, repository)
    request = MonthlyReadingDateRequest(
        ("changed-definition", "unchanged-definition"),
        "2026-02",
        MONTHLY_DATE,
        STAFF_ID,
    )

    preview = service.preview(request)
    assert preview.can_apply
    assert [item.change_kind for item in preview.items] == ["change", "unchanged"]
    service.apply(request, expected_preview=preview)

    assert [row.revision for row in service.list_history("changed-definition", "2026-02")] == [1]
    assert [row.revision for row in service.list_history("unchanged-definition", "2026-02")] == [1]


def test_monthly_reading_date_service_rejects_past_and_out_of_month_dates(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _create_monthly_definition(conn, repository)
    service = _monthly_date_service(conn, repository)

    past = service.preview(
        MonthlyReadingDateRequest(("monthly-definition",), "2026-02", date(2026, 2, 3), STAFF_ID)
    )
    outside_month = service.preview(
        MonthlyReadingDateRequest(("monthly-definition",), "2026-02", date(2026, 3, 1), STAFF_ID)
    )

    assert not past.can_apply
    assert any("現在業務日より前" in issue for issue in past.items[0].issues)
    assert not outside_month.can_apply
    assert any("対象月" in issue for issue in outside_month.items[0].issues)


def test_monthly_reading_date_service_rolls_back_if_recomposition_fails(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn, repository = file_database_repository
    _create_monthly_definition(conn, repository)
    service = _monthly_date_service(conn, repository)

    def fail_recomposition(*_args: object, **_kwargs: object) -> tuple[int, int]:
        raise RuntimeError("再構成失敗")

    monkeypatch.setattr(repository, "recompose_future_planned_readings", fail_recomposition)
    request = MonthlyReadingDateRequest(("monthly-definition",), "2026-02", MONTHLY_DATE, STAFF_ID)

    with pytest.raises(RuntimeError, match="再構成失敗"):
        service.apply(request)
    assert repository.list_monthly_reading_date_history("monthly-definition", "2026-02") == []
