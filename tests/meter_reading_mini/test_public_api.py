from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import UTC, date, datetime
from decimal import Decimal
from functools import partial
from importlib.resources import files
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from meter_reading_mini.core.aggregation_contracts import (
    AggregationCycleGroup,
    AggregationFormulaCreateInput,
    AggregationFormulaTerm,
    AggregationFormulaVersionInput,
)
from meter_reading_mini.core.aggregation_formulas import AggregationFormulaService
from meter_reading_mini.core.contract_models import (
    CalculationMethod,
    Category,
    Purpose,
    ReadingCycle,
    ReadingSession,
    ResultStatus,
    ValueSchema,
)
from meter_reading_mini.core.meter_reading_sync_repositories import (
    ManualReadingInput,
    MeasurementDefinitionCreateRequest,
    MeterMasterCreateRequest,
    MonthlyReadingDateRecord,
    PlannedReadingCreateRequest,
    ReplacementDefinitionReading,
    ReplacementUpsertRequest,
)
from meter_reading_mini.db.connection import connect, transaction
from meter_reading_mini.db.migrations import SCHEMA_VERSION, create_schema, migrate_schema
from meter_reading_mini.db.repositories import SQLiteRepository
from meter_reading_mini.public_api import create_reader, value_reader
from meter_reading_mini.public_api.contracts import (
    METER_PUBLIC_API_VERSION,
    MeterPublicApiError,
    MeterPublicApiErrorCode,
    MeterPublicInformationCode,
    MeterPublicMissingReason,
    MeterPublicMissingReasonCode,
    MeterPublicReadingStatus,
    MeterPublicReadItem,
    MeterPublicReadRequest,
    MeterPublicReplacementRole,
    MeterPublicTargetType,
    MeterPublicUsedFormulaVersion,
    MeterPublicValue,
    MeterPublicValueKind,
    MeterPublicValueStatus,
    MeterPublicWarning,
    MeterPublicWarningCode,
)
from work_log_mini.core.meter_values import serialize_meter_value, validate_meter_value

from .reading_service_helpers import (
    DEFINITION_ID,
    STAFF_ID,
    build_services,
    create_plan,
)

_SOURCE_SERIES_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
_UPDATED_SOURCE_SERIES_ID = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"


def _validate_work_log_snapshot(value: MeterPublicValue) -> None:
    value_json, _, _ = serialize_meter_value(value)
    validate_meter_value(json.loads(value_json), value.value_kind.value)


def _create_current_database(path: Path) -> sqlite3.Connection:
    connection = connect(path)
    create_schema(connection)
    connection.execute(
        "INSERT INTO meter_app_metadata (singleton, source_series_id) VALUES (1, ?)",
        (_SOURCE_SERIES_ID,),
    )
    return connection


def _create_v8_origin_database(path: Path) -> tuple[sqlite3.Connection, SQLiteRepository]:
    connection = connect(path)
    create_schema(
        connection,
        files("meter_reading_mini.db").joinpath("schema_v8.sql").read_text(encoding="utf-8"),
        version=8,
    )
    _insert_series_id(connection)
    return connection, SQLiteRepository(connection)


def _reader(path: Path):
    return create_reader(
        path,
        ZoneInfo("Asia/Tokyo"),
        lambda: datetime(2026, 12, 5, tzinfo=UTC),
    )


def _insert_series_id(connection: sqlite3.Connection) -> None:
    connection.execute(
        "INSERT INTO meter_app_metadata (singleton, source_series_id) VALUES (1, ?)",
        (_SOURCE_SERIES_ID,),
    )


def _reader_at(path: Path, current_time: datetime):
    return create_reader(path, ZoneInfo("Asia/Tokyo"), lambda: current_time)


def _create_weekly_definition(repository: SQLiteRepository, connection: sqlite3.Connection) -> None:
    with transaction(connection):
        repository.create_meter_master(
            MeterMasterCreateRequest(
                meter_id="weekly-meter",
                location_id="weekly-location",
                location_name="週次場所",
                meter_name="週次計器",
                category=Category.ELECTRICITY,
            )
        )
        repository.create_measurement_definition(
            MeasurementDefinitionCreateRequest(
                measurement_definition_id="weekly-definition",
                location_id="weekly-location",
                display_name="週次測定",
                category=Category.ELECTRICITY,
                unit="kWh",
                value_schema=ValueSchema.DECIMAL_STRING,
                multiplier=Decimal("1"),
                decimal_places=2,
                warning_threshold=None,
                rollover_value=None,
                calculation_method=CalculationMethod.DELTA,
                reading_cycle=ReadingCycle.WEEKLY,
                purpose=Purpose.OPERATIONAL,
                generation_start_date=date(2026, 2, 1),
                initial_schedule_json=(
                    '{"weekday":"monday","reading_session":"08:00","day_offset":0}'
                ),
                initial_meter_id="weekly-meter",
            )
        )


def test_describe_uses_current_database_without_modifying_it(tmp_path: Path) -> None:
    path = tmp_path / "meter-reading.db"
    writer = _create_current_database(path)
    try:
        before = path.read_bytes()

        description = _reader(path).describe()

        assert description.source_series_id == _SOURCE_SERIES_ID
        assert description.schema_version == SCHEMA_VERSION
        assert description.api_version == METER_PUBLIC_API_VERSION
        assert writer.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)
        assert path.read_bytes() == before
    finally:
        writer.close()


def test_read_values_catalog_uses_the_same_wal_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "meter-reading.db"
    with closing(_create_current_database(path)) as writer:
        _create_weekly_definition(SQLiteRepository(writer), writer)
        read_catalog = value_reader.read_catalog

        def change_before_catalog(connection: sqlite3.Connection):
            writer.execute(
                "UPDATE measurement_definitions SET display_name = ? "
                "WHERE measurement_definition_id = ?",
                ("変更後", "weekly-definition"),
            )
            return read_catalog(connection)

        monkeypatch.setattr(value_reader, "read_catalog", change_before_catalog)
        response = _reader(path).read_values(MeterPublicReadRequest(date(2026, 2, 1), ()))
        assert response.catalog.definitions[0].display_name == "週次測定"
        assert writer.execute(
            "SELECT display_name FROM measurement_definitions WHERE measurement_definition_id = ?",
            ("weekly-definition",),
        ).fetchone() == ("変更後",)


def test_missing_database_is_reported_without_creating_a_file(tmp_path: Path) -> None:
    path = tmp_path / "missing.db"

    with pytest.raises(MeterPublicApiError) as error:
        _reader(path).describe()

    assert error.value.code is MeterPublicApiErrorCode.DATABASE_NOT_FOUND
    assert not path.exists()


@pytest.mark.parametrize(
    ("timezone_name", "current_time", "business_date", "is_future"),
    [
        ("Asia/Tokyo", datetime(2026, 2, 28, 14, 59, tzinfo=UTC), date(2026, 3, 1), True),
        ("Asia/Tokyo", datetime(2026, 2, 28, 15, 0, tzinfo=UTC), date(2026, 3, 1), False),
        ("America/New_York", datetime(2026, 3, 8, 4, 59, tzinfo=UTC), date(2026, 3, 8), True),
        ("America/New_York", datetime(2026, 3, 8, 5, 0, tzinfo=UTC), date(2026, 3, 8), False),
    ],
)
def test_read_values_rejects_future_business_dates_at_local_date_boundaries(
    tmp_path: Path,
    timezone_name: str,
    current_time: datetime,
    business_date: date,
    is_future: bool,
) -> None:
    path = tmp_path / "meter-reading.db"
    writer = _create_current_database(path)
    try:
        reader = create_reader(
            path,
            ZoneInfo(timezone_name),
            lambda: current_time,
        )
        request = MeterPublicReadRequest(business_date, ())

        if is_future:
            with pytest.raises(MeterPublicApiError) as error:
                reader.read_values(request)
            assert error.value.code is MeterPublicApiErrorCode.FUTURE_BUSINESS_DATE
        else:
            assert reader.read_values(request).values == ()
    finally:
        writer.close()


