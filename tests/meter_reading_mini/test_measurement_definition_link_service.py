from __future__ import annotations

from datetime import UTC, date, datetime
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
from meter_reading_mini.core.errors import MasterInUseError, ValidationError
from meter_reading_mini.core.measurement_definition_link_service import (
    MeasurementDefinitionLinkChange,
    MeasurementDefinitionLinkService,
)
from meter_reading_mini.core.measurement_definition_service import MeasurementDefinitionService
from meter_reading_mini.core.meter_reading_sync_repositories import (
    DailySchedule,
    ManualReadingInput,
    MeasurementDefinitionCreateRequest,
    MeasurementDefinitionLinkRecord,
    MeasurementDefinitionUpdateRequest,
    MeterMasterCreateRequest,
    PlannedReadingCreateRequest,
    ReplacementDefinitionReading,
    ScheduleItem,
)
from meter_reading_mini.core.reading_signature import calculate_meter_reading_signature
from meter_reading_mini.core.reading_write_orchestration import ReadingWriteOrchestrationService
from meter_reading_mini.core.schedule_settings import ScheduleSettingsService
from meter_reading_mini.core.timeutil import parse_utc
from meter_reading_mini.core.timezone_settings import build_scheduled_at
from meter_reading_mini.db.connection import transaction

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


def _create_plan(repository, plan_id: str, definition_id: str) -> None:
    scheduled_at = build_scheduled_at(
        BUSINESS_DATE, ReadingSession.SESSION_0800.value, tzinfo=ZoneInfo("Asia/Tokyo")
    )
    repository.create_planned_reading_if_missing(
        PlannedReadingCreateRequest(
            planned_reading_id=plan_id,
            measurement_definition_id=definition_id,
            meter_id=METER_ID,
            location_id="link-location",
            business_date=BUSINESS_DATE,
            release_date=BUSINESS_DATE,
            reading_session=ReadingSession.SESSION_0800,
            scheduled_at=scheduled_at,
        )
    )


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
