"""公開読取 API の値算出と契約変換。"""

from __future__ import annotations

import sqlite3
from collections import Counter
from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from meter_reading_mini.core.aggregation_contracts import (
    AggregationCycleGroup,
    AggregationFormulaRecord,
    AggregationFormulaVersionRecord,
    AggregationPeriodUnit,
    AggregationResult,
    AggregationTargetType,
)
from meter_reading_mini.core.contract_models import (
    CalculationMethod,
    ReadingCycle,
    ResultStatus,
    ValueSchema,
)
from meter_reading_mini.core.meter_reading_sync_repositories import (
    MeasurementDefinitionRecord,
    PlannedReadingTaskState,
    ScheduleSettings,
)
from meter_reading_mini.core.reading_history import ReadingHistoryService
from meter_reading_mini.core.reading_history_contracts import (
    ReadingHistoryQuery,
    ReadingHistoryRow,
    ReadingHistoryRowKind,
)
from meter_reading_mini.core.reports import AggregationReportService
from meter_reading_mini.core.schedule_settings import CutoffSettingsService
from meter_reading_mini.core.timezone_settings import build_scheduled_at, normalize_to_utc
from meter_reading_mini.core.work_package_download import (
    MissingPlannedReadingLogicalSlot,
    missing_planned_reading_logical_slots,
    planned_reading_logical_slots_for_date,
    resolve_auto_close_through_business_date,
)
from meter_reading_mini.db.connection import read_transaction
from meter_reading_mini.db.repositories import SQLiteRepository
from meter_reading_mini.public_api.contracts import (
    MeterPublicApiDescription,
    MeterPublicApiError,
    MeterPublicApiErrorCode,
    MeterPublicCalculationMethod,
    MeterPublicCatalog,
    MeterPublicCategory,
    MeterPublicDefinition,
    MeterPublicFormula,
    MeterPublicFormulaCycleGroup,
    MeterPublicFormulaTerm,
    MeterPublicFormulaVersion,
    MeterPublicInformation,
    MeterPublicInformationCode,
    MeterPublicMissingReason,
    MeterPublicMissingReasonCode,
    MeterPublicPurpose,
    MeterPublicReading,
    MeterPublicReadingCycle,
    MeterPublicReadingStatus,
    MeterPublicReadItem,
    MeterPublicReadRequest,
    MeterPublicReadResponse,
    MeterPublicReplacementRole,
    MeterPublicTargetType,
    MeterPublicUsedFormulaVersion,
    MeterPublicValue,
    MeterPublicValueKind,
    MeterPublicValueSchema,
    MeterPublicValueStatus,
    MeterPublicWarning,
    MeterPublicWarningCode,
)


@dataclass(frozen=True, slots=True)
class _ExpectedReading:
    definition_id: str
    logical_slot: MissingPlannedReadingLogicalSlot
    scheduled_at: datetime
    meter_id: str


def validate_request(request: MeterPublicReadRequest) -> None:
    if (
        type(request) is not MeterPublicReadRequest
        or type(request.business_date) is not date
        or type(request.items) is not tuple
    ):
        raise MeterPublicApiError(
            MeterPublicApiErrorCode.INVALID_REQUEST, "検針値の取得条件が不正です。"
        )
    for item in request.items:
        if (
            type(item) is not MeterPublicReadItem
            or type(item.target_id) is not str
            or not item.target_id.strip()
            or type(item.show_only_on_reading_days) is not bool
        ):
            raise MeterPublicApiError(
                MeterPublicApiErrorCode.INVALID_REQUEST, "検針値の取得対象が不正です。"
            )
        try:
            MeterPublicTargetType(item.target_type)
            MeterPublicValueKind(item.value_kind)
        except (TypeError, ValueError) as error:
            raise MeterPublicApiError(
                MeterPublicApiErrorCode.INVALID_REQUEST, "検針値の取得対象が不正です。"
            ) from error


def read_values(
    connection: sqlite3.Connection,
    description: MeterPublicApiDescription,
    request: MeterPublicReadRequest,
    *,
    today: date,
    timezone: ZoneInfo,
    clock: Callable[[], datetime],
) -> MeterPublicReadResponse:
    repository = SQLiteRepository(
        connection,
        clock=clock,
        business_timezone_provider=lambda: timezone,
    )

    def transaction_factory():
        return read_transaction(connection)

    reports = AggregationReportService(
        repository,
        read_transaction_factory=transaction_factory,
        current_business_date_provider=lambda: today,
        timezone_provider=lambda: timezone,
        clock=clock,
    )
    history = ReadingHistoryService(
        repository,
        read_transaction_factory=transaction_factory,
        current_business_date_provider=lambda: today,
        timezone_provider=lambda: timezone,
    )
    definitions = {
        item.measurement_definition_id: item
        for item in repository.list_measurement_definitions(show_inactive=True)
    }
    formulas = {item.formula_id: item for item in repository.list_aggregation_formulas()}
    cutoff_settings = CutoffSettingsService(repository, transaction_factory=transaction_factory)
    current_datetime = normalize_to_utc(clock()).astimezone(timezone)
    cutoff_through = resolve_auto_close_through_business_date(
        current_datetime=current_datetime,
        cutoff_time=cutoff_settings.get_cutoff_time(),
    )
    values = tuple(
        _read_item_value(
            item,
            request.business_date,
            definitions,
            formulas,
            repository,
            reports,
            history,
            timezone,
            cutoff_through,
        )
        for item in request.items
    )
    return MeterPublicReadResponse(description, values, read_catalog(connection))