@pytest.mark.parametrize("version", [7, 8])
def test_old_database_requires_migration_without_changing_its_version(
    tmp_path: Path,
    version: int,
) -> None:
    path = tmp_path / "old.db"
    connection = sqlite3.connect(path, autocommit=True)
    connection.execute(f"PRAGMA user_version = {version}")
    connection.close()
    before = path.read_bytes()

    with pytest.raises(MeterPublicApiError) as error:
        _reader(path).describe()

    assert error.value.code is MeterPublicApiErrorCode.MIGRATION_REQUIRED
    assert path.read_bytes() == before
    with closing(sqlite3.connect(path)) as verification:
        assert verification.execute("PRAGMA user_version").fetchone() == (version,)


@pytest.mark.parametrize("version", [0, SCHEMA_VERSION + 1])
def test_unsupported_schema_version_is_not_migrated(tmp_path: Path, version: int) -> None:
    path = tmp_path / "unsupported.db"
    connection = sqlite3.connect(path, autocommit=True)
    connection.execute(f"PRAGMA user_version = {version}")
    connection.close()
    before = path.read_bytes()

    with pytest.raises(MeterPublicApiError) as error:
        _reader(path).describe()

    assert error.value.code is MeterPublicApiErrorCode.UNSUPPORTED_SCHEMA_VERSION
    assert path.read_bytes() == before


def test_unreadable_database_is_reported_without_modifying_it(tmp_path: Path) -> None:
    path = tmp_path / "unreadable.db"
    path.write_bytes(b"not a sqlite database")

    with pytest.raises(MeterPublicApiError) as error:
        _reader(path).describe()

    assert error.value.code is MeterPublicApiErrorCode.DATABASE_UNREADABLE
    assert path.read_bytes() == b"not a sqlite database"


def test_missing_series_metadata_is_reported_as_unreadable(tmp_path: Path) -> None:
    path = tmp_path / "missing-metadata.db"
    connection = sqlite3.connect(path, autocommit=True)
    connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    connection.execute(
        "CREATE TABLE meter_app_metadata (singleton INTEGER PRIMARY KEY, source_series_id TEXT)"
    )
    connection.close()

    with pytest.raises(MeterPublicApiError) as error:
        _reader(path).describe()

    assert error.value.code is MeterPublicApiErrorCode.DATABASE_UNREADABLE


def test_invalid_series_uuid_is_reported_as_unreadable(tmp_path: Path) -> None:
    path = tmp_path / "invalid-metadata.db"
    connection = sqlite3.connect(path, autocommit=True)
    connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    connection.execute(
        "CREATE TABLE meter_app_metadata (singleton INTEGER PRIMARY KEY, source_series_id TEXT)"
    )
    connection.execute(
        "INSERT INTO meter_app_metadata (singleton, source_series_id) VALUES (1, 'invalid')"
    )
    connection.close()

    with pytest.raises(MeterPublicApiError) as error:
        _reader(path).describe()

    assert error.value.code is MeterPublicApiErrorCode.DATABASE_UNREADABLE


def test_read_snapshot_is_consistent_during_a_concurrent_wal_write(tmp_path: Path) -> None:
    path = tmp_path / "live.db"
    writer = _create_current_database(path)
    try:
        reader = _reader(path)

        def read_during_update(
            connection: sqlite3.Connection,
            _description: object,
        ) -> tuple[str, str]:
            before = str(
                connection.execute(
                    "SELECT source_series_id FROM meter_app_metadata WHERE singleton = 1"
                ).fetchone()[0]
            )
            writer.execute(
                "UPDATE meter_app_metadata SET source_series_id = ? WHERE singleton = 1",
                (_UPDATED_SOURCE_SERIES_ID,),
            )
            after = str(
                connection.execute(
                    "SELECT source_series_id FROM meter_app_metadata WHERE singleton = 1"
                ).fetchone()[0]
            )
            return before, after

        before, after = reader._read_snapshot(read_during_update)

        assert before == after == _SOURCE_SERIES_ID
        assert writer.execute(
            "SELECT source_series_id FROM meter_app_metadata WHERE singleton = 1"
        ).fetchone() == (_UPDATED_SOURCE_SERIES_ID,)
    finally:
        writer.close()


def test_reader_can_open_database_while_application_writer_connection_is_open(
    tmp_path: Path,
) -> None:
    writer = _create_current_database(tmp_path / "active.db")
    try:
        assert _reader(tmp_path / "active.db").describe().source_series_id == _SOURCE_SERIES_ID
    finally:
        writer.close()


def test_read_values_preserves_zero_usage(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    tmp_path: Path,
) -> None:
    connection, repository = file_database_repository
    _insert_series_id(connection)
    writer, _ = build_services(connection, repository)
    for day, raw in ((3, "10"), (4, "10")):
        scheduled_at = datetime(2026, 2, day, 3, tzinfo=UTC)
        planned_id = f"zero-usage-{day}"
        create_plan(repository, planned_id, scheduled_at)
        writer.save_manual_reading(
            ManualReadingInput(
                planned_id,
                ResultStatus.MEASURED,
                scheduled_at,
                Decimal(raw),
                None,
            ),
            staff_id=STAFF_ID,
        )

    response = _reader(tmp_path / "meter-reading.db").read_values(
        MeterPublicReadRequest(
            date(2026, 2, 4),
            (
                MeterPublicReadItem(
                    MeterPublicTargetType.DEFINITION,
                    DEFINITION_ID,
                    MeterPublicValueKind.DAILY_USAGE,
                ),
            ),
        )
    )

    value = response.values[0]
    assert value.status is MeterPublicValueStatus.CONFIRMED
    assert value.value == Decimal("0")
    assert value.missing_reasons == ()
    _validate_work_log_snapshot(value)


def test_read_values_keeps_decimal_precision_across_rollover(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    tmp_path: Path,
) -> None:
    connection, repository = file_database_repository
    _insert_series_id(connection)
    writer, _ = build_services(
        connection,
        repository,
        multiplier=Decimal("1.234567"),
        rollover_value=Decimal("1000"),
    )
    for day, raw in ((3, "999.9"), (4, "0.1")):
        scheduled_at = datetime(2026, 2, day, 3, tzinfo=UTC)
        planned_id = f"rollover-{day}"
        create_plan(repository, planned_id, scheduled_at)
        writer.save_manual_reading(
            ManualReadingInput(
                planned_id,
                ResultStatus.MEASURED,
                scheduled_at,
                Decimal(raw),
                None,
            ),
            staff_id=STAFF_ID,
        )

    value = (
        _reader(tmp_path / "meter-reading.db")
        .read_values(
            MeterPublicReadRequest(
                date(2026, 2, 4),
                (
                    MeterPublicReadItem(
                        MeterPublicTargetType.DEFINITION,
                        DEFINITION_ID,
                        MeterPublicValueKind.DAILY_USAGE,
                    ),
                ),
            )
        )
        .values[0]
    )

    assert value.value == Decimal("0.2469134")
    assert value.status is MeterPublicValueStatus.CONFIRMED


def test_period_total_includes_usage_carried_from_previous_month_baseline(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    tmp_path: Path,
) -> None:
    connection, repository = file_database_repository
    _insert_series_id(connection)
    writer, _ = build_services(connection, repository)
    connection.execute(
        "UPDATE measurement_definitions SET generation_start_date = '2026-01-01' "
        "WHERE measurement_definition_id = ?",
        (DEFINITION_ID,),
    )
    connection.execute(
        "UPDATE meter_assignments SET effective_from = '2026-01-30 15:00:00' "
        "WHERE measurement_definition_id = ?",
        (DEFINITION_ID,),
    )
    for business_date, raw in (
        (date(2026, 1, 31), "100"),
        (date(2026, 2, 1), "110"),
    ):
        scheduled_at = datetime(
            business_date.year,
            business_date.month,
            business_date.day,
            3,
            tzinfo=UTC,
        )
        planned_id = f"carryover-{business_date.isoformat()}"
        create_plan(repository, planned_id, scheduled_at)
        writer.save_manual_reading(
            ManualReadingInput(
                planned_id,
                ResultStatus.MEASURED,
                scheduled_at,
                Decimal(raw),
                None,
            ),
            staff_id=STAFF_ID,
        )

    value = (
        _reader(tmp_path / "meter-reading.db")
        .read_values(
            MeterPublicReadRequest(
                date(2026, 2, 1),
                (
                    MeterPublicReadItem(
                        MeterPublicTargetType.DEFINITION,
                        DEFINITION_ID,
                        MeterPublicValueKind.PERIOD_TOTAL,
                    ),
                ),
            )
        )
        .values[0]
    )

    assert value.value == Decimal("10")
    assert value.status is MeterPublicValueStatus.CONFIRMED
    assert any(item.code is MeterPublicInformationCode.CARRYOVER for item in value.information)


