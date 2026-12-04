from __future__ import annotations

import sqlite3
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from functools import partial
from pathlib import Path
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
    NegativeUsageDeltaError,
    SupersededPlannedReadingError,
    ValidationError,
)
from meter_reading_mini.core.meter_reading_sync import MeterReadingSyncService
from meter_reading_mini.core.meter_reading_sync_repositories import (
    CalculatedUsageUpdate,
    DailySchedule,
    HistoricalMeasuredReadingRecord,
    ManualReadingInput,
    MeasurementDefinitionCreateRequest,
    MeasurementDefinitionLinkRecord,
    MeasurementDefinitionRecord,
    MeterMasterCreateRequest,
    PlannedReadingRecord,
    ReadingUpsertRequest,
    ReplacementBoundaryCalculationUpdate,
    ReplacementBoundaryRecord,
    ReplacementDefinitionReading,
    ReplacementUpsertRequest,
    ResultSource,
    ScheduleItem,
    UpsertDisposition,
    UpsertOutcome,
)
from meter_reading_mini.core.mobile_reading import MobileReadingResult
from meter_reading_mini.core.mobile_reading_import import (
    MobileReadingDisposition,
    MobileReadingImportService,
    MobileReadingPreviewChangedError,
    MobileReadingRejectCode,
)
from meter_reading_mini.core.reading_link import (
    LinkAwareRecomposition,
    ReadingLinkReconciler,
    list_linked_planned_readings,
    resolve_source_planned_reading,
)
from meter_reading_mini.core.reading_preview import ReadingPreviewService
from meter_reading_mini.core.reading_signature import verify_meter_reading_signature
from meter_reading_mini.core.reading_write_orchestration import ReadingWriteOrchestrationService
from meter_reading_mini.core.usage_delta_calculation import (
    UsageDeltaCalculationResult,
    UsageDeltaCalculationService,
)
from meter_reading_mini.core.virtual_reading_history import (
    VirtualReadingHistory,
    VirtualRecalculationError,
    VirtualRecalculationStage,
)
from meter_reading_mini.db.bootstrap_seeds import bootstrap_default_settings
from meter_reading_mini.db.connection import transaction
from meter_reading_mini.db.migrations import create_schema
from meter_reading_mini.db.repositories import SQLiteRepository

from .reading_service_helpers import (
    DEFINITION_ID,
    LOCATION_ID,
    METER_ID,
    SHEET_ID,
    STAFF_ID,
    build_services,
    confirmation_context,
    create_plan,
    mobile_submission,
    sync_request,
)


def _at(hour: int) -> datetime:
    return datetime(2026, 2, 4, hour, tzinfo=UTC)


def _request(
    slot: str,
    raw: str | None,
    hour: int,
    *,
    status: ResultStatus = ResultStatus.MEASURED,
) -> ReadingUpsertRequest:
    return ReadingUpsertRequest(
        planned_reading_id=slot,
        measurement_definition_id=DEFINITION_ID,
        result_status=status,
        recorded_at=_at(hour),
        client_updated_at=datetime(2026, 2, 6, tzinfo=UTC) + timedelta(hours=hour),
        raw_reading=Decimal(raw) if raw is not None else None,
        structured_payload_json=None,
        updated_by="試験担当",
        signature=f"署名-{slot}",
        note=None,
        device_id=SHEET_ID,
        result_source=ResultSource.MOBILE_HTML,
    )


def _manual(slot: str, raw: str, hour: int) -> ManualReadingInput:
    return ManualReadingInput(slot, ResultStatus.MEASURED, _at(hour), Decimal(raw), None)


def _create_meter(repository: SQLiteRepository, meter_id: str) -> None:
    repository.create_meter_master(
        MeterMasterCreateRequest(
            meter_id=meter_id,
            location_id=LOCATION_ID,
            location_name="試験場所",
            meter_name="交換用メーター",
            category=Category.WATER,
        )
    )


def _replace_meter(
    conn: sqlite3.Connection,
    repository: SQLiteRepository,
    writer: ReadingWriteOrchestrationService,
    *,
    event_id: str,
    old_meter: str,
    new_meter: str,
    hour: int,
    final: str,
    initial: str | None,
) -> None:
    request = ReplacementUpsertRequest(
        replacement_event_id=event_id,
        location_id=LOCATION_ID,
        old_meter_id=old_meter,
        new_meter_id=new_meter,
        replaced_at=_at(hour),
        client_updated_at=_at(hour),
        old_final_reading=None,
        new_initial_reading=None,
        updated_by="試験担当",
        note=None,
        definition_readings=(
            ReplacementDefinitionReading(
                DEFINITION_ID, Decimal(final), Decimal(initial) if initial is not None else None
            ),
        ),
    )
    with transaction(conn):
        repository.upsert_replacement(request)
        repository.reflect_replacement(request)
        writer.recalculate_after_replacement(request)


def _create_other_definition(
    repository: SQLiteRepository,
    *,
    structured: bool = False,
) -> None:
    repository.create_measurement_definition(
        MeasurementDefinitionCreateRequest(
            measurement_definition_id="other-definition",
            location_id=LOCATION_ID,
            display_name="別の測定対象",
            category=Category.WATER,
            unit="m3",
            value_schema=(
                ValueSchema.POWER_FACTOR_PERCENT_PHASE if structured else ValueSchema.DECIMAL_STRING
            ),
            multiplier=Decimal("1"),
            decimal_places=None if structured else 2,
            warning_threshold=None,
            rollover_value=None,
            calculation_method=CalculationMethod.RAW_ONLY
            if structured
            else CalculationMethod.DELTA,
            reading_cycle=ReadingCycle.DAILY_1X,
            purpose=Purpose.OPERATIONAL,
            generation_start_date=date(2026, 2, 1),
            initial_schedule_json=None,
            initial_meter_id=METER_ID,
        )
    )


def _linked_pair(
    conn: sqlite3.Connection, repository: SQLiteRepository
) -> tuple[ReadingWriteOrchestrationService, MeterReadingSyncService]:
    writer, sync = build_services(conn, repository, enable_links=True)
    _create_other_definition(repository)
    repository.append_measurement_definition_link(
        MeasurementDefinitionLinkRecord(
            "other-definition", date(2026, 2, 4), DEFINITION_ID, STAFF_ID, "担当", None, _at(4)
        )
    )
    create_plan(repository, "source", _at(8))
    create_plan(repository, "linked", _at(8), measurement_definition_id="other-definition")
    return writer, sync


def _importer(
    conn: sqlite3.Connection, repository: SQLiteRepository, sync: MeterReadingSyncService
) -> MobileReadingImportService:
    return MobileReadingImportService(
        repository,
        sync_service=sync,
        transaction_factory=partial(transaction, conn),
        link_repository=repository,
    )


def _second_linked_definition(conn: sqlite3.Connection, repository: SQLiteRepository) -> None:
    conn.execute(
        "INSERT INTO measurement_definitions "
        "SELECT 'second-definition', location_id, meter_id, display_name, category, unit, "
        "value_schema, multiplier, decimal_places, warning_threshold, rollover_value, "
        "calculation_method, reading_cycle, purpose, generation_start_date, is_active "
        "FROM measurement_definitions WHERE measurement_definition_id = 'other-definition'"
    )
    conn.execute(
        "INSERT INTO meter_assignments "
        "SELECT 'second-definition', meter_id, effective_from, effective_to, multiplier, "
        "rollover_value, initial_reading FROM meter_assignments "
        "WHERE measurement_definition_id = 'other-definition'"
    )
    repository.append_measurement_definition_link(
        MeasurementDefinitionLinkRecord(
            "second-definition", date(2026, 2, 4), DEFINITION_ID, STAFF_ID, "担当", None, _at(4)
        )
    )


def test_linked_sync_savepoint_preserves_other_accepted_rows(
    memory_conn: sqlite3.Connection,
    sqlite_repository: SQLiteRepository,
) -> None:
    writer, sync = _linked_pair(memory_conn, sqlite_repository)
    previous_at = datetime(2026, 2, 3, 8, tzinfo=UTC)
    create_plan(
        sqlite_repository,
        "linked-previous",
        previous_at,
        measurement_definition_id="other-definition",
    )
    writer.save_manual_reading(
        ManualReadingInput(
            "linked-previous", ResultStatus.MEASURED, previous_at, Decimal("100"), None
        ),
        staff_id=STAFF_ID,
    )
    create_plan(sqlite_repository, "independent", datetime(2026, 2, 5, 8, tzinfo=UTC))
    response = sync.sync(
        sync_request(mobile_submission("source", "90"), mobile_submission("independent", "110")),
        confirmation_context(),
    )
    assert response.accepted_reading_items == 1
    assert len(response.rejected_reading_items) == 1
    assert response.rejected_reading_items[0].planned_reading_id == "source"
    assert memory_conn.execute(
        "SELECT planned_reading_id, raw_reading FROM reading_transactions "
        "ORDER BY planned_reading_id"
    ).fetchall() == [("independent", "110"), ("linked-previous", "100")]
    assert memory_conn.execute(
        "SELECT planned_reading_id, task_state FROM planned_readings "
        "WHERE planned_reading_id IN ('source', 'linked') ORDER BY planned_reading_id"
    ).fetchall() == [("linked", "open"), ("source", "open")]