def _expected_missing_slots(
    repository: SQLiteRepository,
    definition_ids: Collection[str],
    start: date,
    end: date,
    timezone: ZoneInfo,
) -> dict[str, tuple[_ExpectedReading, ...]]:
    if start >= end:
        return {}
    last_date = end - timedelta(days=1)
    requested = set(definition_ids)
    result: dict[str, tuple[_ExpectedReading, ...]] = {}
    for definition in repository.list_planned_reading_generation_definitions():
        if definition.measurement_definition_id not in requested:
            continue
        first_date = max(start, definition.generation_start_date)
        if first_date > last_date:
            continue
        existing = repository.list_planned_reading_logical_slots(
            definition.measurement_definition_id,
            first_date,
            last_date,
        )
        existing_keys = {
            (slot.business_date, slot.reading_session)
            for slot in existing
            if slot.task_state is not PlannedReadingTaskState.SUPERSEDED
        }
        schedules: dict[date, ScheduleSettings] = {}
        current = first_date
        while current <= last_date:
            schedules[current] = repository.get_planned_reading_generation_schedule(
                definition.measurement_definition_id,
                definition.reading_cycle,
                current,
            )
            current += timedelta(days=1)
        missing = missing_planned_reading_logical_slots(
            first_date,
            last_date,
            definition.reading_cycle,
            schedules,
            existing_keys,
        )
        expected: list[_ExpectedReading] = []
        for slot in missing:
            scheduled_at = build_scheduled_at(
                slot.business_date,
                slot.reading_session.value,
                day_offset=slot.day_offset,
                tzinfo=timezone,
            )
            expected.append(
                _ExpectedReading(
                    definition.measurement_definition_id,
                    slot,
                    scheduled_at.astimezone(UTC),
                    repository.get_meter_id_for_planned_reading(
                        definition.measurement_definition_id, scheduled_at
                    ),
                )
            )
        result[definition.measurement_definition_id] = tuple(expected)
    return result


def read_catalog(connection: sqlite3.Connection) -> MeterPublicCatalog:
    repository = SQLiteRepository(connection)
    location_names = {
        item.location_id: " / ".join(item.location_names) or item.location_name
        for item in repository.list_meter_locations()
    }
    definitions: list[MeterPublicDefinition] = []
    for item in repository.list_measurement_definitions(show_inactive=True):
        if (
            item.location_id is None
            or item.location_id not in location_names
            or not item.display_name
            or item.unit is None
            or item.category is None
            or item.purpose is None
            or item.reading_cycle is None
        ):
            raise MeterPublicApiError(
                MeterPublicApiErrorCode.DATABASE_UNREADABLE,
                f"測定定義の公開属性が不正です: {item.measurement_definition_id}",
            )
        try:
            definitions.append(
                MeterPublicDefinition(
                    item.measurement_definition_id,
                    item.display_name,
                    item.location_id,
                    location_names[item.location_id],
                    item.unit,
                    MeterPublicCategory(item.category.value),
                    MeterPublicPurpose(item.purpose.value),
                    MeterPublicCalculationMethod(item.calculation_method.value),
                    MeterPublicValueSchema(item.value_schema.value),
                    MeterPublicReadingCycle(item.reading_cycle.value),
                    item.decimal_places,
                    item.is_active,
                )
            )
        except ValueError as error:
            raise MeterPublicApiError(
                MeterPublicApiErrorCode.DATABASE_UNREADABLE,
                f"測定定義の公開属性が不正です: {item.measurement_definition_id}",
            ) from error

    formulas: list[MeterPublicFormula] = []
    for formula in repository.list_aggregation_formulas():
        versions: list[MeterPublicFormulaVersion] = []
        for version in repository.list_aggregation_formula_versions(formula.formula_id):
            versions.append(
                MeterPublicFormulaVersion(
                    version.effective_from_date,
                    version.is_active,
                    version.is_initial,
                    tuple(
                        MeterPublicFormulaTerm(
                            term.measurement_definition_id, term.coefficient, term.sort_order
                        )
                        for term in version.terms
                    ),
                )
            )
        try:
            formulas.append(
                MeterPublicFormula(
                    formula.formula_id,
                    formula.display_name,
                    formula.unit,
                    MeterPublicCategory(formula.category.value),
                    MeterPublicPurpose(formula.purpose.value),
                    MeterPublicFormulaCycleGroup(formula.cycle_group.value),
                    formula.decimal_places,
                    tuple(versions),
                )
            )
        except ValueError as error:
            raise MeterPublicApiError(
                MeterPublicApiErrorCode.DATABASE_UNREADABLE,
                f"集計式の公開属性が不正です: {formula.formula_id}",
            ) from error
    return MeterPublicCatalog(tuple(definitions), tuple(formulas))