@pytest.mark.parametrize(
    ("new_initial_reading", "expected_total"),
    [(Decimal("5"), Decimal("14")), (None, Decimal("10"))],
)
def test_period_total_includes_exchange_usage_with_or_without_new_initial_value(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    tmp_path: Path,
    new_initial_reading: Decimal | None,
    expected_total: Decimal,
) -> None:
    connection, repository = file_database_repository
    _insert_series_id(connection)
    writer, _ = build_services(connection, repository)
    first_at = datetime(2026, 2, 1, 3, tzinfo=UTC)
    create_plan(repository, "before-exchange", first_at)
    writer.save_manual_reading(
        ManualReadingInput(
            "before-exchange",
            ResultStatus.MEASURED,
            first_at,
            Decimal("100"),
            None,
        ),
        staff_id=STAFF_ID,
    )
    with transaction(connection):
        repository.create_meter_master(
            MeterMasterCreateRequest(
                meter_id="exchange-total-meter",
                location_id="test-location",
                location_name="試験場所",
                meter_name="交換後メーター",
                category=Category.WATER,
            )
        )
        replacement = ReplacementUpsertRequest(
            replacement_event_id="exchange-total",
            location_id="test-location",
            old_meter_id="test-meter",
            new_meter_id="exchange-total-meter",
            replaced_at=datetime(2026, 2, 2, 4, tzinfo=UTC),
            client_updated_at=datetime(2026, 2, 2, 4, tzinfo=UTC),
            old_final_reading=None,
            new_initial_reading=None,
            updated_by="試験担当",
            note=None,
            definition_readings=(
                ReplacementDefinitionReading(
                    DEFINITION_ID,
                    Decimal("110"),
                    new_initial_reading,
                ),
            ),
        )
        repository.upsert_replacement(replacement)
        repository.reflect_replacement(replacement)
        writer.recalculate_after_replacement(replacement)
    after_at = datetime(2026, 2, 3, 3, tzinfo=UTC)
    create_plan(
        repository,
        "after-exchange",
        after_at,
        meter_id="exchange-total-meter",
    )
    writer.save_manual_reading(
        ManualReadingInput(
            "after-exchange",
            ResultStatus.MEASURED,
            after_at,
            Decimal("9"),
            None,
        ),
        staff_id=STAFF_ID,
    )

    value = (
        _reader(tmp_path / "meter-reading.db")
        .read_values(
            MeterPublicReadRequest(
                date(2026, 2, 4),
                (
                    MeterPublicReadItem(
                        MeterPublicTargetType.DEFINITION,
                        DEFINITION_ID,
                        MeterPublicValueKind.PERIOD_TOTAL,
                    ),
                ),
            )
        )
        .values[0]
    )

    assert value.value == expected_total
    assert value.status is MeterPublicValueStatus.REFERENCE_WITH_MISSING
    _validate_work_log_snapshot(value)


@pytest.mark.parametrize(
    "value_kind",
    [MeterPublicValueKind.PERIOD_MAX, MeterPublicValueKind.PERIOD_MIN],
)
def test_raw_period_extreme_uses_earliest_scheduled_reading_for_ties(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    tmp_path: Path,
    value_kind: MeterPublicValueKind,
) -> None:
    connection, repository = file_database_repository
    _insert_series_id(connection)
    writer, _ = build_services(
        connection, repository, calculation_method=CalculationMethod.RAW_ONLY
    )
    for session, hour, planned_id in (
        (ReadingSession.SESSION_0800, 3, "raw-morning"),
        (ReadingSession.SESSION_1400, 5, "raw-afternoon"),
    ):
        scheduled_at = datetime(2026, 2, 2, hour, tzinfo=UTC)
        repository.create_planned_reading_if_missing(
            PlannedReadingCreateRequest(
                planned_reading_id=planned_id,
                measurement_definition_id=DEFINITION_ID,
                meter_id="test-meter",
                location_id="test-location",
                business_date=date(2026, 2, 2),
                release_date=date(2026, 2, 2),
                reading_session=session,
                scheduled_at=scheduled_at,
            )
        )
        writer.save_manual_reading(
            ManualReadingInput(
                planned_id,
                ResultStatus.MEASURED,
                scheduled_at,
                Decimal("9"),
                None,
            ),
            staff_id=STAFF_ID,
        )
    superseded_at = datetime(2026, 2, 3, 3, tzinfo=UTC)
    create_plan(repository, "raw-superseded", superseded_at)
    writer.save_manual_reading(
        ManualReadingInput(
            "raw-superseded",
            ResultStatus.MEASURED,
            superseded_at,
            Decimal("100"),
            None,
        ),
        staff_id=STAFF_ID,
    )
    with transaction(connection):
        repository.supersede_planned_readings(["raw-superseded"], superseded_at=superseded_at)

    value = (
        _reader(tmp_path / "meter-reading.db")
        .read_values(
            MeterPublicReadRequest(
                date(2026, 2, 2),
                (
                    MeterPublicReadItem(
                        MeterPublicTargetType.DEFINITION,
                        DEFINITION_ID,
                        value_kind,
                    ),
                ),
            )
        )
        .values[0]
    )

    assert value.value == Decimal("9")
    assert value.occurrence_at == datetime(2026, 2, 2, 3, tzinfo=UTC)
    assert value.status is MeterPublicValueStatus.REFERENCE_WITH_MISSING
    assert value.missing_reasons[0].code is (
        MeterPublicMissingReasonCode.PLANNED_READING_NOT_GENERATED
    )


@pytest.mark.parametrize(
    ("value_kind", "expected_value", "expected_date"),
    [
        (MeterPublicValueKind.PERIOD_MAX, Decimal("7"), date(2026, 2, 3)),
        (MeterPublicValueKind.PERIOD_MIN, Decimal("5"), date(2026, 2, 2)),
    ],
)
def test_daily_period_extreme_excludes_unmeasured_and_uncreated_days(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    tmp_path: Path,
    value_kind: MeterPublicValueKind,
    expected_value: Decimal,
    expected_date: date,
) -> None:
    connection, repository = file_database_repository
    _insert_series_id(connection)
    writer, _ = build_services(connection, repository)
    for day, raw in ((1, "10"), (2, "15"), (3, "22")):
        scheduled_at = datetime(2026, 2, day, 3, tzinfo=UTC)
        planned_id = f"daily-extreme-{day}"
        create_plan(repository, planned_id, scheduled_at)
        writer.save_manual_reading(
            ManualReadingInput(
                planned_id,
                ResultStatus.MEASURED,
                scheduled_at,
                Decimal(raw),
                None,
            ),
            staff_id=STAFF_ID,
        )
    create_plan(repository, "daily-extreme-open", datetime(2026, 2, 4, 3, tzinfo=UTC))

    value = (
        _reader(tmp_path / "meter-reading.db")
        .read_values(
            MeterPublicReadRequest(
                date(2026, 2, 4),
                (
                    MeterPublicReadItem(
                        MeterPublicTargetType.DEFINITION,
                        DEFINITION_ID,
                        value_kind,
                    ),
                ),
            )
        )
        .values[0]
    )

    assert value.value == expected_value
    assert value.occurrence_date == expected_date
    assert value.excluded_day_count == 2
    assert value.status is MeterPublicValueStatus.REFERENCE_WITH_MISSING
    _validate_work_log_snapshot(value)


