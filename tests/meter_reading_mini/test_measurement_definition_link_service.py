from __future__ import annotations

import sqlite3
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from functools import partial
from zoneinfo import ZoneInfo

import pytest

from meter_reading_mini.core.contract_models import (
    CalculationMethod,
    Category,
    Purpose,
    ReadingCycle,
    ReadingSession,
    ResultStatus,
    ValueSchema,
)
from meter_reading_mini.core.errors import DomainError, MasterInUseError, ValidationError
from meter_reading_mini.core.measurement_definition_link_service import (
    MeasurementDefinitionLinkChange,
    MeasurementDefinitionLinkService,
)
from meter_reading_mini.core.measurement_definition_service import MeasurementDefinitionService
from meter_reading_mini.core.meter_master_service import MeterMasterService
from meter_reading_mini.core.meter_reading_sync_repositories import (
    AssignmentCalculationTerms,
    DailySchedule,
    EveryTwoMonthsSchedule,
    ManualReadingInput,
    MeasurementDefinitionCreateRequest,
    MeasurementDefinitionLinkRecord,
    MeasurementDefinitionUpdateRequest,
    MeterMasterCreateRequest,
    MonthlySchedule,
    MonthlyScheduleSelectorType,
    MonthParity,
    PlannedReadingCreateRequest,
    ReadingUpsertRequest,
    ReplacementDefinitionReading,
    ScheduleItem,
    WeeklySchedule,
)
from meter_reading_mini.core.meter_replacement_service import (
    MeterReplacementCorrectionInput,
    MeterReplacementInput,
    MeterReplacementService,
)
from meter_reading_mini.core.reading_signature import calculate_meter_reading_signature
from meter_reading_mini.core.reading_write_orchestration import ReadingWriteOrchestrationService
from meter_reading_mini.core.schedule_settings import (
    MeasurementDefinitionScheduleService,
    ScheduleSettingsService,
    serialize_schedule,
)
from meter_reading_mini.core.timeutil import parse_utc
from meter_reading_mini.core.timezone_settings import build_scheduled_at
from meter_reading_mini.db.connection import transaction
from meter_reading_mini.db.integrity import check_business_integrity

from .conftest import TEST_STAFF_ID, TestStaffRepository

SOURCE_ID = "definition-link-source"
LINKED_ID = "definition-link-linked"
METER_ID = "definition-link-meter"
BUSINESS_DATE = date(2026, 2, 4)
RECORDED_AT = datetime(2026, 2, 4, 0, 0, tzinfo=UTC)


def _create_definitions(repository) -> None:
    repository.create_meter_master(
        MeterMasterCreateRequest(
            meter_id=METER_ID,
            location_id="link-location",
            location_name="連動試験場所",
            meter_name="連動試験メーター",
            category=Category.WATER,
        )
    )
    for definition_id, cycle, purpose in (
        (SOURCE_ID, ReadingCycle.DAILY_1X, Purpose.OPERATIONAL),
        (LINKED_ID, ReadingCycle.MONTHLY, Purpose.BILLING),
    ):
        repository.create_measurement_definition(
            MeasurementDefinitionCreateRequest(
                measurement_definition_id=definition_id,
                location_id="link-location",
                display_name=definition_id,
                category=Category.WATER,
                unit="m3",
                value_schema=ValueSchema.DECIMAL_STRING,
                multiplier=Decimal("1"),
                decimal_places=2,
                warning_threshold=None,
                rollover_value=None,
                calculation_method=CalculationMethod.DELTA,
                reading_cycle=cycle,
                purpose=purpose,
                generation_start_date=date(2026, 2, 1),
                initial_schedule_json=None,
                initial_meter_id=METER_ID,
            )
        )


def _create_plan(
    repository,
    plan_id: str,
    definition_id: str,
    business_date: date = BUSINESS_DATE,
    meter_id: str = METER_ID,
) -> None:
    scheduled_at = build_scheduled_at(
        business_date, ReadingSession.SESSION_0800.value, tzinfo=ZoneInfo("Asia/Tokyo")
    )
    repository.create_planned_reading_if_missing(
        PlannedReadingCreateRequest(
            planned_reading_id=plan_id,
            measurement_definition_id=definition_id,
            meter_id=meter_id,
            location_id="link-location",
            business_date=business_date,
            release_date=business_date,
            reading_session=ReadingSession.SESSION_0800,
            scheduled_at=scheduled_at,
        )
    )


def _create_additional_definition(
    repository,
    definition_id: str,
    *,
    cycle: ReadingCycle = ReadingCycle.DAILY_1X,
    generation_start_date: date = date(2026, 2, 1),
) -> None:
    repository.create_measurement_definition(
        MeasurementDefinitionCreateRequest(
            measurement_definition_id=definition_id,
            location_id="link-location",
            display_name=definition_id,
            category=Category.WATER,
            unit="m3",
            value_schema=ValueSchema.DECIMAL_STRING,
            multiplier=Decimal("1"),
            decimal_places=2,
            warning_threshold=None,
            rollover_value=None,
            calculation_method=CalculationMethod.DELTA,
            reading_cycle=cycle,
            purpose=Purpose.OPERATIONAL,
            generation_start_date=generation_start_date,
            initial_schedule_json=None,
            initial_meter_id=METER_ID,
        )
    )


def _database_state(conn: sqlite3.Connection) -> tuple[tuple[str, tuple], ...]:
    tables = (
        "measurement_definitions",
        "measurement_definition_links",
        "measurement_definition_schedules",
        "reading_cycle_schedule_defaults",
        "meter_assignments",
        "planned_readings",
        "reading_transactions",
        "replacement_events",
        "replacement_boundaries",
    )
    return tuple(
        (table, tuple(conn.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()))
        for table in tables
    )


def _deny_commit(
    action: int,
    first_argument: str | None,
    _second_argument: str | None,
    _database: str | None,
    _trigger: str | None,
) -> int:
    if action == sqlite3.SQLITE_TRANSACTION and first_argument == "COMMIT":
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


def _service(conn, repository, staff_repository: TestStaffRepository):
    transaction_factory = partial(transaction, conn)
    writer = ReadingWriteOrchestrationService(
        repository,
        repository,
        repository,
        planned_reading_repository=repository,
        assignment_repository=repository,
        boundary_repository=repository,
        boundary_maintenance_repository=repository,
        staff_repository=staff_repository,
        transaction_factory=transaction_factory,
        now_provider=lambda: RECORDED_AT,
        link_repository=repository,
    )
    service = MeasurementDefinitionLinkService(
        repository,
        writer,
        staff_repository=staff_repository,
        transaction_factory=transaction_factory,
        current_business_date_provider=lambda: BUSINESS_DATE,
        timezone_provider=lambda: ZoneInfo("Asia/Tokyo"),
        ensure_generated_through=lambda _date: None,
        clock=lambda: RECORDED_AT,
    )
    return service, writer


def _schedule_services(conn, repository, link_service: MeasurementDefinitionLinkService):
    transaction_factory = partial(transaction, conn)
    common = {
        "recomposition_repository": repository,
        "transaction_factory": transaction_factory,
        "current_business_date_provider": lambda: BUSINESS_DATE,
        "link_validation_callback": link_service.validate_all_schedules,
        "clock": lambda: RECORDED_AT,
    }
    return (
        MeasurementDefinitionScheduleService(
            repository,
            schedule_defaults_repository=repository,
            **common,
        ),
        ScheduleSettingsService(
            repository,
            monthly_reading_date_repository=repository,
            **common,
        ),
    )