def _read_item_value(
    item: MeterPublicReadItem,
    business_date: date,
    definitions: dict[str, MeasurementDefinitionRecord],
    formulas: dict[str, AggregationFormulaRecord],
    repository: SQLiteRepository,
    reports: AggregationReportService,
    history: ReadingHistoryService,
    timezone: ZoneInfo,
    cutoff_through: date,
) -> MeterPublicValue:
    target_type = MeterPublicTargetType(item.target_type)
    value_kind = MeterPublicValueKind(item.value_kind)
    definition = (
        definitions.get(item.target_id) if target_type is MeterPublicTargetType.DEFINITION else None
    )
    formula = formulas.get(item.target_id) if target_type is MeterPublicTargetType.FORMULA else None
    if definition is None and formula is None:
        raise MeterPublicApiError(
            MeterPublicApiErrorCode.INVALID_REQUEST,
            f"検針対象が見つかりません: {item.target_id}",
        )
    _validate_target_kind(item, definition)
    start, end = _value_period(business_date, value_kind)
    used_definition_ids = (
        (item.target_id,)
        if definition is not None
        else _formula_definition_ids(repository, item.target_id, start, end)
    )
    expected = _expected_missing_slots(repository, used_definition_ids, start, end, timezone)
    used_formula_versions = (
        ()
        if formula is None
        else _formula_versions_for_period(repository, item.target_id, start, end)
    )

    is_daily_target = (
        definition is not None
        and definition.reading_cycle
        in {ReadingCycle.DAILY_1X, ReadingCycle.DAILY_2X, ReadingCycle.DAILY_3X}
    ) or (formula is not None and formula.cycle_group is AggregationCycleGroup.DAILY)
    if item.show_only_on_reading_days and not (
        is_daily_target
        or _is_reading_day(
            item,
            business_date,
            formula,
            definitions,
            repository,
            history,
            expected,
        )
    ):
        if definition is not None:
            unit, decimal_places = definition.unit or "", definition.decimal_places
        else:
            assert formula is not None
            unit, decimal_places = formula.unit, formula.decimal_places
        return MeterPublicValue(
            target_type,
            item.target_id,
            value_kind,
            MeterPublicValueStatus.NOT_READING_DAY,
            None,
            unit,
            decimal_places,
            start,
            end,
            used_measurement_definition_ids=used_definition_ids,
            used_formula_versions=used_formula_versions,
        )

    if value_kind is MeterPublicValueKind.DAY_READINGS:
        assert definition is not None
        rows = history.get_history(
            ReadingHistoryQuery(item.target_id, business_date, business_date)
        ).rows
        status, readings, missing, warnings = _day_readings(
            rows,
            definition,
            expected.get(item.target_id, ()),
            cutoff_through,
        )
        return MeterPublicValue(
            target_type,
            item.target_id,
            value_kind,
            status,
            None,
            definition.unit or "",
            definition.decimal_places,
            start,
            end,
            missing_reasons=missing,
            warnings=warnings,
            day_readings=readings,
            used_measurement_definition_ids=(item.target_id,),
        )

    if value_kind in {MeterPublicValueKind.PERIOD_MAX, MeterPublicValueKind.PERIOD_MIN}:
        assert definition is not None
        return _read_extreme(
            item,
            definition,
            start,
            end,
            reports,
            history,
            expected.get(item.target_id, ()),
            cutoff_through,
        )

    report = reports.get_target_report(
        start,
        end,
        target_type=AggregationTargetType(target_type.value),
        target_id=item.target_id,
        unit=(
            AggregationPeriodUnit.MONTH
            if value_kind is MeterPublicValueKind.PERIOD_TOTAL
            else AggregationPeriodUnit.DAY
        ),
    )
    result = next(
        (
            result
            for period in report.periods
            for result in period.results
            if result.target_id == item.target_id
        ),
        None,
    )
    if definition is not None:
        unit, decimal_places = definition.unit or "", definition.decimal_places
    else:
        assert formula is not None
        unit, decimal_places = formula.unit, formula.decimal_places
    if result is None:
        return MeterPublicValue(
            target_type,
            item.target_id,
            value_kind,
            MeterPublicValueStatus.NOT_APPLICABLE,
            None,
            unit,
            decimal_places,
            start,
            end,
            used_measurement_definition_ids=used_definition_ids,
            used_formula_versions=used_formula_versions,
        )
    missing, warnings, information = _aggregate_annotations(result)
    expected_count = _missing_expected_count(result, expected)
    stale_open_count = _stale_open_warning_count(
        history, used_definition_ids, start, end, cutoff_through, result
    )
    missing, warnings = _with_startup_annotations(
        missing, warnings, expected_count, stale_open_count
    )
    return MeterPublicValue(
        target_type,
        item.target_id,
        value_kind,
        _aggregate_status(result, missing),
        result.value,
        result.unit,
        result.decimal_places,
        start,
        end,
        missing_reasons=missing,
        warnings=warnings,
        information=information,
        used_measurement_definition_ids=used_definition_ids or _used_definition_ids(result),
        used_formula_versions=used_formula_versions or _used_formula_versions(result),
    )