def test_daily_period_extreme_counts_uncreated_days_after_generation_started(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    tmp_path: Path,
) -> None:
    connection, repository = file_database_repository
    _insert_series_id(connection)
    writer, _ = build_services(connection, repository)
    connection.execute(
        "UPDATE meter_assignments SET effective_from = '2026-01-30 15:00:00' "
        "WHERE measurement_definition_id = ?",
        (DEFINITION_ID,),
    )
    for day, raw in ((31, "10"), (1, "12")):
        month = 1 if day == 31 else 2
        scheduled_at = datetime(2026, month, day, 3, tzinfo=UTC)
        planned_id = f"synthetic-extreme-{scheduled_at.date().isoformat()}"
        create_plan(repository, planned_id, scheduled_at)
        writer.save_manual_reading(
            ManualReadingInput(
                planned_id,
                ResultStatus.MEASURED,
                scheduled_at,
                Decimal(raw),
                None,
            ),
            staff_id=STAFF_ID,
        )

    value = (
        _reader(tmp_path / "meter-reading.db")
        .read_values(
            MeterPublicReadRequest(
                date(2026, 2, 3),
                (
                    MeterPublicReadItem(
                        MeterPublicTargetType.DEFINITION,
                        DEFINITION_ID,
                        MeterPublicValueKind.PERIOD_MAX,
                    ),
                ),
            )
        )
        .values[0]
    )

    assert value.value == Decimal("2")
    assert value.excluded_day_count == 2
    assert value.status is MeterPublicValueStatus.REFERENCE_WITH_MISSING
    assert value.missing_reasons == (
        MeterPublicMissingReason(
            MeterPublicMissingReasonCode.PLANNED_READING_NOT_GENERATED,
            2,
        ),
    )


def test_daily_period_extreme_is_not_applicable_before_generation_starts(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    tmp_path: Path,
) -> None:
    connection, repository = file_database_repository
    _insert_series_id(connection)
    build_services(connection, repository)
    connection.execute(
        "UPDATE measurement_definitions SET generation_start_date = '2026-03-01' "
        "WHERE measurement_definition_id = ?",
        (DEFINITION_ID,),
    )

    value = (
        _reader(tmp_path / "meter-reading.db")
        .read_values(
            MeterPublicReadRequest(
                date(2026, 2, 4),
                (
                    MeterPublicReadItem(
                        MeterPublicTargetType.DEFINITION,
                        DEFINITION_ID,
                        MeterPublicValueKind.PERIOD_MAX,
                    ),
                ),
            )
        )
        .values[0]
    )

    assert value.status is MeterPublicValueStatus.NOT_APPLICABLE
    assert value.value is None
    assert value.excluded_day_count == 0


def test_read_values_reports_uncreated_expected_slot_but_not_unscheduled_day(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    tmp_path: Path,
) -> None:
    connection, repository = file_database_repository
    _insert_series_id(connection)
    _create_weekly_definition(repository, connection)
    api = _reader(tmp_path / "meter-reading.db")

    unscheduled = api.read_values(
        MeterPublicReadRequest(
            date(2026, 2, 4),
            (
                MeterPublicReadItem(
                    MeterPublicTargetType.DEFINITION,
                    "weekly-definition",
                    MeterPublicValueKind.DAY_READINGS,
                ),
            ),
        )
    ).values[0]
    assert unscheduled.status is MeterPublicValueStatus.NOT_APPLICABLE
    assert unscheduled.day_readings == ()
    assert unscheduled.missing_reasons == ()
    assert unscheduled.warnings == ()

    expected = api.read_values(
        MeterPublicReadRequest(
            date(2026, 2, 2),
            (
                MeterPublicReadItem(
                    MeterPublicTargetType.DEFINITION,
                    "weekly-definition",
                    MeterPublicValueKind.DAY_READINGS,
                ),
            ),
        )
    ).values[0]
    assert expected.status is MeterPublicValueStatus.UNAVAILABLE
    assert len(expected.day_readings) == 1
    assert expected.day_readings[0].status is MeterPublicReadingStatus.NOT_GENERATED
    assert expected.missing_reasons[0].code is (
        MeterPublicMissingReasonCode.PLANNED_READING_NOT_GENERATED
    )
    assert expected.missing_reasons[0].count == 1
    assert expected.warnings[0].code is MeterPublicWarningCode.STARTUP_PROCESS_NOT_RUN

    connection.execute(
        "UPDATE measurement_definitions SET is_active = 0 "
        "WHERE measurement_definition_id = 'weekly-definition'"
    )
    inactive = api.read_values(
        MeterPublicReadRequest(
            date(2026, 2, 9),
            (
                MeterPublicReadItem(
                    MeterPublicTargetType.DEFINITION,
                    "weekly-definition",
                    MeterPublicValueKind.DAY_READINGS,
                ),
            ),
        )
    ).values[0]
    assert inactive.status is MeterPublicValueStatus.NOT_APPLICABLE
    assert inactive.missing_reasons == ()
    assert inactive.warnings == ()


def test_missing_weekly_slot_is_combined_into_period_daily_and_formula_values(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    tmp_path: Path,
) -> None:
    connection, repository = file_database_repository
    _insert_series_id(connection)
    _create_weekly_definition(repository, connection)
    api = _reader(tmp_path / "meter-reading.db")

    for value_kind in (
        MeterPublicValueKind.PERIOD_TOTAL,
        MeterPublicValueKind.DAILY_USAGE,
    ):
        value = api.read_values(
            MeterPublicReadRequest(
                date(2026, 2, 2),
                (
                    MeterPublicReadItem(
                        MeterPublicTargetType.DEFINITION,
                        "weekly-definition",
                        value_kind,
                    ),
                ),
            )
        ).values[0]
        assert value.status is MeterPublicValueStatus.UNAVAILABLE
        assert value.missing_reasons == (
            MeterPublicMissingReason(
                MeterPublicMissingReasonCode.PLANNED_READING_NOT_GENERATED,
                1,
            ),
        )
        assert value.warnings == (
            MeterPublicWarning(MeterPublicWarningCode.STARTUP_PROCESS_NOT_RUN, 1),
        )

    formula_service = AggregationFormulaService(
        repository,
        repository,
        transaction_factory=partial(transaction, connection),
        current_business_date_provider=lambda: date(2026, 2, 5),
        clock=lambda: datetime(2026, 2, 5, 3, tzinfo=UTC),
        id_provider=lambda: "weekly-formula",
    )
    formula = formula_service.create_formula(
        AggregationFormulaCreateInput(
            display_name="週次検針式",
            unit="kWh",
            category=Category.ELECTRICITY,
            cycle_group=AggregationCycleGroup.WEEKLY,
            purpose=Purpose.OPERATIONAL,
            decimal_places=2,
            initial_version=AggregationFormulaVersionInput(
                date(2026, 1, 1),
                True,
                (AggregationFormulaTerm("weekly-definition", Decimal("1"), 0),),
            ),
        )
    )
    formula_value = api.read_values(
        MeterPublicReadRequest(
            date(2026, 2, 2),
            (
                MeterPublicReadItem(
                    MeterPublicTargetType.FORMULA,
                    formula.formula_id,
                    MeterPublicValueKind.PERIOD_TOTAL,
                ),
            ),
        )
    ).values[0]

    assert formula_value.status is MeterPublicValueStatus.UNAVAILABLE
    assert formula_value.missing_reasons == (
        MeterPublicMissingReason(
            MeterPublicMissingReasonCode.PLANNED_READING_NOT_GENERATED,
            1,
        ),
    )
    assert formula_value.warnings == (
        MeterPublicWarning(MeterPublicWarningCode.STARTUP_PROCESS_NOT_RUN, 1),
    )


