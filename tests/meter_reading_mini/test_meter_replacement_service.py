from __future__ import annotations

import sqlite3
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from functools import partial
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError as ContractValidationError

from meter_reading_mini.core.contract_models import (
    CalculationMethod,
    Category,
    MeterReadingSyncRequest,
    MeterReplacementSubmission,
    Purpose,
    ReadingCycle,
    ResultStatus,
    SyncItemIgnoreCode,
    SyncItemRejectCode,
    ValueSchema,
)
from meter_reading_mini.core.errors import (
    InactiveMasterError,
    SupersededPlannedReadingError,
    ValidationError,
)
from meter_reading_mini.core.measurement_definition_service import MeasurementDefinitionService
from meter_reading_mini.core.meter_master_service import MeterMasterService
from meter_reading_mini.core.meter_reading_sync_repositories import (
    AssignmentCalculationTerms,
    ManualReadingInput,
    MeasurementDefinitionCreateRequest,
    MeterMasterCreateInput,
    MeterMasterCreateRequest,
    PlannedReadingTaskState,
    ReplacementDefinitionReading,
    ReplacementUpsertRequest,
)
from meter_reading_mini.core.meter_replacement_service import (
    MeterReplacementCorrectionInput,
    MeterReplacementInput,
    MeterReplacementService,
)
from meter_reading_mini.core.reading_write_orchestration import ReadingWriteOrchestrationService
from meter_reading_mini.core.timeutil import utc_now_str
from meter_reading_mini.db.bootstrap_seeds import bootstrap_default_settings
from meter_reading_mini.db.connection import transaction
from meter_reading_mini.db.integrity import check_business_integrity
from meter_reading_mini.db.migrations import create_schema
from meter_reading_mini.db.repositories import SQLiteRepository

from .conftest import build_test_staff_repository
from .reading_service_helpers import (
    DEFINITION_ID,
    LOCATION_ID,
    METER_ID,
    STAFF_ID,
    build_services,
    confirmation_context,
    create_plan,
    mobile_submission,
    sync_request,
)

NOW = datetime(2026, 2, 5, tzinfo=UTC)


def _at(hour: int) -> datetime:
    return datetime(2026, 2, 4, hour, tzinfo=UTC)


def _meter(repository: SQLiteRepository, meter_id: str, *, location_id: str = LOCATION_ID) -> None:
    repository.create_meter_master(
        MeterMasterCreateRequest(
            meter_id=meter_id,
            location_id=location_id,
            location_name="試験場所" if location_id == LOCATION_ID else "別の場所",
            meter_name=meter_id,
            category=Category.WATER,
        )
    )


def _service(
    conn: sqlite3.Connection,
    repository: SQLiteRepository,
    writer: ReadingWriteOrchestrationService,
    *,
    event_id: str = "replacement-id",
) -> MeterReplacementService:
    meter_service = MeterMasterService(
        repository,
        transaction_factory=partial(transaction, conn),
        id_provider=lambda: "created-meter",
    )
    return MeterReplacementService(
        repository,
        repository,
        repository,
        repository,
        repository,
        repository,
        repository,
        build_test_staff_repository(),
        meter_service,
        writer,
        transaction_factory=partial(transaction, conn),
        now_provider=lambda: NOW,
        id_provider=lambda: event_id,
        timezone_provider=lambda: ZoneInfo("Asia/Tokyo"),
    )


def _request() -> MeterReplacementInput:
    return MeterReplacementInput(
        old_meter_id=METER_ID,
        new_meter_id="new-meter",
        replaced_at=_at(5),
        old_final_reading=Decimal("120"),
        new_initial_reading=Decimal("5"),
        staff_id=STAFF_ID,
        note="交換",
        new_terms={DEFINITION_ID: AssignmentCalculationTerms(Decimal("20"), Decimal("50"))},
    )


def _create_assigned_definition(
    repository: SQLiteRepository,
    *,
    measurement_definition_id: str,
    reading_cycle: ReadingCycle,
    purpose: Purpose = Purpose.OPERATIONAL,
    category: Category = Category.WATER,
    calculation_method: CalculationMethod = CalculationMethod.DELTA,
) -> None:
    repository.create_measurement_definition(
        MeasurementDefinitionCreateRequest(
            measurement_definition_id=measurement_definition_id,
            location_id=LOCATION_ID,
            display_name=measurement_definition_id,
            category=category,
            unit="m3",
            value_schema=ValueSchema.DECIMAL_STRING,
            multiplier=Decimal("1"),
            decimal_places=2,
            warning_threshold=None,
            rollover_value=None,
            calculation_method=calculation_method,
            reading_cycle=reading_cycle,
            purpose=purpose,
            generation_start_date=date(2026, 2, 1),
            initial_schedule_json=None,
            initial_meter_id="new-meter",
        )
    )


def _setup(conn: sqlite3.Connection, repository: SQLiteRepository):
    writer, sync = build_services(
        conn, repository, multiplier=Decimal("10"), rollover_value=Decimal("1000")
    )
    _meter(repository, "new-meter")
    create_plan(repository, "before", _at(4))
    create_plan(repository, "nonmeasured", _at(6))
    create_plan(repository, "open", _at(7))
    writer.save_manual_reading(
        ManualReadingInput("before", ResultStatus.MEASURED, _at(4), Decimal("100"), None),
        staff_id=STAFF_ID,
    )
    return writer, sync, _service(conn, repository, writer)


def _database_state(conn: sqlite3.Connection) -> tuple[list[tuple], ...]:
    tables = (
        "physical_meters",
        "meter_assignments",
        "planned_readings",
        "reading_transactions",
        "replacement_events",
        "replacement_boundaries",
    )
    return tuple(
        conn.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall() for table in tables
    )


@pytest.mark.parametrize(
    ("new_initial", "expected_last", "expected_delta"),
    [(None, None, "0"), ("5", "5", "60")],
)
def test_replacement_before_first_reading_uses_definition_initial(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    new_initial: str | None,
    expected_last: str | None,
    expected_delta: str,
) -> None:
    conn, repository = file_database_repository
    writer, _ = build_services(conn, repository, multiplier=Decimal("10"))
    _meter(repository, "new-meter")
    definitions = MeasurementDefinitionService(
        repository,
        repository,
        repository,
        reading_route_repository=repository,
        transaction_factory=partial(transaction, conn),
    )
    definitions.set_initial_reading(DEFINITION_ID, Decimal("100"))
    service = _service(conn, repository, writer)
    create_plan(repository, "after-replacement", _at(6))
    request = replace(
        _request(), new_initial_reading=Decimal(new_initial) if new_initial is not None else None
    )
    preview = service.preview_replacement(request)
    assert preview.can_register
    assert preview.definitions[0].old_usage_delta == Decimal("200")
    service.register_replacement(request)
    assert conn.execute(
        "SELECT previous_measured_reading, previous_measured_planned_reading_id, "
        "old_meter_usage_delta FROM replacement_boundaries"
    ).fetchone() == (None, None, "200")
    old_slot = repository.get_planned_reading("after-replacement")
    assert old_slot is not None and old_slot.superseded_by_planned_reading_id is not None
    successor = old_slot.superseded_by_planned_reading_id
    writer.save_manual_reading(
        ManualReadingInput(successor, ResultStatus.MEASURED, _at(6), Decimal("8"), None),
        staff_id=STAFF_ID,
    )
    assert conn.execute(
        "SELECT last_reading, usage_delta FROM reading_transactions WHERE planned_reading_id = ?",
        (successor,),
    ).fetchone() == (expected_last, expected_delta)
    assert check_business_integrity(conn) == []
    with pytest.raises(ValidationError):
        definitions.set_initial_reading(DEFINITION_ID, Decimal("90"))