def _validate_target_kind(
    item: MeterPublicReadItem, definition: MeasurementDefinitionRecord | None
) -> None:
    value_kind = MeterPublicValueKind(item.value_kind)
    if definition is None:
        valid = value_kind in {
            MeterPublicValueKind.PERIOD_TOTAL,
            MeterPublicValueKind.DAILY_USAGE,
        }
    elif value_kind in {
        MeterPublicValueKind.PERIOD_TOTAL,
        MeterPublicValueKind.DAILY_USAGE,
    }:
        valid = (
            definition.calculation_method is CalculationMethod.DELTA
            and definition.value_schema is ValueSchema.DECIMAL_STRING
        )
    elif value_kind is MeterPublicValueKind.DAY_READINGS:
        valid = True
    else:
        valid = definition.value_schema is ValueSchema.DECIMAL_STRING and (
            definition.calculation_method is CalculationMethod.RAW_ONLY
            or (
                definition.calculation_method is CalculationMethod.DELTA
                and definition.reading_cycle
                in {ReadingCycle.DAILY_1X, ReadingCycle.DAILY_2X, ReadingCycle.DAILY_3X}
            )
        )
    if not valid:
        raise MeterPublicApiError(
            MeterPublicApiErrorCode.INVALID_REQUEST,
            f"検針対象と値の種類の組み合わせが不正です: {item.target_id}/{value_kind.value}",
        )


def _value_period(business_date: date, value_kind: MeterPublicValueKind) -> tuple[date, date]:
    try:
        end = business_date + timedelta(days=1)
        if value_kind in {
            MeterPublicValueKind.PERIOD_TOTAL,
            MeterPublicValueKind.PERIOD_MAX,
            MeterPublicValueKind.PERIOD_MIN,
        }:
            return date(business_date.year, business_date.month, 1), end
        return business_date, end
    except (OverflowError, ValueError) as error:
        raise MeterPublicApiError(
            MeterPublicApiErrorCode.INVALID_REQUEST, "検針値の期間を表現できません。"
        ) from error


def _formula_versions_for_period(
    repository: SQLiteRepository,
    formula_id: str,
    start: date,
    end: date,
) -> tuple[MeterPublicUsedFormulaVersion, ...]:
    versions = repository.list_aggregation_formula_versions(formula_id)
    applied: list[MeterPublicUsedFormulaVersion] = []
    for index, version in enumerate(versions):
        next_start = versions[index + 1].effective_from_date if index + 1 < len(versions) else end
        if version.is_active and max(start, version.effective_from_date) < min(end, next_start):
            applied.append(
                MeterPublicUsedFormulaVersion(
                    formula_id,
                    version.effective_from_date,
                    tuple(sorted({term.measurement_definition_id for term in version.terms})),
                )
            )
    return tuple(applied)


def _formula_definition_ids(
    repository: SQLiteRepository,
    formula_id: str,
    start: date,
    end: date,
) -> tuple[str, ...]:
    versions = repository.list_aggregation_formula_versions(formula_id)
    definition_ids: set[str] = set()
    for index, version in enumerate(versions):
        next_start = versions[index + 1].effective_from_date if index + 1 < len(versions) else end
        if version.is_active and max(start, version.effective_from_date) < min(end, next_start):
            definition_ids.update(term.measurement_definition_id for term in version.terms)
    return tuple(sorted(definition_ids))