def test_linked_sync_savepoint_rolls_back_after_linked_recalculation(
    memory_conn: sqlite3.Connection,
    sqlite_repository: SQLiteRepository,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    writer, sync = _linked_pair(memory_conn, sqlite_repository)
    create_plan(sqlite_repository, "independent", datetime(2026, 2, 5, 8, tzinfo=UTC))
    recalculate = writer._recalculate_following_measured_readings

    def fail_after_recalculation(
        definition: MeasurementDefinitionRecord,
        planned: PlannedReadingRecord,
        *,
        after_scheduled_at: datetime,
    ) -> None:
        recalculate(definition, planned, after_scheduled_at=after_scheduled_at)
        if planned.planned_reading_id == "linked":
            raise ValidationError("連動先再計算の障害")

    monkeypatch.setattr(
        writer, "_recalculate_following_measured_readings", fail_after_recalculation
    )
    response = sync.sync(
        sync_request(mobile_submission("source", "20"), mobile_submission("independent", "30")),
        confirmation_context(),
    )
    assert response.accepted_reading_items == 1
    assert len(response.rejected_reading_items) == 1
    assert response.rejected_reading_items[0].planned_reading_id == "source"
    assert memory_conn.execute(
        "SELECT planned_reading_id FROM reading_transactions"
    ).fetchall() == [("independent",)]
    assert memory_conn.execute(
        "SELECT planned_reading_id, task_state FROM planned_readings "
        "WHERE planned_reading_id IN ('source', 'linked') ORDER BY planned_reading_id"
    ).fetchall() == [("linked", "open"), ("source", "open")]


@pytest.mark.parametrize("source_state", ["missing", "superseded"])
def test_linked_inputs_reject_missing_or_superseded_source(
    memory_conn: sqlite3.Connection,
    sqlite_repository: SQLiteRepository,
    source_state: str,
) -> None:
    writer, sync = _linked_pair(memory_conn, sqlite_repository)
    if source_state == "missing":
        memory_conn.execute("DELETE FROM planned_readings WHERE planned_reading_id = 'source'")
    else:
        memory_conn.execute(
            "UPDATE planned_readings SET task_state = 'superseded', "
            "close_reason = 'schedule_recomposed', closed_at = '2026-02-04 10:00:00' "
            "WHERE planned_reading_id = 'source'"
        )
    preview_service = ReadingPreviewService(
        sqlite_repository,
        sqlite_repository,
        sqlite_repository,
        sqlite_repository,
        sqlite_repository,
        sqlite_repository,
        now_provider=lambda: _at(14),
        link_repository=sqlite_repository,
    )
    before = tuple(memory_conn.iterdump())
    with pytest.raises(ValidationError, match="連動元の予定枠"):
        preview_service.preview_manual_reading(_manual("linked", "20", 8))
    with pytest.raises(ValidationError, match="連動元の予定枠"):
        writer.save_manual_reading(_manual("linked", "20", 8), staff_id=STAFF_ID)
    result = MobileReadingResult(sheet_id=SHEET_ID, entries=(mobile_submission("linked", "20"),))
    preview = _importer(memory_conn, sqlite_repository, sync).preview(result)
    assert preview.summary.rejected == 1
    assert not preview.can_commit
    assert tuple(memory_conn.iterdump()) == before


def test_linked_superseded_input_is_rejected(
    memory_conn: sqlite3.Connection,
    sqlite_repository: SQLiteRepository,
) -> None:
    writer, sync = _linked_pair(memory_conn, sqlite_repository)
    memory_conn.execute(
        "UPDATE planned_readings SET task_state = 'superseded', "
        "close_reason = 'schedule_recomposed', closed_at = '2026-02-04 10:00:00' "
        "WHERE planned_reading_id = 'linked'"
    )
    request = replace(_request("linked", "20", 8), measurement_definition_id="other-definition")
    with pytest.raises(SupersededPlannedReadingError), transaction(memory_conn):
        writer.upsert_reading(request)
    with pytest.raises(SupersededPlannedReadingError):
        writer.save_manual_reading(_manual("linked", "20", 8), staff_id=STAFF_ID)
    preview_service = ReadingPreviewService(
        sqlite_repository,
        sqlite_repository,
        sqlite_repository,
        sqlite_repository,
        sqlite_repository,
        sqlite_repository,
        now_provider=lambda: _at(14),
        link_repository=sqlite_repository,
    )
    with pytest.raises(SupersededPlannedReadingError):
        preview_service.preview_manual_reading(_manual("linked", "20", 8))
    result = MobileReadingResult(sheet_id=SHEET_ID, entries=(mobile_submission("linked", "20"),))
    assert _importer(memory_conn, sqlite_repository, sync).preview(result).summary.rejected == 1


@pytest.mark.parametrize(
    "status", [ResultStatus.SKIPPED, ResultStatus.UNREACHABLE, ResultStatus.METER_FAULT]
)
def test_manual_nonmeasured_linked_input_revives_both_slots(
    memory_conn: sqlite3.Connection,
    sqlite_repository: SQLiteRepository,
    status: ResultStatus,
) -> None:
    writer, _ = _linked_pair(memory_conn, sqlite_repository)
    memory_conn.execute(
        "UPDATE planned_readings SET task_state = 'auto_closed', "
        "close_reason = 'cutoff_elapsed', closed_at = '2026-02-05 00:00:00' "
        "WHERE planned_reading_id IN ('source', 'linked')"
    )
    writer.save_manual_reading(
        ManualReadingInput("linked", status, _at(8), None, None, "確認"),
        staff_id=STAFF_ID,
    )
    assert memory_conn.execute(
        "SELECT p.planned_reading_id, p.task_state, r.result_status, r.raw_reading, "
        "r.usage_delta, r.note, r.linked_source_planned_reading_id "
        "FROM planned_readings p JOIN reading_transactions r USING (planned_reading_id) "
        "ORDER BY p.planned_reading_id"
    ).fetchall() == [
        ("linked", "completed", status.value, None, None, "確認", "source"),
        ("source", "completed", status.value, None, None, "確認", None),
    ]


@pytest.mark.parametrize("initial", [None, "5"])
@pytest.mark.parametrize("path", ["manual", "mobile"])
def test_linked_first_reading_uses_linked_assignment_initial(
    memory_conn: sqlite3.Connection,
    sqlite_repository: SQLiteRepository,
    initial: str | None,
    path: str,
) -> None:
    writer, sync = _linked_pair(memory_conn, sqlite_repository)
    memory_conn.execute(
        "UPDATE meter_assignments SET initial_reading = ?, multiplier = '2' "
        "WHERE measurement_definition_id = 'other-definition'",
        (initial,),
    )
    if path == "manual":
        writer.save_manual_reading(_manual("source", "20", 8), staff_id=STAFF_ID)
    else:
        importer = _importer(memory_conn, sqlite_repository, sync)
        result = MobileReadingResult(
            sheet_id=SHEET_ID, entries=(mobile_submission("source", "20"),)
        )
        preview = importer.preview(result)
        assert preview.can_commit
        assert preview.summary.linked_copies == 1
        assert preview.rows[0].linked_rows[0].target.planned_reading_id == "linked"
        assert preview.rows[0].linked_rows[0].final.result is not None
        assert preview.rows[0].linked_rows[0].final.result.raw_reading == Decimal("20")
        importer.commit(result, preview, staff_id=STAFF_ID)
    assert memory_conn.execute(
        "SELECT last_reading, usage_delta FROM reading_transactions "
        "WHERE planned_reading_id = 'linked'"
    ).fetchone() == (initial, "30" if initial else "0")


def test_linked_upsert_and_virtual_normalize_and_sign_source(
    memory_conn: sqlite3.Connection,
    sqlite_repository: SQLiteRepository,
) -> None:
    writer, _ = _linked_pair(memory_conn, sqlite_repository)
    request = replace(_request("linked", "20", 8), measurement_definition_id="other-definition")
    history = VirtualReadingHistory(sqlite_repository, link_repository=sqlite_repository)
    assert history.apply(request).accepted
    with transaction(memory_conn):
        assert writer.upsert_reading(request).accepted
    for slot in ("source", "linked"):
        actual = sqlite_repository.get_mobile_reading_import_targets([slot])[slot].existing_result
        assert actual is not None
        assert history.get_result(slot) == actual
        verify_meter_reading_signature(
            planned_reading_id=slot,
            result_status=actual.result_status,
            raw_reading=actual.raw_reading,
            structured_payload_json=None,
            recorded_at=actual.recorded_at,
            device_id=actual.device_id,
            signature=actual.signature,
        )
    source = history.get_result("source")
    linked = history.get_result("linked")
    assert source is not None and source.linked_source_planned_reading_id is None
    assert linked is not None and linked.linked_source_planned_reading_id == "source"


@pytest.mark.parametrize(
    ("first_time", "second_time", "winner"),
    [
        ("2026-02-04T08:05:00+09:00", "2026-02-04T08:06:00+09:00", "second"),
        ("2026-02-04T08:05:00+09:00", "2026-02-04T08:05:00+09:00", "linked"),
    ],
)
def test_linked_mobile_selects_latest_then_first_linked_entry(
    memory_conn: sqlite3.Connection,
    sqlite_repository: SQLiteRepository,
    first_time: str,
    second_time: str,
    winner: str,
) -> None:
    _, sync = _linked_pair(memory_conn, sqlite_repository)
    _second_linked_definition(memory_conn, sqlite_repository)
    create_plan(sqlite_repository, "second", _at(8), measurement_definition_id="second-definition")
    entries = (
        mobile_submission("linked", "20", client_updated_at=first_time),
        mobile_submission("second", "20", client_updated_at=second_time),
    )
    result = MobileReadingResult(sheet_id=SHEET_ID, entries=entries)
    importer = _importer(memory_conn, sqlite_repository, sync)
    preview = importer.preview(result)
    assert preview.summary.accepted == 1 and preview.summary.duplicate == 1
    assert [
        row.input.planned_reading_id
        for row in preview.rows
        if row.disposition is MobileReadingDisposition.NEW
    ] == [winner]
    importer.commit(result, preview, staff_id=STAFF_ID)
    assert memory_conn.execute(
        "SELECT planned_reading_id, raw_reading FROM reading_transactions "
        "ORDER BY planned_reading_id"
    ).fetchall() == [("linked", "20"), ("second", "20"), ("source", "20")]


def test_linked_mobile_rejects_different_notes(
    memory_conn: sqlite3.Connection,
    sqlite_repository: SQLiteRepository,
) -> None:
    _, sync = _linked_pair(memory_conn, sqlite_repository)
    result = MobileReadingResult(
        sheet_id=SHEET_ID,
        entries=(
            mobile_submission("linked", "20").model_copy(update={"note": "連動側"}),
            mobile_submission("source", "20").model_copy(update={"note": "主側"}),
        ),
    )
    before = tuple(memory_conn.iterdump())
    preview = _importer(memory_conn, sqlite_repository, sync).preview(result)
    assert preview.summary.rejected == 2 and not preview.can_commit
    assert tuple(memory_conn.iterdump()) == before


def test_linked_assignment_review_rejects_source_with_linked_cause(
    memory_conn: sqlite3.Connection,
    sqlite_repository: SQLiteRepository,
) -> None:
    _, sync = _linked_pair(memory_conn, sqlite_repository)
    memory_conn.execute(
        "INSERT INTO assignment_review_flags "
        "(measurement_definition_id, meter_id, assignment_effective_from, reason, created_at) "
        "SELECT measurement_definition_id, meter_id, effective_from, '要確認', ? "
        "FROM meter_assignments WHERE measurement_definition_id = ?",
        ("2026-02-04 00:00:00", "other-definition"),
    )
    before = tuple(memory_conn.iterdump())
    preview = _importer(memory_conn, sqlite_repository, sync).preview(
        MobileReadingResult(sheet_id=SHEET_ID, entries=(mobile_submission("source", "20"),))
    )
    reason = preview.rows[0].reason
    assert reason is not None
    assert reason.code is MobileReadingRejectCode.ASSIGNMENT_NEEDS_REVIEW
    assert reason.linked_measurement_definition_id == "other-definition"
    assert reason.linked_planned_reading_id == "linked"
    assert not preview.can_commit
    assert tuple(memory_conn.iterdump()) == before


@pytest.mark.parametrize("change", ["new_link", "new_slot", "superseded_slot"])
def test_linked_mobile_commit_rejects_changed_link_targets_or_slots(
    memory_conn: sqlite3.Connection,
    sqlite_repository: SQLiteRepository,
    change: str,
) -> None:
    _, sync = _linked_pair(memory_conn, sqlite_repository)
    if change == "new_slot":
        _second_linked_definition(memory_conn, sqlite_repository)
    importer = _importer(memory_conn, sqlite_repository, sync)
    result = MobileReadingResult(sheet_id=SHEET_ID, entries=(mobile_submission("source", "20"),))
    preview = importer.preview(result)
    assert preview.can_commit
    if change == "new_link":
        _second_linked_definition(memory_conn, sqlite_repository)
        create_plan(
            sqlite_repository, "second", _at(8), measurement_definition_id="second-definition"
        )
    elif change == "new_slot":
        create_plan(
            sqlite_repository, "second", _at(8), measurement_definition_id="second-definition"
        )
    else:
        memory_conn.execute(
            "UPDATE planned_readings SET task_state = 'superseded', "
            "close_reason = 'schedule_recomposed', closed_at = '2026-02-04 10:00:00' "
            "WHERE planned_reading_id = 'linked'"
        )
    before = tuple(memory_conn.iterdump())
    with pytest.raises(MobileReadingPreviewChangedError):
        importer.commit(result, preview, staff_id=STAFF_ID)
    assert tuple(memory_conn.iterdump()) == before


@pytest.mark.parametrize("has_source_result", [False, True])
def test_recomposition_is_atomic_when_source_is_open_or_linked_calculation_fails(
    memory_conn: sqlite3.Connection,
    sqlite_repository: SQLiteRepository,
    has_source_result: bool,
) -> None:
    writer, _ = build_services(memory_conn, sqlite_repository, enable_links=True)
    _create_other_definition(sqlite_repository)
    create_plan(sqlite_repository, "source", _at(8))
    if has_source_result:
        writer.save_manual_reading(_manual("source", "90", 8), staff_id=STAFF_ID)
        memory_conn.execute(
            "UPDATE meter_assignments SET initial_reading = '100' "
            "WHERE measurement_definition_id = 'other-definition'"
        )
    create_plan(sqlite_repository, "linked", _at(8), measurement_definition_id="other-definition")
    memory_conn.execute(
        "UPDATE planned_readings SET task_state = 'superseded', "
        "close_reason = 'schedule_recomposed', closed_at = '2026-02-04 10:00:00' "
        "WHERE planned_reading_id = 'linked'"
    )
    sqlite_repository.append_measurement_definition_link(
        MeasurementDefinitionLinkRecord(
            "other-definition", date(2026, 2, 4), DEFINITION_ID, STAFF_ID, "担当", None, _at(4)
        )
    )
    app = create_app_context(
        memory_conn, clock=lambda: _at(14), timezone_provider=lambda: ZoneInfo("UTC")
    )
    before = tuple(memory_conn.iterdump())
    schedule = DailySchedule((ScheduleItem(ReadingSession.SESSION_0800),))
    if has_source_result:
        with pytest.raises(NegativeUsageDeltaError):
            app.measurement_schedules.save_schedule(
                "other-definition",
                ReadingCycle.DAILY_1X,
                schedule,
                effective_from_date=date(2026, 2, 4),
            )
        assert tuple(memory_conn.iterdump()) == before
    else:
        app.measurement_schedules.save_schedule(
            "other-definition",
            ReadingCycle.DAILY_1X,
            schedule,
            effective_from_date=date(2026, 2, 4),
        )
        assert memory_conn.execute(
            "SELECT task_state FROM planned_readings WHERE planned_reading_id = 'linked'"
        ).fetchone() == ("open",)
        assert memory_conn.execute("SELECT COUNT(*) FROM reading_transactions").fetchone() == (0,)


@pytest.mark.parametrize("path", ["manual", "mobile", "recompose"])
def test_linked_structured_value_is_copied_with_audit_signature(
    memory_conn: sqlite3.Connection,
    sqlite_repository: SQLiteRepository,
    path: str,
) -> None:
    writer, sync = build_services(
        memory_conn,
        sqlite_repository,
        calculation_method=CalculationMethod.RAW_ONLY,
        decimal_places=None,
        enable_links=True,
    )
    memory_conn.execute(
        "UPDATE measurement_definitions SET value_schema = 'power_factor_percent_phase' "
        "WHERE measurement_definition_id = ?",
        (DEFINITION_ID,),
    )
    _create_other_definition(sqlite_repository, structured=True)
    create_plan(sqlite_repository, "source", _at(8))
    payload = {"percent": "95.50", "phase": "lag"}
    if path == "recompose":
        writer.save_manual_reading(
            ManualReadingInput("source", ResultStatus.MEASURED, _at(8), None, payload, "力率"),
            staff_id=STAFF_ID,
        )
    sqlite_repository.append_measurement_definition_link(
        MeasurementDefinitionLinkRecord(
            "other-definition", date(2026, 2, 4), DEFINITION_ID, STAFF_ID, "担当", None, _at(4)
        )
    )
    create_plan(sqlite_repository, "linked", _at(8), measurement_definition_id="other-definition")
    if path == "manual":
        writer.save_manual_reading(
            ManualReadingInput("source", ResultStatus.MEASURED, _at(8), None, payload, "力率"),
            staff_id=STAFF_ID,
        )
    elif path == "mobile":
        entry = mobile_submission("source", "20").model_copy(
            update={"raw_reading": None, "structured_payload": payload, "note": "力率"}
        )
        result = MobileReadingResult(sheet_id=SHEET_ID, entries=(entry,))
        importer = _importer(memory_conn, sqlite_repository, sync)
        preview = importer.preview(result)
        assert preview.can_commit
        importer.commit(result, preview, staff_id=STAFF_ID)
    else:
        reconciler = ReadingLinkReconciler(sqlite_repository, write_reading=writer.upsert_reading)
        with transaction(memory_conn):
            reconciler.reconcile(["linked"], new_ids=["linked"])
    results = sqlite_repository.get_mobile_reading_import_targets(["source", "linked"])
    source = results["source"].existing_result
    linked = results["linked"].existing_result
    assert source is not None and linked is not None
    assert (
        linked.structured_payload_json
        == source.structured_payload_json
        == ('{"percent":"95.50","phase":"lag"}')
    )
    assert linked.note == source.note == "力率"
    assert linked.linked_source_planned_reading_id == "source"
    verify_meter_reading_signature(
        planned_reading_id="linked",
        result_status=linked.result_status,
        raw_reading=None,
        structured_payload_json=payload,
        recorded_at=linked.recorded_at,
        device_id=linked.device_id,
        signature=linked.signature,
    )


@pytest.mark.parametrize("payload", ["{", "[]"])
def test_reconciliation_rejects_invalid_structured_source_and_rolls_back(
    memory_conn: sqlite3.Connection,
    sqlite_repository: SQLiteRepository,
    payload: str,
) -> None:
    writer, _ = build_services(
        memory_conn,
        sqlite_repository,
        calculation_method=CalculationMethod.RAW_ONLY,
        decimal_places=None,
        enable_links=True,
    )
    memory_conn.execute(
        "UPDATE measurement_definitions SET value_schema = 'power_factor_percent_phase' "
        "WHERE measurement_definition_id = ?",
        (DEFINITION_ID,),
    )
    _create_other_definition(sqlite_repository, structured=True)
    create_plan(sqlite_repository, "source", _at(8))
    writer.save_manual_reading(
        ManualReadingInput(
            "source", ResultStatus.MEASURED, _at(8), None, {"percent": "95", "phase": "lag"}
        ),
        staff_id=STAFF_ID,
    )
    sqlite_repository.append_measurement_definition_link(
        MeasurementDefinitionLinkRecord(
            "other-definition", date(2026, 2, 4), DEFINITION_ID, STAFF_ID, "担当", None, _at(4)
        )
    )
    memory_conn.execute("PRAGMA ignore_check_constraints = ON")
    memory_conn.execute(
        "UPDATE reading_transactions SET structured_payload_json = ? "
        "WHERE planned_reading_id = 'source'",
        (payload,),
    )
    memory_conn.execute("PRAGMA ignore_check_constraints = OFF")
    reconciler = ReadingLinkReconciler(sqlite_repository, write_reading=writer.upsert_reading)
    before = tuple(memory_conn.iterdump())
    with pytest.raises(ValidationError, match="構造化値が不正"), transaction(memory_conn):
        create_plan(
            sqlite_repository, "linked", _at(8), measurement_definition_id="other-definition"
        )
        reconciler.reconcile(["linked"], new_ids=["linked"])
    assert tuple(memory_conn.iterdump()) == before


def test_link_resolution_uses_history_and_rejects_missing_or_mismatched_source(
    memory_conn: sqlite3.Connection,
    sqlite_repository: SQLiteRepository,
) -> None:
    build_services(memory_conn, sqlite_repository)
    _create_other_definition(sqlite_repository)
    for day, source in ((4, DEFINITION_ID), (6, None)):
        sqlite_repository.append_measurement_definition_link(
            MeasurementDefinitionLinkRecord(
                "other-definition", date(2026, 2, day), source, STAFF_ID, "担当", None, _at(4)
            )
        )
    create_plan(sqlite_repository, "linked", _at(8), measurement_definition_id="other-definition")
    linked = sqlite_repository.get_planned_reading("linked")
    assert linked is not None
    with pytest.raises(ValidationError, match="連動元"):
        resolve_source_planned_reading(sqlite_repository, linked)

    create_plan(sqlite_repository, "source", _at(8))
    source = sqlite_repository.get_planned_reading("source")
    assert source is not None
    assert resolve_source_planned_reading(sqlite_repository, linked) == source
    assert list_linked_planned_readings(sqlite_repository, source) == [linked]
    assert (
        sqlite_repository.get_link_source_definition("other-definition", date(2026, 2, 3)) is None
    )
    assert (
        sqlite_repository.get_link_source_definition("other-definition", date(2026, 2, 6)) is None
    )
    assert sqlite_repository.list_linked_definition_ids(DEFINITION_ID, date(2026, 2, 6)) == []

    memory_conn.execute(
        "UPDATE planned_readings SET scheduled_at = ? WHERE planned_reading_id = 'linked'",
        ("2026-02-04 09:00:00",),
    )
    linked = sqlite_repository.get_planned_reading("linked")
    assert linked is not None
    with pytest.raises(ValidationError, match="予定日時"):
        resolve_source_planned_reading(sqlite_repository, linked)
    with pytest.raises(ValidationError, match="予定日時"):
        list_linked_planned_readings(sqlite_repository, source)


def test_linked_manual_and_sync_writes_are_atomic(
    memory_conn: sqlite3.Connection,
    sqlite_repository: SQLiteRepository,
) -> None:
    writer, sync = build_services(memory_conn, sqlite_repository, enable_links=True)
    _create_other_definition(sqlite_repository)
    previous_at = datetime(2026, 2, 3, 8, tzinfo=UTC)
    create_plan(
        sqlite_repository,
        "linked-previous",
        previous_at,
        measurement_definition_id="other-definition",
    )
    writer.save_manual_reading(
        ManualReadingInput(
            "linked-previous", ResultStatus.MEASURED, previous_at, Decimal("100"), None
        ),
        staff_id=STAFF_ID,
    )
    sqlite_repository.append_measurement_definition_link(
        MeasurementDefinitionLinkRecord(
            "other-definition", date(2026, 2, 4), DEFINITION_ID, STAFF_ID, "担当", None, _at(4)
        )
    )
    create_plan(sqlite_repository, "source", _at(8))
    create_plan(sqlite_repository, "linked", _at(8), measurement_definition_id="other-definition")
    preview_service = ReadingPreviewService(
        sqlite_repository,
        sqlite_repository,
        sqlite_repository,
        sqlite_repository,
        sqlite_repository,
        sqlite_repository,
        now_provider=lambda: _at(14),
        link_repository=sqlite_repository,
    )
    invalid = _manual("linked", "90", 8)
    assert not preview_service.preview_manual_reading(invalid).can_save
    with pytest.raises(NegativeUsageDeltaError):
        writer.save_manual_reading(invalid, staff_id=STAFF_ID)
    assert memory_conn.execute(
        "SELECT COUNT(*) FROM reading_transactions WHERE planned_reading_id IN ('source', 'linked')"
    ).fetchone() == (0,)

    sync_response = sync.sync(
        sync_request(mobile_submission("source", "90")), confirmation_context()
    )
    assert sync_response.accepted_reading_items == 0
    assert len(sync_response.rejected_reading_items) == 1
    assert memory_conn.execute(
        "SELECT COUNT(*) FROM reading_transactions WHERE planned_reading_id IN ('source', 'linked')"
    ).fetchone() == (0,)

    valid = _manual("linked", "120", 8)
    preview = preview_service.preview_manual_reading(valid)
    assert preview.can_save
    memory_conn.execute(
        "UPDATE meter_assignments SET multiplier = '2' "
        "WHERE measurement_definition_id = 'other-definition'"
    )
    with pytest.raises(ValidationError, match="再度プレビュー"):
        writer.save_manual_reading(valid, staff_id=STAFF_ID, expected_preview=preview)
    memory_conn.execute(
        "UPDATE meter_assignments SET multiplier = '1' "
        "WHERE measurement_definition_id = 'other-definition'"
    )
    writer.save_manual_reading(valid, staff_id=STAFF_ID, expected_preview=preview)
    assert memory_conn.execute(
        "SELECT planned_reading_id, raw_reading, last_reading, usage_delta, "
        "linked_source_planned_reading_id FROM reading_transactions "
        "WHERE planned_reading_id IN ('source', 'linked') ORDER BY planned_reading_id"
    ).fetchall() == [
        ("linked", "120", "100", "20", "source"),
        ("source", "120", None, "0", None),
    ]


@pytest.mark.parametrize("failure_point", ["source", "linked", "recalculation"])
def test_linked_write_rolls_back_after_each_write_stage(
    memory_conn: sqlite3.Connection,
    sqlite_repository: SQLiteRepository,
    monkeypatch: pytest.MonkeyPatch,
    failure_point: str,
) -> None:
    writer, _ = build_services(memory_conn, sqlite_repository, enable_links=True)
    _create_other_definition(sqlite_repository)
    sqlite_repository.append_measurement_definition_link(
        MeasurementDefinitionLinkRecord(
            "other-definition", date(2026, 2, 4), DEFINITION_ID, STAFF_ID, "担当", None, _at(4)
        )
    )
    create_plan(sqlite_repository, "source", _at(8))
    create_plan(sqlite_repository, "linked", _at(8), measurement_definition_id="other-definition")
    write = sqlite_repository.upsert_reading
    recalculate = writer._recalculate_following_measured_readings

    def fail_after_write(request: ReadingUpsertRequest) -> UpsertOutcome:
        outcome = write(request)
        if failure_point == request.planned_reading_id:
            raise RuntimeError("保存中の障害")
        return outcome

    def fail_after_recalculation(
        definition: MeasurementDefinitionRecord,
        planned: PlannedReadingRecord,
        *,
        after_scheduled_at: datetime,
    ) -> None:
        recalculate(definition, planned, after_scheduled_at=after_scheduled_at)
        if failure_point == "recalculation" and planned.planned_reading_id == "linked":
            raise RuntimeError("再計算中の障害")

    monkeypatch.setattr(sqlite_repository, "upsert_reading", fail_after_write)
    if failure_point == "recalculation":
        monkeypatch.setattr(
            writer, "_recalculate_following_measured_readings", fail_after_recalculation
        )
    before = tuple(memory_conn.iterdump())
    with pytest.raises(RuntimeError, match="障害"):
        writer.save_manual_reading(_manual("source", "20", 8), staff_id=STAFF_ID)
    assert tuple(memory_conn.iterdump()) == before
    assert not memory_conn.in_transaction


def test_linked_write_commit_failure_rolls_back(tmp_path: Path) -> None:
    class CommitFailingConnection(sqlite3.Connection):
        fail_commit = False

        def execute(self, sql, parameters=()):
            if self.fail_commit and sql.strip().upper() == "COMMIT":
                raise sqlite3.OperationalError("simulated commit failure")
            return super().execute(sql, parameters)

    conn = sqlite3.connect(
        tmp_path / "linked-commit.db", autocommit=True, factory=CommitFailingConnection
    )
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        create_schema(conn)
        bootstrap_default_settings(conn)
        repository = SQLiteRepository(conn)
        writer, sync = build_services(conn, repository, enable_links=True)
        _create_other_definition(repository)
        repository.append_measurement_definition_link(
            MeasurementDefinitionLinkRecord(
                "other-definition", date(2026, 2, 4), DEFINITION_ID, STAFF_ID, "担当", None, _at(4)
            )
        )
        create_plan(repository, "source", _at(8))
        create_plan(repository, "linked", _at(8), measurement_definition_id="other-definition")
        before = tuple(conn.iterdump())
        conn.fail_commit = True
        with pytest.raises(sqlite3.OperationalError, match="simulated commit failure"):
            writer.save_manual_reading(_manual("source", "20", 8), staff_id=STAFF_ID)
        assert tuple(conn.iterdump()) == before
        assert not conn.in_transaction
        with pytest.raises(sqlite3.OperationalError, match="simulated commit failure"):
            sync.sync(sync_request(mobile_submission("source", "20")), confirmation_context())
        assert tuple(conn.iterdump()) == before
        assert not conn.in_transaction
        conn.fail_commit = False
        importer = _importer(conn, repository, sync)
        result = MobileReadingResult(
            sheet_id=SHEET_ID, entries=(mobile_submission("source", "20"),)
        )
        preview = importer.preview(result)
        conn.fail_commit = True
        with pytest.raises(sqlite3.OperationalError, match="simulated commit failure"):
            importer.commit(result, preview, staff_id=STAFF_ID)
        assert tuple(conn.iterdump()) == before
        assert not conn.in_transaction
    finally:
        conn.close()


def test_linked_copies_use_each_definitions_previous_and_multiplier(
    memory_conn: sqlite3.Connection,
    sqlite_repository: SQLiteRepository,
) -> None:
    writer, _ = build_services(memory_conn, sqlite_repository, enable_links=True)
    _create_other_definition(sqlite_repository)
    memory_conn.execute(
        "UPDATE measurement_definitions SET reading_cycle = 'monthly', purpose = 'billing', "
        "generation_start_date = '2026-01-01' "
        "WHERE measurement_definition_id = 'other-definition'"
    )
    memory_conn.execute(
        "UPDATE meter_assignments SET effective_from = '2025-12-31 15:00:00' "
        "WHERE measurement_definition_id = 'other-definition'"
    )
    memory_conn.execute(
        "UPDATE meter_assignments SET rollover_value = '100' WHERE measurement_definition_id IN "
        "(?, 'other-definition')",
        (DEFINITION_ID,),
    )
    memory_conn.execute(
        "UPDATE meter_assignments SET multiplier = '2' "
        "WHERE measurement_definition_id = 'other-definition'"
    )
    memory_conn.execute(
        "INSERT INTO measurement_definitions "
        "SELECT 'audit-definition', location_id, meter_id, display_name, category, unit, "
        "value_schema, multiplier, decimal_places, warning_threshold, rollover_value, "
        "calculation_method, reading_cycle, purpose, generation_start_date, is_active "
        "FROM measurement_definitions WHERE measurement_definition_id = 'other-definition'"
    )
    memory_conn.execute(
        "INSERT INTO meter_assignments "
        "SELECT 'audit-definition', meter_id, effective_from, effective_to, '3', rollover_value, "
        "'2' FROM meter_assignments WHERE measurement_definition_id = 'other-definition'"
    )
    previous_at = datetime(2026, 1, 20, 8, tzinfo=UTC)
    create_plan(
        sqlite_repository,
        "linked-previous",
        previous_at,
        measurement_definition_id="other-definition",
    )
    writer.save_manual_reading(
        ManualReadingInput(
            "linked-previous", ResultStatus.MEASURED, previous_at, Decimal("95"), None
        ),
        staff_id=STAFF_ID,
    )
    for definition_id in ("other-definition", "audit-definition"):
        sqlite_repository.append_measurement_definition_link(
            MeasurementDefinitionLinkRecord(
                definition_id, date(2026, 2, 4), DEFINITION_ID, STAFF_ID, "担当", None, _at(4)
            )
        )
        create_plan(
            sqlite_repository,
            f"{definition_id}-slot",
            _at(8),
            measurement_definition_id=definition_id,
        )
    create_plan(sqlite_repository, "source", _at(8))
    writer.save_manual_reading(_manual("source", "4", 8), staff_id=STAFF_ID)
    rows = memory_conn.execute(
        "SELECT planned_reading_id, raw_reading, last_reading, usage_delta, signature, device_id "
        "FROM reading_transactions WHERE planned_reading_id <> 'linked-previous' "
        "ORDER BY planned_reading_id"
    ).fetchall()
    assert [row[:4] for row in rows] == [
        ("audit-definition-slot", "4", "2", "6"),
        ("other-definition-slot", "4", "95", "18"),
        ("source", "4", None, "0"),
    ]
    for planned_id, raw, _, _, signature, device_id in rows:
        verify_meter_reading_signature(
            planned_reading_id=planned_id,
            result_status=ResultStatus.MEASURED,
            raw_reading=Decimal(raw),
            structured_payload_json=None,
            recorded_at=_at(8),
            device_id=device_id,
            signature=signature,
        )


def test_linked_preview_checks_downstream_recalculation(
    memory_conn: sqlite3.Connection,
    sqlite_repository: SQLiteRepository,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    writer, sync = build_services(memory_conn, sqlite_repository, enable_links=True)
    _create_other_definition(sqlite_repository)
    for day, slot, raw in ((3, "previous", "100"), (5, "following", "110")):
        at = datetime(2026, 2, day, 8, tzinfo=UTC)
        create_plan(sqlite_repository, slot, at, measurement_definition_id="other-definition")
        writer.save_manual_reading(
            ManualReadingInput(slot, ResultStatus.MEASURED, min(at, _at(14)), Decimal(raw), None),
            staff_id=STAFF_ID,
        )
    sqlite_repository.append_measurement_definition_link(
        MeasurementDefinitionLinkRecord(
            "other-definition", date(2026, 2, 4), DEFINITION_ID, STAFF_ID, "担当", None, _at(4)
        )
    )
    create_plan(sqlite_repository, "source", _at(8))
    create_plan(sqlite_repository, "linked", _at(8), measurement_definition_id="other-definition")
    preview = ReadingPreviewService(
        sqlite_repository,
        sqlite_repository,
        sqlite_repository,
        sqlite_repository,
        sqlite_repository,
        sqlite_repository,
        now_provider=lambda: datetime(2026, 2, 6, tzinfo=UTC),
        link_repository=sqlite_repository,
    )
    reading = _manual("source", "120", 8)
    assert not preview.preview_manual_reading(reading).can_save
    before = tuple(memory_conn.iterdump())
    with pytest.raises(NegativeUsageDeltaError):
        writer.save_manual_reading(reading, staff_id=STAFF_ID)
    assert tuple(memory_conn.iterdump()) == before
    rejected = _importer(memory_conn, sqlite_repository, sync).preview(
        MobileReadingResult(sheet_id=SHEET_ID, entries=(mobile_submission("source", "120"),))
    )
    reason = rejected.rows[0].reason
    assert reason is not None
    assert reason.linked_planned_reading_id == "linked"
    assert reason.linked_measurement_definition_id == "other-definition"
    assert reason.cause is MobileReadingRejectCode.NEGATIVE_USAGE
    assert not rejected.can_commit
    save_usage = sqlite_repository.save_calculated_usage

    def fail_after_downstream_update(update: CalculatedUsageUpdate) -> None:
        save_usage(update)
        if update.planned_reading_id == "following":
            raise RuntimeError("連動先の後続再計算中の障害")

    monkeypatch.setattr(sqlite_repository, "save_calculated_usage", fail_after_downstream_update)
    with pytest.raises(RuntimeError, match="後続再計算中"):
        writer.save_manual_reading(_manual("source", "105", 8), staff_id=STAFF_ID)
    assert tuple(memory_conn.iterdump()) == before
    with pytest.raises(RuntimeError, match="後続再計算中"):
        sync.sync(sync_request(mobile_submission("source", "105")), confirmation_context())
    assert tuple(memory_conn.iterdump()) == before
    importer = _importer(memory_conn, sqlite_repository, sync)
    result = MobileReadingResult(sheet_id=SHEET_ID, entries=(mobile_submission("source", "105"),))
    preview_result = importer.preview(result)
    assert preview_result.can_commit
    with pytest.raises(RuntimeError, match="後続再計算中"):
        importer.commit(result, preview_result, staff_id=STAFF_ID)
    assert tuple(memory_conn.iterdump()) == before


def test_linked_preview_checks_replacement_boundary(
    memory_conn: sqlite3.Connection,
    sqlite_repository: SQLiteRepository,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    writer, sync = build_services(memory_conn, sqlite_repository, enable_links=True)
    _create_other_definition(sqlite_repository)
    _create_meter(sqlite_repository, "new-meter")
    create_plan(sqlite_repository, "source", _at(8))
    create_plan(sqlite_repository, "linked", _at(8), measurement_definition_id="other-definition")
    request = ReplacementUpsertRequest(
        replacement_event_id="replacement",
        location_id=LOCATION_ID,
        old_meter_id=METER_ID,
        new_meter_id="new-meter",
        replaced_at=_at(10),
        client_updated_at=_at(10),
        old_final_reading=None,
        new_initial_reading=None,
        updated_by="担当",
        note=None,
        definition_readings=(
            ReplacementDefinitionReading(DEFINITION_ID, Decimal("200"), Decimal("0")),
            ReplacementDefinitionReading("other-definition", Decimal("110"), Decimal("0")),
        ),
    )
    with transaction(memory_conn):
        sqlite_repository.upsert_replacement(request)
        sqlite_repository.reflect_replacement(request)
        writer.recalculate_after_replacement(request)
    sqlite_repository.append_measurement_definition_link(
        MeasurementDefinitionLinkRecord(
            "other-definition", date(2026, 2, 4), DEFINITION_ID, STAFF_ID, "担当", None, _at(4)
        )
    )
    preview = ReadingPreviewService(
        sqlite_repository,
        sqlite_repository,
        sqlite_repository,
        sqlite_repository,
        sqlite_repository,
        sqlite_repository,
        now_provider=lambda: _at(14),
        link_repository=sqlite_repository,
    )
    reading = _manual("source", "120", 8)
    assert not preview.preview_manual_reading(reading).can_save
    before = tuple(memory_conn.iterdump())
    with pytest.raises(NegativeUsageDeltaError):
        writer.save_manual_reading(reading, staff_id=STAFF_ID)
    assert tuple(memory_conn.iterdump()) == before
    update = sqlite_repository.update_replacement_boundary_calculation

    def fail_after_linked_boundary(change: ReplacementBoundaryCalculationUpdate) -> None:
        update(change)
        if change.measurement_definition_id == "other-definition":
            raise RuntimeError("連動先の交換境界更新中の障害")

    monkeypatch.setattr(
        sqlite_repository, "update_replacement_boundary_calculation", fail_after_linked_boundary
    )
    with pytest.raises(RuntimeError, match="交換境界更新中"):
        writer.save_manual_reading(_manual("source", "105", 8), staff_id=STAFF_ID)
    assert tuple(memory_conn.iterdump()) == before
    with pytest.raises(RuntimeError, match="交換境界更新中"):
        sync.sync(sync_request(mobile_submission("source", "105")), confirmation_context())
    assert tuple(memory_conn.iterdump()) == before
    importer = _importer(memory_conn, sqlite_repository, sync)
    result = MobileReadingResult(sheet_id=SHEET_ID, entries=(mobile_submission("source", "105"),))
    preview_result = importer.preview(result)
    assert preview_result.can_commit
    with pytest.raises(RuntimeError, match="交換境界更新中"):
        importer.commit(result, preview_result, staff_id=STAFF_ID)
    assert tuple(memory_conn.iterdump()) == before


@pytest.mark.parametrize(
    "nonmeasured", [ResultStatus.SKIPPED, ResultStatus.UNREACHABLE, ResultStatus.METER_FAULT]
)
def test_linked_sync_revives_and_does_not_copy_ignored_results(
    memory_conn: sqlite3.Connection,
    sqlite_repository: SQLiteRepository,
    nonmeasured: ResultStatus,
) -> None:
    _, sync = build_services(memory_conn, sqlite_repository, enable_links=True)
    _create_other_definition(sqlite_repository)
    sqlite_repository.append_measurement_definition_link(
        MeasurementDefinitionLinkRecord(
            "other-definition", date(2026, 2, 4), DEFINITION_ID, STAFF_ID, "担当", None, _at(4)
        )
    )
    create_plan(sqlite_repository, "source", _at(8))
    create_plan(sqlite_repository, "linked", _at(8), measurement_definition_id="other-definition")
    memory_conn.execute(
        "UPDATE planned_readings SET task_state = 'auto_closed', "
        "close_reason = 'cutoff_elapsed', closed_at = '2026-02-05 00:00:00' "
        "WHERE planned_reading_id IN ('source', 'linked')"
    )
    submission = mobile_submission("source", "20")
    assert sync.sync(sync_request(submission), confirmation_context()).accepted_reading_items == 1
    assert memory_conn.execute(
        "SELECT task_state FROM planned_readings WHERE planned_reading_id IN ('source', 'linked') "
        "ORDER BY planned_reading_id"
    ).fetchall() == [("completed",), ("completed",)]
    assert (
        len(sync.sync(sync_request(submission), confirmation_context()).ignored_reading_items) == 1
    )
    stale = submission.model_copy(
        update={
            "raw_reading": Decimal("21"),
            "client_updated_at": submission.client_updated_at - timedelta(seconds=1),
        }
    )
    assert len(sync.sync(sync_request(stale), confirmation_context()).ignored_reading_items) == 1
    assert memory_conn.execute(
        "SELECT raw_reading, arrival_sequence FROM reading_transactions "
        "WHERE planned_reading_id = 'linked'"
    ).fetchone() == ("20", 1)

    skipped = submission.model_copy(
        update={
            "result_status": nonmeasured,
            "raw_reading": None,
            "client_updated_at": submission.client_updated_at + timedelta(seconds=1),
        }
    )
    assert sync.sync(sync_request(skipped), confirmation_context()).accepted_reading_items == 1
    assert memory_conn.execute(
        "SELECT result_status, raw_reading, usage_delta, linked_source_planned_reading_id "
        "FROM reading_transactions WHERE planned_reading_id = 'linked'"
    ).fetchone() == (nonmeasured.value, None, None, "source")


def test_linked_write_respects_history_and_recalculates_after_release(
    memory_conn: sqlite3.Connection,
    sqlite_repository: SQLiteRepository,
) -> None:
    writer, _ = build_services(memory_conn, sqlite_repository, enable_links=True)
    _create_other_definition(sqlite_repository)
    for day, source_id in ((4, DEFINITION_ID), (6, None)):
        sqlite_repository.append_measurement_definition_link(
            MeasurementDefinitionLinkRecord(
                "other-definition", date(2026, 2, day), source_id, STAFF_ID, "担当", None, _at(4)
            )
        )
    for day in (3, 4, 6):
        at = datetime(2026, 2, day, 8, tzinfo=UTC)
        create_plan(sqlite_repository, f"source-{day}", at)
        create_plan(
            sqlite_repository, f"linked-{day}", at, measurement_definition_id="other-definition"
        )
        writer.save_manual_reading(
            ManualReadingInput(
                f"source-{day}", ResultStatus.MEASURED, _at(8), Decimal(day * 10), None
            ),
            staff_id=STAFF_ID,
        )
    writer.save_manual_reading(_manual("source-4", "41", 8), staff_id=STAFF_ID)
    assert memory_conn.execute(
        "SELECT planned_reading_id, raw_reading, linked_source_planned_reading_id "
        "FROM reading_transactions WHERE planned_reading_id LIKE 'linked-%'"
    ).fetchall() == [("linked-4", "41", "source-4")]


@pytest.mark.parametrize("submitted_slot", ["source", "linked"])
def test_linked_mobile_preview_and_commit_match(
    memory_conn: sqlite3.Connection,
    sqlite_repository: SQLiteRepository,
    submitted_slot: str,
) -> None:
    _, sync = build_services(memory_conn, sqlite_repository, enable_links=True)
    _create_other_definition(sqlite_repository)
    sqlite_repository.append_measurement_definition_link(
        MeasurementDefinitionLinkRecord(
            "other-definition", date(2026, 2, 4), DEFINITION_ID, STAFF_ID, "担当", None, _at(4)
        )
    )
    create_plan(sqlite_repository, "source", _at(8))
    create_plan(sqlite_repository, "linked", _at(8), measurement_definition_id="other-definition")
    importer = MobileReadingImportService(
        sqlite_repository,
        sync_service=sync,
        transaction_factory=partial(transaction, memory_conn),
        link_repository=sqlite_repository,
    )
    result = MobileReadingResult(
        sheet_id=SHEET_ID, entries=(mobile_submission(submitted_slot, "20"),)
    )
    preview = importer.preview(result)
    assert preview.can_commit
    assert preview.effects.accepted_reading_ids == frozenset({"source", "linked"})
    assert importer.commit(result, preview, staff_id=STAFF_ID).summary.confirmed == 1
    assert memory_conn.execute(
        "SELECT planned_reading_id, raw_reading, linked_source_planned_reading_id "
        "FROM reading_transactions ORDER BY planned_reading_id"
    ).fetchall() == [("linked", "20", "source"), ("source", "20", None)]


@pytest.mark.parametrize("linked_value", ["20.0", "21"])
def test_linked_mobile_multiple_entries_are_not_independently_applied(
    memory_conn: sqlite3.Connection,
    sqlite_repository: SQLiteRepository,
    linked_value: str,
) -> None:
    _, sync = build_services(memory_conn, sqlite_repository, enable_links=True)
    _create_other_definition(sqlite_repository)
    sqlite_repository.append_measurement_definition_link(
        MeasurementDefinitionLinkRecord(
            "other-definition", date(2026, 2, 4), DEFINITION_ID, STAFF_ID, "担当", None, _at(4)
        )
    )
    create_plan(sqlite_repository, "source", _at(8))
    create_plan(sqlite_repository, "linked", _at(8), measurement_definition_id="other-definition")
    importer = MobileReadingImportService(
        sqlite_repository,
        sync_service=sync,
        transaction_factory=partial(transaction, memory_conn),
        link_repository=sqlite_repository,
    )
    result = MobileReadingResult(
        sheet_id=SHEET_ID,
        entries=(
            mobile_submission(
                "linked", linked_value, client_updated_at="2026-02-04T08:06:00+09:00"
            ),
            mobile_submission("source", "20"),
        ),
    )
    preview = importer.preview(result)
    if linked_value == "21":
        assert preview.summary.rejected == 2
        assert all(
            row.reason is not None and row.reason.code is MobileReadingRejectCode.LINK_CONFLICT
            for row in preview.rows
        )
        assert not preview.can_commit
        assert memory_conn.execute("SELECT COUNT(*) FROM reading_transactions").fetchone() == (0,)
    else:
        assert preview.summary.accepted == 1
        assert preview.summary.duplicate == 1
        assert preview.rows[0].disposition is MobileReadingDisposition.LINKED_DUPLICATE
        assert preview.rows[1].disposition is MobileReadingDisposition.NEW
        assert importer.commit(result, preview, staff_id=STAFF_ID).summary.confirmed == 1
        assert memory_conn.execute(
            "SELECT raw_reading FROM reading_transactions ORDER BY planned_reading_id"
        ).fetchall() == [("20",), ("20",)]


def test_linked_mobile_forces_overwrite_of_newer_existing_result(
    memory_conn: sqlite3.Connection,
    sqlite_repository: SQLiteRepository,
) -> None:
    writer, sync = build_services(memory_conn, sqlite_repository, enable_links=True)
    _create_other_definition(sqlite_repository)
    create_plan(sqlite_repository, "linked", _at(8), measurement_definition_id="other-definition")
    writer.save_manual_reading(_manual("linked", "50", 8), staff_id=STAFF_ID)
    create_plan(sqlite_repository, "source", _at(8))
    sqlite_repository.append_measurement_definition_link(
        MeasurementDefinitionLinkRecord(
            "other-definition", date(2026, 2, 4), DEFINITION_ID, STAFF_ID, "担当", None, _at(4)
        )
    )
    importer = MobileReadingImportService(
        sqlite_repository,
        sync_service=sync,
        transaction_factory=partial(transaction, memory_conn),
        link_repository=sqlite_repository,
    )
    result = MobileReadingResult(sheet_id=SHEET_ID, entries=(mobile_submission("source", "20"),))
    preview = importer.preview(result)
    assert preview.can_commit
    importer.commit(result, preview, staff_id=STAFF_ID)
    assert memory_conn.execute(
        "SELECT raw_reading, arrival_sequence, linked_source_planned_reading_id "
        "FROM reading_transactions WHERE planned_reading_id = 'linked'"
    ).fetchone() == ("20", 2, "source")


def test_linked_mobile_commit_rejects_changed_link_history(
    memory_conn: sqlite3.Connection,
    sqlite_repository: SQLiteRepository,
) -> None:
    _, sync = build_services(memory_conn, sqlite_repository, enable_links=True)
    _create_other_definition(sqlite_repository)
    create_plan(sqlite_repository, "linked", _at(8), measurement_definition_id="other-definition")
    create_plan(sqlite_repository, "source", _at(8))
    sqlite_repository.append_measurement_definition_link(
        MeasurementDefinitionLinkRecord(
            "other-definition", date(2026, 2, 4), DEFINITION_ID, STAFF_ID, "担当", None, _at(4)
        )
    )
    importer = MobileReadingImportService(
        sqlite_repository,
        sync_service=sync,
        transaction_factory=partial(transaction, memory_conn),
        link_repository=sqlite_repository,
    )
    result = MobileReadingResult(sheet_id=SHEET_ID, entries=(mobile_submission("source", "20"),))
    preview = importer.preview(result)
    memory_conn.execute(
        "UPDATE measurement_definition_links SET source_definition_id = NULL "
        "WHERE linked_definition_id = 'other-definition'"
    )
    with pytest.raises(MobileReadingPreviewChangedError):
        importer.commit(result, preview, staff_id=STAFF_ID)
    assert memory_conn.execute("SELECT COUNT(*) FROM reading_transactions").fetchone() == (0,)


@pytest.mark.parametrize("linked_previous", [None, "100"])
def test_backfill_copies_completed_source_or_rolls_back(
    memory_conn: sqlite3.Connection,
    sqlite_repository: SQLiteRepository,
    linked_previous: str | None,
) -> None:
    writer, _ = build_services(memory_conn, sqlite_repository, enable_links=True)
    _create_other_definition(sqlite_repository)
    if linked_previous is not None:
        previous_at = datetime(2026, 2, 3, 8, tzinfo=UTC)
        create_plan(
            sqlite_repository,
            "linked-previous",
            previous_at,
            measurement_definition_id="other-definition",
        )
        writer.save_manual_reading(
            ManualReadingInput(
                "linked-previous",
                ResultStatus.MEASURED,
                previous_at,
                Decimal(linked_previous),
                None,
            ),
            staff_id=STAFF_ID,
        )
    create_plan(sqlite_repository, "source", _at(8))
    writer.save_manual_reading(_manual("source", "90", 8), staff_id=STAFF_ID)
    sqlite_repository.append_measurement_definition_link(
        MeasurementDefinitionLinkRecord(
            "other-definition", date(2026, 2, 4), DEFINITION_ID, STAFF_ID, "担当", None, _at(4)
        )
    )
    app = create_app_context(
        memory_conn, clock=lambda: _at(14), timezone_provider=lambda: ZoneInfo("UTC")
    )
    before = tuple(memory_conn.iterdump())
    if linked_previous is not None:
        with pytest.raises(NegativeUsageDeltaError):
            app.planned_reading_maintenance.refresh()
        assert tuple(memory_conn.iterdump()) == before
    else:
        app.planned_reading_maintenance.refresh()
        assert memory_conn.execute(
            "SELECT r.raw_reading, r.linked_source_planned_reading_id "
            "FROM planned_readings p JOIN reading_transactions r USING (planned_reading_id) "
            "WHERE p.measurement_definition_id = 'other-definition' "
            "AND p.business_date = '2026-02-04'"
        ).fetchone() == ("90", "source")
        before_repeat = tuple(memory_conn.iterdump())
        app.planned_reading_maintenance.refresh()
        assert tuple(memory_conn.iterdump()) == before_repeat


def test_backfill_rejects_missing_source_and_rolls_back(
    memory_conn: sqlite3.Connection,
    sqlite_repository: SQLiteRepository,
) -> None:
    build_services(memory_conn, sqlite_repository, enable_links=True)
    _create_other_definition(sqlite_repository)
    memory_conn.execute(
        "UPDATE measurement_definitions SET is_active = 0 WHERE measurement_definition_id = ?",
        (DEFINITION_ID,),
    )
    sqlite_repository.append_measurement_definition_link(
        MeasurementDefinitionLinkRecord(
            "other-definition", date(2026, 2, 4), DEFINITION_ID, STAFF_ID, "担当", None, _at(4)
        )
    )
    app = create_app_context(
        memory_conn, clock=lambda: _at(14), timezone_provider=lambda: ZoneInfo("UTC")
    )
    before = tuple(memory_conn.iterdump())
    with pytest.raises(ValidationError, match="連動元の予定枠"):
        app.planned_reading_maintenance.refresh()
    assert tuple(memory_conn.iterdump()) == before


def test_backfill_with_open_source_leaves_linked_slot_open(
    memory_conn: sqlite3.Connection,
    sqlite_repository: SQLiteRepository,
) -> None:
    _linked_pair(memory_conn, sqlite_repository)
    memory_conn.execute("DELETE FROM planned_readings WHERE planned_reading_id = 'linked'")
    app = create_app_context(
        memory_conn, clock=lambda: _at(14), timezone_provider=lambda: ZoneInfo("UTC")
    )
    app.planned_reading_maintenance.refresh()
    assert memory_conn.execute(
        "SELECT task_state FROM planned_readings "
        "WHERE measurement_definition_id = 'other-definition' AND business_date = '2026-02-04'"
    ).fetchone() == ("open",)
    assert memory_conn.execute("SELECT COUNT(*) FROM reading_transactions").fetchone() == (0,)


def test_reconciliation_rejects_unaccepted_copy_and_rolls_back(
    memory_conn: sqlite3.Connection,
    sqlite_repository: SQLiteRepository,
) -> None:
    writer, _ = build_services(memory_conn, sqlite_repository, enable_links=True)
    _create_other_definition(sqlite_repository)
    create_plan(sqlite_repository, "source", _at(8))
    writer.save_manual_reading(_manual("source", "20", 8), staff_id=STAFF_ID)
    sqlite_repository.append_measurement_definition_link(
        MeasurementDefinitionLinkRecord(
            "other-definition", date(2026, 2, 4), DEFINITION_ID, STAFF_ID, "担当", None, _at(4)
        )
    )
    reconciler = ReadingLinkReconciler(
        sqlite_repository, write_reading=lambda _: UpsertOutcome(UpsertDisposition.IGNORED_STALE)
    )
    before = tuple(memory_conn.iterdump())
    with pytest.raises(ValidationError, match="採用されませんでした"), transaction(memory_conn):
        create_plan(
            sqlite_repository, "linked", _at(8), measurement_definition_id="other-definition"
        )
        reconciler.reconcile(["linked"], new_ids=["linked"])
    assert tuple(memory_conn.iterdump()) == before


def test_recomposition_reopened_linked_slot_copies_source(
    memory_conn: sqlite3.Connection,
    sqlite_repository: SQLiteRepository,
) -> None:
    sqlite_repository = SQLiteRepository(
        memory_conn, business_timezone_provider=lambda: ZoneInfo("UTC")
    )
    writer, _ = build_services(memory_conn, sqlite_repository, enable_links=True)
    _create_other_definition(sqlite_repository)
    create_plan(sqlite_repository, "source", _at(8))
    writer.save_manual_reading(_manual("source", "90", 8), staff_id=STAFF_ID)
    create_plan(sqlite_repository, "linked", _at(8), measurement_definition_id="other-definition")
    memory_conn.execute(
        "UPDATE planned_readings SET task_state = 'superseded', "
        "close_reason = 'schedule_recomposed', closed_at = '2026-02-04 10:00:00' "
        "WHERE planned_reading_id = 'linked'"
    )
    sqlite_repository.append_measurement_definition_link(
        MeasurementDefinitionLinkRecord(
            "other-definition", date(2026, 2, 4), DEFINITION_ID, STAFF_ID, "担当", None, _at(4)
        )
    )
    reconciler = ReadingLinkReconciler(sqlite_repository, write_reading=writer.upsert_reading)
    recompose = LinkAwareRecomposition(sqlite_repository, sqlite_repository, reconciler)
    with transaction(memory_conn):
        recompose.recompose_future_planned_readings(
            "other-definition", from_business_date=date(2026, 2, 4)
        )
    assert memory_conn.execute(
        "SELECT p.task_state, r.raw_reading, r.linked_source_planned_reading_id "
        "FROM planned_readings p JOIN reading_transactions r USING (planned_reading_id) "
        "WHERE p.planned_reading_id = 'linked'"
    ).fetchone() == ("completed", "90", "source")


@pytest.mark.parametrize("case", ["insert", "duplicate", "stale", "tie"])
def test_linked_upsert_forces_same_result_in_virtual_and_sqlite(
    memory_conn: sqlite3.Connection,
    sqlite_repository: SQLiteRepository,
    case: str,
) -> None:
    writer, _ = build_services(memory_conn, sqlite_repository)
    create_plan(sqlite_repository, "source", _at(6))
    create_plan(sqlite_repository, "target", _at(8))
    existing = _request("target", "30", 8)
    if case != "insert":
        sqlite_repository.upsert_reading(existing)
    incoming = replace(existing, linked_source_planned_reading_id="source")
    if case == "stale":
        incoming = replace(
            incoming,
            raw_reading=Decimal("31"),
            client_updated_at=existing.client_updated_at - timedelta(seconds=1),
        )
    elif case == "tie":
        incoming = replace(incoming, raw_reading=Decimal("31"))

    history = VirtualReadingHistory(sqlite_repository)
    virtual_outcome = history.apply(incoming)
    with transaction(memory_conn):
        sqlite_outcome = sqlite_repository.upsert_reading(
            writer.calculate_reading(incoming).request
        )

    expected = UpsertDisposition.INSERTED if case == "insert" else UpsertDisposition.UPDATED
    assert virtual_outcome.disposition is expected
    assert sqlite_outcome.disposition is expected
    assert memory_conn.execute(
        "SELECT linked_source_planned_reading_id, arrival_sequence FROM reading_transactions "
        "WHERE planned_reading_id = 'target'"
    ).fetchone() == ("source", 1 if case == "insert" else 2)
    assert history.get_result("target") == (
        sqlite_repository.get_mobile_reading_import_targets(["target"])["target"].existing_result
    )

    manual = replace(
        incoming, result_source=ResultSource.MANUAL, linked_source_planned_reading_id=None
    )
    sqlite_repository.upsert_reading(manual)
    assert memory_conn.execute(
        "SELECT linked_source_planned_reading_id FROM reading_transactions "
        "WHERE planned_reading_id = 'target'"
    ).fetchone() == (None,)


def test_virtual_additions_recalculate_in_schedule_order_and_match_saved_results(
    memory_conn: sqlite3.Connection,
    sqlite_repository: SQLiteRepository,
) -> None:
    writer, _ = build_services(memory_conn, sqlite_repository)
    for slot, hour in (("previous", 3), ("early", 8), ("late", 14)):
        create_plan(sqlite_repository, slot, _at(hour))
    writer.save_manual_reading(_manual("previous", "100", 3), staff_id=STAFF_ID)
    history = VirtualReadingHistory(sqlite_repository)
    late = _request("late", "130", 14)
    early = _request("early", "110", 8)
    before = tuple(memory_conn.iterdump())
    changes = memory_conn.total_changes

    assert history.apply(late).accepted
    late_first = history.get_result("late")
    assert late_first is not None and (late_first.last_reading, late_first.usage_delta) == (
        Decimal("100"),
        Decimal("30"),
    )
    assert history.apply(early).accepted

    early_result = history.get_result("early")
    late_result = history.get_result("late")
    assert early_result is not None and (early_result.last_reading, early_result.usage_delta) == (
        Decimal("100"),
        Decimal("10"),
    )
    assert late_result is not None and (late_result.last_reading, late_result.usage_delta) == (
        Decimal("110"),
        Decimal("20"),
    )
    assert history.snapshot().recalculated_reading_ids == frozenset({"late"})
    assert tuple(memory_conn.iterdump()) == before
    assert memory_conn.total_changes == changes

    with transaction(memory_conn):
        assert writer.upsert_reading(late).accepted
        assert writer.upsert_reading(early).accepted
    for slot in ("early", "late"):
        assert (
            history.get_result(slot)
            == sqlite_repository.get_mobile_reading_import_targets([slot])[slot].existing_result
        )


def test_rejected_virtual_change_does_not_affect_later_inputs(
    memory_conn: sqlite3.Connection,
    sqlite_repository: SQLiteRepository,
) -> None:
    writer, _ = build_services(memory_conn, sqlite_repository)
    for slot, hour in (("previous", 3), ("early", 8), ("late", 14)):
        create_plan(sqlite_repository, slot, _at(hour))
    writer.save_manual_reading(_manual("previous", "100", 3), staff_id=STAFF_ID)
    history = VirtualReadingHistory(sqlite_repository)
    late = _request("late", "110", 14)
    rejected = _request("early", "120", 8)
    assert history.apply(late).accepted
    before = history.snapshot()
    database_before = tuple(memory_conn.iterdump())

    calculated = history.calculate_reading(rejected)
    assert (calculated.request.last_reading, calculated.request.usage_delta) == (
        Decimal("100"),
        Decimal("20"),
    )
    with pytest.raises(VirtualRecalculationError) as failure:
        history.apply(rejected)
    assert failure.value.stage is VirtualRecalculationStage.READING
    assert isinstance(failure.value.original_error, NegativeUsageDeltaError)
    assert history.snapshot() == before
    assert tuple(memory_conn.iterdump()) == database_before

    accepted = _request("early", "105", 8)
    assert history.apply(accepted).accepted
    late_result = history.get_result("late")
    assert late_result is not None and (late_result.last_reading, late_result.usage_delta) == (
        Decimal("105"),
        Decimal("5"),
    )
    with transaction(memory_conn):
        assert writer.upsert_reading(late).accepted
    with pytest.raises(NegativeUsageDeltaError) as saved_failure, transaction(memory_conn):
        writer.upsert_reading(rejected)
    assert str(failure.value.original_error) == str(saved_failure.value)
    with transaction(memory_conn):
        assert writer.upsert_reading(accepted).accepted
    assert (
        history.get_result("late")
        == sqlite_repository.get_mobile_reading_import_targets(["late"])["late"].existing_result
    )


@pytest.mark.parametrize("initial", ["5", None])
@pytest.mark.parametrize("order", [("early", "late"), ("late", "early")])
def test_virtual_additions_use_replacement_initial_and_then_virtual_previous(
    memory_conn: sqlite3.Connection,
    sqlite_repository: SQLiteRepository,
    initial: str | None,
    order: tuple[str, str],
) -> None:
    writer, _ = build_services(memory_conn, sqlite_repository)
    _create_meter(sqlite_repository, "new-meter")
    create_plan(sqlite_repository, "old", _at(3))
    writer.save_manual_reading(_manual("old", "100", 3), staff_id=STAFF_ID)
    _replace_meter(
        memory_conn,
        sqlite_repository,
        writer,
        event_id="replacement",
        old_meter=METER_ID,
        new_meter="new-meter",
        hour=6,
        final="120",
        initial=initial,
    )
    create_plan(sqlite_repository, "early", _at(8), meter_id="new-meter")
    create_plan(sqlite_repository, "late", _at(14), meter_id="new-meter")
    requests = {"early": _request("early", "8", 8), "late": _request("late", "12", 14)}
    history = VirtualReadingHistory(sqlite_repository)
    before = tuple(memory_conn.iterdump())

    for slot in order:
        assert history.apply(requests[slot]).accepted

    early = history.get_result("early")
    late = history.get_result("late")
    assert early is not None and (early.last_reading, early.usage_delta) == (
        Decimal("5") if initial is not None else None,
        Decimal("3") if initial is not None else Decimal("0"),
    )
    assert late is not None and (late.last_reading, late.usage_delta) == (
        Decimal("8"),
        Decimal("4"),
    )
    early_context = history.get_calculation_context("early")
    late_context = history.get_calculation_context("late")
    assert early_context.previous is None and early_context.boundary is not None
    assert early_context.boundary.new_initial_reading == (
        Decimal(initial) if initial is not None else None
    )
    assert late_context.boundary is None and late_context.previous is not None
    assert late_context.previous.planned_reading_id == "early"
    assert tuple(memory_conn.iterdump()) == before

    with transaction(memory_conn):
        for slot in order:
            assert writer.upsert_reading(requests[slot]).accepted
    for slot in order:
        assert (
            history.get_result(slot)
            == sqlite_repository.get_mobile_reading_import_targets([slot])[slot].existing_result
        )


@pytest.mark.parametrize("initial", ["5", None])
def test_virtual_nonmeasured_first_reading_restores_replacement_boundary(
    memory_conn: sqlite3.Connection,
    sqlite_repository: SQLiteRepository,
    initial: str | None,
) -> None:
    writer, _ = build_services(memory_conn, sqlite_repository)
    _create_meter(sqlite_repository, "new-meter")
    _replace_meter(
        memory_conn,
        sqlite_repository,
        writer,
        event_id="replacement",
        old_meter=METER_ID,
        new_meter="new-meter",
        hour=6,
        final="120",
        initial=initial,
    )
    create_plan(sqlite_repository, "early", _at(8), meter_id="new-meter")
    create_plan(sqlite_repository, "late", _at(14), meter_id="new-meter")
    with transaction(memory_conn):
        writer.upsert_reading(_request("early", "8", 8))
        writer.upsert_reading(_request("late", "12", 14))
    before = tuple(memory_conn.iterdump())
    history = VirtualReadingHistory(sqlite_repository)
    skipped = _request("early", None, 8, status=ResultStatus.SKIPPED)
    skipped = replace(skipped, client_updated_at=skipped.client_updated_at + timedelta(seconds=1))

    assert history.apply(skipped).accepted

    late = history.get_result("late")
    assert late is not None and (late.last_reading, late.usage_delta) == (
        Decimal("5") if initial is not None else None,
        Decimal("7") if initial is not None else Decimal("0"),
    )
    context = history.get_calculation_context("late")
    assert context.previous is None and context.boundary is not None
    assert tuple(memory_conn.iterdump()) == before
    with transaction(memory_conn):
        assert writer.upsert_reading(skipped).accepted
    assert (
        history.get_result("late")
        == sqlite_repository.get_mobile_reading_import_targets(["late"])["late"].existing_result
    )


def test_virtual_equal_time_readings_follow_id_order_at_replacement_boundary(
    memory_conn: sqlite3.Connection,
    sqlite_repository: SQLiteRepository,
) -> None:
    writer, _ = build_services(memory_conn, sqlite_repository)
    _create_meter(sqlite_repository, "new-meter")
    _replace_meter(
        memory_conn,
        sqlite_repository,
        writer,
        event_id="replacement",
        old_meter=METER_ID,
        new_meter="new-meter",
        hour=6,
        final="120",
        initial="5",
    )
    for slot in ("a-first", "m-middle", "z-last"):
        create_plan(sqlite_repository, slot, _at(6), meter_id="new-meter")
    requests = (
        _request("z-last", "12", 6),
        _request("a-first", "8", 6),
        _request("m-middle", "10", 6),
    )
    history = VirtualReadingHistory(sqlite_repository)
    for request in requests:
        assert history.apply(request).accepted

    for slot, previous, usage in (
        ("a-first", "5", "3"),
        ("m-middle", "8", "2"),
        ("z-last", "10", "2"),
    ):
        result = history.get_result(slot)
        assert result is not None and (result.last_reading, result.usage_delta) == (
            Decimal(previous),
            Decimal(usage),
        )
    assert history.get_calculation_context("a-first").boundary is not None
    assert history.get_calculation_context("m-middle").previous is not None

    with transaction(memory_conn):
        for request in requests:
            assert writer.upsert_reading(request).accepted
    for request in requests:
        slot = request.planned_reading_id
        assert (
            history.get_result(slot)
            == sqlite_repository.get_mobile_reading_import_targets([slot])[slot].existing_result
        )


def test_virtual_skips_multiple_existing_readings_and_keeps_definitions_separate(
    memory_conn: sqlite3.Connection,
    sqlite_repository: SQLiteRepository,
) -> None:
    writer, _ = build_services(memory_conn, sqlite_repository)
    _create_other_definition(sqlite_repository)
    for slot, hour, raw in (("previous", 3, "100"), ("first", 8, "110"), ("second", 9, "120")):
        create_plan(sqlite_repository, slot, _at(hour))
        writer.save_manual_reading(_manual(slot, raw, hour), staff_id=STAFF_ID)
    create_plan(sqlite_repository, "last", _at(10))
    create_plan(
        sqlite_repository,
        "other",
        _at(9),
        measurement_definition_id="other-definition",
    )
    other = replace(_request("other", "900", 9), measurement_definition_id="other-definition")
    history = VirtualReadingHistory(sqlite_repository)
    requests = (
        other,
        _request("second", None, 9, status=ResultStatus.SKIPPED),
        _request("first", None, 8, status=ResultStatus.SKIPPED),
        _request("last", "130", 10),
        replace(_request("first", "115", 8), client_updated_at=datetime(2026, 2, 7, tzinfo=UTC)),
    )
    for request in requests:
        assert history.apply(request).accepted

    last = history.get_result("last")
    assert last is not None and (last.last_reading, last.usage_delta) == (
        Decimal("115"),
        Decimal("15"),
    )
    other_result = history.get_result("other")
    assert other_result is not None and other_result.usage_delta == Decimal("0")
    previous = history.get_calculation_context("last").previous
    assert previous is not None and previous.planned_reading_id == "first"

    with transaction(memory_conn):
        for request in requests:
            assert writer.upsert_reading(request).accepted
    for slot in ("first", "second", "last", "other"):
        assert (
            history.get_result(slot)
            == sqlite_repository.get_mobile_reading_import_targets([slot])[slot].existing_result
        )


def test_virtual_boundary_failure_rolls_back_trial_and_keeps_prior_accepted_rows(
    memory_conn: sqlite3.Connection,
    sqlite_repository: SQLiteRepository,
) -> None:
    writer, _ = build_services(memory_conn, sqlite_repository)
    _create_meter(sqlite_repository, "new-meter")
    create_plan(sqlite_repository, "previous", _at(3))
    create_plan(sqlite_repository, "old-target", _at(4))
    writer.save_manual_reading(_manual("previous", "100", 3), staff_id=STAFF_ID)
    _replace_meter(
        memory_conn,
        sqlite_repository,
        writer,
        event_id="replacement",
        old_meter=METER_ID,
        new_meter="new-meter",
        hour=6,
        final="120",
        initial="5",
    )
    create_plan(sqlite_repository, "new-first", _at(8), meter_id="new-meter")
    new_first = _request("new-first", "8", 8)
    rejected = _request("old-target", "130", 4)
    history = VirtualReadingHistory(sqlite_repository)
    assert history.apply(new_first).accepted
    before = history.snapshot()
    database_before = tuple(memory_conn.iterdump())

    with pytest.raises(VirtualRecalculationError) as failure:
        history.apply(rejected)
    assert failure.value.stage is VirtualRecalculationStage.BOUNDARY
    assert failure.value.replacement_event_id == "replacement"
    assert isinstance(failure.value.original_error, NegativeUsageDeltaError)
    assert history.snapshot() == before
    assert tuple(memory_conn.iterdump()) == database_before

    accepted = _request("old-target", "110", 4)
    assert history.apply(accepted).accepted
    snapshot = history.snapshot()
    assert snapshot.recalculated_reading_ids == frozenset({"new-first"})
    assert len(snapshot.boundary_updates) == 1
    boundary = snapshot.boundary_updates[0]
    assert (boundary.previous_measured_reading, boundary.old_meter_usage_delta) == (
        Decimal("110"),
        Decimal("10"),
    )
    with transaction(memory_conn):
        writer.upsert_reading(new_first)
    with pytest.raises(NegativeUsageDeltaError) as saved_failure, transaction(memory_conn):
        writer.upsert_reading(rejected)
    assert str(failure.value.original_error) == str(saved_failure.value)
    with transaction(memory_conn):
        writer.upsert_reading(accepted)
    stored = sqlite_repository.list_replacement_boundaries_for_event("replacement")[0]
    assert (
        stored.previous_measured_reading,
        stored.previous_measured_planned_reading_id,
        stored.old_meter_usage_delta,
    ) == (
        boundary.previous_measured_reading,
        boundary.previous_measured_planned_reading_id,
        boundary.old_meter_usage_delta,
    )


def test_virtual_meter_reuse_preserves_boundary_before_following_error_order(
    memory_conn: sqlite3.Connection,
    sqlite_repository: SQLiteRepository,
) -> None:
    writer, _ = build_services(memory_conn, sqlite_repository)
    _create_meter(sqlite_repository, "new-meter")
    create_plan(sqlite_repository, "old", _at(3))
    writer.save_manual_reading(_manual("old", "100", 3), staff_id=STAFF_ID)
    _replace_meter(
        memory_conn,
        sqlite_repository,
        writer,
        event_id="first",
        old_meter=METER_ID,
        new_meter="new-meter",
        hour=5,
        final="120",
        initial="5",
    )
    create_plan(sqlite_repository, "new", _at(6), meter_id="new-meter")
    writer.save_manual_reading(_manual("new", "8", 6), staff_id=STAFF_ID)
    _replace_meter(
        memory_conn,
        sqlite_repository,
        writer,
        event_id="second",
        old_meter="new-meter",
        new_meter=METER_ID,
        hour=7,
        final="12",
        initial="10",
    )
    create_plan(sqlite_repository, "target", _at(8))
    create_plan(sqlite_repository, "following", _at(9))
    sqlite_repository.upsert_reading(_request("following", "9", 9))
    memory_conn.execute(
        "UPDATE replacement_boundaries SET old_final_reading = ? WHERE replacement_event_id = ?",
        ("90", "first"),
    )
    request = _request("target", "11", 8)

    for expected_stage, expected_message in (
        (VirtualRecalculationStage.BOUNDARY, "前回値 100 より小さい今回値 90"),
        (VirtualRecalculationStage.READING, "前回値 11 より小さい今回値 9"),
    ):
        history = VirtualReadingHistory(sqlite_repository)
        before = history.snapshot()
        database_before = tuple(memory_conn.iterdump())
        with pytest.raises(VirtualRecalculationError) as failure:
            history.apply(request)
        assert failure.value.stage is expected_stage
        assert expected_message in str(failure.value.original_error)
        assert history.snapshot() == before
        assert tuple(memory_conn.iterdump()) == database_before
        with pytest.raises(NegativeUsageDeltaError) as saved_failure, transaction(memory_conn):
            writer.upsert_reading(request)
        assert str(failure.value.original_error) == str(saved_failure.value)
        memory_conn.execute(
            "UPDATE replacement_boundaries SET old_final_reading = ? "
            "WHERE replacement_event_id = ?",
            ("120", "first"),
        )
    memory_conn.execute(
        "UPDATE reading_transactions SET raw_reading = ? WHERE planned_reading_id = ?",
        ("12", "following"),
    )
    history = VirtualReadingHistory(sqlite_repository)
    assert history.apply(request).accepted
    snapshot = history.snapshot()
    assert {update.replacement_event_id for update in snapshot.boundary_updates} == {
        "first",
        "second",
    }
    assert snapshot.recalculated_reading_ids == frozenset({"new", "target", "following"})
    with transaction(memory_conn):
        assert writer.upsert_reading(request).accepted
    for slot in ("new", "target", "following"):
        assert (
            history.get_result(slot)
            == sqlite_repository.get_mobile_reading_import_targets([slot])[slot].existing_result
        )
    for update in snapshot.boundary_updates:
        stored = sqlite_repository.list_replacement_boundaries_for_event(
            update.replacement_event_id
        )[0]
        assert (
            stored.previous_measured_reading,
            stored.previous_measured_planned_reading_id,
            stored.old_meter_usage_delta,
        ) == (
            update.previous_measured_reading,
            update.previous_measured_planned_reading_id,
            update.old_meter_usage_delta,
        )


def test_virtual_downstream_failure_discards_boundary_and_earlier_recalculations(
    memory_conn: sqlite3.Connection,
    sqlite_repository: SQLiteRepository,
) -> None:
    writer, _ = build_services(memory_conn, sqlite_repository)
    _create_meter(sqlite_repository, "new-meter")
    create_plan(sqlite_repository, "old", _at(3))
    create_plan(sqlite_repository, "old-target", _at(4))
    writer.save_manual_reading(_manual("old", "100", 3), staff_id=STAFF_ID)
    _replace_meter(
        memory_conn,
        sqlite_repository,
        writer,
        event_id="replacement",
        old_meter=METER_ID,
        new_meter="new-meter",
        hour=6,
        final="120",
        initial="5",
    )
    create_plan(sqlite_repository, "new-first", _at(8), meter_id="new-meter")
    create_plan(sqlite_repository, "new-late", _at(14), meter_id="new-meter")
    create_plan(sqlite_repository, "other", _at(15), meter_id="new-meter")
    with transaction(memory_conn):
        writer.upsert_reading(_request("new-first", "8", 8))
        writer.upsert_reading(_request("new-late", "12", 14))
    memory_conn.execute(
        "UPDATE reading_transactions SET raw_reading = ? WHERE planned_reading_id = ?",
        ("6", "new-late"),
    )
    history = VirtualReadingHistory(sqlite_repository)
    other = _request("other", "20", 15)
    assert history.apply(other).accepted
    before = history.snapshot()
    database_before = tuple(memory_conn.iterdump())
    target = _request("old-target", "110", 4)

    with pytest.raises(VirtualRecalculationError) as failure:
        history.apply(target)
    assert failure.value.stage is VirtualRecalculationStage.READING
    assert isinstance(failure.value.original_error, NegativeUsageDeltaError)
    assert history.snapshot() == before
    assert tuple(memory_conn.iterdump()) == database_before
    with pytest.raises(NegativeUsageDeltaError) as saved_failure, transaction(memory_conn):
        writer.upsert_reading(target)
    assert str(failure.value.original_error) == str(saved_failure.value)

    memory_conn.execute(
        "UPDATE reading_transactions SET raw_reading = ? WHERE planned_reading_id = ?",
        ("12", "new-late"),
    )
    assert history.apply(target).accepted
    assert history.snapshot().recalculated_reading_ids == frozenset(
        {"new-first", "new-late", "other"}
    )
    assert len(history.snapshot().boundary_updates) == 1
    with transaction(memory_conn):
        writer.upsert_reading(other)
        writer.upsert_reading(target)
    for slot in ("other", "old-target", "new-first", "new-late"):
        assert (
            history.get_result(slot)
            == sqlite_repository.get_mobile_reading_import_targets([slot])[slot].existing_result
        )


def test_virtual_recalculation_ids_are_unique_even_when_values_do_not_change(
    memory_conn: sqlite3.Connection,
    sqlite_repository: SQLiteRepository,
) -> None:
    writer, _ = build_services(memory_conn, sqlite_repository)
    for slot, hour in (("previous", 3), ("first", 8), ("second", 9), ("late", 14)):
        create_plan(sqlite_repository, slot, _at(hour))
    writer.save_manual_reading(_manual("previous", "100", 3), staff_id=STAFF_ID)
    writer.save_manual_reading(_manual("late", "120", 14), staff_id=STAFF_ID)
    history = VirtualReadingHistory(sqlite_repository)
    first = _request("first", "100", 8)
    second = _request("second", "100", 9)

    assert history.apply(first).accepted
    first_snapshot = history.snapshot()
    assert first_snapshot.recalculated_reading_ids == frozenset({"late"})
    result = history.get_result("late")
    assert result is not None and (result.last_reading, result.usage_delta) == (
        Decimal("100"),
        Decimal("20"),
    )
    assert history.apply(second).accepted
    assert history.snapshot().recalculated_reading_ids == frozenset({"late"})
    with transaction(memory_conn):
        writer.upsert_reading(first)
        writer.upsert_reading(second)
    assert (
        history.get_result("late")
        == sqlite_repository.get_mobile_reading_import_targets(["late"])["late"].existing_result
    )


def test_virtual_uses_replacement_assignment_multiplier_and_rollover(
    memory_conn: sqlite3.Connection,
    sqlite_repository: SQLiteRepository,
) -> None:
    writer, _ = build_services(memory_conn, sqlite_repository)
    _create_meter(sqlite_repository, "new-meter")
    _replace_meter(
        memory_conn,
        sqlite_repository,
        writer,
        event_id="replacement",
        old_meter=METER_ID,
        new_meter="new-meter",
        hour=6,
        final="120",
        initial="5",
    )
    memory_conn.execute(
        "UPDATE meter_assignments SET multiplier = ?, rollover_value = ? WHERE meter_id = ?",
        ("2", "10", "new-meter"),
    )
    create_plan(sqlite_repository, "early", _at(8), meter_id="new-meter")
    create_plan(sqlite_repository, "late", _at(14), meter_id="new-meter")
    early = _request("early", "8", 8)
    late = _request("late", "2", 14)
    history = VirtualReadingHistory(sqlite_repository)
    assert history.apply(late).accepted
    assert history.apply(early).accepted
    early_result = history.get_result("early")
    late_result = history.get_result("late")
    assert early_result is not None and (early_result.last_reading, early_result.usage_delta) == (
        Decimal("5"),
        Decimal("6"),
    )
    assert late_result is not None and (late_result.last_reading, late_result.usage_delta) == (
        Decimal("8"),
        Decimal("8"),
    )
    calculated = history.calculate_reading(late)
    assert (calculated.assignment.multiplier, calculated.assignment.rollover_value) == (
        Decimal("2"),
        Decimal("10"),
    )
    with transaction(memory_conn):
        writer.upsert_reading(late)
        writer.upsert_reading(early)
    assert (
        history.get_result("late")
        == sqlite_repository.get_mobile_reading_import_targets(["late"])["late"].existing_result
    )


def test_virtual_unexpected_failure_does_not_publish_partial_changes(
    memory_conn: sqlite3.Connection,
    sqlite_repository: SQLiteRepository,
) -> None:
    writer, _ = build_services(memory_conn, sqlite_repository)
    for slot, hour in (("previous", 3), ("target", 8), ("following", 14)):
        create_plan(sqlite_repository, slot, _at(hour))
    writer.save_manual_reading(_manual("previous", "100", 3), staff_id=STAFF_ID)
    writer.save_manual_reading(_manual("following", "130", 14), staff_id=STAFF_ID)

    class FailingCalculation(UsageDeltaCalculationService):
        def calculate_measured_reading(
            self,
            measurement_definition: MeasurementDefinitionRecord,
            raw_reading: Decimal,
            previous_measured_reading: HistoricalMeasuredReadingRecord | None,
            replacement_boundary: ReplacementBoundaryRecord | None = None,
            *,
            definition_initial_reading: Decimal | None = None,
        ) -> UsageDeltaCalculationResult:
            if raw_reading == Decimal("130"):
                raise RuntimeError("予期しない計算障害")
            return super().calculate_measured_reading(
                measurement_definition,
                raw_reading,
                previous_measured_reading,
                replacement_boundary,
                definition_initial_reading=definition_initial_reading,
            )

    history = VirtualReadingHistory(sqlite_repository, calculation_service=FailingCalculation())
    before = history.snapshot()
    database_before = tuple(memory_conn.iterdump())
    with pytest.raises(RuntimeError, match="予期しない計算障害"):
        history.apply(_request("target", "110", 8))
    assert history.snapshot() == before
    assert tuple(memory_conn.iterdump()) == database_before


def test_virtual_duplicate_then_earlier_input_keeps_audit_and_recalculates_existing(
    memory_conn: sqlite3.Connection,
    sqlite_repository: SQLiteRepository,
) -> None:
    writer, _ = build_services(memory_conn, sqlite_repository)
    for slot, hour in (("previous", 3), ("early", 8), ("late", 14)):
        create_plan(sqlite_repository, slot, _at(hour))
    writer.save_manual_reading(_manual("previous", "100", 3), staff_id=STAFF_ID)
    stored = _request("late", "120.00", 14)
    with transaction(memory_conn):
        writer.upsert_reading(stored)
    original = sqlite_repository.get_mobile_reading_import_targets(["late"])["late"].existing_result
    assert original is not None
    japan = timezone(timedelta(hours=9))
    duplicate = replace(
        stored,
        raw_reading=Decimal("120.0"),
        recorded_at=stored.recorded_at.astimezone(japan).replace(microsecond=999999),
        client_updated_at=stored.client_updated_at.astimezone(japan).replace(microsecond=999999),
        updated_by="別の担当者",
        signature="異なる署名",
    )
    history = VirtualReadingHistory(sqlite_repository)
    before = history.snapshot()
    assert history.apply(duplicate).disposition is UpsertDisposition.IGNORED_DUPLICATE
    assert history.snapshot() == before
    early = _request("early", "110", 8)
    assert history.apply(early).accepted
    late = history.get_result("late")
    assert late is not None and (late.last_reading, late.usage_delta) == (
        Decimal("110"),
        Decimal("10"),
    )
    assert (late.signature, late.updated_by, late.device_id, late.arrival_sequence) == (
        original.signature,
        original.updated_by,
        original.device_id,
        original.arrival_sequence,
    )
    with transaction(memory_conn):
        assert writer.upsert_reading(duplicate).disposition is UpsertDisposition.IGNORED_DUPLICATE
        assert writer.upsert_reading(early).accepted
    assert (
        history.get_result("late")
        == sqlite_repository.get_mobile_reading_import_targets(["late"])["late"].existing_result
    )


def test_virtual_conflict_order_matches_saved_stale_and_same_time_inputs(
    memory_conn: sqlite3.Connection,
    sqlite_repository: SQLiteRepository,
) -> None:
    writer, _ = build_services(memory_conn, sqlite_repository)
    for slot, hour in (("previous", 3), ("target", 8), ("following", 14)):
        create_plan(sqlite_repository, slot, _at(hour))
    writer.save_manual_reading(_manual("previous", "100", 3), staff_id=STAFF_ID)
    current = _request("target", "110", 8)
    with transaction(memory_conn):
        writer.upsert_reading(current)
        writer.upsert_reading(_request("following", "120", 14))
    history = VirtualReadingHistory(sqlite_repository)
    stale = replace(
        current,
        raw_reading=Decimal("130"),
        client_updated_at=current.client_updated_at - timedelta(seconds=1),
    )
    before = history.snapshot()
    assert history.apply(stale).disposition is UpsertDisposition.IGNORED_STALE
    assert history.snapshot() == before
    with pytest.raises(NegativeUsageDeltaError):
        history.apply(replace(stale, raw_reading=Decimal("90")))
    assert history.snapshot() == before

    same_time = replace(current, raw_reading=Decimal("115"))
    assert history.apply(same_time).disposition is UpsertDisposition.REPLACED_ON_TIE
    following = history.get_result("following")
    assert following is not None and (following.last_reading, following.usage_delta) == (
        Decimal("115"),
        Decimal("5"),
    )
    with transaction(memory_conn):
        assert writer.upsert_reading(stale).disposition is UpsertDisposition.IGNORED_STALE
        assert writer.upsert_reading(same_time).disposition is UpsertDisposition.REPLACED_ON_TIE
    assert (
        history.get_result("following")
        == sqlite_repository.get_mobile_reading_import_targets(["following"])[
            "following"
        ].existing_result
    )


def test_virtual_structured_payload_is_immutable_and_compares_normalized_json(
    memory_conn: sqlite3.Connection,
    sqlite_repository: SQLiteRepository,
) -> None:
    writer, _ = build_services(memory_conn, sqlite_repository)
    _create_other_definition(sqlite_repository, structured=True)
    create_plan(
        sqlite_repository, "structured", _at(8), measurement_definition_id="other-definition"
    )
    payload = {"phase": "lag", "nested": {"a": 1, "b": 2}}
    request = replace(
        _request("structured", None, 8),
        measurement_definition_id="other-definition",
        structured_payload_json=payload,
    )
    history = VirtualReadingHistory(sqlite_repository)
    assert history.apply(request).accepted
    snapshot = history.snapshot()
    payload["nested"]["a"] = 99
    assert history.snapshot() == snapshot
    result = history.get_result("structured")
    assert result is not None
    assert result.structured_payload_json == ('{"nested":{"a":1,"b":2},"phase":"lag"}')

    stored = replace(request, structured_payload_json={"nested": {"b": 2, "a": 1}, "phase": "lag"})
    with transaction(memory_conn):
        writer.upsert_reading(stored)
    memory_conn.execute(
        "UPDATE reading_transactions SET structured_payload_json = ? WHERE planned_reading_id = ?",
        ('{ "phase": "lag", "nested": {"b": 2, "a": 1} }', "structured"),
    )
    fresh_history = VirtualReadingHistory(sqlite_repository)
    assert fresh_history.apply(stored).disposition is UpsertDisposition.IGNORED_DUPLICATE
    with transaction(memory_conn):
        assert writer.upsert_reading(stored).disposition is UpsertDisposition.IGNORED_DUPLICATE


@pytest.mark.parametrize(("payload", "message"), [("{", "JSON が不正"), ("[]", "JSON object")])
def test_virtual_and_repository_reject_invalid_stored_structured_payload(
    memory_conn: sqlite3.Connection,
    sqlite_repository: SQLiteRepository,
    payload: str,
    message: str,
) -> None:
    writer, _ = build_services(memory_conn, sqlite_repository)
    _create_other_definition(sqlite_repository, structured=True)
    create_plan(
        sqlite_repository, "structured", _at(8), measurement_definition_id="other-definition"
    )
    request = replace(
        _request("structured", None, 8),
        measurement_definition_id="other-definition",
        structured_payload_json={"phase": "lag"},
    )
    with transaction(memory_conn):
        writer.upsert_reading(request)
    memory_conn.execute("PRAGMA ignore_check_constraints = ON")
    memory_conn.execute(
        "UPDATE reading_transactions SET structured_payload_json = ? WHERE planned_reading_id = ?",
        (payload, "structured"),
    )
    memory_conn.execute("PRAGMA ignore_check_constraints = OFF")
    history = VirtualReadingHistory(sqlite_repository)
    with pytest.raises(ValidationError, match=message):
        history.apply(request)
    with pytest.raises(ValidationError, match=message), transaction(memory_conn):
        writer.upsert_reading(request)


def test_virtual_nonmeasured_update_recalculates_existing_result_without_changing_audit(
    memory_conn: sqlite3.Connection,
    sqlite_repository: SQLiteRepository,
) -> None:
    writer, _ = build_services(memory_conn, sqlite_repository)
    for slot, hour, raw in (("previous", 3, "100"), ("early", 8, "110"), ("late", 14, "130")):
        create_plan(sqlite_repository, slot, _at(hour))
        writer.save_manual_reading(_manual(slot, raw, hour), staff_id=STAFF_ID)
    original = sqlite_repository.get_mobile_reading_import_targets(["late"])["late"].existing_result
    assert original is not None
    history = VirtualReadingHistory(sqlite_repository)
    skipped = _request("early", None, 8, status=ResultStatus.SKIPPED)
    before = tuple(memory_conn.iterdump())

    assert history.apply(skipped).accepted

    early_result = history.get_result("early")
    late_result = history.get_result("late")
    assert early_result is not None and early_result.result_status is ResultStatus.SKIPPED
    assert early_result.raw_reading is None and early_result.usage_delta is None
    assert late_result is not None and (late_result.last_reading, late_result.usage_delta) == (
        Decimal("100"),
        Decimal("30"),
    )
    assert (
        late_result.signature,
        late_result.updated_by,
        late_result.device_id,
        late_result.arrival_sequence,
    ) == (original.signature, original.updated_by, original.device_id, original.arrival_sequence)
    assert tuple(memory_conn.iterdump()) == before

    with transaction(memory_conn):
        assert writer.upsert_reading(skipped).accepted
    assert (
        history.get_result("early")
        == sqlite_repository.get_mobile_reading_import_targets(["early"])["early"].existing_result
    )
    assert (
        history.get_result("late")
        == sqlite_repository.get_mobile_reading_import_targets(["late"])["late"].existing_result
    )
