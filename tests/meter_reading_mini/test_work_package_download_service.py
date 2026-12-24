from __future__ import annotations

import sqlite3
from datetime import UTC, date, datetime, time
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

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
from meter_reading_mini.core.errors import (
    MeterAssignmentResolutionError,
    ScheduleHistoryResolutionError,
    ValidationError,
)
from meter_reading_mini.core.meter_reading_sync_repositories import (
    EveryTwoMonthsSchedule,
    ManualReadingInput,
    MeasurementDefinitionCreateRequest,
    MeasurementDefinitionLinkRecord,
    MeterMasterCreateRequest,
    MonthlyReadingDateRecord,
    MonthlySchedule,
    MonthlyScheduleSelectorType,
    MonthParity,
    PlannedReadingCloseReason,
    PlannedReadingCreateRequest,
    StaffRecord,
    UpsertDisposition,
    UpsertOutcome,
    WeeklySchedule,
)
from meter_reading_mini.core.reading_link import ReadingLinkReconciler
from meter_reading_mini.core.schedule_settings import ReleaseOffsetSettingsService
from meter_reading_mini.core.timezone_settings import build_scheduled_at
from meter_reading_mini.core.work_package_download import (
    FutureBusinessDateError,
    PlannedReadingGeneratorService,
    PlannedReadingLifecycleService,
    WorkPackageDownloadService,
    WorkPackageDownloadServiceError,
    _resolve_auto_close_through_business_date,
    planned_reading_logical_slots_for_date,
)
from meter_reading_mini.db.connection import transaction
from meter_reading_mini.db.repositories import SQLiteRepository

_CURRENT_TIMEZONE = ZoneInfo("Asia/Tokyo")
_CURRENT_BUSINESS_DATE = date(2026, 2, 4)
_FIXED_CLOCK = datetime(2026, 2, 4, 3, 0, tzinfo=UTC)


