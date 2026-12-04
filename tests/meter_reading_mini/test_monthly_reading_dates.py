from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, date, datetime, time
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from building_manager_mini.db.migrations import create_database as create_common_database
from meter_reading_mini.app_context import create_app_context
from meter_reading_mini.core.contract_models import (
    CalculationMethod,
    Category,
    Purpose,
    ReadingCycle,
    ReadingSession,
    ResultStatus,
    ValueSchema,
)
from meter_reading_mini.core.errors import ValidationError
from meter_reading_mini.core.meter_reading_sync_repositories import (
    EveryTwoMonthsSchedule,
    ManualReadingInput,
    MeasurementDefinitionCreateRequest,
    MeasurementDefinitionLinkRecord,
    MeterMasterCreateRequest,
    MonthlyReadingDateRecord,
    MonthlyScheduleSelectorType,
    MonthParity,
)
from meter_reading_mini.core.mobile_reading_sheet import EmptySheetError
from meter_reading_mini.core.monthly_reading_dates import (
    MonthlyReadingDateRequest,
    MonthlyReadingDateService,
)
from meter_reading_mini.core.planned_reading_maintenance import PlannedReadingMaintenanceService
from meter_reading_mini.core.schedule_settings import (
    MeasurementDefinitionScheduleService,
    ReleaseOffsetSettingsService,
    ScheduleSettingsService,
    ScheduleValidationError,
)
from meter_reading_mini.core.work_package_download import (
    PlannedReadingGeneratorService,
    PlannedReadingLifecycleService,
)
from meter_reading_mini.db import integrity as integrity_module
from meter_reading_mini.db.bootstrap_seeds import bootstrap_default_settings
from meter_reading_mini.db.connection import transaction
from meter_reading_mini.db.integrity import check_business_integrity
from meter_reading_mini.db.migrations import (
    SCHEMA_SPECS,
    SCHEMA_VERSION,
    create_schema,
    inspect_schema,
    open_database,
)
from meter_reading_mini.db.repositories import SQLiteRepository
from meter_reading_mini.runtime import (
    meter_database_requires_migration,
    validate_meter_backup_against_common,
    validate_meter_reading_database,
)

from .conftest import TestStaffRepository, build_test_staff_repository, unchecked_constraints
from .test_mobile_reading_sheet import _build_sheet_service, _extract_data