@pytest.mark.parametrize(
    ("invalid_case", "message"),
    [
        ("source_cycle", "主定義は"),
        ("linked_cycle_2x", "連動定義の検針周期"),
        ("linked_cycle_3x", "連動定義の検針周期"),
        ("location", "場所"),
        ("category", "カテゴリ"),
        ("value_schema", "値形式"),
        ("calculation_method", "カテゴリ"),
        ("decimal_places", "カテゴリ"),
        ("generation_start", "生成開始日"),
        ("source_generation_start", "主定義の生成開始日"),
        ("inactive_source", "有効である必要"),
        ("inactive_linked", "有効である必要"),
        ("same_definition", "同じ測定定義"),
        ("missing_staff", "有効な担当者"),
        ("inactive_staff", "有効な担当者"),
        ("blank_reason", "理由は空白"),
        ("history_order", "既存の連動履歴より後"),
        ("direct_reassignment", "直接付け替える"),
        ("source_is_linked", "主定義は他の定義"),
        ("linked_is_source", "連動定義を他の定義の主定義"),
        ("no_assignments", "割当が必要"),
        ("no_assignments_both", "割当が必要"),
    ],
)
def test_link_configuration_rejects_invalid_relationships_without_changes(
    file_database_repository: tuple,
    invalid_case: str,
    message: str,
) -> None:
    conn, repository = file_database_repository
    staff = TestStaffRepository()
    staff.add_staff("連動試験担当")
    with transaction(conn):
        _create_definitions(repository)
        if invalid_case in {"direct_reassignment", "source_is_linked", "linked_is_source"}:
            _create_additional_definition(repository, "definition-link-other")
        if invalid_case == "source_cycle":
            conn.execute(
                "UPDATE measurement_definitions SET reading_cycle = 'monthly' "
                "WHERE measurement_definition_id = ?",
                (SOURCE_ID,),
            )
        elif invalid_case == "linked_cycle_2x":
            conn.execute(
                "UPDATE measurement_definitions SET reading_cycle = 'daily_2x' "
                "WHERE measurement_definition_id = ?",
                (LINKED_ID,),
            )
        elif invalid_case == "linked_cycle_3x":
            conn.execute(
                "UPDATE measurement_definitions SET reading_cycle = 'daily_3x' "
                "WHERE measurement_definition_id = ?",
                (LINKED_ID,),
            )
        elif invalid_case == "category":
            conn.execute(
                "UPDATE measurement_definitions SET category = 'gas' "
                "WHERE measurement_definition_id = ?",
                (LINKED_ID,),
            )
        elif invalid_case == "location":
            repository.create_meter_master(
                MeterMasterCreateRequest(
                    meter_id="definition-link-other-location-meter",
                    location_id="other-link-location",
                    location_name="別の場所",
                    meter_name="別場所の計器",
                    category=Category.WATER,
                )
            )
            conn.execute(
                "UPDATE measurement_definitions SET location_id = 'other-link-location' "
                "WHERE measurement_definition_id = ?",
                (LINKED_ID,),
            )
        elif invalid_case == "value_schema":
            conn.execute(
                "UPDATE measurement_definitions SET value_schema = 'power_factor_percent_phase' "
                "WHERE measurement_definition_id = ?",
                (LINKED_ID,),
            )
        elif invalid_case == "calculation_method":
            conn.execute(
                "UPDATE measurement_definitions SET calculation_method = 'raw_only' "
                "WHERE measurement_definition_id = ?",
                (LINKED_ID,),
            )
        elif invalid_case == "decimal_places":
            conn.execute(
                "UPDATE measurement_definitions SET decimal_places = 3 "
                "WHERE measurement_definition_id = ?",
                (LINKED_ID,),
            )
        elif invalid_case == "generation_start":
            conn.execute(
                "UPDATE measurement_definitions SET generation_start_date = '2026-02-05' "
                "WHERE measurement_definition_id = ?",
                (LINKED_ID,),
            )
        elif invalid_case == "source_generation_start":
            conn.execute(
                "UPDATE measurement_definitions SET generation_start_date = '2026-02-05' "
                "WHERE measurement_definition_id = ?",
                (SOURCE_ID,),
            )
        elif invalid_case == "inactive_source":
            conn.execute(
                "UPDATE measurement_definitions SET is_active = 0 "
                "WHERE measurement_definition_id = ?",
                (SOURCE_ID,),
            )
        elif invalid_case == "inactive_linked":
            conn.execute(
                "UPDATE measurement_definitions SET is_active = 0 "
                "WHERE measurement_definition_id = ?",
                (LINKED_ID,),
            )
        elif invalid_case == "inactive_staff":
            staff.add_staff("無効担当", is_active=False)
        elif invalid_case == "history_order":
            repository.append_measurement_definition_link(
                MeasurementDefinitionLinkRecord(
                    LINKED_ID,
                    date(2026, 2, 1),
                    None,
                    TEST_STAFF_ID,
                    "連動試験担当",
                    None,
                    RECORDED_AT,
                )
            )
        elif invalid_case == "direct_reassignment":
            repository.append_measurement_definition_link(
                MeasurementDefinitionLinkRecord(
                    LINKED_ID,
                    date(2026, 2, 1),
                    "definition-link-other",
                    TEST_STAFF_ID,
                    "連動試験担当",
                    None,
                    RECORDED_AT,
                )
            )
        elif invalid_case in {"source_is_linked", "linked_is_source"}:
            repository.append_measurement_definition_link(
                MeasurementDefinitionLinkRecord(
                    SOURCE_ID if invalid_case == "source_is_linked" else "definition-link-other",
                    date(2026, 2, 1),
                    "definition-link-other" if invalid_case == "source_is_linked" else LINKED_ID,
                    TEST_STAFF_ID,
                    "連動試験担当",
                    None,
                    RECORDED_AT,
                )
            )
        elif invalid_case == "no_assignments":
            conn.execute(
                "DELETE FROM meter_assignments WHERE measurement_definition_id = ?",
                (LINKED_ID,),
            )
        elif invalid_case == "no_assignments_both":
            conn.execute(
                "DELETE FROM meter_assignments WHERE measurement_definition_id IN (?, ?)",
                (SOURCE_ID, LINKED_ID),
            )

    service, _ = _service(conn, repository, staff)
    source_id = LINKED_ID if invalid_case == "same_definition" else SOURCE_ID
    change = MeasurementDefinitionLinkChange(
        LINKED_ID,
        source_id,
        date(2026, 2, 5) if invalid_case == "direct_reassignment" else date(2026, 2, 1),
        "missing-staff" if invalid_case == "missing_staff" else TEST_STAFF_ID,
        " " if invalid_case == "blank_reason" else None,
    )
    before = _database_state(conn)
    with pytest.raises(ValidationError, match=message):
        service.preview(change)
    assert _database_state(conn) == before


@pytest.mark.parametrize("staff_id", [None, "", "   "])
def test_source_candidates_without_staff_skip_generation_and_transaction(
    file_database_repository: tuple,
    monkeypatch: pytest.MonkeyPatch,
    staff_id: str | None,
) -> None:
    conn, repository = file_database_repository
    staff = TestStaffRepository()
    with transaction(conn):
        _create_definitions(repository)
        inactive_id = "definition-link-source-inactive"
        weekly_id = "definition-link-source-weekly"
        _create_additional_definition(repository, inactive_id)
        _create_additional_definition(repository, weekly_id, cycle=ReadingCycle.WEEKLY)
        conn.execute(
            "UPDATE measurement_definitions SET is_active = 0 WHERE measurement_definition_id = ?",
            (inactive_id,),
        )
    service, _ = _service(conn, repository, staff)
    monkeypatch.setattr(
        service,
        "_transaction_factory",
        lambda: pytest.fail("候補がない場合はトランザクションを開始しない"),
    )

    candidates = service.list_source_candidates(LINKED_ID, BUSINESS_DATE, staff_id)

    by_id = {item.definition.measurement_definition_id: item for item in candidates}
    assert by_id[LINKED_ID].excluded_reason == "同じ定義です"
    assert by_id[SOURCE_ID].excluded_reason == "担当者を選択してください"
    assert by_id[inactive_id].excluded_reason == "無効です"
    assert by_id[weekly_id].excluded_reason == "日次定義ではありません"