def _create_definition(
    conn: sqlite3.Connection,
    repository: SQLiteRepository,
    *,
    definition_id: str,
    cycle: ReadingCycle = ReadingCycle.DAILY_1X,
    generation_start_date: date = date(2026, 2, 5),
    schedule_json: str | None = '{"reading_sessions":[{"reading_session":"08:00","day_offset":0}]}',
) -> str:
    meter_id = f"meter-{definition_id}"
    with transaction(conn):
        repository.create_meter_master(
            MeterMasterCreateRequest(
                meter_id=meter_id,
                location_id="location-work-package",
                location_name="架空の試験棟",
                meter_name="試験用メーター",
                category=Category.ELECTRICITY,
            )
        )
        repository.create_measurement_definition(
            MeasurementDefinitionCreateRequest(
                measurement_definition_id=definition_id,
                location_id="location-work-package",
                display_name="試験用積算電力量",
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


def _build_download_service(
    conn: sqlite3.Connection,
    repository: SQLiteRepository,
    *,
    current_datetime: datetime,
    cutoff_time: time = time(7),
) -> WorkPackageDownloadService:
    def transaction_factory():
        return transaction(conn)

    def date_provider() -> date:
        return current_datetime.astimezone(_CURRENT_TIMEZONE).date()

    def timezone_provider() -> ZoneInfo:
        return _CURRENT_TIMEZONE

    release_offset_service = ReleaseOffsetSettingsService(
        repository,
        recomposition_repository=repository,
        transaction_factory=transaction_factory,
        current_business_date_provider=date_provider,
        clock=lambda: _FIXED_CLOCK,
    )
    generator = PlannedReadingGeneratorService(
        repository,
        release_date_calculator=release_offset_service,
        scheduled_timezone_provider=timezone_provider,
    )
    lifecycle = PlannedReadingLifecycleService(
        repository,
        current_datetime_provider=lambda: current_datetime.astimezone(_CURRENT_TIMEZONE),
        cutoff_time_provider=lambda: cutoff_time,
    )
    return WorkPackageDownloadService(
        generator,
        repository,
        repository,
        repository,
        planned_reading_lifecycle_service=lifecycle,
        business_date_provider=date_provider,
        transaction_factory=transaction_factory,
    )


def _build_generator(
    conn: sqlite3.Connection,
    repository: SQLiteRepository,
    *,
    link_reconciler: ReadingLinkReconciler | None = None,
) -> PlannedReadingGeneratorService:
    def transaction_factory():
        return transaction(conn)

    def business_date_provider() -> date:
        return _CURRENT_BUSINESS_DATE

    release_offset_service = ReleaseOffsetSettingsService(
        repository,
        recomposition_repository=repository,
        transaction_factory=transaction_factory,
        current_business_date_provider=business_date_provider,
        clock=lambda: _FIXED_CLOCK,
    )
    return PlannedReadingGeneratorService(
        repository,
        release_date_calculator=release_offset_service,
        scheduled_timezone_provider=lambda: _CURRENT_TIMEZONE,
        link_reconciler=link_reconciler,
    )


def test_backfill_completes_in_fourteen_day_chunks_and_is_idempotent(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn, repository = file_database_repository
    _create_definition(conn, repository, definition_id="definition-backfill")
    service = _build_download_service(
        conn,
        repository,
        current_datetime=datetime(2026, 2, 25, 8, 0, tzinfo=_CURRENT_TIMEZONE),
    )
    create_batch = repository.create_planned_readings_if_missing
    batch_sizes: list[int] = []

    def track_batches(requests: list[PlannedReadingCreateRequest]) -> int:
        batch_sizes.append(len(requests))
        return create_batch(requests)

    monkeypatch.setattr(repository, "create_planned_readings_if_missing", track_batches)
    service.download_for_business_date(date(2026, 2, 25))

    assert batch_sizes == [14, 7]
    assert conn.execute(
        "SELECT COUNT(*) FROM planned_readings WHERE measurement_definition_id = ?",
        ("definition-backfill",),
    ).fetchone() == (21,)
    batch_sizes.clear()
    service.download_for_business_date(date(2026, 2, 25))
    assert batch_sizes == []


def test_backfill_uses_one_timezone_snapshot_for_the_whole_operation(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _create_definition(
        conn,
        repository,
        definition_id="definition-timezone-snapshot",
        generation_start_date=date(2026, 2, 5),
    )
    release_offsets = ReleaseOffsetSettingsService(
        repository,
        recomposition_repository=repository,
        transaction_factory=lambda: transaction(conn),
        current_business_date_provider=lambda: _CURRENT_BUSINESS_DATE,
        clock=lambda: _FIXED_CLOCK,
    )
    calls = 0

    def changing_timezone() -> ZoneInfo:
        nonlocal calls
        calls += 1
        return ZoneInfo("Asia/Tokyo" if calls == 1 else "UTC")

    generator = PlannedReadingGeneratorService(
        repository,
        release_date_calculator=release_offsets,
        scheduled_timezone_provider=changing_timezone,
    )
    generator.ensure_generated_through(date(2026, 2, 6))

    assert calls == 1
    assert conn.execute(
        "SELECT scheduled_at FROM planned_readings "
        "WHERE measurement_definition_id = ? ORDER BY business_date",
        ("definition-timezone-snapshot",),
    ).fetchall() == [("2026-02-04 23:00:00",), ("2026-02-05 23:00:00",)]


def test_backfill_schedule_resolver_matches_point_lookup_across_history_and_month_overrides(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    definition_id = "definition-schedule-resolver"
    initial_schedule = (
        '{"selector_type":"day_of_month","day_of_month":5,"reading_session":"08:00","day_offset":0}'
    )
    default_before = (
        '{"selector_type":"day_of_month","day_of_month":8,"reading_session":"06:00","day_offset":1}'
    )
    default_after = (
        '{"selector_type":"day_of_month","day_of_month":12,'
        '"reading_session":"14:00","day_offset":2}'
    )
    later_definition_schedule = (
        '{"selector_type":"day_of_month","day_of_month":16,'
        '"reading_session":"17:00","day_offset":0}'
    )
    _create_definition(
        conn,
        repository,
        definition_id=definition_id,
        cycle=ReadingCycle.MONTHLY,
        generation_start_date=date(2026, 2, 5),
        schedule_json=initial_schedule,
    )
    staff_id = "00000000-0000-4000-8000-000000000001"
    with transaction(conn):
        repository.save_reading_cycle_schedule_default(
            ReadingCycle.MONTHLY,
            date(2026, 2, 1),
            default_before,
            created_at=_FIXED_CLOCK,
        )
        repository.save_reading_cycle_schedule_default(
            ReadingCycle.MONTHLY,
            date(2026, 2, 15),
            default_after,
            created_at=_FIXED_CLOCK,
        )
        repository.upsert_measurement_definition_schedule(
            definition_id,
            None,
            effective_from_date=date(2026, 2, 10),
            created_at=_FIXED_CLOCK,
        )
        repository.upsert_measurement_definition_schedule(
            definition_id,
            later_definition_schedule,
            effective_from_date=date(2026, 3, 1),
            created_at=_FIXED_CLOCK,
        )
        repository.append_monthly_reading_date(
            MonthlyReadingDateRecord(
                definition_id,
                "2026-02",
                1,
                date(2026, 2, 22),
                staff_id,
                "試験担当",
                None,
                _FIXED_CLOCK,
            )
        )
        repository.append_monthly_reading_date(
            MonthlyReadingDateRecord(
                definition_id,
                "2026-03",
                1,
                date(2026, 3, 10),
                staff_id,
                "試験担当",
                None,
                _FIXED_CLOCK,
            )
        )
        repository.append_monthly_reading_date(
            MonthlyReadingDateRecord(
                definition_id,
                "2026-03",
                2,
                None,
                staff_id,
                "試験担当",
                "取消",
                _FIXED_CLOCK,
            )
        )

    resolve = repository.load_planned_reading_generation_schedule_resolver(
        definition_id, ReadingCycle.MONTHLY
    )
    for business_date in (
        date(2026, 2, 5),
        date(2026, 2, 10),
        date(2026, 2, 14),
        date(2026, 2, 20),
        date(2026, 2, 22),
        date(2026, 2, 28),
        date(2026, 3, 1),
        date(2026, 3, 10),
        date(2026, 3, 20),
    ):
        assert resolve(business_date) == repository.get_planned_reading_generation_schedule(
            definition_id, ReadingCycle.MONTHLY, business_date
        )


def test_backfill_schedule_resolver_defers_invalid_history_outside_requested_range(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    definition_id = "definition-out-of-range-schedule"
    _create_definition(conn, repository, definition_id=definition_id)
    with transaction(conn):
        repository.upsert_measurement_definition_schedule(
            definition_id,
            "{invalid json",
            effective_from_date=date(2050, 1, 1),
            created_at=_FIXED_CLOCK,
        )

    resolve = repository.load_planned_reading_generation_schedule_resolver(
        definition_id, ReadingCycle.DAILY_1X
    )
    assert resolve(date(2026, 2, 5)) == repository.get_planned_reading_generation_schedule(
        definition_id, ReadingCycle.DAILY_1X, date(2026, 2, 5)
    )


def test_backfill_schedule_resolver_matches_point_lookup_for_every_two_months(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    definition_id = "definition-every-two-months-resolver"
    schedule_json = (
        '{"selector_type":"day_of_month","month_parity":"odd","day_of_month":9,'
        '"reading_session":"08:00","day_offset":1}'
    )
    _create_definition(
        conn,
        repository,
        definition_id=definition_id,
        cycle=ReadingCycle.EVERY_TWO_MONTHS,
        generation_start_date=date(2026, 2, 5),
        schedule_json=schedule_json,
    )
    with transaction(conn):
        repository.append_monthly_reading_date(
            MonthlyReadingDateRecord(
                definition_id,
                "2026-02",
                1,
                date(2026, 2, 19),
                "00000000-0000-4000-8000-000000000001",
                "試験担当",
                None,
                _FIXED_CLOCK,
            )
        )

    resolve = repository.load_planned_reading_generation_schedule_resolver(
        definition_id, ReadingCycle.EVERY_TWO_MONTHS
    )
    for business_date in (
        date(2026, 2, 5),
        date(2026, 2, 19),
        date(2026, 2, 28),
        date(2026, 3, 5),
    ):
        assert resolve(business_date) == repository.get_planned_reading_generation_schedule(
            definition_id, ReadingCycle.EVERY_TWO_MONTHS, business_date
        )


def test_backfill_schedule_resolver_preserves_missing_history_error(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    definition_id = "definition-missing-schedule-history"
    _create_definition(
        conn,
        repository,
        definition_id=definition_id,
        schedule_json=None,
    )
    with transaction(conn):
        conn.execute(
            "DELETE FROM measurement_definition_schedules WHERE measurement_definition_id = ?",
            (definition_id,),
        )
        conn.execute(
            "DELETE FROM reading_cycle_schedule_defaults WHERE reading_cycle = ?",
            (ReadingCycle.DAILY_1X.value,),
        )

    resolve = repository.load_planned_reading_generation_schedule_resolver(
        definition_id, ReadingCycle.DAILY_1X
    )
    with pytest.raises(ScheduleHistoryResolutionError) as resolver_error:
        resolve(date(2026, 2, 5))
    with pytest.raises(ScheduleHistoryResolutionError) as point_error:
        repository.get_planned_reading_generation_schedule(
            definition_id, ReadingCycle.DAILY_1X, date(2026, 2, 5)
        )
    assert resolver_error.value.message == point_error.value.message


def test_backfill_schedule_history_queries_do_not_scale_with_date_range(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _create_definition(conn, repository, definition_id="definition-query-count")
    statements: list[str] = []
    conn.set_trace_callback(statements.append)
    try:
        _build_generator(conn, repository).ensure_generated_through(date(2026, 3, 6))
    finally:
        conn.set_trace_callback(None)

    schedule_history_selects = [
        statement.upper()
        for statement in statements
        if statement.lstrip().upper().startswith("SELECT")
        and (
            "FROM MEASUREMENT_DEFINITION_SCHEDULES" in statement.upper()
            or "FROM READING_CYCLE_SCHEDULE_DEFAULTS" in statement.upper()
            or "FROM MONTHLY_READING_DATES" in statement.upper()
        )
    ]
    assert len(schedule_history_selects) == 2


def test_backfill_skips_resolver_for_definitions_starting_after_target(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn, repository = file_database_repository
    _create_definition(
        conn,
        repository,
        definition_id="definition-starts-later",
        generation_start_date=date(2026, 2, 10),
    )
    monkeypatch.setattr(
        repository,
        "load_planned_reading_generation_schedule_resolver",
        lambda *_args, **_kwargs: pytest.fail("対象外の定義の履歴を読んだ"),
    )

    _build_generator(conn, repository).ensure_generated_through(date(2026, 2, 9))

    assert conn.execute("SELECT COUNT(*) FROM planned_readings").fetchone() == (0,)


def test_backfill_does_not_read_link_dates_without_reconciler(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn, repository = file_database_repository
    _create_definition(conn, repository, definition_id="definition-without-link-reconciler")
    monkeypatch.setattr(
        repository,
        "list_linked_definition_min_effective_dates",
        lambda: pytest.fail("連動照合が無効なのに連動履歴を読んだ"),
    )

    _build_generator(conn, repository).ensure_generated_through(date(2026, 2, 5))


def test_backfill_reconciles_only_linked_definitions_on_or_after_first_link_date(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn, repository = file_database_repository
    for definition_id in (
        "definition-link-source",
        "definition-link-target",
        "definition-link-unrelated",
    ):
        _create_definition(
            conn,
            repository,
            definition_id=definition_id,
            generation_start_date=date(2026, 2, 5),
        )
    _build_generator(conn, repository).ensure_generated_through(date(2026, 2, 6))
    with transaction(conn):
        repository.append_measurement_definition_link(
            MeasurementDefinitionLinkRecord(
                "definition-link-target",
                date(2026, 2, 7),
                "definition-link-source",
                "00000000-0000-4000-8000-000000000001",
                "試験担当",
                None,
                _FIXED_CLOCK,
            )
        )

    reconciler = ReadingLinkReconciler(
        repository,
        write_reading=lambda _request: UpsertOutcome(UpsertDisposition.INSERTED),
    )
    reconciliation_calls: list[tuple[list[str], list[str]]] = []
    monkeypatch.setattr(
        reconciler,
        "reconcile",
        lambda planned_ids, *, new_ids: reconciliation_calls.append(
            (list(planned_ids), list(new_ids))
        ),
    )
    min_date_queries = 0
    list_min_dates = repository.list_linked_definition_min_effective_dates

    def track_min_date_queries() -> dict[str, date]:
        nonlocal min_date_queries
        min_date_queries += 1
        return list_min_dates()

    monkeypatch.setattr(
        repository, "list_linked_definition_min_effective_dates", track_min_date_queries
    )

    _build_generator(conn, repository, link_reconciler=reconciler).ensure_generated_through(
        date(2026, 2, 25)
    )

    assert min_date_queries == 1
    reconciled_ids = {
        planned_id for planned_ids, _new_ids in reconciliation_calls for planned_id in planned_ids
    }
    expected_ids = {
        str(row[0])
        for row in conn.execute(
            "SELECT planned_reading_id FROM planned_readings "
            "WHERE measurement_definition_id = ? AND business_date >= ?",
            ("definition-link-target", "2026-02-07"),
        )
    }
    assert reconciled_ids == expected_ids
    assert all(planned_ids == new_ids for planned_ids, new_ids in reconciliation_calls)


def test_backfill_copies_source_results_only_to_new_linked_slots_after_start_date(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    source_id = "definition-copy-source"
    linked_id = "definition-copy-target"
    for definition_id in (source_id, linked_id):
        _create_definition(
            conn,
            repository,
            definition_id=definition_id,
            generation_start_date=date(2026, 2, 5),
        )
    _build_generator(conn, repository).ensure_generated_through(date(2026, 2, 9))

    staff_id = "00000000-0000-4000-8000-000000000001"
    staff = StaffRecord(staff_id, "試験担当", True)

    class TestStaffs:
        def list_staff(self, *, include_inactive: bool = False) -> list[StaffRecord]:
            return [staff] if include_inactive or staff.is_active else []

        def get_staff(self, staff_id: str) -> StaffRecord | None:
            return staff if staff_id == staff.staff_id else None

    now = datetime(2026, 2, 25, 3, 0, tzinfo=UTC)
    services = create_app_context(
        conn,
        clock=lambda: now,
        staff_repository=TestStaffs(),
        timezone_provider=lambda: _CURRENT_TIMEZONE,
    )
    for day in range(7, 10):
        source_planned_id = str(
            conn.execute(
                "SELECT planned_reading_id FROM planned_readings "
                "WHERE measurement_definition_id = ? AND business_date = ?",
                (source_id, f"2026-02-{day:02d}"),
            ).fetchone()[0]
        )
        outcome = services.reading_writer.save_manual_reading(
            ManualReadingInput(
                source_planned_id,
                ResultStatus.MEASURED,
                build_scheduled_at(date(2026, 2, day), "08:00", tzinfo=_CURRENT_TIMEZONE),
                Decimal(str(day)),
                None,
            ),
            staff_id=staff_id,
        )
        assert outcome.accepted

    with transaction(conn):
        conn.execute(
            "DELETE FROM planned_readings "
            "WHERE measurement_definition_id = ? AND business_date >= ?",
            (linked_id, "2026-02-07"),
        )
        repository.append_measurement_definition_link(
            MeasurementDefinitionLinkRecord(
                linked_id,
                date(2026, 2, 7),
                source_id,
                staff_id,
                staff.display_name,
                None,
                now,
            )
        )
    reconciler = ReadingLinkReconciler(
        repository, write_reading=services.reading_writer.upsert_reading
    )

    with transaction(conn):
        _build_generator(conn, repository, link_reconciler=reconciler).ensure_generated_through(
            date(2026, 2, 9)
        )

    linked_slots = conn.execute(
        "SELECT planned_reading_id, business_date FROM planned_readings "
        "WHERE measurement_definition_id = ? ORDER BY business_date",
        (linked_id,),
    ).fetchall()
    linked_results = repository.get_mobile_reading_import_targets(
        [str(row[0]) for row in linked_slots]
    )
    assert linked_results[str(linked_slots[0][0])].existing_result is None
    assert linked_results[str(linked_slots[1][0])].existing_result is None
    for row in linked_slots[2:]:
        target_id = str(row[0])
        target_result = linked_results[target_id].existing_result
        assert target_result is not None
        assert target_result.raw_reading == Decimal(row[1][-2:])
        assert (
            target_result.linked_source_planned_reading_id
            == conn.execute(
                "SELECT planned_reading_id FROM planned_readings "
                "WHERE measurement_definition_id = ? AND business_date = ?",
                (source_id, row[1]),
            ).fetchone()[0]
        )


def test_backfill_keeps_link_schedule_consistency_check_for_existing_linked_slots(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    for definition_id in ("definition-check-source", "definition-check-target"):
        _create_definition(
            conn,
            repository,
            definition_id=definition_id,
            generation_start_date=date(2026, 2, 5),
        )
    _build_generator(conn, repository).ensure_generated_through(date(2026, 2, 9))
    with transaction(conn):
        repository.append_measurement_definition_link(
            MeasurementDefinitionLinkRecord(
                "definition-check-target",
                date(2026, 2, 7),
                "definition-check-source",
                "00000000-0000-4000-8000-000000000001",
                "試験担当",
                None,
                _FIXED_CLOCK,
            )
        )
        conn.execute(
            "UPDATE planned_readings SET scheduled_at = ? "
            "WHERE measurement_definition_id = ? AND business_date = ?",
            ("2026-02-07 00:00:00", "definition-check-target", "2026-02-07"),
        )
        reconciler = ReadingLinkReconciler(
            repository,
            write_reading=lambda _request: UpsertOutcome(UpsertDisposition.INSERTED),
        )
        with pytest.raises(ValidationError, match="連動する予定枠の予定日時が一致しません"):
            _build_generator(conn, repository, link_reconciler=reconciler).ensure_generated_through(
                date(2026, 2, 9)
            )


def test_backfill_does_not_treat_a_superseded_slot_as_an_existing_active_slot(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _create_definition(conn, repository, definition_id="definition-missing-successor")
    generator = _build_generator(conn, repository)
    target = date(2026, 2, 5)
    generator.ensure_generated_through(target)
    conn.execute(
        "UPDATE planned_readings SET task_state = 'superseded', "
        "close_reason = 'meter_replaced' "
        "WHERE measurement_definition_id = ?",
        ("definition-missing-successor",),
    )

    with pytest.raises(WorkPackageDownloadServiceError, match="補完を完了できません"):
        generator.ensure_generated_through(target)

    assert conn.execute(
        "SELECT COUNT(*) FROM planned_readings WHERE task_state != 'superseded'"
    ).fetchone() == (0,)


def test_backfill_accepts_a_replacement_successor_for_a_superseded_slot(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    meter_id = _create_definition(conn, repository, definition_id="definition-successor")
    generator = _build_generator(conn, repository)
    target = date(2026, 2, 5)
    generator.ensure_generated_through(target)
    old_id = conn.execute("SELECT planned_reading_id FROM planned_readings").fetchone()[0]
    successor = PlannedReadingCreateRequest(
        planned_reading_id="successor",
        measurement_definition_id="definition-successor",
        meter_id=meter_id,
        location_id="location-work-package",
        business_date=target,
        release_date=target,
        reading_session=ReadingSession.SESSION_0800,
        scheduled_at=build_scheduled_at(target, "08:00"),
    )
    repository.create_planned_reading_if_missing(successor)
    conn.execute(
        "UPDATE planned_readings SET task_state = 'superseded', "
        "close_reason = 'meter_replaced', superseded_by_planned_reading_id = ? "
        "WHERE planned_reading_id = ?",
        ("successor", old_id),
    )

    generator.ensure_generated_through(target)

    assert conn.execute("SELECT COUNT(*) FROM planned_readings").fetchone() == (2,)


def test_new_definition_backfills_from_its_own_start_despite_other_existing_rows(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _create_definition(conn, repository, definition_id="definition-already-running")
    service = _build_download_service(
        conn,
        repository,
        current_datetime=datetime(2026, 2, 12, 8, 0, tzinfo=_CURRENT_TIMEZONE),
    )
    service.download_for_business_date(date(2026, 2, 12))

    _create_definition(
        conn,
        repository,
        definition_id="definition-added-later",
        generation_start_date=date(2026, 2, 10),
    )
    service.download_for_business_date(date(2026, 2, 12))

    assert {
        row[0]
        for row in conn.execute(
            "SELECT business_date FROM planned_readings WHERE measurement_definition_id = ?",
            ("definition-added-later",),
        )
    } == {"2026-02-10", "2026-02-11", "2026-02-12"}


def test_backfill_fills_partial_daily_gaps_without_generating_before_start(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _create_definition(
        conn,
        repository,
        definition_id="definition-partial",
        cycle=ReadingCycle.DAILY_2X,
        schedule_json=(
            '{"reading_sessions":[{"reading_session":"08:00","day_offset":0},'
            '{"reading_session":"22:00","day_offset":0}]}'
        ),
    )
    generator = _build_generator(conn, repository)
    with transaction(conn):
        generator.ensure_generated_through(date(2026, 2, 6))
    conn.execute(
        "DELETE FROM planned_readings WHERE measurement_definition_id = ? "
        "AND business_date = ? AND reading_session = ?",
        ("definition-partial", "2026-02-05", "22:00"),
    )
    with transaction(conn):
        generator.ensure_generated_through(date(2026, 2, 6))

    rows = conn.execute(
        "SELECT business_date, reading_session FROM planned_readings "
        "WHERE measurement_definition_id = ? ORDER BY business_date, reading_session",
        ("definition-partial",),
    ).fetchall()
    assert rows == [
        ("2026-02-05", "08:00"),
        ("2026-02-05", "22:00"),
        ("2026-02-06", "08:00"),
        ("2026-02-06", "22:00"),
    ]


def test_inactive_measurement_definitions_are_not_backfilled(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _create_definition(conn, repository, definition_id="definition-inactive")
    conn.execute(
        "UPDATE measurement_definitions SET is_active = 0 WHERE measurement_definition_id = ?",
        ("definition-inactive",),
    )

    with transaction(conn):
        _build_generator(conn, repository).ensure_generated_through(date(2026, 2, 6))

    assert conn.execute(
        "SELECT COUNT(*) FROM planned_readings WHERE measurement_definition_id = ?",
        ("definition-inactive",),
    ).fetchone() == (0,)


def test_work_package_groups_daily_weekly_monthly_and_every_two_month_slots(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    schedules = (
        (
            "definition-daily",
            ReadingCycle.DAILY_1X,
            '{"reading_sessions":[{"reading_session":"08:00"}]}',
        ),
        (
            "definition-weekly",
            ReadingCycle.WEEKLY,
            '{"weekday":"sunday","reading_session":"08:00","day_offset":0}',
        ),
        (
            "definition-monthly",
            ReadingCycle.MONTHLY,
            '{"selector_type":"day_of_month","day_of_month":1,"reading_session":"08:00","day_offset":0}',
        ),
        (
            "definition-two-month",
            ReadingCycle.EVERY_TWO_MONTHS,
            '{"selector_type":"day_of_month","month_parity":"odd","day_of_month":1,'
            '"reading_session":"08:00","day_offset":0}',
        ),
    )
    for definition_id, cycle, schedule_json in schedules:
        _create_definition(
            conn,
            repository,
            definition_id=definition_id,
            cycle=cycle,
            schedule_json=schedule_json,
        )
    service = _build_download_service(
        conn,
        repository,
        current_datetime=datetime(2026, 3, 1, 8, 0, tzinfo=_CURRENT_TIMEZONE),
    )

    response = service.download_for_business_date(date(2026, 3, 1))

    assert [task.measurement_definition_id for task in response.work_package.daily_tasks] == [
        "definition-daily"
    ]
    assert [task.measurement_definition_id for task in response.work_package.weekly_tasks] == [
        "definition-weekly"
    ]
    assert [task.measurement_definition_id for task in response.work_package.monthly_tasks] == [
        "definition-monthly"
    ]
    assert [
        task.measurement_definition_id for task in response.work_package.every_two_months_tasks
    ] == ["definition-two-month"]


@pytest.mark.parametrize(
    ("reading_cycle", "business_date", "schedule", "expected_offset"),
    [
        (
            ReadingCycle.WEEKLY,
            date(2026, 2, 2),
            WeeklySchedule(0, ReadingSession.SESSION_0800, 1),
            1,
        ),
        (
            ReadingCycle.MONTHLY,
            date(2026, 2, 28),
            MonthlySchedule(
                MonthlyScheduleSelectorType.DAY_OF_MONTH,
                day_of_month=31,
            ),
            0,
        ),
        (
            ReadingCycle.MONTHLY,
            date(2026, 2, 9),
            MonthlySchedule(
                MonthlyScheduleSelectorType.NTH_WEEKDAY,
                nth=2,
                nth_weekday=0,
            ),
            0,
        ),
        (
            ReadingCycle.MONTHLY,
            date(2026, 2, 28),
            MonthlySchedule(
                MonthlyScheduleSelectorType.MONTH_EDGE,
                edge="last",
            ),
            0,
        ),
        (
            ReadingCycle.EVERY_TWO_MONTHS,
            date(2026, 2, 28),
            EveryTwoMonthsSchedule(
                MonthlyScheduleSelectorType.MONTH_EDGE,
                month_parity=MonthParity.EVEN,
                edge="last",
                day_offset=1,
            ),
            1,
        ),
    ],
)
def test_planned_logical_slots_for_date_use_generation_schedule_rules(
    reading_cycle: ReadingCycle,
    business_date: date,
    schedule: WeeklySchedule | MonthlySchedule | EveryTwoMonthsSchedule,
    expected_offset: int,
) -> None:
    slots = planned_reading_logical_slots_for_date(business_date, reading_cycle, schedule)

    assert len(slots) == 1
    assert slots[0].business_date == business_date
    assert slots[0].reading_session is ReadingSession.SESSION_0800
    assert slots[0].day_offset == expected_offset
    assert planned_reading_logical_slots_for_date(date(2026, 2, 3), reading_cycle, schedule) == ()


def test_backfill_fills_older_gaps_even_when_a_later_slot_already_exists(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    meter_id = _create_definition(conn, repository, definition_id="definition-gap")
    target = date(2026, 2, 20)
    with transaction(conn):
        repository.create_planned_reading_if_missing(
            PlannedReadingCreateRequest(
                planned_reading_id="plan-definition-gap-2026-02-20-0800",
                measurement_definition_id="definition-gap",
                meter_id=meter_id,
                location_id="location-work-package",
                business_date=target,
                release_date=target,
                reading_session=ReadingSession.SESSION_0800,
                scheduled_at=build_scheduled_at(target, "08:00"),
            )
        )
        _build_generator(conn, repository).ensure_generated_through(target)

    dates = {
        row[0]
        for row in conn.execute(
            "SELECT business_date FROM planned_readings WHERE measurement_definition_id = ?",
            ("definition-gap",),
        )
    }
    assert dates == {date(2026, 2, day).isoformat() for day in range(5, 21)}


def test_backfill_requires_schedule_time_assignment_and_rejects_missing_history(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    meter_id = _create_definition(
        conn,
        repository,
        definition_id="definition-no-assignment",
        generation_start_date=date(2026, 2, 5),
    )
    conn.execute(
        "UPDATE meter_assignments SET effective_from = ? WHERE measurement_definition_id = ?",
        ("2026-02-06 00:00:00", "definition-no-assignment"),
    )
    with pytest.raises(MeterAssignmentResolutionError), transaction(conn):
        _build_generator(conn, repository).ensure_generated_through(date(2026, 2, 5))

    with transaction(conn):
        conn.execute(
            "UPDATE meter_assignments SET effective_from = ? WHERE measurement_definition_id = ?",
            ("2026-02-01 00:00:00", "definition-no-assignment"),
        )
        _build_generator(conn, repository).ensure_generated_through(date(2026, 2, 5))

    assert conn.execute(
        "SELECT COUNT(*) FROM planned_readings WHERE meter_id = ?",
        (meter_id,),
    ).fetchone() == (1,)

    conn.execute(
        "DELETE FROM measurement_definition_schedules WHERE measurement_definition_id = ?",
        ("definition-no-assignment",),
    )
    conn.execute(
        "DELETE FROM reading_cycle_schedule_defaults WHERE reading_cycle = ?",
        (ReadingCycle.DAILY_1X.value,),
    )
    with pytest.raises(ScheduleHistoryResolutionError), transaction(conn):
        _build_generator(conn, repository).ensure_generated_through(date(2026, 2, 6))


def test_cutoff_uses_current_business_datetime_not_requested_work_package_date(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _create_definition(conn, repository, definition_id="definition-cutoff")
    service = _build_download_service(
        conn,
        repository,
        current_datetime=datetime(2026, 2, 10, 8, 0, tzinfo=_CURRENT_TIMEZONE),
    )

    service.download_for_business_date(date(2026, 2, 5))

    assert conn.execute(
        "SELECT task_state, close_reason FROM planned_readings "
        "WHERE measurement_definition_id = ? AND business_date = ?",
        ("definition-cutoff", "2026-02-05"),
    ).fetchone() == ("auto_closed", PlannedReadingCloseReason.CUTOFF_ELAPSED.value)


@pytest.mark.parametrize(
    ("current_datetime", "expected_through"),
    [
        (
            datetime(2026, 3, 8, 6, 59, 59, tzinfo=ZoneInfo("America/New_York")),
            date(2026, 3, 6),
        ),
        (
            datetime(2026, 3, 8, 7, 0, tzinfo=ZoneInfo("America/New_York")),
            date(2026, 3, 7),
        ),
    ],
)
def test_cutoff_boundary_uses_local_time_across_daylight_saving_transition(
    current_datetime: datetime, expected_through: date
) -> None:
    assert (
        _resolve_auto_close_through_business_date(
            current_datetime=current_datetime,
            cutoff_time=time(7),
        )
        == expected_through
    )


@pytest.mark.parametrize(
    ("current_datetime", "previous_day_state"),
    [
        (datetime(2026, 3, 8, 6, 59, 59, tzinfo=ZoneInfo("America/New_York")), "open"),
        (datetime(2026, 3, 8, 7, 0, tzinfo=ZoneInfo("America/New_York")), "auto_closed"),
    ],
)
def test_past_custom_schedule_backfills_across_dst_and_cutoff(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    current_datetime: datetime,
    previous_day_state: str,
) -> None:
    conn, repository = file_database_repository
    context = create_app_context(
        conn,
        clock=lambda: current_datetime.astimezone(UTC),
        timezone_provider=lambda: ZoneInfo("America/New_York"),
    )
    _create_definition(
        conn,
        repository,
        definition_id="definition-dst",
        generation_start_date=date(2026, 3, 6),
    )

    context.planned_reading_maintenance.refresh()

    assert context.cutoff_settings.get_cutoff_time() == time(7)
    assert conn.execute(
        "SELECT business_date, reading_session, scheduled_at, task_state FROM planned_readings "
        "WHERE measurement_definition_id = ? ORDER BY business_date",
        ("definition-dst",),
    ).fetchall() == [
        ("2026-03-06", "08:00", "2026-03-06 13:00:00", "auto_closed"),
        ("2026-03-07", "08:00", "2026-03-07 13:00:00", previous_day_state),
        ("2026-03-08", "08:00", "2026-03-08 12:00:00", "open"),
    ]


def test_work_package_generation_and_auto_close_roll_back_after_late_chunk_failure(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn, repository = file_database_repository
    _create_definition(conn, repository, definition_id="definition-rollback")
    service = _build_download_service(
        conn,
        repository,
        current_datetime=datetime(2026, 2, 25, 8, 0, tzinfo=_CURRENT_TIMEZONE),
    )
    create_batch = repository.create_planned_readings_if_missing
    batch_count = 0

    def fail_after_second_batch(requests: list[PlannedReadingCreateRequest]) -> int:
        nonlocal batch_count
        batch_count += 1
        created = create_batch(requests)
        if batch_count == 2:
            raise RuntimeError("later backfill chunk failed")
        return created

    monkeypatch.setattr(repository, "create_planned_readings_if_missing", fail_after_second_batch)
    with pytest.raises(RuntimeError, match="later backfill chunk failed"):
        service.download_for_business_date(date(2026, 2, 25))

    assert conn.execute("SELECT COUNT(*) FROM planned_readings").fetchone() == (0,)


def test_future_work_package_date_is_rejected_before_starting_transaction(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    service = _build_download_service(
        conn,
        repository,
        current_datetime=datetime(2026, 2, 4, 12, 0, tzinfo=_CURRENT_TIMEZONE),
    )

    with pytest.raises(FutureBusinessDateError):
        service.download_for_business_date(date(2026, 2, 5))

    assert not conn.in_transaction