def _is_reading_day(
    item: MeterPublicReadItem,
    business_date: date,
    formula: AggregationFormulaRecord | None,
    definitions: dict[str, MeasurementDefinitionRecord],
    repository: SQLiteRepository,
    history: ReadingHistoryService,
    expected: dict[str, tuple[_ExpectedReading, ...]],
) -> bool:
    if formula is None:
        definition_ids = (item.target_id,)
    else:
        current_version: AggregationFormulaVersionRecord | None = None
        for version in repository.list_aggregation_formula_versions(formula.formula_id):
            if version.effective_from_date <= business_date:
                current_version = version
            else:
                break
        if current_version is None or not current_version.is_active:
            return True
        definition_ids = tuple(term.measurement_definition_id for term in current_version.terms)

    for definition_id in definition_ids:
        definition = definitions.get(definition_id)
        if (
            definition is not None
            and definition.is_active
            and definition.reading_cycle is not None
            and definition.generation_start_date is not None
            and definition.generation_start_date <= business_date
        ):
            schedule = repository.get_planned_reading_generation_schedule(
                definition_id,
                definition.reading_cycle,
                business_date,
            )
            if planned_reading_logical_slots_for_date(
                business_date, definition.reading_cycle, schedule
            ):
                return True
        if any(
            slot.logical_slot.business_date == business_date
            for slot in expected.get(definition_id, ())
        ):
            return True
        if any(
            slot.task_state is not PlannedReadingTaskState.SUPERSEDED
            for slot in repository.list_planned_reading_logical_slots(
                definition_id, business_date, business_date
            )
        ):
            return True
        rows = history.get_history(
            ReadingHistoryQuery(definition_id, business_date, business_date)
        ).rows
        if any(row.row_kind is not ReadingHistoryRowKind.READING for row in rows):
            return True
    return False


def _missing_expected_count(
    result: AggregationResult,
    expected: dict[str, tuple[_ExpectedReading, ...]],
) -> int:
    if result.target_type is AggregationTargetType.DEFINITION:
        return len(expected.get(result.target_id, ()))

    count = 0
    for application in result.applications:
        term_ids = {term.measurement_definition_id for term in application.version.terms}
        for definition_id in term_ids:
            count += sum(
                application.start <= slot.logical_slot.business_date < application.end
                for slot in expected.get(definition_id, ())
            )
    return count


def _with_startup_annotations(
    missing: tuple[MeterPublicMissingReason, ...],
    warnings: tuple[MeterPublicWarning, ...],
    missing_slot_count: int,
    stale_open_count: int,
) -> tuple[tuple[MeterPublicMissingReason, ...], tuple[MeterPublicWarning, ...]]:
    missing_counts = Counter({item.code: item.count for item in missing})
    warning_counts = Counter({item.code: item.count for item in warnings})
    if missing_slot_count:
        missing_counts[MeterPublicMissingReasonCode.PLANNED_READING_NOT_GENERATED] += (
            missing_slot_count
        )
        warning_counts[MeterPublicWarningCode.STARTUP_PROCESS_NOT_RUN] += missing_slot_count
    if stale_open_count:
        warning_counts[MeterPublicWarningCode.STARTUP_PROCESS_NOT_RUN] += stale_open_count
    return (
        tuple(MeterPublicMissingReason(code, count) for code, count in missing_counts.items()),
        tuple(MeterPublicWarning(code, count) for code, count in warning_counts.items()),
    )


def _stale_open_warning_count(
    history: ReadingHistoryService,
    definition_ids: Collection[str],
    start: date,
    end: date,
    cutoff_through: date,
    result: AggregationResult | None = None,
) -> int:
    if start >= end:
        return 0
    count = 0
    for definition_id in definition_ids:
        rows = history.get_history(
            ReadingHistoryQuery(definition_id, start, end - timedelta(days=1))
        ).rows
        count += sum(
            row.row_kind is ReadingHistoryRowKind.READING
            and row.task_state is PlannedReadingTaskState.OPEN
            and row.business_date <= cutoff_through
            and (
                result is None
                or result.target_type is AggregationTargetType.DEFINITION
                or any(
                    application.start <= row.business_date < application.end
                    and definition_id
                    in {term.measurement_definition_id for term in application.version.terms}
                    for application in result.applications
                )
            )
            for row in rows
        )
    return count


def _aggregate_annotations(
    result: AggregationResult,
) -> tuple[
    tuple[MeterPublicMissingReason, ...],
    tuple[MeterPublicWarning, ...],
    tuple[MeterPublicInformation, ...],
]:
    missing_counts: Counter[MeterPublicMissingReasonCode] = Counter()
    warning_counts: Counter[MeterPublicWarningCode] = Counter()
    information_counts: Counter[MeterPublicInformationCode] = Counter()
    for issue in result.issues:
        code = issue.code.value
        if code.startswith("MISSING_"):
            missing_counts[MeterPublicMissingReasonCode(code)] += 1
        elif code.startswith("WARN_"):
            warning_counts[MeterPublicWarningCode(code)] += 1
        elif code.startswith("INFO_"):
            information_counts[MeterPublicInformationCode(code)] += 1
    if result.is_partial_application:
        missing_counts[MeterPublicMissingReasonCode.PARTIAL_ITEMS] += 1
    return (
        tuple(MeterPublicMissingReason(code, count) for code, count in missing_counts.items()),
        tuple(MeterPublicWarning(code, count) for code, count in warning_counts.items()),
        tuple(MeterPublicInformation(code, count) for code, count in information_counts.items()),
    )