def test_source_candidates_generate_once_and_preserve_candidate_order(
    file_database_repository: tuple,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn, repository = file_database_repository
    staff = TestStaffRepository()
    staff.add_staff("連動試験担当")
    extra_id = "definition-link-source-extra"
    with transaction(conn):
        _create_definitions(repository)
        _create_additional_definition(repository, extra_id)
    service, _ = _service(conn, repository, staff)
    generated: list[date] = []
    monkeypatch.setattr(service, "_ensure_generated_through", generated.append)
    before = _database_state(conn)

    candidates = service.list_source_candidates(LINKED_ID, BUSINESS_DATE, f" {TEST_STAFF_ID} ")

    by_id = {item.definition.measurement_definition_id: item for item in candidates}
    assert generated == [BUSINESS_DATE]
    assert by_id[SOURCE_ID].excluded_reason is None
    assert by_id[extra_id].excluded_reason is None
    assert [item.definition.measurement_definition_id for item in candidates] == [
        item.measurement_definition_id
        for item in repository.list_measurement_definitions(show_inactive=True)
    ]
    assert _database_state(conn) == before


def test_source_candidate_domain_error_does_not_skip_other_definitions(
    file_database_repository: tuple,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn, repository = file_database_repository
    staff = TestStaffRepository()
    staff.add_staff("連動試験担当")
    bad_id = "definition-link-source-bad"
    with transaction(conn):
        _create_definitions(repository)
        _create_additional_definition(repository, bad_id)
        conn.execute(
            "UPDATE measurement_definitions SET category = 'gas' "
            "WHERE measurement_definition_id = ?",
            (bad_id,),
        )
    service, _ = _service(conn, repository, staff)
    generated: list[date] = []
    monkeypatch.setattr(service, "_ensure_generated_through", generated.append)
    before = _database_state(conn)

    candidates = service.list_source_candidates(LINKED_ID, BUSINESS_DATE, TEST_STAFF_ID)

    by_id = {item.definition.measurement_definition_id: item for item in candidates}
    assert generated == [BUSINESS_DATE]
    assert by_id[SOURCE_ID].excluded_reason is None
    assert by_id[bad_id].excluded_reason == (
        "主定義と連動定義の場所・カテゴリ・値形式・計算条件が一致しません。"
    )
    assert _database_state(conn) == before


def test_source_candidate_generation_failure_rolls_back_and_reports_domain_message(
    file_database_repository: tuple,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn, repository = file_database_repository
    staff = TestStaffRepository()
    staff.add_staff("連動試験担当")
    with transaction(conn):
        _create_definitions(repository)
    service, _ = _service(conn, repository, staff)
    before = _database_state(conn)

    def fail_generation(business_date: date) -> None:
        _create_plan(repository, "generated-before-failure", SOURCE_ID, business_date)
        raise DomainError("予定枠の補完に失敗しました")

    monkeypatch.setattr(service, "_ensure_generated_through", fail_generation)

    candidates = service.list_source_candidates(LINKED_ID, BUSINESS_DATE, TEST_STAFF_ID)

    by_id = {item.definition.measurement_definition_id: item for item in candidates}
    assert by_id[SOURCE_ID].excluded_reason == "予定枠の補完に失敗しました"
    assert _database_state(conn) == before


def test_source_candidate_reports_mismatching_existing_results_without_changes(
    file_database_repository: tuple,
) -> None:
    conn, repository = file_database_repository
    staff = TestStaffRepository()
    staff.add_staff("連動試験担当")
    with transaction(conn):
        _create_definitions(repository)
        _create_plan(repository, "source-result-plan", SOURCE_ID)
        _create_plan(repository, "linked-result-plan", LINKED_ID)
    service, writer = _service(conn, repository, staff)
    for planned_id, value in (("source-result-plan", "100"), ("linked-result-plan", "101")):
        writer.save_manual_reading(
            ManualReadingInput(
                planned_id,
                ResultStatus.MEASURED,
                RECORDED_AT,
                Decimal(value),
                None,
            ),
            staff_id=TEST_STAFF_ID,
        )
    before = _database_state(conn)

    candidates = service.list_source_candidates(LINKED_ID, BUSINESS_DATE, TEST_STAFF_ID)

    source_candidate = next(
        item for item in candidates if item.definition.measurement_definition_id == SOURCE_ID
    )
    assert source_candidate.excluded_reason is not None
    assert "主定義と連動定義の既存結果が一致しません" in source_candidate.excluded_reason
    assert service.list_history(LINKED_ID) == []
    assert _database_state(conn) == before


@pytest.mark.parametrize("mismatch", ["meter", "rollover", "effective_to"])
def test_link_configuration_requires_matching_assignment_at_boundary(
    file_database_repository: tuple,
    mismatch: str,
) -> None:
    conn, repository = file_database_repository
    staff = TestStaffRepository()
    staff.add_staff("連動試験担当")
    with transaction(conn):
        _create_definitions(repository)
        if mismatch == "meter":
            repository.create_meter_master(
                MeterMasterCreateRequest(
                    meter_id="definition-link-other-meter",
                    location_id="link-location",
                    location_name="連動試験場所",
                    meter_name="別計器",
                    category=Category.WATER,
                )
            )
            conn.execute(
                "UPDATE meter_assignments SET meter_id = ? WHERE measurement_definition_id = ?",
                ("definition-link-other-meter", LINKED_ID),
            )
        elif mismatch == "rollover":
            conn.execute(
                "UPDATE meter_assignments SET rollover_value = '999' "
                "WHERE measurement_definition_id = ?",
                (LINKED_ID,),
            )
        else:
            conn.execute(
                "UPDATE meter_assignments SET effective_to = '2026-03-01 15:00:00' "
                "WHERE measurement_definition_id = ?",
                (LINKED_ID,),
            )

    service, _ = _service(conn, repository, staff)
    before = _database_state(conn)
    with pytest.raises(ValidationError, match="連動開始時点"):
        service.preview(
            MeasurementDefinitionLinkChange(LINKED_ID, SOURCE_ID, date(2026, 2, 1), TEST_STAFF_ID)
        )
    assert _database_state(conn) == before


@pytest.mark.parametrize(
    "source_cycle",
    [ReadingCycle.DAILY_1X, ReadingCycle.DAILY_2X, ReadingCycle.DAILY_3X],
)
@pytest.mark.parametrize(
    "linked_cycle",
    [
        ReadingCycle.DAILY_1X,
        ReadingCycle.WEEKLY,
        ReadingCycle.MONTHLY,
        ReadingCycle.EVERY_TWO_MONTHS,
    ],
)
def test_link_configuration_accepts_supported_cycle_pairs_when_slots_are_contained(
    file_database_repository: tuple,
    source_cycle: ReadingCycle,
    linked_cycle: ReadingCycle,
) -> None:
    conn, repository = file_database_repository
    staff = TestStaffRepository()
    staff.add_staff("連動試験担当")
    session = (
        ReadingSession.SESSION_0600
        if source_cycle is ReadingCycle.DAILY_3X
        else ReadingSession.SESSION_0800
    )
    with transaction(conn):
        _create_definitions(repository)
        conn.execute(
            "UPDATE measurement_definitions SET reading_cycle = ? "
            "WHERE measurement_definition_id = ?",
            (source_cycle.value, SOURCE_ID),
        )
        conn.execute(
            "UPDATE measurement_definitions SET reading_cycle = ? "
            "WHERE measurement_definition_id = ?",
            (linked_cycle.value, LINKED_ID),
        )
    if linked_cycle is ReadingCycle.DAILY_1X:
        linked_schedule = DailySchedule((ScheduleItem(session),))
    elif linked_cycle is ReadingCycle.WEEKLY:
        linked_schedule = WeeklySchedule(0, session)
    elif linked_cycle is ReadingCycle.MONTHLY:
        linked_schedule = MonthlySchedule(
            MonthlyScheduleSelectorType.DAY_OF_MONTH,
            day_of_month=1,
            reading_session=session,
        )
    else:
        linked_schedule = EveryTwoMonthsSchedule(
            MonthlyScheduleSelectorType.DAY_OF_MONTH,
            MonthParity.ODD,
            day_of_month=1,
            reading_session=session,
        )
    definition_schedules = MeasurementDefinitionScheduleService(
        repository,
        schedule_defaults_repository=repository,
        recomposition_repository=repository,
        transaction_factory=partial(transaction, conn),
        current_business_date_provider=lambda: BUSINESS_DATE,
        clock=lambda: RECORDED_AT,
    )
    definition_schedules.save_schedule(
        LINKED_ID,
        linked_cycle,
        linked_schedule,
        effective_from_date=BUSINESS_DATE,
    )

    service, _ = _service(conn, repository, staff)
    preview = service.preview(
        MeasurementDefinitionLinkChange(LINKED_ID, SOURCE_ID, BUSINESS_DATE, TEST_STAFF_ID)
    )
    assert preview.can_apply


def test_link_configuration_allows_different_initial_assignment_start_and_terms(
    file_database_repository: tuple,
) -> None:
    conn, repository = file_database_repository
    staff = TestStaffRepository()
    staff.add_staff("連動試験担当")
    with transaction(conn):
        _create_definitions(repository)
        conn.execute(
            "UPDATE meter_assignments SET effective_from = '2026-01-30 15:00:00', "
            "multiplier = '2', initial_reading = '100' "
            "WHERE measurement_definition_id = ?",
            (SOURCE_ID,),
        )
        conn.execute(
            "UPDATE meter_assignments SET multiplier = '3', initial_reading = '200' "
            "WHERE measurement_definition_id = ?",
            (LINKED_ID,),
        )
        conn.execute(
            "UPDATE measurement_definitions SET unit = 'L' WHERE measurement_definition_id = ?",
            (LINKED_ID,),
        )

    service, _ = _service(conn, repository, staff)
    preview = service.preview(
        MeasurementDefinitionLinkChange(LINKED_ID, SOURCE_ID, date(2026, 2, 1), TEST_STAFF_ID)
    )
    assert preview.can_apply


def test_link_assignment_boundary_accounts_for_negative_schedule_day_offset(
    file_database_repository: tuple,
) -> None:
    conn, repository = file_database_repository
    staff = TestStaffRepository()
    staff.add_staff("連動試験担当")
    source_schedule = DailySchedule((ScheduleItem(ReadingSession.SESSION_0800, day_offset=-1),))
    linked_schedule = MonthlySchedule(
        MonthlyScheduleSelectorType.DAY_OF_MONTH,
        day_of_month=1,
        reading_session=ReadingSession.SESSION_0800,
        day_offset=-1,
    )
    with transaction(conn):
        _create_definitions(repository)
        repository.upsert_measurement_definition_schedule(
            SOURCE_ID,
            serialize_schedule(source_schedule),
            effective_from_date=date(2026, 2, 1),
            created_at=RECORDED_AT,
        )
        repository.upsert_measurement_definition_schedule(
            LINKED_ID,
            serialize_schedule(linked_schedule),
            effective_from_date=date(2026, 2, 1),
            created_at=RECORDED_AT,
        )
        conn.execute(
            "UPDATE meter_assignments SET effective_from = '2026-01-31 15:00:00' "
            "WHERE measurement_definition_id = ?",
            (SOURCE_ID,),
        )
        conn.execute(
            "UPDATE meter_assignments SET effective_from = '2026-01-30 15:00:00' "
            "WHERE measurement_definition_id = ?",
            (LINKED_ID,),
        )

    service, _ = _service(conn, repository, staff)
    change = MeasurementDefinitionLinkChange(LINKED_ID, SOURCE_ID, date(2026, 2, 1), TEST_STAFF_ID)
    before = _database_state(conn)
    with pytest.raises(ValidationError, match="連動開始時点"):
        service.preview(change)
    assert _database_state(conn) == before

    conn.execute(
        "UPDATE meter_assignments SET effective_from = '2026-01-30 15:00:00' "
        "WHERE measurement_definition_id = ?",
        (SOURCE_ID,),
    )
    assert service.preview(change).can_apply


def test_link_configuration_rejects_mismatching_future_assignment(
    file_database_repository: tuple,
) -> None:
    conn, repository = file_database_repository
    staff = TestStaffRepository()
    staff.add_staff("連動試験担当")
    with transaction(conn):
        _create_definitions(repository)
        conn.execute(
            "UPDATE meter_assignments SET effective_to = '2026-03-01 15:00:00' "
            "WHERE measurement_definition_id = ?",
            (SOURCE_ID,),
        )
        conn.execute(
            "UPDATE meter_assignments SET effective_to = '2026-03-01 15:00:00' "
            "WHERE measurement_definition_id = ?",
            (LINKED_ID,),
        )
        conn.execute(
            "INSERT INTO meter_assignments "
            "(measurement_definition_id, meter_id, effective_from, multiplier, rollover_value) "
            "VALUES (?, ?, '2026-03-01 15:00:00', '1', '100')",
            (SOURCE_ID, METER_ID),
        )

    service, _ = _service(conn, repository, staff)
    before = _database_state(conn)
    with pytest.raises(ValidationError, match="交換後割当"):
        service.preview(
            MeasurementDefinitionLinkChange(LINKED_ID, SOURCE_ID, date(2026, 2, 1), TEST_STAFF_ID)
        )
    assert _database_state(conn) == before


def test_link_configuration_rejects_mismatching_replacement_boundary_readings(
    file_database_repository: tuple,
) -> None:
    conn, repository = file_database_repository
    staff = TestStaffRepository()
    staff.add_staff("連動試験担当")
    replaced_at_text = "2026-03-01 15:00:00"
    with transaction(conn):
        _create_definitions(repository)
        repository.create_meter_master(
            MeterMasterCreateRequest(
                meter_id="definition-link-new-meter",
                location_id="link-location",
                location_name="連動試験場所",
                meter_name="交換後メーター",
                category=Category.WATER,
            )
        )
        conn.execute(
            "INSERT INTO replacement_events "
            "(replacement_event_id, location_id, old_meter_id, new_meter_id, replaced_at, "
            "old_final_reading, new_initial_reading, client_updated_at, updated_by) "
            "VALUES ('link-boundary', 'link-location', ?, ?, ?, '20', '1', ?, '連動試験担当')",
            (
                METER_ID,
                "definition-link-new-meter",
                replaced_at_text,
                replaced_at_text,
            ),
        )
        for definition_id in (SOURCE_ID, LINKED_ID):
            old_assignment = repository.list_meter_assignments(definition_id)[0]
            conn.execute(
                "UPDATE meter_assignments SET effective_to = ? "
                "WHERE measurement_definition_id = ? AND meter_id = ?",
                (replaced_at_text, definition_id, METER_ID),
            )
            conn.execute(
                "INSERT INTO meter_assignments "
                "(measurement_definition_id, meter_id, effective_from, multiplier) "
                "VALUES (?, 'definition-link-new-meter', ?, '1')",
                (definition_id, replaced_at_text),
            )
            conn.execute(
                "INSERT INTO replacement_boundaries "
                "(replacement_event_id, measurement_definition_id, location_id, business_date, "
                "old_meter_id, new_meter_id, replaced_at, old_assignment_effective_from, "
                "new_assignment_effective_from, old_final_reading, new_initial_reading, "
                "created_at, updated_at) VALUES (?, ?, 'link-location', '2026-03-02', ?, ?, ?, "
                "?, ?, ?, '1', ?, ?)",
                (
                    "link-boundary",
                    definition_id,
                    METER_ID,
                    "definition-link-new-meter",
                    replaced_at_text,
                    old_assignment.effective_from.strftime("%Y-%m-%d %H:%M:%S"),
                    replaced_at_text,
                    "20" if definition_id == SOURCE_ID else "21",
                    replaced_at_text,
                    replaced_at_text,
                ),
            )

    service, _ = _service(conn, repository, staff)
    before = _database_state(conn)
    with pytest.raises(ValidationError, match="交換境界"):
        service.preview(
            MeasurementDefinitionLinkChange(LINKED_ID, SOURCE_ID, date(2026, 2, 1), TEST_STAFF_ID)
        )
    assert _database_state(conn) == before


def test_retroactive_backfill_recalculates_both_replacement_boundaries(
    file_database_repository: tuple,
) -> None:
    conn, repository = file_database_repository
    staff = TestStaffRepository()
    staff.add_staff("連動試験担当")
    replaced_at_text = "2026-03-01 15:00:00"
    with transaction(conn):
        _create_definitions(repository)
        repository.create_meter_master(
            MeterMasterCreateRequest(
                meter_id="definition-link-boundary-meter",
                location_id="link-location",
                location_name="連動試験場所",
                meter_name="交換後メーター",
                category=Category.WATER,
            )
        )
        conn.execute(
            "UPDATE meter_assignments SET rollover_value = '1000' "
            "WHERE measurement_definition_id IN (?, ?)",
            (SOURCE_ID, LINKED_ID),
        )
        conn.execute(
            "INSERT INTO replacement_events "
            "(replacement_event_id, location_id, old_meter_id, new_meter_id, replaced_at, "
            "old_final_reading, new_initial_reading, client_updated_at, updated_by) "
            "VALUES ('retro-boundary', 'link-location', ?, ?, ?, '120', '5', ?, '担当')",
            (
                METER_ID,
                "definition-link-boundary-meter",
                replaced_at_text,
                replaced_at_text,
            ),
        )
        for definition_id in (SOURCE_ID, LINKED_ID):
            old_assignment = repository.list_meter_assignments(definition_id)[0]
            conn.execute(
                "UPDATE meter_assignments SET effective_to = ? "
                "WHERE measurement_definition_id = ? AND meter_id = ?",
                (replaced_at_text, definition_id, METER_ID),
            )
            conn.execute(
                "INSERT INTO meter_assignments "
                "(measurement_definition_id, meter_id, effective_from, multiplier, "
                "rollover_value, initial_reading) "
                "VALUES (?, 'definition-link-boundary-meter', ?, '1', '1000', '5')",
                (definition_id, replaced_at_text),
            )
            conn.execute(
                "INSERT INTO replacement_boundaries "
                "(replacement_event_id, measurement_definition_id, location_id, business_date, "
                "old_meter_id, new_meter_id, replaced_at, old_assignment_effective_from, "
                "new_assignment_effective_from, old_final_reading, new_initial_reading, "
                "created_at, updated_at) VALUES ('retro-boundary', ?, 'link-location', "
                "'2026-03-02', ?, 'definition-link-boundary-meter', ?, ?, ?, '120', '5', ?, ?)",
                (
                    definition_id,
                    METER_ID,
                    replaced_at_text,
                    old_assignment.effective_from.strftime("%Y-%m-%d %H:%M:%S"),
                    replaced_at_text,
                    replaced_at_text,
                    replaced_at_text,
                ),
            )
        _create_plan(repository, "source-first-plan", SOURCE_ID, date(2026, 2, 3))
        _create_plan(repository, "linked-first-plan", LINKED_ID, date(2026, 2, 3))
        _create_plan(repository, "source-latest-plan", SOURCE_ID, BUSINESS_DATE)
        _create_plan(repository, "linked-latest-plan", LINKED_ID, BUSINESS_DATE)

    service, writer = _service(conn, repository, staff)
    for plan_id, value in (
        ("source-first-plan", "80"),
        ("source-latest-plan", "100"),
    ):
        writer.save_manual_reading(
            ManualReadingInput(plan_id, ResultStatus.MEASURED, RECORDED_AT, Decimal(value), None),
            staff_id=TEST_STAFF_ID,
        )
    change = MeasurementDefinitionLinkChange(LINKED_ID, SOURCE_ID, date(2026, 2, 1), TEST_STAFF_ID)
    preview = service.preview(change)
    assert preview.can_apply, preview.issues
    service.configure(change, expected_preview=preview)

    assert conn.execute(
        "SELECT measurement_definition_id, previous_measured_reading, old_meter_usage_delta "
        "FROM replacement_boundaries ORDER BY measurement_definition_id"
    ).fetchall() == [(LINKED_ID, "100", "20"), (SOURCE_ID, "100", "20")]


def test_matching_backfill_results_preserve_the_linked_audit_and_signature(
    file_database_repository: tuple,
) -> None:
    conn, repository = file_database_repository
    staff = TestStaffRepository()
    staff.add_staff("連動試験担当")
    with transaction(conn):
        _create_definitions(repository)
        _create_plan(repository, "source-plan", SOURCE_ID)
        _create_plan(repository, "linked-plan", LINKED_ID)
    service, writer = _service(conn, repository, staff)
    writer.save_manual_reading(
        ManualReadingInput(
            "source-plan", ResultStatus.MEASURED, RECORDED_AT, Decimal("88.25"), None
        ),
        staff_id=TEST_STAFF_ID,
    )
    linked_time = RECORDED_AT - timedelta(hours=5)
    writer.save_manual_reading(
        ManualReadingInput(
            "linked-plan", ResultStatus.MEASURED, linked_time, Decimal("88.25"), None
        ),
        staff_id=TEST_STAFF_ID,
    )
    before = conn.execute(
        "SELECT result_status, raw_reading, recorded_at, client_updated_at, device_id, updated_by, "
        "result_source, signature FROM reading_transactions "
        "WHERE planned_reading_id = 'linked-plan'"
    ).fetchone()
    change = MeasurementDefinitionLinkChange(LINKED_ID, SOURCE_ID, date(2026, 2, 1), TEST_STAFF_ID)

    preview = service.preview(change)
    assert preview.can_apply
    assert [action.action for action in preview.actions] == ["mark_linked_source"]
    service.configure(change, expected_preview=preview)

    after = conn.execute(
        "SELECT result_status, raw_reading, recorded_at, client_updated_at, device_id, updated_by, "
        "result_source, signature, linked_source_planned_reading_id "
        "FROM reading_transactions WHERE planned_reading_id = 'linked-plan'"
    ).fetchone()
    assert after[:8] == before
    assert after[8] == "source-plan"


@pytest.mark.parametrize(
    ("input_plan", "revived_plan"),
    [("source-plan", "linked-plan"), ("linked-plan", "source-plan")],
)
def test_backfill_revives_auto_closed_linked_and_source_slots(
    file_database_repository: tuple,
    input_plan: str,
    revived_plan: str,
) -> None:
    conn, repository = file_database_repository
    staff = TestStaffRepository()
    staff.add_staff("連動試験担当")
    with transaction(conn):
        _create_definitions(repository)
        _create_plan(repository, "source-plan", SOURCE_ID)
        _create_plan(repository, "linked-plan", LINKED_ID)
        if input_plan == "linked-plan":
            repository.append_measurement_definition_link(
                MeasurementDefinitionLinkRecord(
                    LINKED_ID,
                    date(2026, 2, 1),
                    None,
                    TEST_STAFF_ID,
                    "連動試験担当",
                    None,
                    RECORDED_AT,
                )
            )
    service, writer = _service(conn, repository, staff)
    writer.save_manual_reading(
        ManualReadingInput(
            input_plan,
            ResultStatus.MEASURED,
            RECORDED_AT,
            Decimal("123") if input_plan == "source-plan" else Decimal("88"),
            None,
        ),
        staff_id=TEST_STAFF_ID,
    )
    conn.execute(
        "UPDATE planned_readings SET task_state = 'auto_closed', close_reason = 'cutoff_elapsed' "
        "WHERE planned_reading_id = ?",
        (revived_plan,),
    )
    change = MeasurementDefinitionLinkChange(LINKED_ID, SOURCE_ID, date(2026, 2, 2), TEST_STAFF_ID)
    preview = service.preview(change)
    service.configure(change, expected_preview=preview)
    assert conn.execute(
        "SELECT task_state FROM planned_readings WHERE planned_reading_id = ?",
        (revived_plan,),
    ).fetchone() == ("completed",)
    if input_plan == "linked-plan":
        assert conn.execute(
            "SELECT raw_reading, linked_source_planned_reading_id FROM reading_transactions "
            "WHERE planned_reading_id = 'linked-plan'"
        ).fetchone() == ("88", "source-plan")


def test_backfill_rejects_superseded_source_slot_and_leaves_database_unchanged(
    file_database_repository: tuple,
) -> None:
    conn, repository = file_database_repository
    staff = TestStaffRepository()
    staff.add_staff("連動試験担当")
    with transaction(conn):
        _create_definitions(repository)
        _create_plan(repository, "source-plan", SOURCE_ID)
        _create_plan(repository, "linked-plan", LINKED_ID)
    service, writer = _service(conn, repository, staff)
    writer.save_manual_reading(
        ManualReadingInput("source-plan", ResultStatus.MEASURED, RECORDED_AT, Decimal("123"), None),
        staff_id=TEST_STAFF_ID,
    )
    conn.execute(
        "UPDATE planned_readings SET task_state = 'superseded' "
        "WHERE planned_reading_id = 'source-plan'"
    )
    before = _database_state(conn)
    with pytest.raises(ValidationError, match="連動元の予定枠がありません"):
        service.preview(
            MeasurementDefinitionLinkChange(LINKED_ID, SOURCE_ID, date(2026, 2, 1), TEST_STAFF_ID)
        )
    assert _database_state(conn) == before


def test_backfill_recalculates_each_definition_own_successor_chain(
    file_database_repository: tuple,
) -> None:
    conn, repository = file_database_repository
    staff = TestStaffRepository()
    staff.add_staff("連動試験担当")
    next_date = date(2026, 2, 5)
    with transaction(conn):
        _create_definitions(repository)
        _create_plan(repository, "source-plan", SOURCE_ID)
        _create_plan(repository, "linked-plan", LINKED_ID)
        _create_plan(repository, "source-next-plan", SOURCE_ID, next_date)
        _create_plan(repository, "linked-next-plan", LINKED_ID, next_date)
    service, writer = _service(conn, repository, staff)
    writer.save_manual_reading(
        ManualReadingInput("source-plan", ResultStatus.MEASURED, RECORDED_AT, Decimal("100"), None),
        staff_id=TEST_STAFF_ID,
    )
    writer.save_manual_reading(
        ManualReadingInput(
            "source-next-plan", ResultStatus.MEASURED, RECORDED_AT, Decimal("110"), None
        ),
        staff_id=TEST_STAFF_ID,
    )
    writer.save_manual_reading(
        ManualReadingInput(
            "linked-next-plan", ResultStatus.MEASURED, RECORDED_AT, Decimal("110"), None
        ),
        staff_id=TEST_STAFF_ID,
    )
    change = MeasurementDefinitionLinkChange(LINKED_ID, SOURCE_ID, date(2026, 2, 1), TEST_STAFF_ID)
    preview = service.preview(change)
    assert preview.can_apply, preview.issues
    service.configure(change, expected_preview=preview)

    assert conn.execute(
        "SELECT last_reading, usage_delta FROM reading_transactions "
        "WHERE planned_reading_id = 'source-next-plan'"
    ).fetchone() == ("100", "10")
    assert conn.execute(
        "SELECT last_reading, usage_delta, linked_source_planned_reading_id "
        "FROM reading_transactions WHERE planned_reading_id = 'linked-next-plan'"
    ).fetchone() == ("100", "10", "source-next-plan")
    assert conn.execute(
        "SELECT raw_reading, linked_source_planned_reading_id FROM reading_transactions "
        "WHERE planned_reading_id = 'linked-plan'"
    ).fetchone() == ("100", "source-plan")


@pytest.mark.parametrize("operation", ["source_change", "linked_reset"])
@pytest.mark.parametrize("linked_active", [True, False])
def test_definition_schedule_changes_cannot_break_link_containment(
    file_database_repository: tuple,
    operation: str,
    linked_active: bool,
) -> None:
    conn, repository = file_database_repository
    staff = TestStaffRepository()
    staff.add_staff("連動試験担当")
    source_schedule = DailySchedule((ScheduleItem(ReadingSession.SESSION_1400),))
    linked_schedule = MonthlySchedule(
        MonthlyScheduleSelectorType.DAY_OF_MONTH,
        day_of_month=1,
        reading_session=ReadingSession.SESSION_1400,
    )
    with transaction(conn):
        _create_definitions(repository)
    no_validation_definitions = MeasurementDefinitionScheduleService(
        repository,
        schedule_defaults_repository=repository,
        recomposition_repository=repository,
        transaction_factory=partial(transaction, conn),
        current_business_date_provider=lambda: BUSINESS_DATE,
        clock=lambda: RECORDED_AT,
    )
    no_validation_definitions.save_schedule(
        SOURCE_ID,
        ReadingCycle.DAILY_1X,
        source_schedule,
        effective_from_date=BUSINESS_DATE,
    )
    no_validation_definitions.save_schedule(
        LINKED_ID,
        ReadingCycle.MONTHLY,
        linked_schedule,
        effective_from_date=BUSINESS_DATE,
    )
    repository.append_measurement_definition_link(
        MeasurementDefinitionLinkRecord(
            LINKED_ID,
            BUSINESS_DATE,
            SOURCE_ID,
            TEST_STAFF_ID,
            "連動試験担当",
            None,
            RECORDED_AT,
        )
    )
    link_service, _ = _service(conn, repository, staff)
    if not linked_active:
        MeasurementDefinitionService(
            repository,
            repository,
            repository,
            reading_route_repository=repository,
            transaction_factory=partial(transaction, conn),
            measurement_definition_link_service=link_service,
        ).deactivate_measurement_definition(LINKED_ID)
    definition_schedules, _ = _schedule_services(conn, repository, link_service)
    before = _database_state(conn)

    with pytest.raises(ValidationError, match="包含"):
        if operation == "source_change":
            definition_schedules.save_schedule(
                SOURCE_ID,
                ReadingCycle.DAILY_1X,
                DailySchedule((ScheduleItem(ReadingSession.SESSION_0800),)),
                effective_from_date=date(2026, 2, 5),
            )
        else:
            definition_schedules.reset_to_default(
                LINKED_ID,
                ReadingCycle.MONTHLY,
                effective_from_date=date(2026, 2, 5),
            )
    assert _database_state(conn) == before


def test_schedule_changes_preserve_containment_and_cycle_default_change_is_allowed(
    file_database_repository: tuple,
) -> None:
    conn, repository = file_database_repository
    staff = TestStaffRepository()
    staff.add_staff("連動試験担当")
    with transaction(conn):
        _create_definitions(repository)
        repository.append_measurement_definition_link(
            MeasurementDefinitionLinkRecord(
                LINKED_ID,
                date(2026, 2, 1),
                SOURCE_ID,
                TEST_STAFF_ID,
                "連動試験担当",
                None,
                RECORDED_AT,
            )
        )
    link_service, _ = _service(conn, repository, staff)
    definition_schedules, cycle_schedules = _schedule_services(conn, repository, link_service)
    definition_schedules.save_schedule(
        SOURCE_ID,
        ReadingCycle.DAILY_1X,
        DailySchedule((ScheduleItem(ReadingSession.SESSION_0800),)),
        effective_from_date=date(2026, 2, 5),
    )
    cycle_schedules.save_schedule(
        ReadingCycle.DAILY_1X,
        DailySchedule((ScheduleItem(ReadingSession.SESSION_0800),)),
        effective_from_date=date(2026, 2, 6),
    )
    assert repository.list_measurement_definition_schedule_history(SOURCE_ID)[
        -1
    ].effective_from_date == date(2026, 2, 5)
    assert repository.list_reading_cycle_schedule_defaults(ReadingCycle.DAILY_1X)[
        -1
    ].effective_from_date == date(2026, 2, 6)


def test_linked_definition_reactivation_rechecks_pair_and_unlink_allows_later_attribute_change(
    file_database_repository: tuple,
) -> None:
    conn, repository = file_database_repository
    staff = TestStaffRepository()
    staff.add_staff("連動試験担当")
    with transaction(conn):
        _create_definitions(repository)
        repository.append_measurement_definition_link(
            MeasurementDefinitionLinkRecord(
                LINKED_ID,
                date(2026, 2, 1),
                SOURCE_ID,
                TEST_STAFF_ID,
                "連動試験担当",
                None,
                RECORDED_AT,
            )
        )
    link_service, writer = _service(conn, repository, staff)
    definitions = MeasurementDefinitionService(
        repository,
        repository,
        repository,
        reading_route_repository=repository,
        transaction_factory=partial(transaction, conn),
        measurement_definition_link_service=link_service,
    )
    definitions.deactivate_measurement_definition(LINKED_ID)
    conn.execute(
        "UPDATE measurement_definitions SET category = 'gas' WHERE measurement_definition_id = ?",
        (LINKED_ID,),
    )
    before = _database_state(conn)
    with pytest.raises(ValidationError, match="カテゴリ"):
        definitions.activate_measurement_definition(LINKED_ID)
    assert _database_state(conn) == before

    conn.execute(
        "UPDATE measurement_definitions SET category = 'water' WHERE measurement_definition_id = ?",
        (LINKED_ID,),
    )
    definitions.activate_measurement_definition(LINKED_ID)
    repository.append_measurement_definition_link(
        MeasurementDefinitionLinkRecord(
            LINKED_ID,
            date(2026, 2, 5),
            None,
            TEST_STAFF_ID,
            "連動試験担当",
            None,
            RECORDED_AT,
        )
    )
    later_link_service = MeasurementDefinitionLinkService(
        repository,
        writer,
        staff_repository=staff,
        transaction_factory=partial(transaction, conn),
        current_business_date_provider=lambda: date(2026, 2, 6),
        timezone_provider=lambda: ZoneInfo("Asia/Tokyo"),
        ensure_generated_through=lambda _date: None,
        clock=lambda: RECORDED_AT,
    )
    definitions = MeasurementDefinitionService(
        repository,
        repository,
        repository,
        reading_route_repository=repository,
        transaction_factory=partial(transaction, conn),
        measurement_definition_link_service=later_link_service,
    )
    definitions.update_measurement_definition(
        LINKED_ID,
        MeasurementDefinitionUpdateRequest(
            display_name="請求用",
            category=Category.GAS,
            unit="m3",
            decimal_places=2,
            warning_threshold=None,
            purpose=Purpose.BILLING,
        ),
    )
    definitions.deactivate_measurement_definition(SOURCE_ID)
    source_definition = repository.get_measurement_definition(SOURCE_ID)
    assert source_definition is not None and not source_definition.is_active
    assert check_business_integrity(conn, business_timezone=ZoneInfo("Asia/Tokyo")) == []


def test_replacement_registration_and_correction_require_group_readings_to_match(
    file_database_repository: tuple,
) -> None:
    conn, repository = file_database_repository
    staff = TestStaffRepository()
    staff.add_staff("連動試験担当")
    with transaction(conn):
        _create_definitions(repository)
        repository.create_meter_master(
            MeterMasterCreateRequest(
                meter_id="definition-link-replacement-meter",
                location_id="link-location",
                location_name="連動試験場所",
                meter_name="交換後メーター",
                category=Category.WATER,
            )
        )
        repository.append_measurement_definition_link(
            MeasurementDefinitionLinkRecord(
                LINKED_ID,
                date(2026, 2, 1),
                SOURCE_ID,
                TEST_STAFF_ID,
                "連動試験担当",
                None,
                RECORDED_AT,
            )
        )
    link_service, writer = _service(conn, repository, staff)
    meter_service = MeterMasterService(
        repository,
        transaction_factory=partial(transaction, conn),
        id_provider=lambda: "unused-meter",
    )
    replacement_service = MeterReplacementService(
        repository,
        repository,
        repository,
        repository,
        repository,
        repository,
        repository,
        staff,
        meter_service,
        writer,
        transaction_factory=partial(transaction, conn),
        now_provider=lambda: RECORDED_AT,
        id_provider=lambda: "definition-link-replacement",
        timezone_provider=lambda: ZoneInfo("Asia/Tokyo"),
        measurement_definition_link_service=link_service,
    )
    terms = {
        SOURCE_ID: AssignmentCalculationTerms(Decimal("1"), None),
        LINKED_ID: AssignmentCalculationTerms(Decimal("1"), None),
    }
    bad_registration = MeterReplacementInput(
        old_meter_id=METER_ID,
        new_meter_id="definition-link-replacement-meter",
        replaced_at=RECORDED_AT,
        old_final_reading=None,
        new_initial_reading=None,
        staff_id=TEST_STAFF_ID,
        new_terms=terms,
        definition_readings=(
            ReplacementDefinitionReading(SOURCE_ID, Decimal("20"), Decimal("5")),
            ReplacementDefinitionReading(LINKED_ID, Decimal("21"), Decimal("5")),
        ),
    )
    before = _database_state(conn)
    with pytest.raises(ValidationError, match="連動グループ"):
        replacement_service.register_replacement(bad_registration)
    assert _database_state(conn) == before

    registration = replace(
        bad_registration,
        definition_readings=(
            ReplacementDefinitionReading(SOURCE_ID, Decimal("20"), Decimal("5")),
            ReplacementDefinitionReading(LINKED_ID, Decimal("20"), Decimal("5")),
        ),
    )
    before = _database_state(conn)
    conn.set_authorizer(_deny_commit)
    try:
        with pytest.raises(sqlite3.DatabaseError):
            replacement_service.register_replacement(registration)
    finally:
        conn.set_authorizer(None)
    assert _database_state(conn) == before

    event = replacement_service.register_replacement(registration)
    assert conn.execute(
        "SELECT measurement_definition_id, old_final_reading, new_initial_reading "
        "FROM replacement_boundaries WHERE replacement_event_id = ? "
        "ORDER BY measurement_definition_id",
        (event.replacement_event_id,),
    ).fetchall() == [(LINKED_ID, "20", "5"), (SOURCE_ID, "20", "5")]
    with transaction(conn):
        _create_plan(
            repository,
            "source-after-replacement",
            SOURCE_ID,
            date(2026, 3, 1),
            "definition-link-replacement-meter",
        )
        _create_plan(
            repository,
            "linked-after-replacement",
            LINKED_ID,
            date(2026, 3, 1),
            "definition-link-replacement-meter",
        )
    writer.save_manual_reading(
        ManualReadingInput(
            "source-after-replacement",
            ResultStatus.MEASURED,
            RECORDED_AT,
            Decimal("7"),
            None,
        ),
        staff_id=TEST_STAFF_ID,
    )
    assert conn.execute(
        "SELECT raw_reading, last_reading, usage_delta, linked_source_planned_reading_id "
        "FROM reading_transactions WHERE planned_reading_id = 'linked-after-replacement'"
    ).fetchone() == ("7", "5", "2", "source-after-replacement")

    bad_correction = MeterReplacementCorrectionInput(
        event.replacement_event_id,
        None,
        None,
        TEST_STAFF_ID,
        definition_readings=(
            ReplacementDefinitionReading(SOURCE_ID, Decimal("22"), Decimal("6")),
            ReplacementDefinitionReading(LINKED_ID, Decimal("23"), Decimal("6")),
        ),
    )
    before = _database_state(conn)
    with pytest.raises(ValidationError, match="連動グループ"):
        replacement_service.correct_replacement(bad_correction)
    assert _database_state(conn) == before

    correction = replace(
        bad_correction,
        definition_readings=(
            ReplacementDefinitionReading(SOURCE_ID, Decimal("22"), Decimal("6")),
            ReplacementDefinitionReading(LINKED_ID, Decimal("22"), Decimal("6")),
        ),
    )
    before = _database_state(conn)
    conn.set_authorizer(_deny_commit)
    try:
        with pytest.raises(sqlite3.DatabaseError):
            replacement_service.correct_replacement(correction)
    finally:
        conn.set_authorizer(None)
    assert _database_state(conn) == before

    replacement_service.correct_replacement(correction)
    assert conn.execute(
        "SELECT measurement_definition_id, old_final_reading, new_initial_reading "
        "FROM replacement_boundaries WHERE replacement_event_id = ? "
        "ORDER BY measurement_definition_id",
        (event.replacement_event_id,),
    ).fetchall() == [(LINKED_ID, "22", "6"), (SOURCE_ID, "22", "6")]


@pytest.mark.parametrize("failure_point", ["linked_write", "history_append", "commit"])
def test_link_configuration_rolls_back_backfill_and_history_on_failure(
    file_database_repository: tuple,
    monkeypatch: pytest.MonkeyPatch,
    failure_point: str,
) -> None:
    conn, repository = file_database_repository
    staff = TestStaffRepository()
    staff.add_staff("連動試験担当")
    with transaction(conn):
        _create_definitions(repository)
        _create_plan(repository, "source-plan", SOURCE_ID)
        _create_plan(repository, "linked-plan", LINKED_ID)
    service, writer = _service(conn, repository, staff)
    writer.save_manual_reading(
        ManualReadingInput("source-plan", ResultStatus.MEASURED, RECORDED_AT, Decimal("123"), None),
        staff_id=TEST_STAFF_ID,
    )
    change = MeasurementDefinitionLinkChange(LINKED_ID, SOURCE_ID, date(2026, 2, 1), TEST_STAFF_ID)
    preview = service.preview(change)
    before = _database_state(conn)

    if failure_point == "linked_write":
        original_upsert = writer.upsert_reading

        def fail_after_linked_write(request: ReadingUpsertRequest) -> None:
            original_upsert(request)
            raise RuntimeError("linked write failed")

        monkeypatch.setattr(writer, "upsert_reading", fail_after_linked_write)
        expected_error = RuntimeError
    elif failure_point == "history_append":
        original_append = service._append_history

        def fail_after_history_append(change: MeasurementDefinitionLinkChange) -> None:
            original_append(change)
            raise RuntimeError("history append failed")

        monkeypatch.setattr(service, "_append_history", fail_after_history_append)
        expected_error = RuntimeError
    else:

        def deny_commit(
            action: int,
            first_argument: str | None,
            _second_argument: str | None,
            _database: str | None,
            _trigger: str | None,
        ) -> int:
            if action == sqlite3.SQLITE_TRANSACTION and first_argument == "COMMIT":
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        conn.set_authorizer(deny_commit)
        expected_error = sqlite3.DatabaseError

    try:
        with pytest.raises(expected_error):
            service.configure(change, expected_preview=preview)
    finally:
        conn.set_authorizer(None)
    assert _database_state(conn) == before


def test_link_configuration_backfills_source_result_and_unlink_is_future_only(
    file_database_repository: tuple,
) -> None:
    conn, repository = file_database_repository
    staff = TestStaffRepository()
    staff.add_staff("連動試験担当")
    with transaction(conn):
        _create_definitions(repository)
        _create_plan(repository, "source-plan", SOURCE_ID)
        _create_plan(repository, "linked-plan", LINKED_ID)

    service, writer = _service(conn, repository, staff)
    writer.save_manual_reading(
        ManualReadingInput(
            "source-plan", ResultStatus.MEASURED, RECORDED_AT, Decimal("123.45"), None
        ),
        staff_id=TEST_STAFF_ID,
    )
    change = MeasurementDefinitionLinkChange(
        LINKED_ID, SOURCE_ID, date(2026, 2, 1), TEST_STAFF_ID, "月次請求へ連動"
    )
    preview = service.preview(change)
    assert preview.can_apply
    assert [action.action for action in preview.actions] == ["copy_source_to_linked"]

    service.configure(change, expected_preview=preview)

    row = conn.execute(
        "SELECT result_status, raw_reading, recorded_at, linked_source_planned_reading_id, "
        "signature FROM reading_transactions WHERE planned_reading_id = 'linked-plan'"
    ).fetchone()
    assert row[:2] == ("measured", "123.45")
    assert parse_utc(row[2]) == RECORDED_AT
    assert row[3] == "source-plan"
    assert row[4] == calculate_meter_reading_signature(
        planned_reading_id="linked-plan",
        result_status=ResultStatus.MEASURED,
        raw_reading=Decimal("123.45"),
        structured_payload_json=None,
        recorded_at=RECORDED_AT,
        device_id="pc-direct",
    )

    unlink = MeasurementDefinitionLinkChange(
        LINKED_ID, None, date(2026, 2, 5), TEST_STAFF_ID, "運用変更"
    )
    unlink_preview = service.preview(unlink)
    service.unlink(unlink, expected_preview=unlink_preview)
    assert repository.get_link_source_definition(LINKED_ID, date(2026, 2, 4)) == SOURCE_ID
    assert repository.get_link_source_definition(LINKED_ID, date(2026, 2, 5)) is None


def test_mismatching_existing_results_block_link_without_database_changes(
    file_database_repository: tuple,
) -> None:
    conn, repository = file_database_repository
    staff = TestStaffRepository()
    staff.add_staff("連動試験担当")
    with transaction(conn):
        _create_definitions(repository)
        _create_plan(repository, "source-plan", SOURCE_ID)
        _create_plan(repository, "linked-plan", LINKED_ID)
    service, writer = _service(conn, repository, staff)
    for plan_id, value in (("source-plan", "100"), ("linked-plan", "101")):
        writer.save_manual_reading(
            ManualReadingInput(plan_id, ResultStatus.MEASURED, RECORDED_AT, Decimal(value), None),
            staff_id=TEST_STAFF_ID,
        )

    change = MeasurementDefinitionLinkChange(LINKED_ID, SOURCE_ID, date(2026, 2, 1), TEST_STAFF_ID)
    preview = service.preview(change)
    assert not preview.can_apply
    assert "一致しません" in preview.issues[0]
    with pytest.raises(ValidationError, match="一致しません"):
        service.configure(change, expected_preview=preview)

    assert repository.list_measurement_definition_link_history(LINKED_ID) == []
    assert conn.execute(
        "SELECT planned_reading_id, raw_reading FROM reading_transactions "
        "ORDER BY planned_reading_id"
    ).fetchall() == [("linked-plan", "101"), ("source-plan", "100")]


def test_link_configuration_rejects_preview_after_schedule_slot_changes(
    file_database_repository: tuple,
) -> None:
    conn, repository = file_database_repository
    staff = TestStaffRepository()
    staff.add_staff("連動試験担当")
    with transaction(conn):
        _create_definitions(repository)
        _create_plan(repository, "source-plan", SOURCE_ID)
        _create_plan(repository, "linked-plan", LINKED_ID)
    service, writer = _service(conn, repository, staff)
    writer.save_manual_reading(
        ManualReadingInput("source-plan", ResultStatus.MEASURED, RECORDED_AT, Decimal("100"), None),
        staff_id=TEST_STAFF_ID,
    )
    change = MeasurementDefinitionLinkChange(LINKED_ID, SOURCE_ID, date(2026, 2, 1), TEST_STAFF_ID)
    preview = service.preview(change)
    assert preview.can_apply

    conn.execute(
        "UPDATE planned_readings SET scheduled_at = ? WHERE planned_reading_id IN (?, ?)",
        ("2026-02-03 23:30:00", "source-plan", "linked-plan"),
    )
    with pytest.raises(ValidationError, match="再度プレビュー"):
        service.configure(change, expected_preview=preview)

    assert repository.list_measurement_definition_link_history(LINKED_ID) == []
    assert conn.execute("SELECT planned_reading_id FROM reading_transactions").fetchall() == [
        ("source-plan",)
    ]


@pytest.mark.parametrize("changed_state", ["assignment", "definition", "result"])
def test_link_configuration_invalidates_preview_after_relevant_state_changes(
    file_database_repository: tuple,
    changed_state: str,
) -> None:
    conn, repository = file_database_repository
    staff = TestStaffRepository()
    staff.add_staff("連動試験担当")
    with transaction(conn):
        _create_definitions(repository)
        _create_plan(repository, "source-plan", SOURCE_ID)
        _create_plan(repository, "linked-plan", LINKED_ID)
    service, writer = _service(conn, repository, staff)
    writer.save_manual_reading(
        ManualReadingInput("source-plan", ResultStatus.MEASURED, RECORDED_AT, Decimal("100"), None),
        staff_id=TEST_STAFF_ID,
    )
    change = MeasurementDefinitionLinkChange(LINKED_ID, SOURCE_ID, date(2026, 2, 1), TEST_STAFF_ID)
    preview = service.preview(change)
    assert preview.can_apply

    if changed_state == "assignment":
        conn.execute(
            "UPDATE meter_assignments SET multiplier = '2' WHERE measurement_definition_id = ?",
            (LINKED_ID,),
        )
    elif changed_state == "definition":
        conn.execute(
            "UPDATE measurement_definitions SET display_name = '変更後' "
            "WHERE measurement_definition_id = ?",
            (LINKED_ID,),
        )
    else:
        writer.save_manual_reading(
            ManualReadingInput(
                "linked-plan",
                ResultStatus.MEASURED,
                RECORDED_AT - timedelta(hours=1),
                Decimal("101"),
                None,
            ),
            staff_id=TEST_STAFF_ID,
        )
    changed_database = _database_state(conn)
    with pytest.raises(ValidationError, match="再度プレビュー"):
        service.configure(change, expected_preview=preview)
    assert _database_state(conn) == changed_database


def test_link_configuration_rejects_downstream_negative_usage(
    file_database_repository: tuple,
) -> None:
    conn, repository = file_database_repository
    staff = TestStaffRepository()
    staff.add_staff("連動試験担当")
    with transaction(conn):
        _create_definitions(repository)
        _create_plan(repository, "source-plan", SOURCE_ID)
        _create_plan(repository, "linked-plan", LINKED_ID)
        next_date = date(2026, 2, 5)
        repository.create_planned_reading_if_missing(
            PlannedReadingCreateRequest(
                planned_reading_id="linked-next-plan",
                measurement_definition_id=LINKED_ID,
                meter_id=METER_ID,
                location_id="link-location",
                business_date=next_date,
                release_date=next_date,
                reading_session=ReadingSession.SESSION_0800,
                scheduled_at=build_scheduled_at(
                    next_date,
                    ReadingSession.SESSION_0800.value,
                    tzinfo=ZoneInfo("Asia/Tokyo"),
                ),
            )
        )
        repository.create_planned_reading_if_missing(
            PlannedReadingCreateRequest(
                planned_reading_id="source-next-plan",
                measurement_definition_id=SOURCE_ID,
                meter_id=METER_ID,
                location_id="link-location",
                business_date=next_date,
                release_date=next_date,
                reading_session=ReadingSession.SESSION_0800,
                scheduled_at=build_scheduled_at(
                    next_date,
                    ReadingSession.SESSION_0800.value,
                    tzinfo=ZoneInfo("Asia/Tokyo"),
                ),
            )
        )
    service, writer = _service(conn, repository, staff)
    writer.save_manual_reading(
        ManualReadingInput("source-plan", ResultStatus.MEASURED, RECORDED_AT, Decimal("120"), None),
        staff_id=TEST_STAFF_ID,
    )
    writer.save_manual_reading(
        ManualReadingInput(
            "linked-next-plan", ResultStatus.MEASURED, RECORDED_AT, Decimal("100"), None
        ),
        staff_id=TEST_STAFF_ID,
    )

    change = MeasurementDefinitionLinkChange(LINKED_ID, SOURCE_ID, date(2026, 2, 1), TEST_STAFF_ID)
    preview = service.preview(change)

    assert not preview.can_apply
    assert "ロールオーバー値未設定" in preview.issues[0]
    with pytest.raises(ValidationError, match="ロールオーバー値未設定"):
        service.configure(change, expected_preview=preview)
    assert repository.list_measurement_definition_link_history(LINKED_ID) == []


def test_link_configuration_rejects_linked_assignment_needing_review(
    file_database_repository: tuple,
) -> None:
    conn, repository = file_database_repository
    staff = TestStaffRepository()
    staff.add_staff("連動試験担当")
    with transaction(conn):
        _create_definitions(repository)
        _create_plan(repository, "source-plan", SOURCE_ID)
        _create_plan(repository, "linked-plan", LINKED_ID)
        assignment = repository.list_meter_assignments(LINKED_ID)[0]
        conn.execute(
            "INSERT INTO assignment_review_flags "
            "(measurement_definition_id, meter_id, assignment_effective_from, reason, created_at) "
            "VALUES (?, ?, ?, '連動割当の確認待ち', ?)",
            (
                LINKED_ID,
                assignment.meter_id,
                assignment.effective_from.strftime("%Y-%m-%d %H:%M:%S"),
                RECORDED_AT.strftime("%Y-%m-%d %H:%M:%S"),
            ),
        )
    service, writer = _service(conn, repository, staff)
    writer.save_manual_reading(
        ManualReadingInput("source-plan", ResultStatus.MEASURED, RECORDED_AT, Decimal("100"), None),
        staff_id=TEST_STAFF_ID,
    )
    change = MeasurementDefinitionLinkChange(LINKED_ID, SOURCE_ID, date(2026, 2, 1), TEST_STAFF_ID)
    preview = service.preview(change)
    assert not preview.can_apply
    assert "確認" in preview.issues[0]
    before = _database_state(conn)
    with pytest.raises(ValidationError, match="確認"):
        service.configure(change, expected_preview=preview)
    assert _database_state(conn) == before


def test_link_only_result_is_copied_to_source_and_original_audit_is_preserved(
    file_database_repository: tuple,
) -> None:
    conn, repository = file_database_repository
    staff = TestStaffRepository()
    staff.add_staff("連動試験担当")
    with transaction(conn):
        _create_definitions(repository)
        _create_plan(repository, "source-plan", SOURCE_ID)
        _create_plan(repository, "linked-plan", LINKED_ID)
    service, writer = _service(conn, repository, staff)
    writer.save_manual_reading(
        ManualReadingInput(
            "linked-plan", ResultStatus.MEASURED, RECORDED_AT, Decimal("88.25"), None
        ),
        staff_id=TEST_STAFF_ID,
    )
    before = conn.execute(
        "SELECT recorded_at, client_updated_at, device_id, updated_by, result_source, signature "
        "FROM reading_transactions WHERE planned_reading_id = 'linked-plan'"
    ).fetchone()
    change = MeasurementDefinitionLinkChange(LINKED_ID, SOURCE_ID, date(2026, 2, 1), TEST_STAFF_ID)

    preview = service.preview(change)
    assert preview.can_apply
    assert [action.action for action in preview.actions] == ["copy_linked_to_source"]
    service.configure(change, expected_preview=preview)

    source = conn.execute(
        "SELECT raw_reading, recorded_at, client_updated_at, device_id, updated_by, result_source "
        "FROM reading_transactions WHERE planned_reading_id = 'source-plan'"
    ).fetchone()
    linked = conn.execute(
        "SELECT recorded_at, client_updated_at, device_id, updated_by, result_source, signature, "
        "linked_source_planned_reading_id FROM reading_transactions "
        "WHERE planned_reading_id = 'linked-plan'"
    ).fetchone()
    assert source[0] == "88.25"
    assert source[1:6] == before[:5]
    assert linked[:6] == before
    assert linked[6] == "source-plan"


def test_schedule_change_and_master_lifecycle_are_validated_for_linked_definitions(
    file_database_repository: tuple,
) -> None:
    conn, repository = file_database_repository
    staff = TestStaffRepository()
    staff.add_staff("連動試験担当")
    with transaction(conn):
        _create_definitions(repository)
        repository.append_measurement_definition_link(
            MeasurementDefinitionLinkRecord(
                LINKED_ID,
                date(2026, 2, 1),
                SOURCE_ID,
                TEST_STAFF_ID,
                "連動試験担当",
                None,
                RECORDED_AT,
            )
        )
    service, _ = _service(conn, repository, staff)
    with pytest.raises(ValidationError, match="連動グループ"):
        service.validate_replacement_readings(
            (
                ReplacementDefinitionReading(SOURCE_ID, Decimal("10"), Decimal("20")),
                ReplacementDefinitionReading(LINKED_ID, Decimal("11"), Decimal("20")),
            ),
            RECORDED_AT,
        )
    service.validate_replacement_readings(
        (
            ReplacementDefinitionReading(SOURCE_ID, Decimal("10"), Decimal("20")),
            ReplacementDefinitionReading(LINKED_ID, Decimal("10"), Decimal("20")),
        ),
        RECORDED_AT,
    )
    definition_service = MeasurementDefinitionService(
        repository,
        repository,
        repository,
        reading_route_repository=repository,
        transaction_factory=partial(transaction, conn),
        measurement_definition_link_service=service,
    )
    with pytest.raises(MasterInUseError):
        definition_service.deactivate_measurement_definition(SOURCE_ID)
    definition_service.deactivate_measurement_definition(LINKED_ID)
    definition_service.activate_measurement_definition(LINKED_ID)
    with pytest.raises(ValidationError, match="カテゴリ・小数桁数"):
        definition_service.update_measurement_definition(
            LINKED_ID,
            MeasurementDefinitionUpdateRequest(
                display_name="請求用",
                category=Category.GAS,
                unit="m3",
                decimal_places=2,
                warning_threshold=None,
                purpose=Purpose.BILLING,
            ),
        )

    before = repository.list_reading_cycle_schedule_defaults(ReadingCycle.DAILY_1X)
    schedule_service = ScheduleSettingsService(
        repository,
        recomposition_repository=repository,
        monthly_reading_date_repository=repository,
        transaction_factory=partial(transaction, conn),
        current_business_date_provider=lambda: BUSINESS_DATE,
        link_validation_callback=service.validate_all_schedules,
        clock=lambda: RECORDED_AT,
    )
    with pytest.raises(ValidationError, match="包含"):
        schedule_service.save_schedule(
            ReadingCycle.DAILY_1X,
            DailySchedule((ScheduleItem(ReadingSession.SESSION_1400),)),
            effective_from_date=BUSINESS_DATE,
        )
    assert repository.list_reading_cycle_schedule_defaults(ReadingCycle.DAILY_1X) == before


def test_unlink_before_latest_linked_result_is_rejected(
    file_database_repository: tuple,
) -> None:
    conn, repository = file_database_repository
    staff = TestStaffRepository()
    staff.add_staff("連動試験担当")
    with transaction(conn):
        _create_definitions(repository)
        _create_plan(repository, "source-plan", SOURCE_ID)
        _create_plan(repository, "linked-plan", LINKED_ID)
        repository.append_measurement_definition_link(
            MeasurementDefinitionLinkRecord(
                LINKED_ID,
                date(2026, 2, 1),
                SOURCE_ID,
                TEST_STAFF_ID,
                "連動試験担当",
                None,
                RECORDED_AT,
            )
        )

    service, writer = _service(conn, repository, staff)
    writer.save_manual_reading(
        ManualReadingInput("source-plan", ResultStatus.MEASURED, RECORDED_AT, Decimal("123"), None),
        staff_id=TEST_STAFF_ID,
    )
    unlink = MeasurementDefinitionLinkChange(LINKED_ID, None, date(2026, 2, 4), TEST_STAFF_ID)
    with pytest.raises(ValidationError, match="書き写し済み結果"):
        service.preview(unlink)


def test_unlink_rejects_a_past_effective_date_without_changing_history(
    file_database_repository: tuple,
) -> None:
    conn, repository = file_database_repository
    staff = TestStaffRepository()
    staff.add_staff("連動試験担当")
    with transaction(conn):
        _create_definitions(repository)
        repository.append_measurement_definition_link(
            MeasurementDefinitionLinkRecord(
                LINKED_ID,
                date(2026, 2, 1),
                SOURCE_ID,
                TEST_STAFF_ID,
                "連動試験担当",
                None,
                RECORDED_AT,
            )
        )
    service, _ = _service(conn, repository, staff)
    before = _database_state(conn)
    with pytest.raises(ValidationError, match="過去日"):
        service.preview(
            MeasurementDefinitionLinkChange(LINKED_ID, None, date(2026, 2, 3), TEST_STAFF_ID)
        )
    assert _database_state(conn) == before