@pytest.mark.parametrize(
    ("reading_cycle", "schedule_json"),
    [
        (
            ReadingCycle.MONTHLY,
            '{"selector_type":"day_of_month","day_of_month":10,'
            '"reading_session":"08:00","day_offset":0}',
        ),
        (
            ReadingCycle.EVERY_TWO_MONTHS,
            '{"selector_type":"day_of_month","month_parity":"even","day_of_month":10,'
            '"reading_session":"08:00","day_offset":0}',
        ),
    ],
)
def test_public_reader_applies_monthly_override_and_cancellation_to_missing_slots(
    tmp_path: Path,
    request: pytest.FixtureRequest,
    reading_cycle: ReadingCycle,
    schedule_json: str,
) -> None:
    path = tmp_path / "meter-reading.db"
    connection, repository = _create_v8_origin_database(path)
    request.addfinalizer(connection.close)
    with transaction(connection):
        repository.create_meter_master(
            MeterMasterCreateRequest(
                meter_id="monthly-api-meter",
                location_id="monthly-api-location",
                location_name="月次場所",
                meter_name="月次計器",
                category=Category.ELECTRICITY,
            )
        )
        repository.create_measurement_definition(
            MeasurementDefinitionCreateRequest(
                measurement_definition_id="monthly-api-definition",
                location_id="monthly-api-location",
                display_name="月次測定",
                category=Category.ELECTRICITY,
                unit="kWh",
                value_schema=ValueSchema.DECIMAL_STRING,
                multiplier=Decimal("1"),
                decimal_places=2,
                warning_threshold=None,
                rollover_value=None,
                calculation_method=CalculationMethod.DELTA,
                reading_cycle=reading_cycle,
                purpose=Purpose.OPERATIONAL,
                generation_start_date=date(2026, 2, 1),
                initial_schedule_json=schedule_json,
                initial_meter_id="monthly-api-meter",
            )
        )
        repository.append_monthly_reading_date(
            MonthlyReadingDateRecord(
                "monthly-api-definition",
                "2026-02",
                1,
                date(2026, 2, 18),
                STAFF_ID,
                "試験担当",
                None,
                datetime(2026, 2, 15, tzinfo=UTC),
            )
        )
        connection.execute(
            "INSERT INTO measurement_definition_schedules "
            "(measurement_definition_id, effective_from_date, schedule_json, created_at) "
            "VALUES (?, ?, ?, ?)",
            (
                "monthly-api-definition",
                "2026-02-15",
                '{"selector_type":"day_of_month","month_parity":"even","day_of_month":1,'
                '"reading_session":"14:00","day_offset":1}',
                "2026-02-15 00:00:00",
            ),
        )

    migrate_schema(connection, 8, SCHEMA_VERSION)
    assert connection.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)
    monthly_date = repository.get_current_monthly_reading_date("monthly-api-definition", "2026-02")
    assert monthly_date is not None
    assert monthly_date.reading_date == date(2026, 2, 18)
    api = _reader(path)

    def day_readings(target_date: date):
        return api.read_values(
            MeterPublicReadRequest(
                target_date,
                (
                    MeterPublicReadItem(
                        MeterPublicTargetType.DEFINITION,
                        "monthly-api-definition",
                        MeterPublicValueKind.DAY_READINGS,
                        show_only_on_reading_days=True,
                    ),
                ),
            )
        ).values[0]

    override_day = day_readings(date(2026, 2, 18))
    assert override_day.status is MeterPublicValueStatus.UNAVAILABLE
    assert len(override_day.day_readings) == 1
    assert override_day.day_readings[0].status is MeterPublicReadingStatus.NOT_GENERATED
    assert override_day.day_readings[0].reading_session == "14:00"
    assert override_day.day_readings[0].scheduled_at == datetime(2026, 2, 19, 5, tzinfo=UTC)
    assert day_readings(date(2026, 2, 10)).status is MeterPublicValueStatus.NOT_READING_DAY

    with transaction(connection):
        repository.append_monthly_reading_date(
            MonthlyReadingDateRecord(
                "monthly-api-definition",
                "2026-02",
                2,
                None,
                STAFF_ID,
                "試験担当",
                "取消",
                datetime(2026, 2, 16, tzinfo=UTC),
            )
        )

    regular_day = day_readings(date(2026, 2, 10))
    assert regular_day.status is MeterPublicValueStatus.UNAVAILABLE
    assert len(regular_day.day_readings) == 1
    assert regular_day.day_readings[0].status is MeterPublicReadingStatus.NOT_GENERATED
    assert regular_day.day_readings[0].reading_session == "08:00"
    assert regular_day.day_readings[0].scheduled_at == datetime(2026, 2, 9, 23, tzinfo=UTC)
    assert day_readings(date(2026, 2, 18)).status is MeterPublicValueStatus.NOT_READING_DAY


def test_day_readings_preserves_power_factor_display_string(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    tmp_path: Path,
) -> None:
    connection, repository = file_database_repository
    _insert_series_id(connection)
    writer, _ = build_services(connection, repository)
    with transaction(connection):
        repository.create_meter_master(
            MeterMasterCreateRequest(
                meter_id="power-factor-meter",
                location_id="power-factor-location",
                location_name="力率場所",
                meter_name="力率計器",
                category=Category.ELECTRICITY,
            )
        )
        repository.create_measurement_definition(
            MeasurementDefinitionCreateRequest(
                measurement_definition_id="power-factor-definition",
                location_id="power-factor-location",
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
                generation_start_date=date(2026, 2, 4),
                initial_schedule_json=None,
                initial_meter_id="power-factor-meter",
            )
        )
    scheduled_at = datetime(2026, 2, 4, 3, tzinfo=UTC)
    create_plan(
        repository,
        "power-factor-reading",
        scheduled_at,
        meter_id="power-factor-meter",
        measurement_definition_id="power-factor-definition",
    )
    writer.save_manual_reading(
        ManualReadingInput(
            "power-factor-reading",
            ResultStatus.MEASURED,
            scheduled_at,
            None,
            {"percent": "95.5", "phase": "lag"},
        ),
        staff_id=STAFF_ID,
    )

    value = (
        _reader(tmp_path / "meter-reading.db")
        .read_values(
            MeterPublicReadRequest(
                date(2026, 2, 4),
                (
                    MeterPublicReadItem(
                        MeterPublicTargetType.DEFINITION,
                        "power-factor-definition",
                        MeterPublicValueKind.DAY_READINGS,
                    ),
                ),
            )
        )
        .values[0]
    )

    assert value.day_readings[0].value == "95.5%（遅れ）"
    assert value.status is MeterPublicValueStatus.CONFIRMED
    _validate_work_log_snapshot(value)

    with pytest.raises(MeterPublicApiError) as error:
        _reader(tmp_path / "meter-reading.db").read_values(
            MeterPublicReadRequest(
                date(2026, 2, 4),
                (
                    MeterPublicReadItem(
                        MeterPublicTargetType.DEFINITION,
                        "power-factor-definition",
                        MeterPublicValueKind.PERIOD_MAX,
                    ),
                ),
            )
        )
    assert error.value.code is MeterPublicApiErrorCode.INVALID_REQUEST


def test_day_readings_exposes_exchange_boundaries_and_omits_superseded_slot(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    tmp_path: Path,
) -> None:
    connection, repository = file_database_repository
    _insert_series_id(connection)
    writer, _ = build_services(connection, repository)
    create_plan(repository, "superseded-before-replacement", datetime(2026, 2, 4, 3, tzinfo=UTC))
    with transaction(connection):
        repository.supersede_planned_readings(
            ["superseded-before-replacement"],
            superseded_at=datetime(2026, 2, 4, 4, tzinfo=UTC),
        )
    with transaction(connection):
        repository.create_meter_master(
            MeterMasterCreateRequest(
                meter_id="replacement-meter",
                location_id="test-location",
                location_name="試験場所",
                meter_name="交換後メーター",
                category=Category.WATER,
            )
        )
        replacement = ReplacementUpsertRequest(
            replacement_event_id="public-api-replacement",
            location_id="test-location",
            old_meter_id="test-meter",
            new_meter_id="replacement-meter",
            replaced_at=datetime(2026, 2, 4, 4, tzinfo=UTC),
            client_updated_at=datetime(2026, 2, 4, 4, tzinfo=UTC),
            old_final_reading=None,
            new_initial_reading=None,
            updated_by="試験担当",
            note=None,
            definition_readings=(
                ReplacementDefinitionReading(
                    DEFINITION_ID,
                    Decimal("120"),
                    Decimal("5"),
                ),
            ),
        )
        repository.upsert_replacement(replacement)
        repository.reflect_replacement(replacement)
        writer.recalculate_after_replacement(replacement)

    value = (
        _reader(tmp_path / "meter-reading.db")
        .read_values(
            MeterPublicReadRequest(
                date(2026, 2, 4),
                (
                    MeterPublicReadItem(
                        MeterPublicTargetType.DEFINITION,
                        DEFINITION_ID,
                        MeterPublicValueKind.DAY_READINGS,
                    ),
                ),
            )
        )
        .values[0]
    )

    old_boundary = next(
        reading
        for reading in value.day_readings
        if reading.replacement_role is MeterPublicReplacementRole.OLD_METER_FINAL
    )
    new_boundary = next(
        reading
        for reading in value.day_readings
        if reading.replacement_role is MeterPublicReplacementRole.NEW_METER_INITIAL
    )
    assert old_boundary.value == Decimal("120")
    assert old_boundary.meter_id == "test-meter"
    assert new_boundary.value == Decimal("5")
    assert new_boundary.meter_id == "replacement-meter"
    assert all(
        reading.planned_reading_id != "superseded-before-replacement"
        for reading in value.day_readings
    )
    assert value.status is MeterPublicValueStatus.REFERENCE_WITH_MISSING