def _aggregate_status(
    result: AggregationResult, missing: tuple[MeterPublicMissingReason, ...]
) -> MeterPublicValueStatus:
    if result.value is None:
        return (
            MeterPublicValueStatus.UNAVAILABLE if missing else MeterPublicValueStatus.NOT_APPLICABLE
        )
    return (
        MeterPublicValueStatus.REFERENCE_WITH_MISSING
        if missing
        else MeterPublicValueStatus.CONFIRMED
    )


def _used_definition_ids(result: AggregationResult) -> tuple[str, ...]:
    if result.target_type is AggregationTargetType.DEFINITION:
        return (result.target_id,)
    return tuple(
        sorted(
            {
                term.measurement_definition_id
                for application in result.applications
                for term in application.version.terms
            }
        )
    )


def _used_formula_versions(result: AggregationResult) -> tuple[MeterPublicUsedFormulaVersion, ...]:
    seen: set[date] = set()
    versions: list[MeterPublicUsedFormulaVersion] = []
    for application in result.applications:
        effective = application.version.effective_from_date
        if effective not in seen:
            seen.add(effective)
            versions.append(
                MeterPublicUsedFormulaVersion(
                    result.target_id,
                    effective,
                    tuple(
                        sorted(
                            {term.measurement_definition_id for term in application.version.terms}
                        )
                    ),
                )
            )
    return tuple(versions)


