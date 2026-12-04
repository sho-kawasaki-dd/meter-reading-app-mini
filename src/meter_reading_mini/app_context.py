"""アプリケーションで共有するサービスを組み立てる。"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from functools import partial
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from building_manager_mini.core.settings_contracts import SettingsRepository
from meter_reading_mini.core.aggregation_formulas import AggregationFormulaService
from meter_reading_mini.core.assignment_calculation_settings import (
    AssignmentCalculationSettingsService,
)
from meter_reading_mini.core.errors import InvalidTimezoneError
from meter_reading_mini.core.measurement_definition_link_service import (
    MeasurementDefinitionLinkService,
)
from meter_reading_mini.core.measurement_definition_service import MeasurementDefinitionService
from meter_reading_mini.core.meter_master_service import MeterMasterService
from meter_reading_mini.core.meter_reading_sync import MeterReadingSyncService
from meter_reading_mini.core.meter_reading_sync_repositories import (
    StaffRecord,
    StaffRepository,
)
from meter_reading_mini.core.meter_replacement_service import MeterReplacementService
from meter_reading_mini.core.mobile_reading_import import MobileReadingImportService
from meter_reading_mini.core.mobile_reading_sheet import MobileReadingSheetService
from meter_reading_mini.core.monthly_reading_dates import MonthlyReadingDateService
from meter_reading_mini.core.planned_reading_maintenance import PlannedReadingMaintenanceService
from meter_reading_mini.core.reading_history import ReadingHistoryService
from meter_reading_mini.core.reading_link import LinkAwareRecomposition, ReadingLinkReconciler
from meter_reading_mini.core.reading_overview import ReadingOverviewQueryService
from meter_reading_mini.core.reading_preview import ReadingPreviewService
from meter_reading_mini.core.reading_route_service import ReadingRouteService
from meter_reading_mini.core.reading_write_orchestration import ReadingWriteOrchestrationService
from meter_reading_mini.core.reports import AggregationReportService
from meter_reading_mini.core.schedule_settings import (
    CutoffSettingsService,
    MeasurementDefinitionScheduleService,
    ReleaseOffsetSettingsService,
    ScheduleSettingsService,
)
from meter_reading_mini.core.staff_service import StaffService, normalize_staff_id
from meter_reading_mini.core.startup_preparation import StartupPreparationService
from meter_reading_mini.core.timeutil import utc_now
from meter_reading_mini.core.timezone_settings import (
    DEFAULT_APP_TIMEZONE,
    normalize_to_utc,
)
from meter_reading_mini.core.work_package_download import (
    PlannedReadingGeneratorService,
    PlannedReadingLifecycleService,
)
from meter_reading_mini.db.bootstrap_seeds import bootstrap_default_settings
from meter_reading_mini.db.connection import read_transaction, transaction
from meter_reading_mini.db.repositories import SQLiteRepository


class CommonStaffRepositoryAdapter:
    """共通設定 DB の担当者を検針の読み取り専用契約へ変換する。"""

    def __init__(self, repository: SettingsRepository) -> None:
        self._repository = repository

    def list_staff(self, *, include_inactive: bool = False) -> list[StaffRecord]:
        return [
            StaffRecord(item.staff_id, item.display_name, item.is_active)
            for item in self._repository.list_staff(include_inactive=include_inactive)
        ]

    def get_staff(self, staff_id: str) -> StaffRecord | None:
        item = self._repository.get_staff(normalize_staff_id(staff_id))
        if item is None:
            return None
        return StaffRecord(item.staff_id, item.display_name, item.is_active)


class _EmptyStaffRepository:
    """共通設定のない単体サービス構築時に担当者を返さない。"""

    def list_staff(self, *, include_inactive: bool = False) -> list[StaffRecord]:
        del include_inactive
        return []

    def get_staff(self, staff_id: str) -> StaffRecord | None:
        del staff_id
        return None


def build_common_timezone_provider(
    repository: SettingsRepository,
) -> Callable[[], ZoneInfo]:
    """共通設定 DB から検証済み業務タイムゾーンを取得する関数を作る。"""

    def provide_timezone() -> ZoneInfo:
        name = repository.get_timezone()
        try:
            return ZoneInfo(name)
        except (ValueError, ZoneInfoNotFoundError) as error:
            raise InvalidTimezoneError(f"共通 DB の業務タイムゾーンが不正です: {name}") from error

    return provide_timezone


@dataclass(frozen=True, slots=True)
class AppContext:
    startup_preparation: StartupPreparationService
    planned_reading_maintenance: PlannedReadingMaintenanceService
    reading_overview: ReadingOverviewQueryService
    assignment_calculation_settings: AssignmentCalculationSettingsService
    meter_master: MeterMasterService
    measurement_definitions: MeasurementDefinitionService
    measurement_definition_links: MeasurementDefinitionLinkService
    aggregation_formulas: AggregationFormulaService
    aggregation_reports: AggregationReportService
    reading_history: ReadingHistoryService
    staff: StaffService
    reading_preview: ReadingPreviewService
    reading_writer: ReadingWriteOrchestrationService
    meter_replacement: MeterReplacementService
    mobile_reading_sheet: MobileReadingSheetService
    reading_route: ReadingRouteService
    mobile_reading_import: MobileReadingImportService
    schedule_defaults: ScheduleSettingsService
    measurement_schedules: MeasurementDefinitionScheduleService
    monthly_reading_dates: MonthlyReadingDateService
    release_offsets: ReleaseOffsetSettingsService
    timezone_provider: Callable[[], ZoneInfo]
    cutoff_settings: CutoffSettingsService
    current_datetime: Callable[[], datetime]


def create_app_context(
    connection: sqlite3.Connection,
    *,
    clock: Callable[[], datetime] = utc_now,
    staff_repository: StaffRepository | None = None,
    timezone_provider: Callable[[], ZoneInfo] | None = None,
) -> AppContext:
    transaction_factory = partial(transaction, connection)
    resolved_timezone_provider = timezone_provider or (lambda: DEFAULT_APP_TIMEZONE)
    resolved_staff_repository = staff_repository or _EmptyStaffRepository()
    repository = SQLiteRepository(
        connection,
        clock=clock,
        business_timezone_provider=resolved_timezone_provider,
    )

    def current_datetime() -> datetime:
        return normalize_to_utc(clock()).astimezone(resolved_timezone_provider())

    def business_date() -> date:
        return current_datetime().date()

    reading_writer = ReadingWriteOrchestrationService(
        repository,
        repository,
        repository,
        planned_reading_repository=repository,
        assignment_repository=repository,
        boundary_repository=repository,
        boundary_maintenance_repository=repository,
        staff_repository=resolved_staff_repository,
        transaction_factory=transaction_factory,
        now_provider=clock,
        link_repository=repository,
    )
    link_reconciler = ReadingLinkReconciler(repository, write_reading=reading_writer.upsert_reading)
    link_recomposition = LinkAwareRecomposition(repository, repository, link_reconciler)
    cutoff_settings = CutoffSettingsService(repository, transaction_factory=transaction_factory)
    release_offsets = ReleaseOffsetSettingsService(
        repository,
        recomposition_repository=repository,
        transaction_factory=transaction_factory,
        current_business_date_provider=business_date,
        clock=clock,
    )
    monthly_reading_dates = MonthlyReadingDateService(
        repository,
        resolved_staff_repository,
        link_recomposition,
        transaction_factory=transaction_factory,
        current_business_date_provider=business_date,
        clock=clock,
    )
    generator = PlannedReadingGeneratorService(
        repository,
        release_date_calculator=release_offsets,
        scheduled_timezone_provider=resolved_timezone_provider,
        link_reconciler=link_reconciler,
    )
    measurement_definition_links = MeasurementDefinitionLinkService(
        repository,
        reading_writer,
        staff_repository=resolved_staff_repository,
        transaction_factory=transaction_factory,
        current_business_date_provider=business_date,
        timezone_provider=resolved_timezone_provider,
        ensure_generated_through=generator.ensure_generated_through,
        clock=clock,
    )
    lifecycle = PlannedReadingLifecycleService(
        repository,
        current_datetime_provider=current_datetime,
        cutoff_time_provider=cutoff_settings.get_cutoff_time,
    )
    startup = StartupPreparationService(
        bootstrapper=lambda: bootstrap_default_settings(connection, clock=clock),
        planned_reading_generator=generator,
        planned_reading_lifecycle_service=lifecycle,
        transaction_factory=transaction_factory,
        business_date_provider=business_date,
    )
    maintenance = PlannedReadingMaintenanceService(
        generator,
        lifecycle,
        transaction_factory=transaction_factory,
        business_date_provider=business_date,
    )
    assignment_settings = AssignmentCalculationSettingsService(
        repository,
        repository,
        repository,
        repository,
        repository,
        repository,
        repository,
        resolved_staff_repository,
        transaction_factory=transaction_factory,
        now_provider=clock,
        measurement_definition_link_service=measurement_definition_links,
    )
    meter_master = MeterMasterService(repository, transaction_factory=transaction_factory)
    mobile_sync = MeterReadingSyncService(
        connection,
        repository,
        repository,
        reading_writer,
        repository,
        resolved_staff_repository,
        replacement_reflection_repository=repository,
        assignment_repository=repository,
        link_repository=repository,
    )
    reading_preview = ReadingPreviewService(
        repository,
        repository,
        repository,
        repository,
        repository,
        repository,
        now_provider=clock,
        link_repository=repository,
    )
    meter_replacement = MeterReplacementService(
        repository,
        repository,
        repository,
        repository,
        repository,
        repository,
        repository,
        resolved_staff_repository,
        meter_master,
        reading_writer,
        transaction_factory=transaction_factory,
        now_provider=clock,
        timezone_provider=resolved_timezone_provider,
        measurement_definition_link_service=measurement_definition_links,
    )
    return AppContext(
        startup_preparation=startup,
        planned_reading_maintenance=maintenance,
        reading_overview=ReadingOverviewQueryService(
            repository, business_date_provider=business_date
        ),
        assignment_calculation_settings=assignment_settings,
        meter_master=meter_master,
        measurement_definitions=MeasurementDefinitionService(
            repository,
            repository,
            repository,
            reading_route_repository=repository,
            transaction_factory=transaction_factory,
            measurement_definition_link_service=measurement_definition_links,
        ),
        measurement_definition_links=measurement_definition_links,
        aggregation_formulas=AggregationFormulaService(
            repository,
            repository,
            transaction_factory=transaction_factory,
            current_business_date_provider=business_date,
            clock=clock,
        ),
        aggregation_reports=AggregationReportService(
            repository,
            read_transaction_factory=partial(read_transaction, connection),
            current_business_date_provider=business_date,
            timezone_provider=resolved_timezone_provider,
            clock=clock,
        ),
        reading_history=ReadingHistoryService(
            repository,
            read_transaction_factory=partial(read_transaction, connection),
            current_business_date_provider=business_date,
            timezone_provider=resolved_timezone_provider,
        ),
        staff=StaffService(resolved_staff_repository),
        reading_preview=reading_preview,
        reading_writer=reading_writer,
        meter_replacement=meter_replacement,
        mobile_reading_sheet=MobileReadingSheetService(
            planned_reading_generator=generator,
            planned_reading_lifecycle_service=lifecycle,
            task_repository=repository,
            master_repository=repository,
            historical_reading_repository=repository,
            assignment_repository=repository,
            boundary_repository=repository,
            reading_route_repository=repository,
            transaction_factory=transaction_factory,
            link_repository=repository,
            timezone_provider=resolved_timezone_provider,
            clock=clock,
        ),
        reading_route=ReadingRouteService(repository, transaction_factory=transaction_factory),
        mobile_reading_import=MobileReadingImportService(
            repository,
            sync_service=mobile_sync,
            transaction_factory=transaction_factory,
            link_repository=repository,
        ),
        schedule_defaults=ScheduleSettingsService(
            repository,
            recomposition_repository=link_recomposition,
            monthly_reading_date_repository=repository,
            transaction_factory=transaction_factory,
            current_business_date_provider=business_date,
            link_validation_callback=measurement_definition_links.validate_all_schedules,
            clock=clock,
        ),
        measurement_schedules=MeasurementDefinitionScheduleService(
            repository,
            schedule_defaults_repository=repository,
            recomposition_repository=link_recomposition,
            monthly_reading_date_repository=repository,
            transaction_factory=transaction_factory,
            current_business_date_provider=business_date,
            link_validation_callback=measurement_definition_links.validate_all_schedules,
            clock=clock,
        ),
        monthly_reading_dates=monthly_reading_dates,
        release_offsets=release_offsets,
        timezone_provider=resolved_timezone_provider,
        cutoff_settings=cutoff_settings,
        current_datetime=current_datetime,
    )