def test_show_only_reading_day_keeps_exchange_boundary_on_an_unscheduled_day(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    tmp_path: Path,
) -> None:
    connection, repository = file_database_repository
    _insert_series_id(connection)
    writer, _ = build_services(connection, repository)
    _create_weekly_definition(repository, connection)
    formula_service = AggregationFormulaService(
        repository,
        repository,
        transaction_factory=partial(transaction, connection),
        current_business_date_provider=lambda: date(2026, 2, 4),
        clock=lambda: datetime(2026, 2, 4, 3, tzinfo=UTC),
        id_provider=lambda: "weekly-replacement-formula",
    )
    formula = formula_service.create_formula(
        AggregationFormulaCreateInput(
            display_name="週次交換境界式",
            unit="kWh",
            category=Category.ELECTRICITY,
            cycle_group=AggregationCycleGroup.WEEKLY,
            purpose=Purpose.OPERATIONAL,
            decimal_places=2,
            initial_version=AggregationFormulaVersionInput(
                date(2026, 1, 1),
                True,
                (AggregationFormulaTerm("weekly-definition", Decimal("1"), 0),),
            ),
        )
    )
    with transaction(connection):
        repository.create_meter_master(
            MeterMasterCreateRequest(
                meter_id="weekly-replacement-meter",
                location_id="weekly-location",
                location_name="週次場所",
                meter_name="週次交換後計器",
                category=Category.ELECTRICITY,
            )
        )
        replacement = ReplacementUpsertRequest(
            replacement_event_id="weekly-unscheduled-replacement",
            location_id="weekly-location",
            old_meter_id="weekly-meter",
            new_meter_id="weekly-replacement-meter",
            replaced_at=datetime(2026, 2, 4, 4, tzinfo=UTC),
            client_updated_at=datetime(2026, 2, 4, 4, tzinfo=UTC),
            old_final_reading=None,
            new_initial_reading=None,
            updated_by="試験担当",
            note=None,
            definition_readings=(
                ReplacementDefinitionReading(
                    "weekly-definition",
                    Decimal("120"),
                    Decimal("5"),
                ),
            ),
        )
        repository.upsert_replacement(replacement)
        repository.reflect_replacement(replacement)
        writer.recalculate_after_replacement(replacement)

    value = (
        _reader(tmp_path / "meter-reading.db")
        .read_values(
            MeterPublicReadRequest(
                date(2026, 2, 4),
                (
                    MeterPublicReadItem(
                        MeterPublicTargetType.DEFINITION,
                        "weekly-definition",
                        MeterPublicValueKind.DAY_READINGS,
                        show_only_on_reading_days=True,
                    ),
                    MeterPublicReadItem(
                        MeterPublicTargetType.FORMULA,
                        formula.formula_id,
                        MeterPublicValueKind.PERIOD_TOTAL,
                        show_only_on_reading_days=True,
                    ),
                ),
            )
        )
        .values
    )

    value, formula_value = value
    assert value.status is not MeterPublicValueStatus.NOT_READING_DAY
    assert {reading.replacement_role for reading in value.day_readings} == {
        MeterPublicReplacementRole.OLD_METER_FINAL,
        MeterPublicReplacementRole.NEW_METER_INITIAL,
    }
    assert formula_value.status is not MeterPublicValueStatus.NOT_READING_DAY


def test_read_values_warns_for_open_slots_after_but_not_before_cutoff(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    tmp_path: Path,
) -> None:
    connection, repository = file_database_repository
    _insert_series_id(connection)
    build_services(connection, repository)
    scheduled_at = datetime(2026, 2, 2, 3, tzinfo=UTC)
    create_plan(repository, "cutoff-open", scheduled_at)
    request = MeterPublicReadRequest(
        date(2026, 2, 2),
        (
            MeterPublicReadItem(
                MeterPublicTargetType.DEFINITION,
                DEFINITION_ID,
                MeterPublicValueKind.DAY_READINGS,
            ),
        ),
    )
    path = tmp_path / "meter-reading.db"

    before_cutoff = (
        _reader_at(path, datetime(2026, 2, 3, 6, 59, tzinfo=ZoneInfo("Asia/Tokyo")))
        .read_values(request)
        .values[0]
    )
    after_cutoff = (
        _reader_at(path, datetime(2026, 2, 3, 7, 0, tzinfo=ZoneInfo("Asia/Tokyo")))
        .read_values(request)
        .values[0]
    )

    assert before_cutoff.warnings == ()
    assert after_cutoff.warnings == (
        MeterPublicWarning(MeterPublicWarningCode.STARTUP_PROCESS_NOT_RUN, 1),
    )

    repository.upsert_setting("auto_close.cutoff_time.v1", "05:30")
    configured_before_cutoff = (
        _reader_at(path, datetime(2026, 2, 3, 5, 29, tzinfo=ZoneInfo("Asia/Tokyo")))
        .read_values(request)
        .values[0]
    )
    configured_at_cutoff = (
        _reader_at(path, datetime(2026, 2, 3, 5, 30, tzinfo=ZoneInfo("Asia/Tokyo")))
        .read_values(request)
        .values[0]
    )
    assert configured_before_cutoff.warnings == ()
    assert configured_at_cutoff.warnings == (
        MeterPublicWarning(MeterPublicWarningCode.STARTUP_PROCESS_NOT_RUN, 1),
    )