def _read_extreme(
    item: MeterPublicReadItem,
    definition: MeasurementDefinitionRecord,
    start: date,
    end: date,
    reports: AggregationReportService,
    history: ReadingHistoryService,
    expected: tuple[_ExpectedReading, ...],
    cutoff_through: date,
) -> MeterPublicValue:
    value_kind = MeterPublicValueKind(item.value_kind)
    if definition.calculation_method is CalculationMethod.RAW_ONLY:
        rows = history.get_history(
            ReadingHistoryQuery(item.target_id, start, end - timedelta(days=1))
        ).rows
        raw_candidates: list[tuple[Decimal, ReadingHistoryRow]] = []
        missing_counts: Counter[MeterPublicMissingReasonCode] = Counter()
        stale_open_count = 0
        for row in rows:
            if row.row_kind is not ReadingHistoryRowKind.READING or (
                row.task_state is PlannedReadingTaskState.SUPERSEDED
            ):
                continue
            if row.result_status is ResultStatus.MEASURED and row.raw_reading is not None:
                raw_candidates.append((row.raw_reading, row))
            elif row.result_status is ResultStatus.MEASURED:
                raise ValueError(f"実測済みの予定枠に実測値がありません: {row.planned_reading_id}")
            elif row.task_state in {
                PlannedReadingTaskState.OPEN,
                PlannedReadingTaskState.AUTO_CLOSED,
            }:
                missing_counts[MeterPublicMissingReasonCode.UNMEASURED] += 1
                if (
                    row.task_state is PlannedReadingTaskState.OPEN
                    and row.business_date <= cutoff_through
                ):
                    stale_open_count += 1
            else:
                missing_counts[MeterPublicMissingReasonCode.NON_MEASURED] += 1
        if expected:
            missing_counts[MeterPublicMissingReasonCode.PLANNED_READING_NOT_GENERATED] += len(
                expected
            )
        warnings = (
            (
                MeterPublicWarning(
                    MeterPublicWarningCode.STARTUP_PROCESS_NOT_RUN,
                    len(expected) + stale_open_count,
                ),
            )
            if expected or stale_open_count
            else ()
        )
        if raw_candidates:
            extreme_value = (
                max(value for value, _ in raw_candidates)
                if value_kind is MeterPublicValueKind.PERIOD_MAX
                else min(value for value, _ in raw_candidates)
            )
            selected = min(
                (row for value, row in raw_candidates if value == extreme_value),
                key=lambda row: (
                    row.at.astimezone(UTC),
                    row.planned_reading_id or "",
                ),
            )
            return MeterPublicValue(
                MeterPublicTargetType.DEFINITION,
                item.target_id,
                value_kind,
                (
                    MeterPublicValueStatus.REFERENCE_WITH_MISSING
                    if missing_counts
                    else MeterPublicValueStatus.CONFIRMED
                ),
                extreme_value,
                definition.unit or "",
                definition.decimal_places,
                start,
                end,
                missing_reasons=tuple(
                    MeterPublicMissingReason(code, count) for code, count in missing_counts.items()
                ),
                warnings=warnings,
                occurrence_date=selected.business_date,
                occurrence_at=selected.at.astimezone(UTC),
                used_measurement_definition_ids=(item.target_id,),
            )
        return MeterPublicValue(
            MeterPublicTargetType.DEFINITION,
            item.target_id,
            value_kind,
            (
                MeterPublicValueStatus.UNAVAILABLE
                if missing_counts
                else MeterPublicValueStatus.NOT_APPLICABLE
            ),
            None,
            definition.unit or "",
            definition.decimal_places,
            start,
            end,
            missing_reasons=tuple(
                MeterPublicMissingReason(code, count) for code, count in missing_counts.items()
            ),
            warnings=warnings,
            used_measurement_definition_ids=(item.target_id,),
        )

    report = reports.get_target_report(
        start,
        end,
        target_type=AggregationTargetType.DEFINITION,
        target_id=item.target_id,
        unit=AggregationPeriodUnit.DAY,
    )
    daily_result_pairs = [
        (period.start, result)
        for period in report.periods
        for result in period.results
        if result.target_id == item.target_id
    ]
    daily_results = [result for _, result in daily_result_pairs]
    expected_dates = {slot.logical_slot.business_date for slot in expected}
    incomplete_dates = {
        business_date for business_date, result in daily_result_pairs if result.missing_codes
    }
    excluded_dates = expected_dates | incomplete_dates
    excluded = len(excluded_dates)
    daily_candidates = [
        (result.value, result, business_date)
        for business_date, result in daily_result_pairs
        if result.value is not None
        and not result.missing_codes
        and business_date not in expected_dates
    ]
    missing, warnings, information = _merge_annotations(daily_results)
    missing, warnings = _with_startup_annotations(
        missing,
        warnings,
        len(expected),
        _stale_open_warning_count(history, (item.target_id,), start, end, cutoff_through),
    )
    if not daily_candidates:
        return MeterPublicValue(
            MeterPublicTargetType.DEFINITION,
            item.target_id,
            value_kind,
            (
                MeterPublicValueStatus.UNAVAILABLE
                if excluded
                else MeterPublicValueStatus.NOT_APPLICABLE
            ),
            None,
            definition.unit or "",
            definition.decimal_places,
            start,
            end,
            missing_reasons=missing,
            warnings=warnings,
            excluded_day_count=excluded,
            used_measurement_definition_ids=(item.target_id,),
        )
    chosen_value, chosen, chosen_date = (
        max(daily_candidates, key=lambda pair: pair[0])
        if value_kind is MeterPublicValueKind.PERIOD_MAX
        else min(daily_candidates, key=lambda pair: pair[0])
    )
    return MeterPublicValue(
        MeterPublicTargetType.DEFINITION,
        item.target_id,
        value_kind,
        (
            MeterPublicValueStatus.REFERENCE_WITH_MISSING
            if excluded
            else MeterPublicValueStatus.CONFIRMED
        ),
        chosen_value,
        chosen.unit,
        chosen.decimal_places,
        start,
        end,
        missing_reasons=missing,
        warnings=warnings,
        information=information,
        occurrence_date=chosen_date,
        excluded_day_count=excluded,
        used_measurement_definition_ids=(item.target_id,),
    )


def _merge_annotations(
    results: list[AggregationResult],
) -> tuple[
    tuple[MeterPublicMissingReason, ...],
    tuple[MeterPublicWarning, ...],
    tuple[MeterPublicInformation, ...],
]:
    missing: Counter[MeterPublicMissingReasonCode] = Counter()
    warnings: Counter[MeterPublicWarningCode] = Counter()
    information: Counter[MeterPublicInformationCode] = Counter()
    for result in results:
        value_missing, value_warnings, value_information = _aggregate_annotations(result)
        missing.update({item.code: item.count for item in value_missing})
        warnings.update({item.code: item.count for item in value_warnings})
        information.update({item.code: item.count for item in value_information})
    return (
        tuple(MeterPublicMissingReason(code, count) for code, count in missing.items()),
        tuple(MeterPublicWarning(code, count) for code, count in warnings.items()),
        tuple(MeterPublicInformation(code, count) for code, count in information.items()),
    )