JST = ZoneInfo("Asia/Tokyo")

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
    schedule_json: str | None = (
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


def _build_generator(
    conn: sqlite3.Connection, repository: SQLiteRepository
) -> PlannedReadingGeneratorService:
    release_service = ReleaseOffsetSettingsService(
        repository,
        recomposition_repository=repository,
        transaction_factory=lambda: transaction(conn),
        current_business_date_provider=lambda: BUSINESS_DATE,
        clock=lambda: RECORDED_AT,
    )
    return PlannedReadingGeneratorService(
        repository,
        release_date_calculator=release_service,
        scheduled_timezone_provider=lambda: ZoneInfo("Asia/Tokyo"),
    )


def _generate_through(
    conn: sqlite3.Connection,
    repository: SQLiteRepository,
    target: date,
) -> None:
    generator = _build_generator(conn, repository)
    with transaction(conn):
        generator.ensure_generated_through(target)


def _monthly_date_service(
    conn: sqlite3.Connection,
    repository: SQLiteRepository,
    *,
    today: date = BUSINESS_DATE,
    staff_repository: TestStaffRepository | None = None,
) -> MonthlyReadingDateService:
    return MonthlyReadingDateService(
        repository,
        staff_repository or build_test_staff_repository(),
        repository,
        transaction_factory=lambda: transaction(conn),
        current_business_date_provider=lambda: today,
        clock=lambda: RECORDED_AT,
    )


@pytest.mark.parametrize("linked_initial", [None, "100"])
def test_monthly_registration_copies_source_or_rolls_back(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    linked_initial: str | None,
) -> None:
    conn, repository = file_database_repository
    meter_id = _create_monthly_definition(conn, repository)
    with transaction(conn):
        repository.create_measurement_definition(
            MeasurementDefinitionCreateRequest(
                measurement_definition_id="daily-source",
                location_id="monthly-location",
                display_name="日次",
                category=Category.ELECTRICITY,
                unit="kWh",
                value_schema=ValueSchema.DECIMAL_STRING,
                multiplier=Decimal("1"),
                decimal_places=2,
                warning_threshold=None,
                rollover_value=None,
                calculation_method=CalculationMethod.DELTA,
                reading_cycle=ReadingCycle.DAILY_1X,
                purpose=Purpose.OPERATIONAL,
                generation_start_date=date(2026, 2, 1),
                initial_schedule_json=None,
                initial_meter_id=meter_id,
            )
        )
    if linked_initial is not None:
        conn.execute(
            "UPDATE meter_assignments SET initial_reading = ? "
            "WHERE measurement_definition_id = 'monthly-definition'",
            (linked_initial,),
        )
    _generate_through(conn, repository, date(2026, 2, 10))
    source_id = conn.execute(
        "SELECT planned_reading_id FROM planned_readings WHERE "
        "measurement_definition_id = 'daily-source' AND business_date = '2026-02-04'"
    ).fetchone()[0]
    app = create_app_context(
        conn,
        clock=lambda: RECORDED_AT,
        staff_repository=build_test_staff_repository(),
        timezone_provider=lambda: JST,
    )
    app.reading_writer.save_manual_reading(
        ManualReadingInput(source_id, ResultStatus.MEASURED, RECORDED_AT, Decimal("90"), None),
        staff_id=STAFF_ID,
    )
    repository.append_measurement_definition_link(
        MeasurementDefinitionLinkRecord(
            "monthly-definition", BUSINESS_DATE, "daily-source", STAFF_ID, "担当", None, RECORDED_AT
        )
    )
    request = MonthlyReadingDateRequest(("monthly-definition",), "2026-02", BUSINESS_DATE, STAFF_ID)
    before = tuple(conn.iterdump())
    if linked_initial is not None:
        with pytest.raises(ValidationError):
            app.monthly_reading_dates.apply(request)
        assert tuple(conn.iterdump()) == before
    else:
        app.monthly_reading_dates.apply(request)
        assert conn.execute(
            "SELECT r.raw_reading, r.linked_source_planned_reading_id "
            "FROM planned_readings p JOIN reading_transactions r USING (planned_reading_id) "
            "WHERE p.measurement_definition_id = 'monthly-definition' "
            "AND p.business_date = '2026-02-04'"
        ).fetchone() == ("90", source_id)


def _planned_rows(
    conn: sqlite3.Connection, definition_id: str = "monthly-definition"
) -> list[tuple[str, str, str]]:
    return conn.execute(
        "SELECT business_date, reading_session, task_state FROM planned_readings "
        "WHERE measurement_definition_id = ? ORDER BY business_date, reading_session",
        (definition_id,),
    ).fetchall()


def _all_planned_state(conn: sqlite3.Connection) -> list[tuple[object, ...]]:
    return conn.execute("SELECT * FROM planned_readings ORDER BY planned_reading_id").fetchall()


def _request(
    reading_date: date | None,
    *,
    definition_ids: tuple[str, ...] = ("monthly-definition",),
    target_month: str = "2026-02",
    staff_id: str = STAFF_ID,
    reason: str | None = None,
) -> MonthlyReadingDateRequest:
    return MonthlyReadingDateRequest(definition_ids, target_month, reading_date, staff_id, reason)


def _set_definition_inactive(
    conn: sqlite3.Connection, repository: SQLiteRepository, definition_id: str
) -> None:
    with transaction(conn):
        repository.set_measurement_definition_active(definition_id, False)


def test_v7_schema_is_frozen_and_migrates_to_latest(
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
        schedule_json=None,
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


def _every_two_json(parity: str, day: int = 10) -> str:
    return (
        f'{{"selector_type":"day_of_month","month_parity":"{parity}","day_of_month":{day},'
        '"reading_session":"08:00","day_offset":0}'
    )


def _every_two(parity: MonthParity, day: int = 10) -> EveryTwoMonthsSchedule:
    return EveryTwoMonthsSchedule(
        selector_type=MonthlyScheduleSelectorType.DAY_OF_MONTH,
        month_parity=parity,
        day_of_month=day,
    )


def _append_override(
    repository: SQLiteRepository,
    reading_date: date,
    *,
    definition_id: str = "monthly-definition",
    revision: int = 1,
) -> None:
    repository.append_monthly_reading_date(
        MonthlyReadingDateRecord(
            measurement_definition_id=definition_id,
            target_month=reading_date.strftime("%Y-%m"),
            revision=revision,
            reading_date=reading_date,
            staff_id=STAFF_ID,
            staff_name="試験担当",
            reason=None,
            recorded_at=RECORDED_AT,
        )
    )


def _definition_schedule_service(
    conn: sqlite3.Connection, repository: SQLiteRepository
) -> MeasurementDefinitionScheduleService:
    return MeasurementDefinitionScheduleService(
        repository,
        schedule_defaults_repository=repository,
        recomposition_repository=repository,
        monthly_reading_date_repository=repository,
        transaction_factory=lambda: transaction(conn),
        current_business_date_provider=lambda: BUSINESS_DATE,
        clock=lambda: RECORDED_AT,
    )


def _cycle_default_service(
    conn: sqlite3.Connection, repository: SQLiteRepository
) -> ScheduleSettingsService:
    return ScheduleSettingsService(
        repository,
        recomposition_repository=repository,
        monthly_reading_date_repository=repository,
        transaction_factory=lambda: transaction(conn),
        current_business_date_provider=lambda: BUSINESS_DATE,
        clock=lambda: RECORDED_AT,
    )


def test_inactive_definition_and_dates_before_generation_start_create_no_slots(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _create_monthly_definition(conn, repository, definition_id="inactive-definition")
    _create_monthly_definition(
        conn,
        repository,
        definition_id="late-start-definition",
        generation_start_date=date(2026, 2, 20),
    )
    for definition_id in ("inactive-definition", "late-start-definition"):
        _append_override(repository, MONTHLY_DATE, definition_id=definition_id)
    _set_definition_inactive(conn, repository, "inactive-definition")

    _generate_through(conn, repository, date(2026, 2, 28))

    assert _planned_rows(conn, "inactive-definition") == []
    assert _planned_rows(conn, "late-start-definition") == []


def test_slot_is_generated_only_after_the_clock_reaches_the_registered_date(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _create_monthly_definition(conn, repository)
    _monthly_date_service(conn, repository).apply(_request(MONTHLY_DATE))

    _generate_through(conn, repository, date(2026, 2, 17))
    assert _planned_rows(conn) == []
    _generate_through(conn, repository, MONTHLY_DATE)
    _generate_through(conn, repository, MONTHLY_DATE)

    assert _planned_rows(conn) == [("2026-02-18", "08:00", "open")]


def _maintenance_service(
    conn: sqlite3.Connection, repository: SQLiteRepository, now: datetime
) -> PlannedReadingMaintenanceService:
    return PlannedReadingMaintenanceService(
        _build_generator(conn, repository),
        PlannedReadingLifecycleService(
            repository,
            current_datetime_provider=lambda: now,
            cutoff_time_provider=lambda: time(7),
        ),
        transaction_factory=lambda: transaction(conn),
        business_date_provider=lambda: now.date(),
    )


def test_refresh_generates_slot_for_future_date_moved_to_today(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _create_monthly_definition(conn, repository)
    maintenance = _maintenance_service(conn, repository, datetime(2026, 2, 4, 12, tzinfo=JST))
    maintenance.refresh()
    assert _planned_rows(conn) == []

    _monthly_date_service(conn, repository).apply(_request(BUSINESS_DATE))
    assert _planned_rows(conn) == []
    maintenance.refresh()
    maintenance.refresh()

    assert _planned_rows(conn) == [("2026-02-04", "08:00", "open")]


def test_changing_an_ungenerated_month_keeps_existing_slots(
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
    before = _all_planned_state(conn)
    assert len(before) == 1

    _monthly_date_service(conn, repository).apply(
        _request(date(2026, 3, 20), target_month="2026-03")
    )

    assert _all_planned_state(conn) == before
    assert repository.get_current_monthly_reading_date("monthly-definition", "2026-03") is not None


def test_registered_date_is_auto_closed_around_the_cutoff(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _create_monthly_definition(conn, repository)
    _append_override(repository, MONTHLY_DATE)
    _generate_through(conn, repository, MONTHLY_DATE)

    for now, expected_state in (
        (datetime(2026, 2, 19, 6, 59, tzinfo=JST), "open"),
        (datetime(2026, 2, 19, 7, 0, tzinfo=JST), "auto_closed"),
    ):
        lifecycle = PlannedReadingLifecycleService(
            repository,
            current_datetime_provider=lambda now=now: now,
            cutoff_time_provider=lambda: time(7),
        )
        with transaction(conn):
            lifecycle.reconcile_before_download()
        assert _planned_rows(conn) == [("2026-02-18", "08:00", expected_state)]


def test_sheet_for_the_registered_date_contains_the_slot(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _create_monthly_definition(conn, repository)
    _append_override(repository, MONTHLY_DATE)
    service = _build_sheet_service(conn, repository, now=datetime(2026, 2, 18, 12, tzinfo=JST))

    slots = _extract_data(service.create_sheet(MONTHLY_DATE).html)["slots"]

    assert [slot["planned_reading_id"] for slot in slots] == [
        "plan-monthly-definition-2026-02-18-0800"
    ]
    with pytest.raises(EmptySheetError):
        service.create_sheet(date(2026, 2, 10))


def _assert_rejected_without_changes(
    conn: sqlite3.Connection,
    repository: SQLiteRepository,
    service: MonthlyReadingDateService,
    request: MonthlyReadingDateRequest,
    message: str,
) -> None:
    history_before = repository.list_monthly_reading_date_history(
        request.measurement_definition_ids[0], request.target_month
    )
    slots_before = _all_planned_state(conn)
    preview = service.preview(request)
    assert not preview.can_apply
    assert any(message in issue for item in preview.items for issue in item.issues), preview
    with pytest.raises(ValidationError):
        service.apply(request)
    assert (
        repository.list_monthly_reading_date_history(
            request.measurement_definition_ids[0], request.target_month
        )
        == history_before
    )
    assert _all_planned_state(conn) == slots_before


def test_registration_is_rejected_when_the_current_planned_date_is_in_the_past(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _create_monthly_definition(conn, repository)
    service = _monthly_date_service(conn, repository, today=date(2026, 2, 12))

    _assert_rejected_without_changes(
        conn, repository, service, _request(date(2026, 2, 20)), "現在の予定日"
    )


def test_cancellation_is_rejected_when_it_returns_to_a_past_regular_date(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _create_monthly_definition(conn, repository)
    _append_override(repository, date(2026, 2, 20))
    service = _monthly_date_service(conn, repository, today=date(2026, 2, 12))

    _assert_rejected_without_changes(conn, repository, service, _request(None), "変更後の予定日")


def test_registration_before_generation_start_is_rejected(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _create_monthly_definition(conn, repository, generation_start_date=date(2026, 2, 20))
    service = _monthly_date_service(conn, repository)

    _assert_rejected_without_changes(
        conn, repository, service, _request(date(2026, 2, 18)), "生成開始日"
    )


@pytest.mark.parametrize("task_state", ["completed", "auto_closed"])
def test_month_with_processed_slot_is_rejected(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    task_state: str,
) -> None:
    conn, repository = file_database_repository
    _create_monthly_definition(
        conn,
        repository,
        schedule_json=(
            '{"selector_type":"day_of_month","day_of_month":20,'
            '"reading_session":"08:00","day_offset":0}'
        ),
    )
    _generate_through(conn, repository, date(2026, 2, 20))
    conn.execute("UPDATE planned_readings SET task_state = ?", (task_state,))
    service = _monthly_date_service(conn, repository)

    _assert_rejected_without_changes(
        conn, repository, service, _request(date(2026, 2, 25)), "処理済み"
    )


def test_month_with_open_slot_before_the_current_business_date_is_rejected(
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
    service = _monthly_date_service(conn, repository, today=date(2026, 2, 5))

    _assert_rejected_without_changes(
        conn, repository, service, _request(date(2026, 2, 20)), "処理済み"
    )


def test_inactive_definition_cannot_register_but_can_cancel_a_future_date(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _create_monthly_definition(conn, repository)
    _append_override(repository, MONTHLY_DATE)
    _set_definition_inactive(conn, repository, "monthly-definition")
    service = _monthly_date_service(conn, repository)

    _assert_rejected_without_changes(
        conn, repository, service, _request(date(2026, 2, 20)), "無効な測定定義"
    )
    cancel = _request(None)
    preview = service.preview(cancel)
    assert preview.can_apply and preview.items[0].change_kind == "change"
    service.apply(cancel, expected_preview=preview)

    current = repository.get_current_monthly_reading_date("monthly-definition", "2026-02")
    assert current is not None and current.revision == 2 and current.reading_date is None


def test_inactive_definition_cannot_cancel_a_past_date(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _create_monthly_definition(conn, repository)
    _append_override(repository, date(2026, 2, 3))
    _set_definition_inactive(conn, repository, "monthly-definition")
    service = _monthly_date_service(conn, repository)

    _assert_rejected_without_changes(conn, repository, service, _request(None), "取消できません")


@pytest.mark.parametrize("cycle", [ReadingCycle.DAILY_1X, ReadingCycle.WEEKLY])
def test_daily_and_weekly_definitions_are_rejected(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    cycle: ReadingCycle,
) -> None:
    conn, repository = file_database_repository
    _create_monthly_definition(conn, repository, cycle=cycle, schedule_json=None)
    service = _monthly_date_service(conn, repository)

    _assert_rejected_without_changes(
        conn, repository, service, _request(MONTHLY_DATE), "月次・隔月"
    )


def test_every_two_months_rejects_a_month_outside_the_parity(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _create_monthly_definition(
        conn,
        repository,
        cycle=ReadingCycle.EVERY_TWO_MONTHS,
        schedule_json=_every_two_json("odd"),
        generation_start_date=date(2026, 1, 1),
    )
    service = _monthly_date_service(conn, repository)

    _assert_rejected_without_changes(
        conn, repository, service, _request(MONTHLY_DATE), "隔月の対象外"
    )
    march = _request(date(2026, 3, 18), target_month="2026-03")
    service.apply(march, expected_preview=service.preview(march))
    assert repository.get_current_monthly_reading_date("monthly-definition", "2026-03") is not None


def test_invalid_staff_and_blank_reason_are_rejected(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _create_monthly_definition(conn, repository)
    staff = build_test_staff_repository()
    service = _monthly_date_service(conn, repository, staff_repository=staff)

    _assert_rejected_without_changes(
        conn,
        repository,
        service,
        _request(MONTHLY_DATE, staff_id="99999999-9999-4999-8999-999999999999"),
        "有効な担当者",
    )
    staff.set_active(STAFF_ID, False)
    _assert_rejected_without_changes(
        conn, repository, service, _request(MONTHLY_DATE), "有効な担当者"
    )
    staff.set_active(STAFF_ID, True)
    _assert_rejected_without_changes(
        conn, repository, service, _request(MONTHLY_DATE, reason="  "), "空白だけ"
    )


@pytest.mark.parametrize(
    "schedule_json",
    [
        (
            '{"selector_type":"nth_weekday","nth":5,"nth_weekday":"sunday",'
            '"reading_session":"08:00","day_offset":0}'
        ),
        None,
    ],
    ids=["no-fifth-weekday", "default-day-before-generation-start"],
)
def test_registration_is_allowed_when_the_regular_rule_creates_no_slot(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    schedule_json: str | None,
) -> None:
    conn, repository = file_database_repository
    _create_monthly_definition(
        conn,
        repository,
        schedule_json=schedule_json,
        generation_start_date=date(2026, 2, 2),
    )
    service = _monthly_date_service(conn, repository)

    preview = service.preview(_request(MONTHLY_DATE))
    assert preview.can_apply
    item = preview.items[0]
    assert item.current_planned_date is None
    assert item.proposed_planned_date == MONTHLY_DATE
    service.apply(_request(MONTHLY_DATE), expected_preview=preview)
    cancel = service.preview(_request(None))
    assert cancel.can_apply


def test_unchanged_items_are_skipped_even_when_their_month_has_processed_slots(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _create_monthly_definition(conn, repository, definition_id="processed-definition")
    _create_monthly_definition(conn, repository, definition_id="changed-definition")
    _append_override(repository, MONTHLY_DATE, definition_id="processed-definition")
    conn.execute(
        "INSERT INTO planned_readings (planned_reading_id, measurement_definition_id, meter_id, "
        "location_id, business_date, release_date, reading_session, scheduled_at, task_state) "
        "VALUES ('processed-slot', 'processed-definition', 'meter-processed-definition', "
        "'monthly-location', '2026-02-18', '2026-02-18', '08:00', '2026-02-18 08:00:00', "
        "'completed')"
    )
    service = _monthly_date_service(conn, repository)
    request = _request(MONTHLY_DATE, definition_ids=("processed-definition", "changed-definition"))

    preview = service.preview(request)

    assert [item.change_kind for item in preview.items] == ["unchanged", "change"]
    assert preview.can_apply
    service.apply(request, expected_preview=preview)
    assert [row.revision for row in service.list_history("processed-definition", "2026-02")] == [1]
    assert [row.revision for row in service.list_history("changed-definition", "2026-02")] == [1]


def test_apply_rejects_a_preview_that_became_stale(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _create_monthly_definition(conn, repository)
    service = _monthly_date_service(conn, repository)
    request = _request(MONTHLY_DATE)
    stale = service.preview(request)
    _append_override(repository, date(2026, 2, 20))

    with pytest.raises(ValidationError, match="プレビュー"):
        service.apply(request, expected_preview=stale)

    assert [row.reading_date for row in service.list_history("monthly-definition", "2026-02")] == [
        date(2026, 2, 20)
    ]


def test_load_month_lists_definitions_with_state_and_operability(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _create_monthly_definition(conn, repository, definition_id="b-definition")
    _create_monthly_definition(conn, repository, definition_id="a-definition")
    _create_monthly_definition(conn, repository, definition_id="inactive-definition")
    _create_monthly_definition(
        conn,
        repository,
        definition_id="two-month-definition",
        cycle=ReadingCycle.EVERY_TWO_MONTHS,
        schedule_json=_every_two_json("odd"),
    )
    _create_monthly_definition(
        conn,
        repository,
        definition_id="daily-definition",
        cycle=ReadingCycle.DAILY_1X,
        schedule_json=None,
    )
    _append_override(repository, MONTHLY_DATE, definition_id="a-definition")
    _set_definition_inactive(conn, repository, "inactive-definition")
    service = _monthly_date_service(conn, repository)

    rows = service.load_month("2026-02")
    by_id = {row.measurement_definition_id: row for row in rows}

    assert [row.measurement_definition_id for row in rows] == [
        "a-definition",
        "b-definition",
        "two-month-definition",
    ]
    assert by_id["a-definition"].override_date == MONTHLY_DATE
    assert by_id["a-definition"].regular_planned_date == date(2026, 2, 10)
    assert by_id["a-definition"].current_planned_date == MONTHLY_DATE
    assert by_id["a-definition"].can_register and by_id["a-definition"].can_cancel
    assert by_id["b-definition"].override_date is None and not by_id["b-definition"].can_cancel
    two_month = by_id["two-month-definition"]
    assert not two_month.applicable and not two_month.can_register
    assert two_month.unavailable_reason == "隔月の対象外の月です。"

    with_inactive = service.load_month("2026-02", include_inactive=True)
    inactive = next(
        row for row in with_inactive if row.measurement_definition_id == "inactive-definition"
    )
    assert not inactive.can_register and inactive.unavailable_reason is not None
    past = _monthly_date_service(conn, repository, today=date(2026, 3, 1)).load_month("2026-02")
    assert not any(row.can_register or row.can_cancel for row in past)
    assert all(row.unavailable_reason == "過去の月は閲覧のみです。" for row in past)


def test_reset_to_default_is_rejected_when_the_default_parity_conflicts(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _create_monthly_definition(
        conn,
        repository,
        cycle=ReadingCycle.EVERY_TWO_MONTHS,
        schedule_json=_every_two_json("even"),
    )
    _append_override(repository, MONTHLY_DATE)

    with pytest.raises(ScheduleValidationError, match="月別検針日"):
        _definition_schedule_service(conn, repository).reset_to_default(
            "monthly-definition", ReadingCycle.EVERY_TWO_MONTHS, effective_from_date=BUSINESS_DATE
        )

    history = repository.list_measurement_definition_schedule_history("monthly-definition")
    assert [(row.effective_from_date, row.schedule_json is None) for row in history] == [
        (date(2026, 2, 1), False)
    ]


def test_non_conflicting_schedule_changes_and_reset_are_saved(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _create_monthly_definition(
        conn,
        repository,
        cycle=ReadingCycle.EVERY_TWO_MONTHS,
        schedule_json=_every_two_json("odd"),
    )
    _append_override(repository, date(2026, 3, 18))
    service = _definition_schedule_service(conn, repository)

    service.save_schedule(
        "monthly-definition",
        ReadingCycle.EVERY_TWO_MONTHS,
        _every_two(MonthParity.ODD, 12),
        effective_from_date=BUSINESS_DATE,
    )
    service.reset_to_default(
        "monthly-definition", ReadingCycle.EVERY_TWO_MONTHS, effective_from_date=date(2026, 2, 5)
    )
    _cycle_default_service(conn, repository).save_schedule(
        ReadingCycle.EVERY_TWO_MONTHS,
        _every_two(MonthParity.ODD, 14),
        effective_from_date=date(2026, 2, 6),
    )

    history = repository.list_measurement_definition_schedule_history("monthly-definition")
    assert [row.effective_from_date for row in history] == [
        date(2026, 2, 1),
        date(2026, 2, 4),
        date(2026, 2, 5),
    ]
    assert history[-1].schedule_json is None


def test_default_change_does_not_affect_a_definition_with_its_own_schedule(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _create_monthly_definition(
        conn,
        repository,
        cycle=ReadingCycle.EVERY_TWO_MONTHS,
        schedule_json=_every_two_json("odd"),
    )
    _append_override(repository, date(2026, 3, 18))

    _cycle_default_service(conn, repository).save_schedule(
        ReadingCycle.EVERY_TWO_MONTHS,
        _every_two(MonthParity.EVEN),
        effective_from_date=BUSINESS_DATE,
    )

    assert (
        repository.get_reading_cycle_schedule_default(ReadingCycle.EVERY_TWO_MONTHS, BUSINESS_DATE)
        is not None
    )


def test_inactive_definition_conflict_is_reported_for_ungenerated_months(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _create_monthly_definition(
        conn,
        repository,
        cycle=ReadingCycle.EVERY_TWO_MONTHS,
        schedule_json=_every_two_json("odd"),
    )
    _append_override(repository, date(2026, 3, 18))
    _set_definition_inactive(conn, repository, "monthly-definition")

    with pytest.raises(ScheduleValidationError, match="無効な測定定義") as error:
        _definition_schedule_service(conn, repository).save_schedule(
            "monthly-definition",
            ReadingCycle.EVERY_TWO_MONTHS,
            _every_two(MonthParity.EVEN),
            effective_from_date=BUSINESS_DATE,
        )

    assert "2026-03" in str(error.value)


def test_each_future_override_is_evaluated_with_the_schedule_effective_on_its_date(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _create_monthly_definition(
        conn,
        repository,
        cycle=ReadingCycle.EVERY_TWO_MONTHS,
        schedule_json=_every_two_json("odd"),
    )
    _append_override(repository, date(2026, 3, 18))
    _append_override(repository, date(2026, 5, 20))
    service = _definition_schedule_service(conn, repository)

    with pytest.raises(ScheduleValidationError) as error:
        service.save_schedule(
            "monthly-definition",
            ReadingCycle.EVERY_TWO_MONTHS,
            _every_two(MonthParity.EVEN),
            effective_from_date=date(2026, 5, 1),
        )
    assert "2026-05" in str(error.value) and "2026-03" not in str(error.value)

    service.save_schedule(
        "monthly-definition",
        ReadingCycle.EVERY_TWO_MONTHS,
        _every_two(MonthParity.EVEN),
        effective_from_date=date(2026, 6, 1),
    )
    assert [
        row.effective_from_date
        for row in repository.list_measurement_definition_schedule_history("monthly-definition")
    ] == [date(2026, 2, 1), date(2026, 6, 1)]


def test_schedule_change_conflict_rolls_back_the_saved_history(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _create_monthly_definition(
        conn,
        repository,
        cycle=ReadingCycle.EVERY_TWO_MONTHS,
        schedule_json=None,
    )
    _append_override(repository, date(2026, 3, 18))
    defaults_before = repository.list_reading_cycle_schedule_defaults(ReadingCycle.EVERY_TWO_MONTHS)

    with pytest.raises(ScheduleValidationError):
        _cycle_default_service(conn, repository).save_schedule(
            ReadingCycle.EVERY_TWO_MONTHS,
            _every_two(MonthParity.EVEN),
            effective_from_date=BUSINESS_DATE,
        )

    assert (
        repository.list_reading_cycle_schedule_defaults(ReadingCycle.EVERY_TWO_MONTHS)
        == defaults_before
    )
    assert not conn.in_transaction


def test_commit_failure_rolls_back_registration_and_recomposition(tmp_path: Path) -> None:
    class CommitFailingConnection(sqlite3.Connection):
        fail_commit = False

        def execute(self, sql: str, parameters=()):  # type: ignore[no-untyped-def]
            if self.fail_commit and sql.strip().upper() == "COMMIT":
                raise sqlite3.OperationalError("simulated commit failure")
            return super().execute(sql, parameters)

    conn = sqlite3.connect(
        tmp_path / "commit-failure.db", autocommit=True, factory=CommitFailingConnection
    )
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        create_schema(conn)
        repository = SQLiteRepository(conn, clock=lambda: RECORDED_AT)
        with transaction(conn):
            bootstrap_default_settings(conn, clock=lambda: RECORDED_AT)
        _create_monthly_definition(
            conn,
            repository,
            schedule_json=(
                '{"selector_type":"day_of_month","day_of_month":4,'
                '"reading_session":"08:00","day_offset":0}'
            ),
        )
        _generate_through(conn, repository, BUSINESS_DATE)
        slots_before = _all_planned_state(conn)
        conn.fail_commit = True

        with pytest.raises(sqlite3.OperationalError, match="simulated commit failure"):
            _monthly_date_service(conn, repository).apply(_request(MONTHLY_DATE))

        conn.fail_commit = False
        assert repository.list_monthly_reading_date_history("monthly-definition", "2026-02") == []
        assert _all_planned_state(conn) == slots_before
        assert not conn.in_transaction
    finally:
        conn.close()


def test_common_staff_check_covers_monthly_reading_dates(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    tmp_path: Path,
) -> None:
    conn, repository = file_database_repository
    _create_monthly_definition(conn, repository)
    _append_override(repository, MONTHLY_DATE)
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    common_path = tmp_path / "common.db"
    create_common_database(common_path)

    with pytest.raises(ValueError, match=STAFF_ID):
        validate_meter_backup_against_common(tmp_path / "meter-reading.db", common_path)

    with closing(sqlite3.connect(common_path, autocommit=True)) as common:
        common.execute(
            "INSERT INTO staff (staff_id, display_name, is_active) VALUES (?, '試験担当', 1)",
            (STAFF_ID,),
        )
    validate_meter_backup_against_common(tmp_path / "meter-reading.db", common_path)


def test_runtime_treats_v7_as_migrated_and_validates_it_read_only(tmp_path: Path) -> None:
    path = tmp_path / "meter-v7.db"
    with closing(sqlite3.connect(path, autocommit=True)) as conn:
        _create_schema_version(conn, 7)
    before = path.read_bytes()

    assert not meter_database_requires_migration(path)
    validate_meter_reading_database(path)
    assert path.read_bytes() == before

    legacy = tmp_path / "meter-v6.db"
    with closing(sqlite3.connect(legacy, autocommit=True)) as conn:
        _create_schema_version(conn, 6)
    assert meter_database_requires_migration(legacy)


def _insert_monthly_row(conn: sqlite3.Connection, **overrides: object) -> None:
    values: dict[str, object] = {
        "measurement_definition_id": "monthly-definition",
        "target_month": "2026-02",
        "revision": 1,
        "reading_date": "2026-02-18",
        "staff_id": STAFF_ID,
        "staff_name": "試験担当",
        "reason": "日程確定",
        "recorded_at": "2026-02-04 03:00:00",
        **overrides,
    }
    with unchecked_constraints(conn):
        conn.execute(
            "INSERT INTO monthly_reading_dates "
            "(measurement_definition_id, target_month, revision, reading_date, staff_id, "
            "staff_name, reason, recorded_at) "
            "VALUES (:measurement_definition_id, :target_month, :revision, :reading_date, "
            ":staff_id, :staff_name, :reason, :recorded_at)",
            values,
        )


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"reading_date": "2026-02-30"}, "対象月内の実在する日付"),
        ({"reading_date": "2026-03-01"}, "対象月内の実在する日付"),
        ({"staff_id": "11111111-1111-4111-8111-11111111111G"}, "担当者 UUID"),
        ({"staff_id": "not-a-uuid"}, "担当者 UUID"),
        ({"staff_name": "  "}, "担当者名"),
        ({"reason": "  "}, "理由"),
        ({"recorded_at": "2026-02-04 03:00:00.5"}, "UTC 秒単位"),
        ({"recorded_at": "not-a-date"}, "UTC 秒単位"),
        ({"revision": 0}, "版が不正"),
    ],
)
def test_business_integrity_reports_every_invalid_monthly_reading_date_field(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    monkeypatch: pytest.MonkeyPatch,
    overrides: dict[str, object],
    message: str,
) -> None:
    conn, repository = file_database_repository
    _create_monthly_definition(conn, repository)
    _insert_monthly_row(conn, **overrides)
    # DDL の CHECK 違反は quick_check が先に報告するため、業務検査単体の報告を確認する
    monkeypatch.setattr(integrity_module, "check_sqlite_integrity", lambda _conn: [])

    assert any(message in reason for reason in check_business_integrity(conn))


def test_business_integrity_reports_daily_definition_override(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _create_monthly_definition(conn, repository, cycle=ReadingCycle.DAILY_1X, schedule_json=None)
    _insert_monthly_row(conn)

    assert any("月次・隔月ではありません" in reason for reason in check_business_integrity(conn))


def test_business_integrity_accepts_valid_history_for_inactive_definition(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _create_monthly_definition(
        conn,
        repository,
        cycle=ReadingCycle.EVERY_TWO_MONTHS,
        schedule_json=_every_two_json("even"),
    )
    _append_override(repository, MONTHLY_DATE)
    _set_definition_inactive(conn, repository, "monthly-definition")

    assert check_business_integrity(conn) == []


@pytest.mark.parametrize(
    ("setup", "message"),
    [
        (
            "UPDATE measurement_definition_schedules SET schedule_json = "
            '\'{"selector_type":"day_of_month","month_parity":"odd","day_of_month":10,'
            '"reading_session":"08:00","day_offset":0}\'',
            "奇偶月と月別検針日が矛盾",
        ),
        (
            "UPDATE measurement_definition_schedules SET schedule_json = NULL",
            "スケジュール履歴がありません",
        ),
        (
            "UPDATE measurement_definition_schedules SET schedule_json = 'not json'",
            "スケジュール履歴が不正",
        ),
    ],
)
def test_business_integrity_collects_every_two_months_schedule_problems(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    setup: str,
    message: str,
) -> None:
    conn, repository = file_database_repository
    _create_monthly_definition(
        conn,
        repository,
        cycle=ReadingCycle.EVERY_TWO_MONTHS,
        schedule_json=_every_two_json("even"),
    )
    _append_override(repository, MONTHLY_DATE)
    conn.execute(setup)
    conn.execute("DELETE FROM reading_cycle_schedule_defaults")

    reasons = check_business_integrity(conn)

    assert any(message in reason for reason in reasons), reasons