def test_weekly_values_are_imported_and_saved_through_public_api(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from work_log_mini.core.contracts import ClientMeterItemRecord, ClientRecord, StaffRecord
    from work_log_mini.core.service import WorkLogService
    from work_log_mini.db.connection import connect as connect_work_log
    from work_log_mini.db.integrity import validate_database
    from work_log_mini.db.migrations import create_database
    from work_log_mini.db.repositories import SQLiteJournalRepository

    class Common:
        def list_clients(self, *, include_inactive: bool = False) -> list[ClientRecord]:
            return [ClientRecord("client", "建物", 0, True)]

        def list_staff(self, *, include_inactive: bool = False) -> list[StaffRecord]:
            return [StaffRecord("staff", "担当", True)]

        def get_timezone(self) -> str:
            return "Asia/Tokyo"

    connection, repository = file_database_repository
    _insert_series_id(connection)
    _create_weekly_definition(repository, connection)
    writer, _ = build_services(connection, repository)
    scheduled_at = datetime(2026, 2, 1, 23, tzinfo=UTC)
    repository.create_planned_reading_if_missing(
        PlannedReadingCreateRequest(
            planned_reading_id="weekly-reading",
            measurement_definition_id="weekly-definition",
            meter_id="weekly-meter",
            location_id="weekly-location",
            business_date=date(2026, 2, 2),
            release_date=date(2026, 2, 2),
            reading_session=ReadingSession.SESSION_0800,
            scheduled_at=scheduled_at,
        )
    )
    writer.save_manual_reading(
        ManualReadingInput(
            "weekly-reading", ResultStatus.MEASURED, scheduled_at, Decimal("123.45"), None
        ),
        staff_id=STAFF_ID,
    )
    before = tuple(connection.iterdump())

    def clock() -> datetime:
        return datetime(2026, 2, 4, tzinfo=UTC)

    monkeypatch.setattr("work_log_mini.core.service.utc_now", clock)
    path = tmp_path / "work-log.db"
    create_database(path)
    with closing(connect_work_log(path)) as work_connection:
        work_repository = SQLiteJournalRepository(work_connection)
        service = WorkLogService(
            Common(),
            work_repository,
            meter_reader_factory=lambda timezone: create_reader(
                tmp_path / "meter-reading.db", timezone, clock
            ),
            meter_settings_repository=work_repository,
        )
        item = ClientMeterItemRecord(
            "item",
            "client",
            _SOURCE_SERIES_ID,
            "definition",
            "weekly-definition",
            "day_readings",
            True,
            "週次検針",
            0,
        )
        service.save_client_meter_settings(
            "client", _SOURCE_SERIES_ID, ["weekly-definition"], [item]
        )
        hashes: list[str] = []
        for business_date, expected_status in (
            (date(2026, 2, 2), "確定"),
            (date(2026, 2, 3), "検針日以外"),
        ):
            journal = service.create_journal("client", business_date, "staff")
            changes = work_connection.total_changes
            preview = service.preview_meter_import(journal.journal_id)
            assert work_connection.total_changes == changes
            assert preview[0].error is None and preview[0].value is not None
            assert preview[0].value.status.value == expected_status
            if expected_status == "確定":
                assert preview[0].value.day_readings[0].value == Decimal("123.45")
            staged = service.merge_meter_import(journal.journal_id, [], preview)
            assert work_repository.list_journal_meter_items(journal.journal_id) == []
            saved = service.save_journal(journal.journal_id, [], "staff", staged)
            assert saved.revision == 2 and saved.content_hash != journal.content_hash
            hashes.append(saved.content_hash)
            stored = work_repository.list_journal_meter_items(journal.journal_id)
            assert json.loads(stored[0].value_json)["status"] == expected_status
        assert hashes[0] != hashes[1]
    validate_database(path)
    assert tuple(connection.iterdump()) == before


def test_show_only_reading_day_filter_and_daily_compatibility(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    tmp_path: Path,
) -> None:
    connection, repository = file_database_repository
    _insert_series_id(connection)
    _create_weekly_definition(repository, connection)
    api = _reader(tmp_path / "meter-reading.db")

    not_reading_day = api.read_values(
        MeterPublicReadRequest(
            date(2026, 2, 4),
            (
                MeterPublicReadItem(
                    MeterPublicTargetType.DEFINITION,
                    "weekly-definition",
                    MeterPublicValueKind.PERIOD_TOTAL,
                    show_only_on_reading_days=True,
                ),
            ),
        )
    ).values[0]
    assert not_reading_day.status is MeterPublicValueStatus.NOT_READING_DAY
    assert not_reading_day.value is None

    not_reading_day_readings = api.read_values(
        MeterPublicReadRequest(
            date(2026, 2, 4),
            (
                MeterPublicReadItem(
                    MeterPublicTargetType.DEFINITION,
                    "weekly-definition",
                    MeterPublicValueKind.DAY_READINGS,
                    show_only_on_reading_days=True,
                ),
            ),
        )
    ).values[0]
    assert not_reading_day_readings.status is MeterPublicValueStatus.NOT_READING_DAY

    reading_day = api.read_values(
        MeterPublicReadRequest(
            date(2026, 2, 2),
            (
                MeterPublicReadItem(
                    MeterPublicTargetType.DEFINITION,
                    "weekly-definition",
                    MeterPublicValueKind.PERIOD_TOTAL,
                    show_only_on_reading_days=True,
                ),
            ),
        )
    ).values[0]
    assert reading_day.status is MeterPublicValueStatus.UNAVAILABLE
    assert reading_day.missing_reasons[0].code is (
        MeterPublicMissingReasonCode.PLANNED_READING_NOT_GENERATED
    )
    with pytest.raises(MeterPublicApiError) as invalid_extreme:
        api.read_values(
            MeterPublicReadRequest(
                date(2026, 2, 2),
                (
                    MeterPublicReadItem(
                        MeterPublicTargetType.DEFINITION,
                        "weekly-definition",
                        MeterPublicValueKind.PERIOD_MAX,
                    ),
                ),
            )
        )
    assert invalid_extreme.value.code is MeterPublicApiErrorCode.INVALID_REQUEST

    with transaction(connection):
        repository.create_meter_master(
            MeterMasterCreateRequest(
                meter_id="daily-meter",
                location_id="daily-location",
                location_name="日次場所",
                meter_name="日次計器",
                category=Category.ELECTRICITY,
            )
        )
        repository.create_measurement_definition(
            MeasurementDefinitionCreateRequest(
                measurement_definition_id="daily-definition",
                location_id="daily-location",
                display_name="日次測定",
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
                initial_meter_id="daily-meter",
            )
        )
    legacy_daily = api.read_values(
        MeterPublicReadRequest(
            date(2026, 2, 4),
            (
                MeterPublicReadItem(
                    MeterPublicTargetType.DEFINITION,
                    "daily-definition",
                    MeterPublicValueKind.DAILY_USAGE,
                    show_only_on_reading_days=True,
                ),
            ),
        )
    ).values[0]
    assert legacy_daily.status is MeterPublicValueStatus.UNAVAILABLE


def test_show_only_filter_uses_effective_schedule_and_day_offset_for_all_value_kinds(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    tmp_path: Path,
) -> None:
    connection, repository = file_database_repository
    _insert_series_id(connection)
    _create_weekly_definition(repository, connection)
    with transaction(connection):
        repository.create_meter_master(
            MeterMasterCreateRequest(
                meter_id="weekly-raw-meter",
                location_id="weekly-raw-location",
                location_name="週次生値場所",
                meter_name="週次生値計器",
                category=Category.ELECTRICITY,
            )
        )
        repository.create_measurement_definition(
            MeasurementDefinitionCreateRequest(
                measurement_definition_id="weekly-raw-definition",
                location_id="weekly-raw-location",
                display_name="週次生値測定",
                category=Category.ELECTRICITY,
                unit="kWh",
                value_schema=ValueSchema.DECIMAL_STRING,
                multiplier=Decimal("1"),
                decimal_places=2,
                warning_threshold=None,
                rollover_value=None,
                calculation_method=CalculationMethod.RAW_ONLY,
                reading_cycle=ReadingCycle.WEEKLY,
                purpose=Purpose.OPERATIONAL,
                generation_start_date=date(2026, 2, 1),
                initial_schedule_json=(
                    '{"weekday":"monday","reading_session":"08:00","day_offset":0}'
                ),
                initial_meter_id="weekly-raw-meter",
            )
        )
        for definition_id in ("weekly-definition", "weekly-raw-definition"):
            connection.execute(
                "INSERT INTO measurement_definition_schedules "
                "(measurement_definition_id, effective_from_date, schedule_json, created_at) "
                "VALUES (?, ?, ?, ?)",
                (
                    definition_id,
                    "2026-02-04",
                    '{"weekday":"wednesday","reading_session":"14:00","day_offset":1}',
                    "2026-02-04 00:00:00",
                ),
            )

    items = tuple(
        MeterPublicReadItem(
            MeterPublicTargetType.DEFINITION,
            definition_id,
            value_kind,
            show_only_on_reading_days=True,
        )
        for definition_id, value_kinds in (
            (
                "weekly-definition",
                (
                    MeterPublicValueKind.PERIOD_TOTAL,
                    MeterPublicValueKind.DAILY_USAGE,
                    MeterPublicValueKind.DAY_READINGS,
                ),
            ),
            (
                "weekly-raw-definition",
                (
                    MeterPublicValueKind.DAY_READINGS,
                    MeterPublicValueKind.PERIOD_MAX,
                    MeterPublicValueKind.PERIOD_MIN,
                ),
            ),
        )
        for value_kind in value_kinds
    )
    api = _reader(tmp_path / "meter-reading.db")

    monday = api.read_values(MeterPublicReadRequest(date(2026, 2, 2), items)).values
    tuesday = api.read_values(MeterPublicReadRequest(date(2026, 2, 3), items)).values
    switched_schedule_day = api.read_values(MeterPublicReadRequest(date(2026, 2, 4), items)).values
    offset_calendar_day = api.read_values(MeterPublicReadRequest(date(2026, 2, 5), items)).values

    assert all(value.status is not MeterPublicValueStatus.NOT_READING_DAY for value in monday)
    assert all(value.status is MeterPublicValueStatus.NOT_READING_DAY for value in tuesday)
    assert all(
        value.status is not MeterPublicValueStatus.NOT_READING_DAY
        for value in switched_schedule_day
    )
    assert all(
        value.status is MeterPublicValueStatus.NOT_READING_DAY for value in offset_calendar_day
    )
    assert connection.execute("SELECT COUNT(*) FROM planned_readings").fetchone() == (0,)


def test_formula_reading_day_uses_the_version_effective_on_the_requested_date(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    tmp_path: Path,
) -> None:
    connection, repository = file_database_repository
    _insert_series_id(connection)
    _create_weekly_definition(repository, connection)
    with transaction(connection):
        repository.create_meter_master(
            MeterMasterCreateRequest(
                meter_id="formula-weekly-meter",
                location_id="formula-weekly-location",
                location_name="集計式週次場所",
                meter_name="集計式週次計器",
                category=Category.ELECTRICITY,
            )
        )
        repository.create_measurement_definition(
            MeasurementDefinitionCreateRequest(
                measurement_definition_id="formula-weekly-definition",
                location_id="formula-weekly-location",
                display_name="集計式水曜測定",
                category=Category.ELECTRICITY,
                unit="kWh",
                value_schema=ValueSchema.DECIMAL_STRING,
                multiplier=Decimal("1"),
                decimal_places=2,
                warning_threshold=None,
                rollover_value=None,
                calculation_method=CalculationMethod.DELTA,
                reading_cycle=ReadingCycle.WEEKLY,
                purpose=Purpose.OPERATIONAL,
                generation_start_date=date(2026, 2, 1),
                initial_schedule_json=(
                    '{"weekday":"wednesday","reading_session":"08:00","day_offset":0}'
                ),
                initial_meter_id="formula-weekly-meter",
            )
        )
    formula_service = AggregationFormulaService(
        repository,
        repository,
        transaction_factory=partial(transaction, connection),
        current_business_date_provider=lambda: date(2026, 2, 2),
        clock=lambda: datetime(2026, 2, 4, 3, tzinfo=UTC),
        id_provider=lambda: "weekly-reading-day-formula",
    )
    formula = formula_service.create_formula(
        AggregationFormulaCreateInput(
            display_name="週次検針日切替式",
            unit="kWh",
            category=Category.ELECTRICITY,
            cycle_group=AggregationCycleGroup.WEEKLY,
            purpose=Purpose.OPERATIONAL,
            decimal_places=2,
            initial_version=AggregationFormulaVersionInput(
                date(2026, 1, 1),
                True,
                (AggregationFormulaTerm("weekly-definition", Decimal("1"), 0),),
            ),
        )
    )
    formula_service.save_version(
        formula.formula_id,
        AggregationFormulaVersionInput(
            date(2026, 2, 3),
            True,
            (
                AggregationFormulaTerm(
                    "formula-weekly-definition",
                    Decimal("1"),
                    0,
                ),
            ),
        ),
    )

    def read_formula(target_date: date, formula_id: str = formula.formula_id):
        return (
            _reader(tmp_path / "meter-reading.db")
            .read_values(
                MeterPublicReadRequest(
                    target_date,
                    (
                        MeterPublicReadItem(
                            MeterPublicTargetType.FORMULA,
                            formula_id,
                            MeterPublicValueKind.PERIOD_TOTAL,
                            show_only_on_reading_days=True,
                        ),
                    ),
                )
            )
            .values[0]
        )

    assert read_formula(date(2026, 2, 2)).status is not MeterPublicValueStatus.NOT_READING_DAY
    assert read_formula(date(2026, 2, 3)).status is MeterPublicValueStatus.NOT_READING_DAY
    assert read_formula(date(2026, 2, 4)).status is not MeterPublicValueStatus.NOT_READING_DAY

    inactive_formula_service = AggregationFormulaService(
        repository,
        repository,
        transaction_factory=partial(transaction, connection),
        current_business_date_provider=lambda: date(2026, 2, 2),
        clock=lambda: datetime(2026, 2, 4, 3, tzinfo=UTC),
        id_provider=lambda: "inactive-version-reading-day-formula",
    )
    inactive_version_formula = inactive_formula_service.create_formula(
        AggregationFormulaCreateInput(
            display_name="版未適用日検証式",
            unit="kWh",
            category=Category.ELECTRICITY,
            cycle_group=AggregationCycleGroup.WEEKLY,
            purpose=Purpose.OPERATIONAL,
            decimal_places=2,
            initial_version=AggregationFormulaVersionInput(
                date(2026, 1, 1),
                True,
                (AggregationFormulaTerm("weekly-definition", Decimal("1"), 0),),
            ),
        )
    )
    inactive_formula_service.save_version(
        inactive_version_formula.formula_id,
        AggregationFormulaVersionInput(
            date(2026, 2, 3),
            False,
            (),
        ),
    )
    assert (
        read_formula(date(2026, 2, 3), inactive_version_formula.formula_id).status
        is not MeterPublicValueStatus.NOT_READING_DAY
    )


def test_formula_value_exposes_each_version_applied_during_month(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    tmp_path: Path,
) -> None:
    connection, repository = file_database_repository
    _insert_series_id(connection)
    build_services(connection, repository)
    service = AggregationFormulaService(
        repository,
        repository,
        transaction_factory=partial(transaction, connection),
        current_business_date_provider=lambda: date(2026, 2, 4),
        clock=lambda: datetime(2026, 2, 4, 3, tzinfo=UTC),
        id_provider=lambda: "formula-month-switch",
    )
    with transaction(connection):
        repository.create_measurement_definition(
            MeasurementDefinitionCreateRequest(
                measurement_definition_id="second-definition",
                location_id="test-location",
                display_name="二番目の測定対象",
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
                initial_meter_id="test-meter",
            )
        )
    formula = service.create_formula(
        AggregationFormulaCreateInput(
            display_name="月内切替式",
            unit="m3",
            category=Category.WATER,
            cycle_group=AggregationCycleGroup.DAILY,
            purpose=Purpose.OPERATIONAL,
            decimal_places=2,
            initial_version=AggregationFormulaVersionInput(
                date(2026, 1, 15),
                True,
                (AggregationFormulaTerm(DEFINITION_ID, Decimal("1"), 0),),
            ),
        )
    )
    service.save_version(
        formula.formula_id,
        AggregationFormulaVersionInput(
            date(2026, 2, 4),
            True,
            (AggregationFormulaTerm("second-definition", Decimal("2"), 0),),
        ),
    )
    connection.execute(
        "UPDATE measurement_definitions SET is_active = 0 "
        "WHERE measurement_definition_id = 'second-definition'"
    )

    value = (
        _reader(tmp_path / "meter-reading.db")
        .read_values(
            MeterPublicReadRequest(
                date(2026, 2, 4),
                (
                    MeterPublicReadItem(
                        MeterPublicTargetType.FORMULA,
                        formula.formula_id,
                        MeterPublicValueKind.PERIOD_TOTAL,
                    ),
                ),
            )
        )
        .values[0]
    )

    assert value.used_formula_versions == (
        MeterPublicUsedFormulaVersion(formula.formula_id, date(2026, 1, 15), (DEFINITION_ID,)),
        MeterPublicUsedFormulaVersion(formula.formula_id, date(2026, 2, 4), ("second-definition",)),
    )
    assert value.used_measurement_definition_ids == (
        "second-definition",
        DEFINITION_ID,
    )
    assert any(
        item.code is MeterPublicInformationCode.DISABLED_DEFINITION for item in value.information
    )
    assert any(
        item.code is MeterPublicInformationCode.RETROACTIVE_FORMULA for item in value.information
    )