def _day_readings(
    rows: tuple[ReadingHistoryRow, ...],
    definition: MeasurementDefinitionRecord,
    expected: tuple[_ExpectedReading, ...],
    cutoff_through: date,
) -> tuple[
    MeterPublicValueStatus,
    tuple[MeterPublicReading, ...],
    tuple[MeterPublicMissingReason, ...],
    tuple[MeterPublicWarning, ...],
]:
    readings: list[MeterPublicReading] = []
    missing: Counter[MeterPublicMissingReasonCode] = Counter()
    warnings: Counter[MeterPublicWarningCode] = Counter()
    reading_count = 0
    measured_count = 0
    for row in rows:
        if row.row_kind is ReadingHistoryRowKind.READING:
            if row.task_state is PlannedReadingTaskState.SUPERSEDED:
                continue
            reading_count += 1
            if row.result_status is ResultStatus.MEASURED:
                status = MeterPublicReadingStatus.MEASURED
                value: Decimal | str | None = (
                    row.power_factor
                    if definition.value_schema is ValueSchema.POWER_FACTOR_PERCENT_PHASE
                    else row.raw_reading
                )
                if value is not None:
                    measured_count += 1
                else:
                    raise ValueError(
                        f"実測済みの予定枠に公開可能な値がありません: {row.planned_reading_id}"
                    )
            elif row.task_state is PlannedReadingTaskState.AUTO_CLOSED:
                status = MeterPublicReadingStatus.AUTO_CLOSED
                value = None
                missing[MeterPublicMissingReasonCode.UNMEASURED] += 1
            elif row.task_state is PlannedReadingTaskState.OPEN:
                status = MeterPublicReadingStatus.UNMEASURED
                value = None
                missing[MeterPublicMissingReasonCode.UNMEASURED] += 1
                if row.business_date <= cutoff_through:
                    warnings[MeterPublicWarningCode.STARTUP_PROCESS_NOT_RUN] += 1
            elif row.result_status is ResultStatus.REPLACED:
                status = MeterPublicReadingStatus.REPLACED
                value = None
                missing[MeterPublicMissingReasonCode.REPLACEMENT_READING] += 1
            elif row.result_status is None:
                raise ValueError(
                    f"予定枠の状態に対応する検針結果がありません: {row.planned_reading_id}"
                )
            else:
                status = MeterPublicReadingStatus(row.result_status.value)
                value = None
                missing[MeterPublicMissingReasonCode.NON_MEASURED] += 1
            for issue in row.issues:
                if issue.code.value == "HIST_ASSIGNMENT_PENDING":
                    missing[MeterPublicMissingReasonCode.ASSIGNMENT_PENDING] += 1
                elif issue.code.value == "HIST_NO_BASELINE":
                    missing[MeterPublicMissingReasonCode.NO_BASELINE] += 1
            readings.append(
                MeterPublicReading(
                    row.reading_session.value if row.reading_session else "",
                    row.at.astimezone(UTC),
                    status,
                    value,
                    row.planned_reading_id,
                    row.meter_id,
                )
            )
            continue

        old = row.row_kind is ReadingHistoryRowKind.REPLACEMENT_OLD_FINAL
        value = row.raw_reading
        role = (
            MeterPublicReplacementRole.OLD_METER_FINAL
            if old
            else MeterPublicReplacementRole.NEW_METER_INITIAL
        )
        readings.append(
            MeterPublicReading(
                "",
                row.at.astimezone(UTC),
                MeterPublicReadingStatus.REPLACED,
                value,
                meter_id=row.meter_id,
                replacement_role=role,
            )
        )
        if value is None:
            missing[MeterPublicMissingReasonCode.REPLACEMENT_READING] += 1
        else:
            measured_count += 1
        for issue in row.issues:
            if issue.code.value == "HIST_ASSIGNMENT_PENDING":
                missing[MeterPublicMissingReasonCode.ASSIGNMENT_PENDING] += 1

    for slot in expected:
        missing[MeterPublicMissingReasonCode.PLANNED_READING_NOT_GENERATED] += 1
        warnings[MeterPublicWarningCode.STARTUP_PROCESS_NOT_RUN] += 1
        readings.append(
            MeterPublicReading(
                slot.logical_slot.reading_session.value,
                slot.scheduled_at,
                MeterPublicReadingStatus.NOT_GENERATED,
                None,
                meter_id=slot.meter_id,
            )
        )

    if reading_count == 0 and not readings:
        status = MeterPublicValueStatus.NOT_APPLICABLE
    elif measured_count == 0:
        status = MeterPublicValueStatus.UNAVAILABLE
    elif missing:
        status = MeterPublicValueStatus.REFERENCE_WITH_MISSING
    else:
        status = MeterPublicValueStatus.CONFIRMED
    readings.sort(
        key=lambda item: (
            item.scheduled_at or datetime.min.replace(tzinfo=UTC),
            item.planned_reading_id or "",
            item.replacement_role.value if item.replacement_role is not None else "",
        )
    )
    return (
        status,
        tuple(readings),
        tuple(MeterPublicMissingReason(code, count) for code, count in missing.items()),
        tuple(MeterPublicWarning(code, count) for code, count in warnings.items()),
    )