def test_replacement_retains_nonmeasured_audit_and_correction_updates_both_sides(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    writer, sync, service = _setup(conn, repository)
    writer.save_manual_reading(
        ManualReadingInput("nonmeasured", ResultStatus.MEASURED, _at(6), Decimal("110"), None),
        staff_id=STAFF_ID,
    )
    with pytest.raises(ValidationError, match="非実測へ訂正"):
        service.preview_replacement(_request())
    writer.save_manual_reading(
        ManualReadingInput("nonmeasured", ResultStatus.METER_FAULT, _at(6), None, None, "故障"),
        staff_id=STAFF_ID,
    )
    old_result = conn.execute(
        "SELECT * FROM reading_transactions WHERE planned_reading_id = 'nonmeasured'"
    ).fetchone()
    before = _database_state(conn)
    changes = conn.total_changes

    request = replace(
        _request(),
        old_final_reading=None,
        new_initial_reading=None,
        definition_readings=(
            ReplacementDefinitionReading(DEFINITION_ID, Decimal("120"), Decimal("5")),
        ),
    )
    preview = service.preview_replacement(request)

    assert preview.can_register
    assert (preview.incomplete_count, preview.nonmeasured_count) == (1, 1)
    assert preview.definitions[0].old_usage_delta == Decimal("200")
    assert preview.definitions[0].new_terms.multiplier == Decimal("20")
    assert conn.total_changes == changes and _database_state(conn) == before
    event = service.register_replacement(_request())
    assert event.replacement_event_id == "replacement-id"
    assert event.updated_by == "試験担当"
    assert (
        conn.execute(
            "SELECT * FROM reading_transactions WHERE planned_reading_id = 'nonmeasured'"
        ).fetchone()
        == old_result
    )
    old = repository.get_planned_reading("nonmeasured")
    assert old is not None and old.superseded_by_planned_reading_id is not None
    successor = old.superseded_by_planned_reading_id
    assert old.task_state is PlannedReadingTaskState.SUPERSEDED
    assert conn.execute(
        "SELECT task_state FROM planned_readings WHERE planned_reading_id = ?", (successor,)
    ).fetchone() == ("open",)
    assert (
        conn.execute(
            "SELECT 1 FROM reading_transactions WHERE planned_reading_id = ?", (successor,)
        ).fetchone()
        is None
    )
    with pytest.raises(SupersededPlannedReadingError):
        writer.save_manual_reading(
            ManualReadingInput("nonmeasured", ResultStatus.MEASURED, _at(6), Decimal("1"), None),
            staff_id=STAFF_ID,
        )
    mobile = sync.sync(sync_request(mobile_submission("nonmeasured", "1")), confirmation_context())
    assert mobile.accepted_reading_items == 0 and len(mobile.rejected_reading_items) == 1
    writer.save_manual_reading(
        ManualReadingInput(successor, ResultStatus.MEASURED, _at(6), Decimal("8"), None),
        staff_id=STAFF_ID,
    )
    new_audit = conn.execute(
        "SELECT raw_reading, recorded_at, updated_by, signature FROM reading_transactions "
        "WHERE planned_reading_id = ?",
        (successor,),
    ).fetchone()
    corrected = service.correct_replacement(
        MeterReplacementCorrectionInput(
            event.replacement_event_id, Decimal("130"), Decimal("6"), STAFF_ID, "訂正"
        )
    )
    assert corrected.arrival_sequence == 2
    assert corrected.client_updated_at == event.client_updated_at.replace(second=1)
    assert corrected.note == "訂正"
    assert conn.execute(
        "SELECT old_final_reading, new_initial_reading, old_meter_usage_delta "
        "FROM replacement_boundaries WHERE replacement_event_id = ?",
        (event.replacement_event_id,),
    ).fetchone() == ("130", "6", "300")
    assert conn.execute(
        "SELECT last_reading, usage_delta FROM reading_transactions WHERE planned_reading_id = ?",
        (successor,),
    ).fetchone() == ("6", "40")
    assert (
        conn.execute(
            "SELECT raw_reading, recorded_at, updated_by, signature FROM reading_transactions "
            "WHERE planned_reading_id = ?",
            (successor,),
        ).fetchone()
        == new_audit
    )
    history = service.list_replacements(LOCATION_ID)
    assert len(history) == 1 and history[0].event == corrected
    assert history[0].local_replaced_at.hour == 14
    assert check_business_integrity(conn) == []


def test_signed_raw_only_exchange_and_correction_recalculate_boundary_and_successor(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    writer, _ = build_services(conn, repository, calculation_method=CalculationMethod.RAW_ONLY)
    _meter(repository, "new-meter")
    create_plan(repository, "before", _at(4))
    create_plan(repository, "after", _at(6))
    writer.save_manual_reading(
        ManualReadingInput("before", ResultStatus.MEASURED, _at(4), Decimal("-2"), None),
        staff_id=STAFF_ID,
    )
    service = _service(conn, repository, writer)
    request = replace(
        _request(), old_final_reading=Decimal("-3"), new_initial_reading=Decimal("-4")
    )
    preview = service.preview_replacement(request)
    assert preview.can_register and preview.definitions[0].old_usage_delta is None
    event = service.register_replacement(request)
    boundary_sql = (
        "SELECT previous_measured_reading, old_final_reading, new_initial_reading, "
        "old_meter_usage_delta FROM replacement_boundaries"
    )
    assert conn.execute(boundary_sql).fetchall() == [("-2", "-3", "-4", None)]
    slot = repository.get_planned_reading("after")
    assert slot is not None and slot.superseded_by_planned_reading_id is not None
    successor = slot.superseded_by_planned_reading_id
    writer.save_manual_reading(
        ManualReadingInput(successor, ResultStatus.MEASURED, _at(6), Decimal("-5"), None),
        staff_id=STAFF_ID,
    )
    service.correct_replacement(
        MeterReplacementCorrectionInput(
            event.replacement_event_id, Decimal("-6"), Decimal("-7"), STAFF_ID
        )
    )
    assert conn.execute(boundary_sql).fetchall() == [("-2", "-6", "-7", None)]
    assert conn.execute(
        "SELECT raw_reading, last_reading, usage_delta FROM reading_transactions "
        "WHERE planned_reading_id = ?",
        (successor,),
    ).fetchone() == ("-5", None, None)


@pytest.mark.parametrize(
    ("method", "value"),
    [
        (CalculationMethod.DELTA, "-1"),
        (CalculationMethod.DELTA, "-0"),
        (CalculationMethod.RAW_ONLY, "-0.00"),
    ],
)
@pytest.mark.parametrize("field", ["old_final_reading", "new_initial_reading"])
def test_pc_exchange_rejects_disallowed_signed_value_without_changes(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    method: CalculationMethod,
    value: str,
    field: str,
) -> None:
    conn, repository = file_database_repository
    writer, _ = build_services(conn, repository, calculation_method=method)
    _meter(repository, "new-meter")
    service = _service(conn, repository, writer)
    request = replace(_request(), **{field: Decimal(value)})
    before = _database_state(conn)
    with pytest.raises(ValidationError):
        service.register_replacement(request)
    assert _database_state(conn) == before


def test_auto_closed_slot_creates_an_auto_closed_replacement_successor(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _, _, service = _setup(conn, repository)
    conn.execute(
        "UPDATE planned_readings SET task_state = 'auto_closed', "
        "close_reason = 'cutoff_elapsed' WHERE planned_reading_id = 'open'"
    )

    service.register_replacement(_request())

    old = repository.get_planned_reading("open")
    assert old is not None and old.superseded_by_planned_reading_id is not None
    successor = repository.get_planned_reading(old.superseded_by_planned_reading_id)
    assert successor is not None
    assert successor.task_state is PlannedReadingTaskState.AUTO_CLOSED


def test_registration_can_create_a_meter_in_the_same_transaction(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _, _, service = _setup(conn, repository)
    request = replace(
        _request(),
        new_meter_id=None,
        new_meter=MeterMasterCreateInput(
            meter_name="新規交換先", category=Category.WATER, location_id=LOCATION_ID
        ),
    )
    assert service.preview_replacement(request).can_register
    assert repository.get_meter_master("created-meter") is None
    event = service.register_replacement(request)
    assert event.new_meter_id == "created-meter"
    created = repository.get_meter_master(event.new_meter_id)
    assert created is not None and created.location_name == "試験場所"


def test_definition_lookup_returns_current_assignment_calculation_terms(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _, _, service = _setup(conn, repository)
    service.register_replacement(_request())
    old_repository = SQLiteRepository(conn, clock=lambda: _at(4))
    new_repository = SQLiteRepository(conn, clock=lambda: _at(6))
    old = old_repository.get_measurement_definition(DEFINITION_ID)
    new = new_repository.get_measurement_definition(DEFINITION_ID)
    assert old is not None and new is not None
    assert (old.meter_id, old.multiplier, old.rollover_value) == (
        METER_ID,
        Decimal("10"),
        Decimal("1000"),
    )
    assert (new.meter_id, new.multiplier, new.rollover_value) == (
        "new-meter",
        Decimal("20"),
        Decimal("50"),
    )
    assert new_repository.list_measurement_definitions()[0] == new


def test_replacement_values_are_saved_independently_per_definition(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _, _, service = _setup(conn, repository)
    repository.create_measurement_definition(
        MeasurementDefinitionCreateRequest(
            measurement_definition_id="second-definition",
            location_id=LOCATION_ID,
            display_name="別測定",
            category=Category.WATER,
            unit="m3",
            value_schema=ValueSchema.DECIMAL_STRING,
            multiplier=Decimal("3"),
            decimal_places=2,
            warning_threshold=None,
            rollover_value=Decimal("100"),
            calculation_method=CalculationMethod.DELTA,
            reading_cycle=ReadingCycle.DAILY_1X,
            purpose=Purpose.OPERATIONAL,
            generation_start_date=date(2026, 2, 1),
            initial_schedule_json=None,
            initial_meter_id=METER_ID,
        )
    )
    request = replace(
        _request(),
        old_final_reading=None,
        new_initial_reading=None,
        definition_readings=(
            ReplacementDefinitionReading(DEFINITION_ID, Decimal("120"), Decimal("5")),
            ReplacementDefinitionReading("second-definition", Decimal("35"), Decimal("2")),
        ),
    )

    service.register_replacement(request)

    assert conn.execute(
        "SELECT measurement_definition_id, old_final_reading, new_initial_reading "
        "FROM replacement_boundaries ORDER BY measurement_definition_id"
    ).fetchall() == [
        ("second-definition", "35", "2"),
        (DEFINITION_ID, "120", "5"),
    ]
    assert conn.execute(
        "SELECT old_final_reading, new_initial_reading FROM replacement_events"
    ).fetchone() == (None, None)


def test_mobile_sync_saves_replacement_readings_per_definition(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _, sync, _ = _setup(conn, repository)
    repository.create_measurement_definition(
        MeasurementDefinitionCreateRequest(
            measurement_definition_id="second-definition",
            location_id=LOCATION_ID,
            display_name="別測定",
            category=Category.WATER,
            unit="m3",
            value_schema=ValueSchema.DECIMAL_STRING,
            multiplier=Decimal("3"),
            decimal_places=2,
            warning_threshold=None,
            rollover_value=Decimal("100"),
            calculation_method=CalculationMethod.RAW_ONLY,
            reading_cycle=ReadingCycle.DAILY_1X,
            purpose=Purpose.OPERATIONAL,
            generation_start_date=date(2026, 2, 1),
            initial_schedule_json=None,
            initial_meter_id=METER_ID,
        )
    )
    submission = MeterReplacementSubmission.model_validate(
        {
            "replacement_event_id": "mobile-replacement",
            "location_id": LOCATION_ID,
            "old_meter_id": METER_ID,
            "new_meter_id": "new-meter",
            "replaced_at": _at(5),
            "client_updated_at": _at(5),
            "definition_readings": [
                {
                    "measurement_definition_id": DEFINITION_ID,
                    "old_final_reading": "120",
                    "new_initial_reading": "5",
                },
                {
                    "measurement_definition_id": "second-definition",
                    "old_final_reading": "-35",
                    "new_initial_reading": "-2",
                },
            ],
            "updated_by": "mobile",
        }
    )

    response = sync.sync(
        MeterReadingSyncRequest(reading_items=[], replacement_items=[submission]),
        confirmation_context(),
    )

    assert response.accepted_replacement_items == 1
    assert conn.execute(
        "SELECT measurement_definition_id, old_final_reading, new_initial_reading "
        "FROM replacement_boundaries ORDER BY measurement_definition_id"
    ).fetchall() == [
        ("second-definition", "-35", "-2"),
        (DEFINITION_ID, "120", "5"),
    ]
    assert conn.execute(
        "SELECT old_final_reading, new_initial_reading FROM replacement_events"
    ).fetchone() == (None, None)


@pytest.mark.parametrize("field", ["old_final_reading", "new_initial_reading"])
def test_sync_delta_exchange_rolls_back_signed_resend_but_ignores_stale(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository], field: str
) -> None:
    conn, repository = file_database_repository
    writer, sync, _ = _setup(conn, repository)
    payload = {
        "replacement_event_id": "exchange",
        "location_id": LOCATION_ID,
        "old_meter_id": METER_ID,
        "new_meter_id": "new-meter",
        "replaced_at": _at(5),
        "client_updated_at": _at(6),
        "old_final_reading": "120",
        "new_initial_reading": "5",
        "updated_by": "mobile",
    }

    def submit(item: MeterReplacementSubmission):
        return sync.sync(
            MeterReadingSyncRequest(reading_items=[], replacement_items=[item]),
            confirmation_context(),
        )

    before = _database_state(conn)
    rejected = submit(MeterReplacementSubmission.model_validate(payload | {field: "-1"}))
    assert [r.code for r in rejected.rejected_replacement_items] == [
        SyncItemRejectCode.INVALID_REPLACEMENT_SUBMISSION
    ]
    assert _database_state(conn) == before

    assert (
        submit(MeterReplacementSubmission.model_validate(payload)).accepted_replacement_items == 1
    )
    old = repository.get_planned_reading("open")
    assert old is not None and old.superseded_by_planned_reading_id is not None
    writer.save_manual_reading(
        ManualReadingInput(
            old.superseded_by_planned_reading_id, ResultStatus.MEASURED, _at(7), Decimal("7"), None
        ),
        staff_id=STAFF_ID,
    )
    before = _database_state(conn)
    newer = payload | {"client_updated_at": _at(8), field: "-1"}
    response = submit(MeterReplacementSubmission.model_validate(newer))
    assert [r.code for r in response.rejected_replacement_items] == [
        SyncItemRejectCode.INVALID_REPLACEMENT_SUBMISSION
    ]
    assert _database_state(conn) == before

    stale = newer | {"client_updated_at": _at(5)}
    response = submit(MeterReplacementSubmission.model_validate(stale))
    assert [r.code for r in response.ignored_replacement_items] == [
        SyncItemIgnoreCode.STALE_CLIENT_UPDATE
    ]
    with pytest.raises(ContractValidationError):
        MeterReplacementSubmission.model_validate(stale | {field: "-0.00"})
    assert _database_state(conn) == before


def test_correction_recalculates_a_later_replacement_without_intermediate_readings(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    writer, _, first_service = _setup(conn, repository)
    first = first_service.register_replacement(_request())
    _meter(repository, "third-meter")
    second_service = _service(conn, repository, writer, event_id="second-replacement")
    second = second_service.register_replacement(
        MeterReplacementInput(
            old_meter_id="new-meter",
            replaced_at=_at(8),
            old_final_reading=Decimal("9"),
            new_initial_reading=Decimal("1"),
            staff_id=STAFF_ID,
            new_meter_id="third-meter",
        )
    )
    assert conn.execute(
        "SELECT old_meter_usage_delta FROM replacement_boundaries WHERE replacement_event_id = ?",
        (second.replacement_event_id,),
    ).fetchone() == ("80",)

    first_service.correct_replacement(
        MeterReplacementCorrectionInput(
            first.replacement_event_id,
            Decimal("120"),
            Decimal("6"),
            STAFF_ID,
        )
    )

    assert conn.execute(
        "SELECT old_meter_usage_delta FROM replacement_boundaries WHERE replacement_event_id = ?",
        (second.replacement_event_id,),
    ).fetchone() == ("60",)


def test_late_old_meter_reading_recalculates_later_replacement_chain(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    writer, _, first_service = _setup(conn, repository)
    _create_assigned_definition(
        repository,
        measurement_definition_id="monthly-existing",
        reading_cycle=ReadingCycle.MONTHLY,
    )
    conn.execute(
        "UPDATE meter_assignments SET effective_to = ? "
        "WHERE measurement_definition_id = 'monthly-existing'",
        (utc_now_str(_at(7)),),
    )
    old_open_at = _at(4) + timedelta(minutes=30)
    create_plan(repository, "old-meter-open", old_open_at)
    create_plan(
        repository,
        "monthly-existing-reading",
        _at(6),
        meter_id="new-meter",
        measurement_definition_id="monthly-existing",
    )
    writer.save_manual_reading(
        ManualReadingInput(
            "monthly-existing-reading",
            ResultStatus.MEASURED,
            _at(6),
            Decimal("500"),
            None,
        ),
        staff_id=STAFF_ID,
    )

    first = first_service.register_replacement(_request())
    old_open = repository.get_planned_reading("old-meter-open")
    first_source = repository.get_planned_reading("nonmeasured")
    assert old_open is not None and old_open.task_state is PlannedReadingTaskState.OPEN
    assert first_source is not None and first_source.superseded_by_planned_reading_id is not None
    first_meter_reading = first_source.superseded_by_planned_reading_id
    writer.save_manual_reading(
        ManualReadingInput(first_meter_reading, ResultStatus.MEASURED, _at(6), Decimal("7"), None),
        staff_id=STAFF_ID,
    )
    _meter(repository, "third-meter")
    second_service = _service(conn, repository, writer, event_id="replacement-2")
    second = second_service.register_replacement(
        MeterReplacementInput(
            old_meter_id="new-meter",
            new_meter_id="third-meter",
            replaced_at=_at(8),
            old_final_reading=Decimal("9"),
            new_initial_reading=Decimal("1"),
            staff_id=STAFF_ID,
        )
    )
    create_plan(repository, "third-meter-following", _at(9), meter_id="third-meter")
    writer.save_manual_reading(
        ManualReadingInput(
            "third-meter-following", ResultStatus.MEASURED, _at(9), Decimal("3"), None
        ),
        staff_id=STAFF_ID,
    )
    monthly_state_before = (
        conn.execute(
            "SELECT * FROM meter_assignments WHERE measurement_definition_id = 'monthly-existing'"
        ).fetchall(),
        conn.execute(
            "SELECT * FROM planned_readings "
            "WHERE measurement_definition_id = 'monthly-existing' ORDER BY planned_reading_id"
        ).fetchall(),
        conn.execute(
            "SELECT * FROM reading_transactions WHERE planned_reading_id = "
            "'monthly-existing-reading'"
        ).fetchall(),
        conn.execute(
            "SELECT * FROM replacement_boundaries "
            "WHERE measurement_definition_id = 'monthly-existing'"
        ).fetchall(),
    )

    writer.save_manual_reading(
        ManualReadingInput(
            "old-meter-open", ResultStatus.MEASURED, old_open_at, Decimal("110"), None
        ),
        staff_id=STAFF_ID,
    )

    old_open = repository.get_planned_reading("old-meter-open")
    assert old_open is not None and old_open.task_state is PlannedReadingTaskState.COMPLETED
    assert conn.execute(
        "SELECT previous_measured_reading, previous_measured_planned_reading_id, "
        "old_meter_usage_delta FROM replacement_boundaries WHERE replacement_event_id = ?",
        (first.replacement_event_id,),
    ).fetchone() == ("110", "old-meter-open", "100")
    assert conn.execute(
        "SELECT previous_measured_reading, previous_measured_planned_reading_id, "
        "old_meter_usage_delta FROM replacement_boundaries WHERE replacement_event_id = ?",
        (second.replacement_event_id,),
    ).fetchone() == ("7", first_meter_reading, "40")
    assert conn.execute(
        "SELECT last_reading, usage_delta FROM reading_transactions "
        "WHERE planned_reading_id = 'third-meter-following'"
    ).fetchone() == ("1", "40")
    assert monthly_state_before == (
        conn.execute(
            "SELECT * FROM meter_assignments WHERE measurement_definition_id = 'monthly-existing'"
        ).fetchall(),
        conn.execute(
            "SELECT * FROM planned_readings "
            "WHERE measurement_definition_id = 'monthly-existing' ORDER BY planned_reading_id"
        ).fetchall(),
        conn.execute(
            "SELECT * FROM reading_transactions WHERE planned_reading_id = "
            "'monthly-existing-reading'"
        ).fetchall(),
        conn.execute(
            "SELECT * FROM replacement_boundaries "
            "WHERE measurement_definition_id = 'monthly-existing'"
        ).fetchall(),
    )


def test_correction_rolls_back_when_a_later_boundary_becomes_invalid(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    writer, _, first_service = _setup(conn, repository)
    first = first_service.register_replacement(_request())
    _meter(repository, "third-meter")
    second_service = _service(conn, repository, writer, event_id="second-replacement")
    second = second_service.register_replacement(
        MeterReplacementInput(
            old_meter_id="new-meter",
            replaced_at=_at(8),
            old_final_reading=Decimal("9"),
            new_initial_reading=Decimal("1"),
            staff_id=STAFF_ID,
            new_meter_id="third-meter",
        )
    )
    conn.execute("UPDATE meter_assignments SET rollover_value = NULL WHERE meter_id = 'new-meter'")
    before = _database_state(conn)

    with pytest.raises(ValidationError, match="ロールオーバー"):
        first_service.correct_replacement(
            MeterReplacementCorrectionInput(
                first.replacement_event_id,
                Decimal("120"),
                Decimal("10"),
                STAFF_ID,
                "後続境界エラー",
            )
        )

    assert _database_state(conn) == before
    assert conn.execute(
        "SELECT old_meter_usage_delta FROM replacement_boundaries WHERE replacement_event_id = ?",
        (second.replacement_event_id,),
    ).fetchone() == ("80",)


def test_registration_rechecks_and_rejects_bad_inputs_without_writes(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    writer, _, service = _setup(conn, repository)
    request = _request()
    preview = service.preview_replacement(request)
    assert preview.can_register
    writer.save_manual_reading(
        ManualReadingInput("open", ResultStatus.MEASURED, _at(7), Decimal("110"), None),
        staff_id=STAFF_ID,
    )
    before = _database_state(conn)
    with pytest.raises(ValidationError, match="非実測へ訂正"):
        service.register_replacement(request)
    assert _database_state(conn) == before
    with pytest.raises(InactiveMasterError):
        service.preview_replacement(replace(request, staff_id="999"))
    with pytest.raises(ValidationError, match="未来"):
        service.preview_replacement(replace(request, replaced_at=datetime(2030, 1, 1, tzinfo=UTC)))
    with pytest.raises(ValidationError, match="同じメーター"):
        service.preview_replacement(replace(request, new_meter_id=METER_ID))
    with pytest.raises(ValidationError, match="いずれか"):
        service.preview_replacement(replace(request, new_meter_id=None))


def test_replacement_reports_negative_boundary_and_invalid_conditions(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _, _, service = _setup(conn, repository)
    conn.execute(
        "UPDATE meter_assignments SET rollover_value = NULL WHERE meter_id = ?", (METER_ID,)
    )
    request = replace(_request(), old_final_reading=Decimal("90"))
    preview = service.preview_replacement(request)
    assert not preview.can_register and "ロールオーバー" in preview.errors[0]
    with pytest.raises(ValidationError, match="交換できません"):
        service.register_replacement(request)
    with pytest.raises(ValidationError, match="倍率"):
        service.preview_replacement(
            replace(
                _request(),
                new_terms={DEFINITION_ID: AssignmentCalculationTerms(Decimal("0"), None)},
            )
        )


def test_preview_rollover_uses_each_definition_reading(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _, _, service = _setup(conn, repository)
    request = replace(
        _request(),
        old_final_reading=None,
        new_initial_reading=None,
        definition_readings=(
            ReplacementDefinitionReading(DEFINITION_ID, Decimal("90"), Decimal("5")),
        ),
    )

    preview = service.preview_replacement(request)

    assert preview.can_register
    assert preview.definitions[0].old_usage_delta == Decimal("9900")
    assert preview.definitions[0].rollover_applied


@pytest.mark.parametrize("problem", ["inactive", "other-location", "assigned", "missing"])
def test_unusable_replacement_meter_is_rejected_without_writes(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository], problem: str
) -> None:
    conn, repository = file_database_repository
    _, _, service = _setup(conn, repository)
    if problem == "inactive":
        conn.execute("UPDATE physical_meters SET is_active = 0 WHERE meter_id = 'new-meter'")
    elif problem == "other-location":
        conn.execute(
            "UPDATE physical_meters SET location_id = 'elsewhere' WHERE meter_id = 'new-meter'"
        )
    elif problem == "assigned":
        repository.create_measurement_definition(
            MeasurementDefinitionCreateRequest(
                measurement_definition_id="other-definition",
                location_id=LOCATION_ID,
                display_name="別の測定対象",
                category=Category.WATER,
                unit="m3",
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
                initial_meter_id="new-meter",
            )
        )
    request = replace(_request(), new_meter_id="missing" if problem == "missing" else "new-meter")
    before = _database_state(conn)
    error_type = InactiveMasterError if problem in ("inactive", "missing") else ValidationError
    with pytest.raises(error_type):
        service.register_replacement(request)
    assert _database_state(conn) == before


def test_existing_monthly_assignment_on_replacement_meter_is_preserved(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _, _, service = _setup(conn, repository)
    repository.create_measurement_definition(
        MeasurementDefinitionCreateRequest(
            measurement_definition_id="monthly-existing",
            location_id=LOCATION_ID,
            display_name="既存月次",
            category=Category.WATER,
            unit="m3",
            value_schema=ValueSchema.DECIMAL_STRING,
            multiplier=Decimal("1"),
            decimal_places=2,
            warning_threshold=None,
            rollover_value=None,
            calculation_method=CalculationMethod.DELTA,
            reading_cycle=ReadingCycle.MONTHLY,
            purpose=Purpose.OPERATIONAL,
            generation_start_date=date(2026, 2, 1),
            initial_schedule_json=None,
            initial_meter_id="new-meter",
        )
    )

    preview = service.preview_replacement(_request())

    assert preview.can_register
    assert tuple(item.measurement_definition_id for item in preview.coexisting_definitions) == (
        "monthly-existing",
    )
    service.register_replacement(_request(), expected_preview=preview)
    rows = conn.execute(
        "SELECT measurement_definition_id, meter_id FROM meter_assignments "
        "ORDER BY measurement_definition_id"
    ).fetchall()
    assert ("monthly-existing", "new-meter") in rows
    assert (DEFINITION_ID, "new-meter") in rows


def test_pc_exchange_preserves_coexisting_assignment_slots_and_readings(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    writer, _, service = _setup(conn, repository)
    _create_assigned_definition(
        repository,
        measurement_definition_id="monthly-existing",
        reading_cycle=ReadingCycle.MONTHLY,
    )
    for planned_id, hour in (
        ("monthly-prior", 3),
        ("monthly-before", 4),
        ("monthly-after", 6),
    ):
        create_plan(
            repository,
            planned_id,
            _at(hour),
            meter_id="new-meter",
            measurement_definition_id="monthly-existing",
        )
    writer.save_manual_reading(
        ManualReadingInput("monthly-prior", ResultStatus.MEASURED, _at(3), Decimal("40"), None),
        staff_id=STAFF_ID,
    )
    writer.save_manual_reading(
        ManualReadingInput("monthly-before", ResultStatus.MEASURED, _at(4), Decimal("50"), None),
        staff_id=STAFF_ID,
    )
    assignment_before = conn.execute(
        "SELECT * FROM meter_assignments WHERE measurement_definition_id = 'monthly-existing'"
    ).fetchall()
    plans_before = conn.execute(
        "SELECT * FROM planned_readings "
        "WHERE measurement_definition_id = 'monthly-existing' ORDER BY scheduled_at"
    ).fetchall()
    results_before = conn.execute(
        "SELECT * FROM reading_transactions WHERE planned_reading_id IN "
        "('monthly-prior', 'monthly-before') ORDER BY planned_reading_id"
    ).fetchall()
    preview = service.preview_replacement(_request())

    service.register_replacement(_request(), expected_preview=preview)

    assert (
        conn.execute(
            "SELECT * FROM meter_assignments WHERE measurement_definition_id = 'monthly-existing'"
        ).fetchall()
        == assignment_before
    )
    assert (
        conn.execute(
            "SELECT * FROM planned_readings "
            "WHERE measurement_definition_id = 'monthly-existing' ORDER BY scheduled_at"
        ).fetchall()
        == plans_before
    )
    assert (
        conn.execute(
            "SELECT * FROM reading_transactions WHERE planned_reading_id IN "
            "('monthly-prior', 'monthly-before') ORDER BY planned_reading_id"
        ).fetchall()
        == results_before
    )
    assert conn.execute(
        "SELECT last_reading, usage_delta FROM reading_transactions "
        "WHERE planned_reading_id = 'monthly-before'"
    ).fetchone() == ("40", "10")
    nonmeasured = repository.get_planned_reading("nonmeasured")
    open_target = repository.get_planned_reading("open")
    monthly_after = repository.get_planned_reading("monthly-after")
    assert nonmeasured is not None and nonmeasured.task_state is PlannedReadingTaskState.SUPERSEDED
    assert open_target is not None and open_target.task_state is PlannedReadingTaskState.SUPERSEDED
    assert monthly_after is not None and monthly_after.task_state is PlannedReadingTaskState.OPEN
    assert conn.execute(
        "SELECT DISTINCT measurement_definition_id FROM replacement_boundaries"
    ).fetchall() == [(DEFINITION_ID,)]
    assert check_business_integrity(conn) == []


@pytest.mark.parametrize(
    ("target_cycle", "existing_cycle", "conflicts"),
    [
        (ReadingCycle.DAILY_1X, ReadingCycle.MONTHLY, False),
        (ReadingCycle.MONTHLY, ReadingCycle.DAILY_3X, False),
        (ReadingCycle.DAILY_1X, ReadingCycle.WEEKLY, False),
        (ReadingCycle.DAILY_1X, ReadingCycle.DAILY_1X, True),
        (ReadingCycle.DAILY_1X, ReadingCycle.DAILY_2X, True),
        (ReadingCycle.DAILY_1X, ReadingCycle.DAILY_3X, True),
    ],
)
def test_replacement_conflicts_only_with_matching_cycle_group(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    target_cycle: ReadingCycle,
    existing_cycle: ReadingCycle,
    conflicts: bool,
) -> None:
    conn, repository = file_database_repository
    _, _, service = _setup(conn, repository)
    conn.execute(
        "UPDATE measurement_definitions SET reading_cycle = ? WHERE measurement_definition_id = ?",
        (target_cycle.value, DEFINITION_ID),
    )
    _create_assigned_definition(
        repository,
        measurement_definition_id="existing-cycle",
        reading_cycle=existing_cycle,
    )

    if conflicts:
        before = _database_state(conn)
        with pytest.raises(ValidationError, match="同じ周期グループ"):
            service.preview_replacement(_request())
        with pytest.raises(ValidationError, match="同じ周期グループ"):
            service.register_replacement(_request())
        assert _database_state(conn) == before
    else:
        preview = service.preview_replacement(_request())
        assert preview.can_register
        assert tuple(item.measurement_definition_id for item in preview.coexisting_definitions) == (
            "existing-cycle",
        )


def test_same_cycle_conflicts_regardless_of_other_definition_attributes(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _, _, service = _setup(conn, repository)
    _create_assigned_definition(
        repository,
        measurement_definition_id="billing-electricity-raw",
        reading_cycle=ReadingCycle.DAILY_3X,
        purpose=Purpose.BILLING,
        category=Category.ELECTRICITY,
        calculation_method=CalculationMethod.RAW_ONLY,
    )

    with pytest.raises(ValidationError, match="同じ周期グループ"):
        service.preview_replacement(_request())


def test_preview_rejects_assignment_added_after_preview(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _, _, service = _setup(conn, repository)
    preview = service.preview_replacement(_request())
    repository.create_measurement_definition(
        MeasurementDefinitionCreateRequest(
            measurement_definition_id="monthly-added-later",
            location_id=LOCATION_ID,
            display_name="後から追加した月次",
            category=Category.WATER,
            unit="m3",
            value_schema=ValueSchema.DECIMAL_STRING,
            multiplier=Decimal("1"),
            decimal_places=2,
            warning_threshold=None,
            rollover_value=None,
            calculation_method=CalculationMethod.DELTA,
            reading_cycle=ReadingCycle.MONTHLY,
            purpose=Purpose.OPERATIONAL,
            generation_start_date=date(2026, 2, 1),
            initial_schedule_json=None,
            initial_meter_id="new-meter",
        )
    )
    before = _database_state(conn)

    with pytest.raises(ValidationError, match="再度プレビュー"):
        service.register_replacement(_request(), expected_preview=preview)

    assert _database_state(conn) == before


def test_register_after_same_cycle_assignment_is_added_requires_new_preview(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _, _, service = _setup(conn, repository)
    preview = service.preview_replacement(_request())
    _create_assigned_definition(
        repository,
        measurement_definition_id="daily-added-after-preview",
        reading_cycle=ReadingCycle.DAILY_2X,
    )
    before = _database_state(conn)

    with pytest.raises(ValidationError, match="再度プレビュー"):
        service.register_replacement(_request(), expected_preview=preview)

    assert _database_state(conn) == before


def test_repository_reflection_rejects_same_cycle_atomically(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _, _, _ = _setup(conn, repository)
    repository.create_measurement_definition(
        MeasurementDefinitionCreateRequest(
            measurement_definition_id="daily-added",
            location_id=LOCATION_ID,
            display_name="防御用日次",
            category=Category.WATER,
            unit="m3",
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
            initial_meter_id="new-meter",
        )
    )
    before = _database_state(conn)
    request = ReplacementUpsertRequest(
        replacement_event_id="defensive-replacement",
        location_id=LOCATION_ID,
        old_meter_id=METER_ID,
        new_meter_id="new-meter",
        replaced_at=_at(5),
        client_updated_at=_at(5),
        old_final_reading=None,
        new_initial_reading=None,
        updated_by="テスト担当",
        note="防御",
        definition_readings=(
            ReplacementDefinitionReading(DEFINITION_ID, Decimal("120"), Decimal("5")),
        ),
    )

    with pytest.raises(ValidationError, match="同じ周期グループ"), transaction(conn):
        outcome = repository.upsert_replacement(request)
        assert outcome.accepted
        repository.reflect_verified_replacement(
            request,
            {DEFINITION_ID: AssignmentCalculationTerms(Decimal("20"), Decimal("50"))},
        )

    assert _database_state(conn) == before


@pytest.mark.parametrize(
    ("effective_from", "effective_to", "can_register"),
    [(_at(6), None, False), (_at(4), _at(5), True)],
)
def test_existing_daily_assignment_future_or_exact_end_controls_conflict(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    effective_from: datetime,
    effective_to: datetime | None,
    can_register: bool,
) -> None:
    conn, repository = file_database_repository
    _, _, service = _setup(conn, repository)
    repository.create_measurement_definition(
        MeasurementDefinitionCreateRequest(
            measurement_definition_id="daily-existing",
            location_id=LOCATION_ID,
            display_name="既存日次",
            category=Category.WATER,
            unit="m3",
            value_schema=ValueSchema.DECIMAL_STRING,
            multiplier=Decimal("1"),
            decimal_places=2,
            warning_threshold=None,
            rollover_value=None,
            calculation_method=CalculationMethod.DELTA,
            reading_cycle=ReadingCycle.DAILY_2X,
            purpose=Purpose.OPERATIONAL,
            generation_start_date=date(2026, 2, 1),
            initial_schedule_json=None,
            initial_meter_id="new-meter",
        )
    )
    conn.execute(
        "UPDATE meter_assignments SET effective_from = ?, effective_to = ? "
        "WHERE measurement_definition_id = 'daily-existing'",
        (
            utc_now_str(effective_from),
            utc_now_str(effective_to) if effective_to is not None else None,
        ),
    )
    before = _database_state(conn)

    if can_register:
        preview = service.preview_replacement(_request())
        assert preview.can_register
        assert preview.coexisting_definitions == ()
    else:
        with pytest.raises(ValidationError, match="同じ周期グループ"):
            service.preview_replacement(_request())
        assert _database_state(conn) == before


def test_future_assignment_with_a_different_cycle_group_is_allowed(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _, _, service = _setup(conn, repository)
    _create_assigned_definition(
        repository,
        measurement_definition_id="future-monthly",
        reading_cycle=ReadingCycle.MONTHLY,
    )
    conn.execute(
        "UPDATE meter_assignments SET effective_from = ? "
        "WHERE measurement_definition_id = 'future-monthly'",
        (utc_now_str(_at(6)),),
    )

    preview = service.preview_replacement(_request())

    assert preview.can_register
    assert tuple(item.measurement_definition_id for item in preview.coexisting_definitions) == (
        "future-monthly",
    )


def test_multiple_daily_targets_do_not_self_conflict(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _, _, service = _setup(conn, repository)
    repository.create_measurement_definition(
        MeasurementDefinitionCreateRequest(
            measurement_definition_id="daily-second",
            location_id=LOCATION_ID,
            display_name="交換対象日次2",
            category=Category.WATER,
            unit="m3",
            value_schema=ValueSchema.DECIMAL_STRING,
            multiplier=Decimal("1"),
            decimal_places=2,
            warning_threshold=None,
            rollover_value=None,
            calculation_method=CalculationMethod.DELTA,
            reading_cycle=ReadingCycle.DAILY_3X,
            purpose=Purpose.OPERATIONAL,
            generation_start_date=date(2026, 2, 1),
            initial_schedule_json=None,
            initial_meter_id=METER_ID,
        )
    )

    request = replace(
        _request(),
        old_final_reading=None,
        new_initial_reading=None,
        definition_readings=(
            ReplacementDefinitionReading(DEFINITION_ID, Decimal("120"), Decimal("5")),
            ReplacementDefinitionReading("daily-second", Decimal("120"), Decimal("5")),
        ),
    )
    preview = service.preview_replacement(request)

    assert preview.can_register


def test_duplicate_generated_replacement_event_id_is_rejected_atomically(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    writer, _, service = _setup(conn, repository)
    service.register_replacement(_request())
    _meter(repository, "third-meter")
    duplicated = _service(conn, repository, writer, event_id="replacement-id")
    request = MeterReplacementInput(
        old_meter_id="new-meter",
        new_meter_id="third-meter",
        replaced_at=_at(6),
        old_final_reading=Decimal("6"),
        new_initial_reading=Decimal("1"),
        staff_id=STAFF_ID,
    )
    before = _database_state(conn)
    with pytest.raises(ValidationError, match="交換イベント ID は既に登録"):
        duplicated.register_replacement(request)
    assert _database_state(conn) == before


def test_subsequent_assignment_on_one_definition_rejects_the_whole_replacement(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _, _, service = _setup(conn, repository)
    _meter(repository, "later-meter")
    repository.create_measurement_definition(
        MeasurementDefinitionCreateRequest(
            measurement_definition_id="second-definition",
            location_id=LOCATION_ID,
            display_name="別測定",
            category=Category.WATER,
            unit="m3",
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
            initial_meter_id=METER_ID,
        )
    )
    conn.execute(
        "UPDATE meter_assignments SET effective_to = '2026-02-04 08:00:00' "
        "WHERE measurement_definition_id = 'second-definition'"
    )
    conn.execute(
        "INSERT INTO meter_assignments "
        "(measurement_definition_id, meter_id, effective_from, multiplier) VALUES (?, ?, ?, ?)",
        ("second-definition", "later-meter", "2026-02-04 08:00:00", "1"),
    )
    before = _database_state(conn)
    with pytest.raises(ValidationError, match="後に割当切替"):
        service.register_replacement(_request())
    assert _database_state(conn) == before


@pytest.mark.parametrize(
    ("corruption", "message"),
    [
        ("open-result", "未完了枠に結果"),
        ("completed-missing", "完了枠の結果"),
        ("nonmeasured-value", "非実測結果に値"),
        ("replaced-result", "既存の交換結果"),
    ],
)
def test_inconsistent_or_unresolved_old_results_are_rejected(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    corruption: str,
    message: str,
) -> None:
    conn, repository = file_database_repository
    writer, _, service = _setup(conn, repository)
    if corruption == "completed-missing":
        conn.execute(
            "UPDATE planned_readings SET task_state = 'completed' WHERE planned_reading_id = 'open'"
        )
    else:
        writer.save_manual_reading(
            ManualReadingInput("open", ResultStatus.SKIPPED, _at(7), None, None),
            staff_id=STAFF_ID,
        )
        if corruption == "open-result":
            conn.execute(
                "UPDATE planned_readings SET task_state = 'open' WHERE planned_reading_id = 'open'"
            )
        elif corruption == "nonmeasured-value":
            conn.execute(
                "UPDATE reading_transactions SET raw_reading = '1' "
                "WHERE planned_reading_id = 'open'"
            )
        else:
            conn.execute(
                "UPDATE reading_transactions SET result_status = 'replaced' "
                "WHERE planned_reading_id = 'open'"
            )
    before = _database_state(conn)
    with pytest.raises(ValidationError, match=message):
        service.register_replacement(_request())
    assert _database_state(conn) == before


def test_correction_of_an_earlier_replacement_preserves_later_assignment_conditions(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    writer, _, service = _setup(conn, repository)
    first = service.register_replacement(_request())
    first_source = repository.get_planned_reading("nonmeasured")
    second_source = repository.get_planned_reading("open")
    assert first_source is not None and first_source.superseded_by_planned_reading_id is not None
    assert second_source is not None and second_source.superseded_by_planned_reading_id is not None
    first_slot = first_source.superseded_by_planned_reading_id
    next_slot = second_source.superseded_by_planned_reading_id
    writer.save_manual_reading(
        ManualReadingInput(first_slot, ResultStatus.MEASURED, _at(6), Decimal("8"), None),
        staff_id=STAFF_ID,
    )
    _meter(repository, "third-meter")
    second_service = _service(conn, repository, writer, event_id="replacement-2")
    second_service.register_replacement(
        MeterReplacementInput(
            old_meter_id="new-meter",
            new_meter_id="third-meter",
            replaced_at=_at(7),
            old_final_reading=Decimal("9"),
            new_initial_reading=Decimal("2"),
            staff_id=STAFF_ID,
            new_terms={DEFINITION_ID: AssignmentCalculationTerms(Decimal("30"), Decimal("100"))},
        )
    )
    second_old = repository.get_planned_reading(next_slot)
    assert second_old is not None and second_old.superseded_by_planned_reading_id is not None
    third_slot = second_old.superseded_by_planned_reading_id
    writer.save_manual_reading(
        ManualReadingInput(third_slot, ResultStatus.MEASURED, _at(7), Decimal("4"), None),
        staff_id=STAFF_ID,
    )
    service.correct_replacement(
        MeterReplacementCorrectionInput(
            first.replacement_event_id, Decimal("130"), Decimal("6"), STAFF_ID
        )
    )
    assert conn.execute(
        "SELECT replacement_event_id, old_meter_usage_delta FROM replacement_boundaries "
        "ORDER BY replacement_event_id"
    ).fetchall() == [("replacement-2", "20"), ("replacement-id", "300")]
    assert conn.execute(
        "SELECT planned_reading_id, usage_delta FROM reading_transactions "
        "WHERE planned_reading_id IN (?, ?) ORDER BY planned_reading_id",
        (first_slot, third_slot),
    ).fetchall() == sorted([(first_slot, "40"), (third_slot, "60")])


def test_preview_rollover_uses_previous_replacement_initial_when_no_reading_exists(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    writer, _, service = _setup(conn, repository)
    service.register_replacement(_request())
    _meter(repository, "third-meter")
    next_service = _service(conn, repository, writer, event_id="replacement-2")
    request = MeterReplacementInput(
        old_meter_id="new-meter",
        new_meter_id="third-meter",
        replaced_at=_at(6),
        old_final_reading=Decimal("1"),
        new_initial_reading=Decimal("2"),
        staff_id=STAFF_ID,
    )
    preview = next_service.preview_replacement(request)
    assert preview.can_register
    assert preview.definitions[0].rollover_applied
    assert preview.definitions[0].old_usage_delta == Decimal("920")
    next_service.register_replacement(request)
    assert conn.execute(
        "SELECT old_meter_usage_delta FROM replacement_boundaries "
        "WHERE replacement_event_id = 'replacement-2'"
    ).fetchone() == ("920",)


def test_replacement_normalizes_event_and_assignment_times_to_seconds(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    _, _, service = _setup(conn, repository)
    event = service.register_replacement(
        replace(_request(), replaced_at=_at(5) + timedelta(microseconds=500000))
    )
    assert event.replaced_at == _at(5)
    assert (
        conn.execute(
            "SELECT e.replaced_at, b.replaced_at, b.new_assignment_effective_from "
            "FROM replacement_events e JOIN replacement_boundaries b USING (replacement_event_id)"
        ).fetchone()
        == ("2026-02-04 05:00:00",) * 3
    )


def test_correction_recalculation_failure_rolls_back_event_and_boundary(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    conn, repository = file_database_repository
    writer, _, service = _setup(conn, repository)
    event = service.register_replacement(_request())
    old = repository.get_planned_reading("nonmeasured")
    assert old is not None and old.superseded_by_planned_reading_id is not None
    writer.save_manual_reading(
        ManualReadingInput(
            old.superseded_by_planned_reading_id,
            ResultStatus.MEASURED,
            _at(6),
            Decimal("8"),
            None,
        ),
        staff_id=STAFF_ID,
    )
    conn.execute("UPDATE meter_assignments SET rollover_value = NULL WHERE meter_id = 'new-meter'")
    before = _database_state(conn)
    with pytest.raises(ValidationError, match="ロールオーバー"):
        service.correct_replacement(
            MeterReplacementCorrectionInput(
                event.replacement_event_id, Decimal("130"), Decimal("9"), STAFF_ID
            )
        )
    assert _database_state(conn) == before
    assert not conn.in_transaction


@pytest.mark.parametrize("stage", ["reflection", "recalculation"])
def test_registration_failure_rolls_back_new_meter_and_all_exchange_effects(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    monkeypatch: pytest.MonkeyPatch,
    stage: str,
) -> None:
    conn, repository = file_database_repository
    writer, _, service = _setup(conn, repository)
    request = replace(
        _request(),
        new_meter_id=None,
        new_meter=MeterMasterCreateInput(
            meter_name="新規", category=Category.WATER, location_id=LOCATION_ID
        ),
    )
    before = _database_state(conn)
    if stage == "reflection":
        original = repository.reflect_verified_replacement

        def fail_reflection(
            saved: ReplacementUpsertRequest, terms: dict[str, AssignmentCalculationTerms]
        ) -> None:
            original(saved, terms)
            raise RuntimeError("交換反映後の障害")

        monkeypatch.setattr(repository, "reflect_verified_replacement", fail_reflection)
    else:
        original_calculation = writer.recalculate_after_replacement

        def fail_calculation(saved: ReplacementUpsertRequest) -> None:
            original_calculation(saved)
            raise RuntimeError("再計算後の障害")

        monkeypatch.setattr(writer, "recalculate_after_replacement", fail_calculation)
    with pytest.raises(RuntimeError, match="障害"):
        service.register_replacement(request)
    assert _database_state(conn) == before
    assert repository.get_meter_master("created-meter") is None
    assert not conn.in_transaction


def test_replacement_commit_failure_rolls_back_everything(tmp_path: Path) -> None:
    class CommitFailingConnection(sqlite3.Connection):
        fail_commit = False

        def execute(self, sql, parameters=()):
            if self.fail_commit and sql.strip().upper() == "COMMIT":
                raise sqlite3.OperationalError("simulated commit failure")
            return super().execute(sql, parameters)

    conn = sqlite3.connect(
        tmp_path / "replacement.db", autocommit=True, factory=CommitFailingConnection
    )
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        create_schema(conn)
        bootstrap_default_settings(conn)
        repository = SQLiteRepository(conn)
        _, _, service = _setup(conn, repository)
        before = _database_state(conn)
        conn.fail_commit = True
        with pytest.raises(sqlite3.OperationalError, match="simulated commit failure"):
            service.register_replacement(_request())
        assert _database_state(conn) == before
        assert not conn.in_transaction
    finally:
        conn.close()


def test_replacement_correction_commit_failure_rolls_back_everything(tmp_path: Path) -> None:
    class CommitFailingConnection(sqlite3.Connection):
        fail_commit = False

        def execute(self, sql, parameters=()):
            if self.fail_commit and sql.strip().upper() == "COMMIT":
                raise sqlite3.OperationalError("simulated commit failure")
            return super().execute(sql, parameters)

    conn = sqlite3.connect(
        tmp_path / "correction.db", autocommit=True, factory=CommitFailingConnection
    )
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        create_schema(conn)
        bootstrap_default_settings(conn)
        repository = SQLiteRepository(conn)
        _, _, service = _setup(conn, repository)
        event = service.register_replacement(_request())
        before = _database_state(conn)
        conn.fail_commit = True
        with pytest.raises(sqlite3.OperationalError, match="simulated commit failure"):
            service.correct_replacement(
                MeterReplacementCorrectionInput(
                    event.replacement_event_id, Decimal("130"), Decimal("6"), STAFF_ID
                )
            )
        assert _database_state(conn) == before
        assert not conn.in_transaction
    finally:
        conn.close()
