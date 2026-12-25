"""検針結果の repository interface と保存要求モデルを定義する。

Service が利用する Protocol と入出力レコードを提供し、lookup と upsert の責務を分離する。
このモジュールの dataclass は「永続化へ渡す確定済み要求」を表し、transport contract を
そのまま DB へ流し込まないための境界になっている。
"""

from __future__ import annotations

from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any, Protocol

from meter_reading_mini.core.aggregation_contracts import (
    AggregationFormulaRecord,
    AggregationFormulaUpdateInput,
    AggregationFormulaVersionRecord,
)
from meter_reading_mini.core.contract_models import (
    CalculationMethod,
    Category,
    MeasurementDefinitionData,
    MeterMasterData,
    PlannedReadingTask,
    Purpose,
    ReadingCycle,
    ReadingSession,
    ResultStatus,
    ValueSchema,
)


class MonthlyScheduleSelectorType(StrEnum):
    DAY_OF_MONTH = "day_of_month"
    NTH_WEEKDAY = "nth_weekday"
    MONTH_EDGE = "month_edge"


class MonthParity(StrEnum):
    ODD = "odd"
    EVEN = "even"


@dataclass(frozen=True, slots=True)
class ScheduleItem:
    reading_session: ReadingSession
    day_offset: int = 0


@dataclass(frozen=True, slots=True)
class DailySchedule:
    reading_items: tuple[ScheduleItem, ...]

    @property
    def reading_sessions(self) -> tuple[ReadingSession, ...]:
        return tuple(item.reading_session for item in self.reading_items)

    def get_day_offset(self, reading_session: ReadingSession) -> int:
        for item in self.reading_items:
            if item.reading_session is reading_session:
                return item.day_offset
        return 0


@dataclass(frozen=True, slots=True)
class WeeklySchedule:
    weekday: int
    reading_session: ReadingSession
    day_offset: int = 0


@dataclass(frozen=True, slots=True)
class MonthlySchedule:
    selector_type: MonthlyScheduleSelectorType
    day_of_month: int | None = None
    nth: int | None = None
    nth_weekday: int | None = None
    edge: str | None = None
    reading_session: ReadingSession = ReadingSession.SESSION_0800
    day_offset: int = 0


@dataclass(frozen=True, slots=True)
class EveryTwoMonthsSchedule:
    selector_type: MonthlyScheduleSelectorType
    month_parity: MonthParity
    day_of_month: int | None = None
    nth: int | None = None
    nth_weekday: int | None = None
    edge: str | None = None
    reading_session: ReadingSession = ReadingSession.SESSION_0800
    day_offset: int = 0


ScheduleSettings = DailySchedule | WeeklySchedule | MonthlySchedule | EveryTwoMonthsSchedule


class PlannedReadingTaskState(StrEnum):
    OPEN = "open"
    COMPLETED = "completed"
    AUTO_CLOSED = "auto_closed"
    SUPERSEDED = "superseded"


class PlannedReadingCloseReason(StrEnum):
    CUTOFF_ELAPSED = "cutoff_elapsed"
    METER_REPLACED = "meter_replaced"
    SCHEDULE_RECOMPOSED = "schedule_recomposed"
    DEFINITION_DEACTIVATED = "definition_deactivated"


@dataclass(frozen=True, slots=True)
class AggregationReadingRecord:
    planned_reading_id: str
    measurement_definition_id: str
    meter_id: str
    location_id: str
    business_date: date
    scheduled_at: datetime
    task_state: PlannedReadingTaskState
    result_status: ResultStatus | None
    raw_reading: Decimal | None
    last_reading: Decimal | None
    usage_delta: Decimal | None
    structured_payload_json: str | None


@dataclass(frozen=True, slots=True)
class AggregationBoundaryRecord:
    replacement_event_id: str
    measurement_definition_id: str
    location_id: str
    business_date: date
    old_meter_id: str
    new_meter_id: str
    replaced_at: datetime
    old_assignment_effective_from: datetime
    new_assignment_effective_from: datetime
    previous_measured_reading: Decimal | None
    previous_measured_planned_reading_id: str | None
    old_final_reading: Decimal | None
    old_meter_usage_delta: Decimal | None
    new_initial_reading: Decimal | None


@dataclass(frozen=True, slots=True)
class ReadingHistoryReadingRecord:
    planned_reading_id: str
    measurement_definition_id: str
    meter_id: str
    location_id: str
    business_date: date
    reading_session: ReadingSession
    scheduled_at: datetime
    task_state: PlannedReadingTaskState
    close_reason: PlannedReadingCloseReason | None
    superseded_by_planned_reading_id: str | None
    result_status: ResultStatus | None
    raw_reading: Decimal | None
    last_reading: Decimal | None
    usage_delta: Decimal | None
    structured_payload_json: str | None
    recorded_at: datetime | None
    updated_by: str | None
    result_source: str | None
    note: str | None
    meter_name: str
    meter_serial: str | None
    meter_is_active: bool
    linked_source_planned_reading_id: str | None = None
    linked_source_display_name: str | None = None
    linked_source_result_status: ResultStatus | None = None
    linked_source_raw_reading: Decimal | None = None
    linked_source_structured_payload_json: str | None = None


@dataclass(frozen=True, slots=True)
class ReadingHistoryBoundaryRecord:
    replacement_event_id: str
    measurement_definition_id: str
    location_id: str
    business_date: date
    old_meter_id: str
    new_meter_id: str
    replaced_at: datetime
    old_assignment_effective_from: datetime
    new_assignment_effective_from: datetime
    previous_measured_reading: Decimal | None
    previous_measured_planned_reading_id: str | None
    old_final_reading: Decimal | None
    old_meter_usage_delta: Decimal | None
    new_initial_reading: Decimal | None
    updated_by: str
    note: str | None
    old_meter_name: str
    old_meter_serial: str | None
    old_meter_is_active: bool
    new_meter_name: str
    new_meter_serial: str | None
    new_meter_is_active: bool


@dataclass(frozen=True, slots=True)
class MeasurementDefinitionScheduleRecord:
    measurement_definition_id: str
    effective_from_date: date
    schedule_json: str | None
    created_at: datetime


@dataclass(frozen=True, slots=True)
class ReadingCycleScheduleDefaultRecord:
    reading_cycle: ReadingCycle
    effective_from_date: date
    schedule_json: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class MeasurementDefinitionLinkRecord:
    linked_definition_id: str
    effective_from_date: date
    source_definition_id: str | None
    staff_id: str
    staff_name: str
    reason: str | None
    recorded_at: datetime


@dataclass(frozen=True, slots=True)
class MonthlyReadingDateRecord:
    measurement_definition_id: str
    target_month: str
    revision: int
    reading_date: date | None
    staff_id: str
    staff_name: str
    reason: str | None
    recorded_at: datetime


@dataclass(frozen=True, slots=True)
class MonthlyPlannedSlotRecord:
    business_date: date
    task_state: PlannedReadingTaskState


def apply_monthly_reading_date_override(
    schedule: ScheduleSettings, reading_date: date
) -> ScheduleSettings:
    """月別検針日で通常規則を置き換えたスケジュールを返す。月次・隔月以外はそのまま返す。"""

    if isinstance(schedule, MonthlySchedule):
        return MonthlySchedule(
            selector_type=MonthlyScheduleSelectorType.DAY_OF_MONTH,
            day_of_month=reading_date.day,
            reading_session=schedule.reading_session,
            day_offset=schedule.day_offset,
        )
    if isinstance(schedule, EveryTwoMonthsSchedule):
        return EveryTwoMonthsSchedule(
            selector_type=MonthlyScheduleSelectorType.DAY_OF_MONTH,
            month_parity=schedule.month_parity,
            day_of_month=reading_date.day,
            reading_session=schedule.reading_session,
            day_offset=schedule.day_offset,
        )
    return schedule


@dataclass(frozen=True, slots=True)
class ReadingSessionReleaseOffsetRecord:
    reading_session: ReadingSession
    effective_from_date: date
    offset_days: int
    created_at: datetime


@dataclass(frozen=True, slots=True)
class MeterAssignmentRecord:
    measurement_definition_id: str
    meter_id: str
    effective_from: datetime
    multiplier: Decimal
    rollover_value: Decimal | None
    effective_to: datetime | None = None
    needs_review: bool = False
    initial_reading: Decimal | None = None


@dataclass(frozen=True, slots=True)
class ExistingMeterAssignmentRecord:
    measurement_definition_id: str
    display_name: str
    reading_cycle: ReadingCycle
    meter_id: str
    effective_from: datetime
    effective_to: datetime | None


@dataclass(frozen=True, slots=True)
class AssignmentReviewFlagRecord:
    measurement_definition_id: str
    meter_id: str
    assignment_effective_from: datetime
    reason: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class AssignmentMeasuredReadingRecord:
    planned_reading_id: str
    raw_reading: Decimal | None
    last_reading: Decimal | None
    usage_delta: Decimal | None


@dataclass(frozen=True, slots=True)
class AssignmentCalculationCorrectionRecord:
    correction_id: str
    measurement_definition_id: str
    meter_id: str
    assignment_effective_from: datetime
    old_multiplier: Decimal
    old_rollover_value: Decimal | None
    new_multiplier: Decimal
    new_rollover_value: Decimal | None
    staff_id: str
    staff_name: str
    corrected_at: datetime
    reason: str


@dataclass(frozen=True, slots=True)
class MeterMasterRecord:
    meter_id: str
    location_id: str
    location_name: str
    meter_name: str
    category: Category
    meter_serial: str | None
    is_active: bool


@dataclass(frozen=True, slots=True)
class MeterLocationRecord:
    location_id: str
    location_name: str
    location_names: tuple[str, ...] = ()

    @property
    def has_name_conflict(self) -> bool:
        return len(self.location_names) > 1


@dataclass(frozen=True, slots=True)
class MeterMasterCreateInput:
    meter_name: str
    category: Category
    location_id: str | None = None
    new_location_name: str | None = None
    meter_serial: str | None = None


@dataclass(frozen=True, slots=True)
class MeterMasterCreateRequest:
    meter_id: str
    location_id: str
    location_name: str
    meter_name: str
    category: Category
    meter_serial: str | None = None


@dataclass(frozen=True, slots=True)
class MeterMasterUpdateRequest:
    meter_name: str
    category: Category
    meter_serial: str | None = None


@dataclass(frozen=True, slots=True)
class MeterMasterUsageRecord:
    has_active_assignment: bool
    has_open_planned_readings: bool


@dataclass(frozen=True, slots=True)
class MeasurementDefinitionCreateInput:
    location_id: str
    display_name: str
    category: Category
    unit: str
    value_schema: ValueSchema
    multiplier: Decimal
    decimal_places: int | None
    warning_threshold: Decimal | None
    rollover_value: Decimal | None
    calculation_method: CalculationMethod
    reading_cycle: ReadingCycle
    purpose: Purpose
    generation_start_date: date
    initial_schedule_json: str | None
    initial_meter_id: str | None
    initial_reading: Decimal | None = field(default=None, kw_only=True)


@dataclass(frozen=True, slots=True)
class MeasurementDefinitionCreateRequest(MeasurementDefinitionCreateInput):
    measurement_definition_id: str


@dataclass(frozen=True, slots=True)
class MeasurementDefinitionUpdateRequest:
    display_name: str
    category: Category
    unit: str
    decimal_places: int | None
    warning_threshold: Decimal | None
    purpose: Purpose | str
    location_id: str | None = None
    reading_cycle: ReadingCycle | None = None
    value_schema: ValueSchema | None = None
    calculation_method: CalculationMethod | None = None


@dataclass(frozen=True, slots=True)
class StaffRecord:
    staff_id: str
    display_name: str
    is_active: bool


@dataclass(frozen=True, slots=True)
class ReadingConfirmationContext:
    sheet_id: str
    staff_id: str
    staff_name: str


@dataclass(frozen=True, slots=True)
class ManualReadingInput:
    planned_reading_id: str
    result_status: ResultStatus
    recorded_at: datetime
    raw_reading: Decimal | None
    structured_payload_json: dict[str, Any] | None
    note: str | None = None


@dataclass(frozen=True, slots=True)
class PlannedReadingLogicalSlotRecord:
    measurement_definition_id: str
    business_date: date
    reading_session: ReadingSession
    planned_reading_id: str
    task_state: PlannedReadingTaskState
    close_reason: PlannedReadingCloseReason | None = None
    superseded_by_planned_reading_id: str | None = None


PC_DIRECT_DEVICE_ID = "pc-direct"


@dataclass(frozen=True, slots=True)
class PlannedReadingRecord:
    """planned_reading lookup の最小結果。

    strict validation に入る前に、planned reading がどの measurement definition を
    指しているかだけを知れれば十分なので、この段階では必要最小限の情報に絞る。
    boundary lookup では meter_id も必要になるため保持する。
    """

    planned_reading_id: str
    measurement_definition_id: str
    meter_id: str
    scheduled_at: datetime | None = None
    business_date: date | None = None
    reading_session: ReadingSession | None = None
    task_state: PlannedReadingTaskState | None = None
    close_reason: PlannedReadingCloseReason | None = None
    superseded_by_planned_reading_id: str | None = None


@dataclass(frozen=True, slots=True)
class ReadingRouteLocationRecord:
    location_id: str
    sort_order: int


@dataclass(frozen=True, slots=True)
class ReadingRouteCategoryRecord:
    location_id: str
    category: Category
    sort_order: int


@dataclass(frozen=True, slots=True)
class ReadingRouteDefinitionRecord:
    measurement_definition_id: str
    sort_order: int


@dataclass(frozen=True, slots=True)
class ReadingRouteTargetRecord:
    measurement_definition_id: str
    location_id: str
    category: Category
    display_name: str
    unit: str
    is_active: bool


@dataclass(frozen=True, slots=True)
class MeasurementDefinitionRecord:
    """現在割当があればその条件を返し、なければ初期登録時の条件を返す。"""

    measurement_definition_id: str
    value_schema: ValueSchema
    calculation_method: CalculationMethod = CalculationMethod.DELTA
    multiplier: Decimal = Decimal("1.0")
    decimal_places: int | None = None
    rollover_value: Decimal | None = None
    location_id: str | None = None
    reading_cycle: ReadingCycle | None = None
    is_active: bool = True
    generation_start_date: date | None = None
    display_name: str | None = None
    category: Category | None = None
    unit: str | None = None
    purpose: Purpose | None = None
    warning_threshold: Decimal | None = None
    meter_id: str | None = None


@dataclass(frozen=True, slots=True)
class PlannedReadingGenerationDefinitionRecord:
    """planned reading 生成に必要な measurement definition 情報。"""

    measurement_definition_id: str
    location_id: str
    meter_id: str | None
    reading_cycle: ReadingCycle
    generation_start_date: date
    schedule: ScheduleSettings | None = None


@dataclass(frozen=True, slots=True)
class MeasurementDefinitionWithoutActiveAssignmentRecord:
    measurement_definition_id: str


@dataclass(frozen=True, slots=True)
class PlannedReadingCreateRequest:
    """planned reading を冪等に作るための保存要求。"""

    planned_reading_id: str
    measurement_definition_id: str
    meter_id: str
    location_id: str
    business_date: date
    release_date: date
    reading_session: ReadingSession
    scheduled_at: datetime
    day_offset: int = 0


@dataclass(frozen=True, slots=True)
class PlannedReadingRecompositionRecord:
    """future planned reading の再構成に必要な最小結果。"""

    planned_reading_id: str
    measurement_definition_id: str
    meter_id: str
    location_id: str
    business_date: date
    release_date: date
    reading_session: ReadingSession
    scheduled_at: datetime
    task_state: PlannedReadingTaskState
    close_reason: PlannedReadingCloseReason | None = None
    superseded_by_planned_reading_id: str | None = None


@dataclass(frozen=True, slots=True)
class SheetPlannedReadingRecord:
    """検針シートに載せる予定枠。状態を含む。"""

    planned_reading_id: str
    measurement_definition_id: str
    meter_id: str
    location_id: str
    business_date: date
    reading_session: ReadingSession
    scheduled_at: datetime
    reading_cycle: ReadingCycle
    task_state: PlannedReadingTaskState


@dataclass(frozen=True, slots=True)
class ReadingOverviewRecord:
    planned_reading_id: str
    measurement_definition_id: str
    meter_id: str
    location_id: str
    location_name: str
    meter_name: str
    display_name: str
    category: Category
    reading_cycle: ReadingCycle
    unit: str
    business_date: date
    reading_session: ReadingSession
    scheduled_at: datetime
    task_state: PlannedReadingTaskState
    close_reason: PlannedReadingCloseReason | None
    superseded_by_planned_reading_id: str | None
    result_status: ResultStatus | None
    raw_reading: Decimal | None
    structured_payload_json: str | None
    last_reading: Decimal | None
    usage_delta: Decimal | None
    warning_threshold: Decimal | None
    recorded_at: datetime | None
    note: str | None


class ResultSource(StrEnum):
    """reading transaction の監査用ソース語彙。"""

    MOBILE_HTML = "mobile_html"
    MANUAL = "manual"


@dataclass(frozen=True, slots=True)
class MobileReadingImportResultRecord:
    """取込対象の保存済み結果と、比較・監査に必要な情報。"""

    result_status: ResultStatus
    raw_reading: Decimal | None
    structured_payload_json: str | None
    note: str | None
    recorded_at: datetime
    client_updated_at: datetime
    result_source: ResultSource
    device_id: str
    updated_by: str
    signature: str
    last_reading: Decimal | None
    usage_delta: Decimal | None
    arrival_sequence: int
    linked_source_planned_reading_id: str | None = None


@dataclass(frozen=True, slots=True)
class MobileReadingImportTargetRecord:
    """スマホ結果の照合・説明に必要な予定枠とマスタ。"""

    planned_reading_id: str
    measurement_definition_id: str
    meter_id: str
    location_id: str
    business_date: date
    reading_session: ReadingSession
    scheduled_at: datetime
    task_state: PlannedReadingTaskState
    close_reason: PlannedReadingCloseReason | None
    closed_at: datetime | None
    superseded_by_planned_reading_id: str | None
    location_name: str
    meter_name: str
    meter_is_active: bool
    display_name: str
    category: Category
    unit: str
    value_schema: ValueSchema
    calculation_method: CalculationMethod
    decimal_places: int | None
    warning_threshold: Decimal | None
    reading_cycle: ReadingCycle
    purpose: Purpose
    definition_is_active: bool
    existing_result: MobileReadingImportResultRecord | None


@dataclass(frozen=True, slots=True)
class ReadingUpsertRequest:
    """resolved validation 後の検針結果を保存するための要求オブジェクト。"""

    planned_reading_id: str
    measurement_definition_id: str
    result_status: ResultStatus
    recorded_at: datetime
    client_updated_at: datetime
    raw_reading: Decimal | None
    structured_payload_json: dict[str, Any] | None
    updated_by: str
    signature: str
    note: str | None
    device_id: str
    result_source: ResultSource
    last_reading: Decimal | None = None
    usage_delta: Decimal | None = None
    linked_source_planned_reading_id: str | None = None


@dataclass(frozen=True, slots=True)
class HistoricalMeasuredReadingRecord:
    """usage_delta 計算に使う直近 measured 読値。"""

    planned_reading_id: str
    raw_reading: Decimal
    recorded_at: datetime
    meter_id: str | None = None
    scheduled_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class CalculatedUsageUpdate:
    planned_reading_id: str
    last_reading: Decimal | None
    usage_delta: Decimal | None


@dataclass(frozen=True, slots=True)
class ReplacementUpsertRequest:
    """メーター交換イベントを保存するための要求オブジェクト。"""

    replacement_event_id: str
    location_id: str
    old_meter_id: str
    new_meter_id: str
    replaced_at: datetime
    client_updated_at: datetime
    old_final_reading: Decimal | None
    new_initial_reading: Decimal | None
    updated_by: str
    note: str | None
    definition_readings: tuple[ReplacementDefinitionReading, ...] = ()


@dataclass(frozen=True, slots=True)
class ReplacementDefinitionReading:
    measurement_definition_id: str
    old_final_reading: Decimal | None
    new_initial_reading: Decimal | None


@dataclass(frozen=True, slots=True)
class AssignmentCalculationTerms:
    multiplier: Decimal
    rollover_value: Decimal | None


@dataclass(frozen=True, slots=True)
class ReplacementEventRecord:
    replacement_event_id: str
    location_id: str
    old_meter_id: str
    new_meter_id: str
    replaced_at: datetime
    old_final_reading: Decimal | None
    new_initial_reading: Decimal | None
    client_updated_at: datetime
    updated_by: str
    note: str | None
    arrival_sequence: int


@dataclass(frozen=True, slots=True)
class ReplacementAffectedSlot:
    planned_reading_id: str
    task_state: PlannedReadingTaskState
    result_status: ResultStatus | None
    raw_reading: Decimal | None
    last_reading: Decimal | None
    usage_delta: Decimal | None
    structured_payload_json: str | None


@dataclass(frozen=True, slots=True)
class ReplacementBoundaryRecord:
    """replacement boundary lookup の結果。"""

    replacement_event_id: str
    measurement_definition_id: str
    new_initial_reading: Decimal | None
    new_meter_id: str | None = None
    replaced_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class ReplacementBoundaryCalculationRecord:
    replacement_event_id: str
    measurement_definition_id: str
    old_meter_id: str
    new_meter_id: str
    replaced_at: datetime
    old_final_reading: Decimal | None
    new_initial_reading: Decimal | None
    old_assignment_effective_from: datetime
    new_assignment_effective_from: datetime
    old_meter_usage_delta: Decimal | None = None
    previous_measured_reading: Decimal | None = None
    previous_measured_planned_reading_id: str | None = None


@dataclass(frozen=True, slots=True)
class ReplacementBoundaryCalculationUpdate:
    replacement_event_id: str
    measurement_definition_id: str
    previous_measured_reading: Decimal | None
    previous_measured_planned_reading_id: str | None
    old_meter_usage_delta: Decimal | None


class UpsertDisposition(StrEnum):
    """upsert の結果を service が解釈しやすい語彙で表したもの。"""

    INSERTED = "inserted"
    UPDATED = "updated"
    REPLACED_ON_TIE = "replaced_on_tie"
    IGNORED_STALE = "ignored_stale"
    IGNORED_DUPLICATE = "ignored_duplicate"


@dataclass(frozen=True, slots=True)
class UpsertOutcome:
    """repository が返す upsert 結果。"""

    disposition: UpsertDisposition
    detail: str | None = None

    @property
    def accepted(self) -> bool:
        return self.disposition not in {
            UpsertDisposition.IGNORED_STALE,
            UpsertDisposition.IGNORED_DUPLICATE,
        }


class PlannedReadingLookupRepository(Protocol):
    """planned_reading_id から予定枠の最小メタデータを引く repository。"""

    def get_planned_reading(self, planned_reading_id: str) -> PlannedReadingRecord | None:
        """Return planned reading metadata for the provided natural key."""
        ...


class ReadingLinkRepository(Protocol):
    def get_link_source_definition(
        self, linked_definition_id: str, business_date: date
    ) -> str | None: ...

    def list_linked_definition_ids(
        self, source_definition_id: str, business_date: date
    ) -> list[str]: ...

    def get_active_planned_reading(
        self, measurement_definition_id: str, business_date: date, reading_session: ReadingSession
    ) -> PlannedReadingRecord | None: ...


class ReadingLinkReconciliationRepository(
    ReadingLinkRepository, PlannedReadingLookupRepository, Protocol
):
    def has_measurement_definition_links(self) -> bool: ...

    def list_linked_definition_min_effective_dates(self) -> dict[str, date]: ...

    def get_mobile_reading_import_targets(
        self, planned_reading_ids: Collection[str]
    ) -> dict[str, MobileReadingImportTargetRecord]: ...


class RecompositionCandidatesRepository(Protocol):
    def list_planned_reading_recomposition_candidates(
        self, measurement_definition_id: str, from_business_date: date
    ) -> list[PlannedReadingRecompositionRecord]: ...


class MeasurementDefinitionLookupRepository(Protocol):
    """strict validation に必要な measurement definition 情報を引く repository。"""

    def get_measurement_definition(
        self,
        measurement_definition_id: str,
    ) -> MeasurementDefinitionRecord | None:
        """Return measurement definition metadata for the provided identifier."""
        ...


class PlannedReadingGenerationRepository(Protocol):
    """planned reading の backfill 生成に必要な repository。"""

    def list_planned_reading_generation_definitions(
        self,
    ) -> list[PlannedReadingGenerationDefinitionRecord]:
        """Return measurement definitions eligible for planned reading generation."""
        ...

    def get_planned_reading_generation_schedule(
        self, measurement_definition_id: str, reading_cycle: ReadingCycle, business_date: date
    ) -> ScheduleSettings:
        """Return the schedule history effective on the requested business date."""
        ...

    def load_planned_reading_generation_schedule_resolver(
        self, measurement_definition_id: str, reading_cycle: ReadingCycle
    ) -> Callable[[date], ScheduleSettings]:
        """Load schedule histories once and return an in-memory date resolver."""
        ...

    def get_meter_id_for_planned_reading(
        self, measurement_definition_id: str, scheduled_at: datetime
    ) -> str:
        """Resolve the active meter assignment for the scheduled instant."""
        ...

    def list_planned_reading_logical_slots(
        self,
        measurement_definition_id: str,
        from_business_date: date,
        through_business_date: date,
    ) -> list[PlannedReadingLogicalSlotRecord]:
        """Return all stored implementations of logical slots in the date range."""
        ...

    def create_planned_reading_if_missing(self, request: PlannedReadingCreateRequest) -> bool:
        """Create a planned reading when its stable identifier is not present yet."""
        ...

    def create_planned_readings_if_missing(
        self, requests: list[PlannedReadingCreateRequest]
    ) -> int:
        """Create multiple planned readings in one batch and return the number inserted."""
        ...


class MeasurementDefinitionScheduleRepository(Protocol):
    """measurement_definition_schedules の読み書きに必要な repository。"""

    def get_measurement_definition_schedule(
        self, measurement_definition_id: str, business_date: date | None = None
    ) -> str | None:
        """Return schedule JSON for the provided measurement definition, if any."""
        ...

    def upsert_measurement_definition_schedule(
        self,
        measurement_definition_id: str,
        schedule_json: str | None,
        *,
        effective_from_date: date,
        created_at: datetime,
    ) -> None:
        """Persist schedule history effective from the requested business date."""
        ...

    def list_measurement_definition_schedule_history(
        self, measurement_definition_id: str
    ) -> list[MeasurementDefinitionScheduleRecord]:
        """Return schedule history ordered by effective date."""
        ...

    def get_measurement_definition_schedule_for_date(
        self, measurement_definition_id: str, business_date: date
    ) -> MeasurementDefinitionScheduleRecord | None:
        """Return the schedule version effective on the requested business date."""
        ...


class ReadingCycleScheduleDefaultsRepository(Protocol):
    def get_reading_cycle_schedule_default(
        self, reading_cycle: ReadingCycle, business_date: date
    ) -> ReadingCycleScheduleDefaultRecord | None: ...

    def list_reading_cycle_schedule_defaults(
        self, reading_cycle: ReadingCycle
    ) -> list[ReadingCycleScheduleDefaultRecord]: ...

    def save_reading_cycle_schedule_default(
        self,
        reading_cycle: ReadingCycle,
        effective_from_date: date,
        schedule_json: str,
        *,
        created_at: datetime,
    ) -> None: ...

    def list_measurement_definitions_using_cycle_default(
        self, reading_cycle: ReadingCycle, from_business_date: date
    ) -> list[str]: ...


class MeasurementDefinitionLinkRepository(Protocol):
    def list_measurement_definition_link_history(
        self, linked_definition_id: str
    ) -> list[MeasurementDefinitionLinkRecord]: ...

    def append_measurement_definition_link(
        self, record: MeasurementDefinitionLinkRecord
    ) -> None: ...


class MonthlyReadingDateRepository(Protocol):
    """月別検針日の履歴読み書きを扱う repository。"""

    def get_measurement_definition(
        self, measurement_definition_id: str
    ) -> MeasurementDefinitionRecord | None: ...

    def list_measurement_definitions(
        self, *, show_inactive: bool = False
    ) -> list[MeasurementDefinitionRecord]: ...

    def list_meter_locations(self) -> list[MeterLocationRecord]: ...

    def get_current_monthly_reading_date(
        self, measurement_definition_id: str, target_month: str
    ) -> MonthlyReadingDateRecord | None: ...

    def list_monthly_reading_dates(self, target_month: str) -> list[MonthlyReadingDateRecord]: ...

    def list_future_monthly_reading_dates(self, from_month: str) -> list[MonthlyReadingDateRecord]:
        """対象月が from_month 以降で、最新の履歴が検針日を持つ登録を返す。"""
        ...

    def list_monthly_reading_date_history(
        self, measurement_definition_id: str, target_month: str
    ) -> list[MonthlyReadingDateRecord]: ...

    def append_monthly_reading_date(self, record: MonthlyReadingDateRecord) -> None: ...

    def list_monthly_reading_date_planned_slots(
        self, measurement_definition_id: str, target_month: str
    ) -> list[MonthlyPlannedSlotRecord]:
        """対象月の予定枠 (superseded を除く) の業務日と状態を返す。"""
        ...

    def get_regular_planned_reading_generation_schedule(
        self,
        measurement_definition_id: str,
        reading_cycle: ReadingCycle,
        business_date: date,
    ) -> ScheduleSettings:
        """月別検針日を適用しない通常規則のスケジュールを返す。"""
        ...


class ReadingSessionReleaseOffsetsRepository(Protocol):
    def get_reading_session_release_offset(
        self, reading_session: ReadingSession, business_date: date
    ) -> ReadingSessionReleaseOffsetRecord | None: ...

    def list_reading_session_release_offsets(
        self, reading_session: ReadingSession
    ) -> list[ReadingSessionReleaseOffsetRecord]: ...

    def save_reading_session_release_offset(
        self,
        reading_session: ReadingSession,
        effective_from_date: date,
        offset_days: int,
        *,
        created_at: datetime,
    ) -> None: ...


class ScheduleSettingsRepository(Protocol):
    """アプリ全体の設定を読み書きする Repository 契約。"""

    def get_setting(self, key: str) -> str | None: ...

    def upsert_setting(self, key: str, value: str) -> None: ...


class BusinessDateDependencyRepository(Protocol):
    """業務日・時刻に依存するデータの有無を照会する契約。"""

    def has_business_date_dependencies(self) -> bool: ...


class MeterMasterWriteRepository(Protocol):
    def list_meter_masters(self, *, include_inactive: bool = False) -> list[MeterMasterRecord]: ...

    def get_meter_master(self, meter_id: str) -> MeterMasterRecord | None: ...

    def list_meter_locations(self) -> list[MeterLocationRecord]: ...

    def get_meter_location(self, location_id: str) -> MeterLocationRecord | None: ...

    def rename_meter_location(self, location_id: str, location_name: str) -> None: ...

    def create_meter_master(self, request: MeterMasterCreateRequest) -> MeterMasterRecord: ...

    def update_meter_master(
        self, meter_id: str, request: MeterMasterUpdateRequest
    ) -> MeterMasterRecord: ...

    def set_meter_master_active(self, meter_id: str, is_active: bool) -> None: ...

    def get_meter_master_usage(self, meter_id: str) -> MeterMasterUsageRecord: ...


class MeasurementDefinitionWriteRepository(Protocol):
    def create_measurement_definition(
        self, request: MeasurementDefinitionCreateRequest
    ) -> None: ...

    def update_measurement_definition(
        self,
        measurement_definition_id: str,
        request: MeasurementDefinitionUpdateRequest,
    ) -> None: ...

    def set_measurement_definition_active(
        self,
        measurement_definition_id: str,
        is_active: bool,
        *,
        generation_start_date: date | None = None,
    ) -> None: ...


class AssignmentCalculationLookupRepository(Protocol):
    def get_meter_assignment(
        self, measurement_definition_id: str, at: datetime
    ) -> MeterAssignmentRecord | None: ...

    def get_meter_assignment_by_key(
        self, measurement_definition_id: str, meter_id: str, effective_from: datetime
    ) -> MeterAssignmentRecord | None: ...


class MeterAssignmentRepository(AssignmentCalculationLookupRepository, Protocol):
    def list_meter_assignments(
        self, measurement_definition_id: str
    ) -> list[MeterAssignmentRecord]: ...

    def set_initial_meter_assignment(
        self, measurement_definition_id: str, meter_id: str, effective_from: datetime
    ) -> None: ...

    def set_assignment_initial_reading(
        self, assignment: MeterAssignmentRecord, value: Decimal | None
    ) -> None: ...

    def has_assignment_measured_readings(self, assignment: MeterAssignmentRecord) -> bool: ...

    def has_definition_replacement(self, measurement_definition_id: str) -> bool: ...


class AssignmentCalculationSettingsRepository(MeterAssignmentRepository, Protocol):
    def list_assignment_review_flags(self) -> list[AssignmentReviewFlagRecord]: ...

    def clear_assignment_review_flag(self, assignment: MeterAssignmentRecord) -> None: ...

    def list_assignment_measured_readings(
        self, assignment: MeterAssignmentRecord
    ) -> list[AssignmentMeasuredReadingRecord]: ...

    def list_assignment_boundaries(
        self, assignment: MeterAssignmentRecord
    ) -> list[ReplacementBoundaryCalculationRecord]: ...

    def update_assignment_calculation(self, assignment: MeterAssignmentRecord) -> None: ...

    def save_assignment_calculation_correction(
        self, correction: AssignmentCalculationCorrectionRecord
    ) -> None: ...

    def list_assignment_calculation_corrections(
        self, assignment: MeterAssignmentRecord
    ) -> list[AssignmentCalculationCorrectionRecord]: ...


class StaffRepository(Protocol):
    def list_staff(self, *, include_inactive: bool = False) -> list[StaffRecord]: ...

    def get_staff(self, staff_id: str) -> StaffRecord | None: ...


class PlannedReadingLogicalSlotRepository(Protocol):
    def list_planned_reading_logical_slots(
        self,
        measurement_definition_id: str,
        from_business_date: date,
        through_business_date: date,
    ) -> list[PlannedReadingLogicalSlotRecord]: ...


class MeterMasterQueryRepository(Protocol):
    """work package download 用の物理メーターマスター取得境界。"""

    def list_meter_master_data(self) -> list[MeterMasterData]:
        """Return all physical meters required by the Android client."""
        ...


class MeasurementDefinitionManagementRepository(
    MeasurementDefinitionWriteRepository,
    MeasurementDefinitionLookupRepository,
    Protocol,
):
    """測定定義の読み書きをまとめる管理用境界。"""

    def list_measurement_definitions(
        self, *, show_inactive: bool = False
    ) -> list[MeasurementDefinitionRecord]: ...

    def is_measurement_definition_referenced_by_formula(
        self, measurement_definition_id: str
    ) -> bool: ...


class AggregationFormulaRepository(Protocol):
    def get_aggregation_formula(self, formula_id: str) -> AggregationFormulaRecord | None: ...

    def list_aggregation_formulas(self) -> list[AggregationFormulaRecord]: ...

    def list_aggregation_formula_versions(
        self, formula_id: str
    ) -> list[AggregationFormulaVersionRecord]: ...

    def create_aggregation_formula(self, formula: AggregationFormulaRecord) -> None: ...

    def update_aggregation_formula(
        self, formula_id: str, request: AggregationFormulaUpdateInput
    ) -> None: ...

    def insert_aggregation_formula_version(
        self, version: AggregationFormulaVersionRecord
    ) -> None: ...

    def replace_aggregation_formula_version(
        self, version: AggregationFormulaVersionRecord, *, previous_effective_date: date
    ) -> None: ...


class AggregationReportRepository(Protocol):
    def list_measurement_definitions(
        self, *, show_inactive: bool = False
    ) -> list[MeasurementDefinitionRecord]: ...

    def list_meter_locations(self) -> list[MeterLocationRecord]: ...

    def list_aggregation_formulas(self) -> list[AggregationFormulaRecord]: ...

    def list_aggregation_formula_versions(
        self, formula_id: str
    ) -> list[AggregationFormulaVersionRecord]: ...

    def list_meter_assignments(
        self, measurement_definition_id: str
    ) -> list[MeterAssignmentRecord]: ...

    def list_assignment_review_flags(self) -> list[AssignmentReviewFlagRecord]: ...

    def list_aggregation_readings(
        self, measurement_definition_ids: Collection[str]
    ) -> list[AggregationReadingRecord]: ...

    def list_aggregation_boundaries(
        self, measurement_definition_ids: Collection[str]
    ) -> list[AggregationBoundaryRecord]: ...


class ReadingHistoryRepository(Protocol):
    def list_reading_history_definitions(
        self, *, show_inactive: bool = False
    ) -> list[MeasurementDefinitionRecord]: ...

    def list_meter_locations(self) -> list[MeterLocationRecord]: ...

    def list_meter_assignments(
        self, measurement_definition_id: str
    ) -> list[MeterAssignmentRecord]: ...

    def list_assignment_review_flags(self) -> list[AssignmentReviewFlagRecord]: ...

    def list_reading_history_readings(
        self, measurement_definition_id: str
    ) -> list[ReadingHistoryReadingRecord]: ...

    def list_reading_history_boundaries(
        self, measurement_definition_id: str
    ) -> list[ReadingHistoryBoundaryRecord]: ...


class MeasurementDefinitionQueryRepository(Protocol):
    """work package download 用の measurement definition 取得境界。"""

    def list_measurement_definition_data(self) -> list[MeasurementDefinitionData]:
        """Return all measurement definitions required by the Android client."""
        ...


class SheetMasterQueryRepository(Protocol):
    """検針シート用に、論理削除済みを含めて対象枠のマスタを取得する境界。"""

    def list_sheet_meters(self, meter_ids: Collection[str]) -> list[MeterMasterData]:
        """Return the physical meters with the given ids, including inactive ones."""
        ...

    def list_sheet_measurement_definitions(
        self, measurement_definition_ids: Collection[str]
    ) -> list[MeasurementDefinitionData]:
        """Return the definitions with the given ids, including inactive ones."""
        ...


class ReadingRouteRepository(Protocol):
    """検針順路の保存値と編集・シート出力に必要なマスタ取得境界。"""

    def list_reading_route_locations(self) -> list[ReadingRouteLocationRecord]: ...

    def list_reading_route_categories(self) -> list[ReadingRouteCategoryRecord]: ...

    def list_reading_route_definitions(self) -> list[ReadingRouteDefinitionRecord]: ...

    def replace_reading_route(
        self,
        locations: Collection[ReadingRouteLocationRecord],
        categories: Collection[ReadingRouteCategoryRecord],
        definitions: Collection[ReadingRouteDefinitionRecord],
    ) -> None: ...

    def delete_reading_route_definition(self, measurement_definition_id: str) -> None: ...

    def list_reading_route_targets(self) -> list[ReadingRouteTargetRecord]: ...

    def list_reading_route_location_names(self) -> dict[str, tuple[str, ...]]: ...


class PlannedReadingTaskQueryRepository(Protocol):
    """work package download 用の open planned reading 一覧取得境界。"""

    def list_planned_reading_tasks_for_sheet(
        self,
        business_date: date,
        task_states: Collection[PlannedReadingTaskState],
    ) -> list[SheetPlannedReadingRecord]:
        """Return slots of the business_date in the given states, in sheet order."""
        ...

    def list_open_planned_reading_tasks_for_release_date(
        self, release_date: date
    ) -> list[PlannedReadingTask]:
        """Return open tasks whose release_date is on or before the specified date."""
        ...

    def list_open_planned_reading_tasks_for_business_date(
        self, business_date: date
    ) -> list[PlannedReadingTask]:
        """Return open tasks for the specified business_date."""
        ...

    def list_open_planned_reading_tasks(self, business_date: date) -> list[PlannedReadingTask]:
        """Deprecated alias for business_date-specific queries."""
        ...


class ReadingOverviewRepository(Protocol):
    def list_reading_overview(self, business_date: date) -> list[ReadingOverviewRecord]: ...


class ReleaseDateCalculator(Protocol):
    """planned reading の配布可能日を計算する境界。"""

    def compute_release_date(self, business_date: date, reading_session: ReadingSession) -> date:
        """Return the release date for the given planned reading slot."""
        ...


class PlannedReadingLifecycleRepository(Protocol):
    """planned reading の lifecycle reconciliation を扱う repository。"""

    def auto_close_open_planned_readings(
        self,
        through_business_date: date,
        *,
        closed_at: datetime,
        close_reason: PlannedReadingCloseReason,
    ) -> int:
        """Auto-close open planned readings up to the provided business_date inclusive."""
        ...

    def list_planned_reading_recomposition_candidates(
        self,
        measurement_definition_id: str,
        from_business_date: date,
    ) -> list[PlannedReadingRecompositionRecord]:
        """Return planned readings that may need future recomposition."""
        ...

    def supersede_planned_readings(
        self, planned_reading_ids: list[str], *, superseded_at: datetime
    ) -> int:
        """Mark the provided planned readings as superseded when they are no longer valid."""
        ...


class PlannedReadingRecompositionRepository(Protocol):
    """schedule 変更時の future planned reading 再構成を扱う repository。"""

    def recompose_future_planned_readings(
        self,
        measurement_definition_id: str,
        *,
        from_business_date: date,
    ) -> tuple[int, int]:
        """Return `(superseded_count, generated_count)` after recomposition."""
        ...


class ReleaseOffsetRecompositionRepository(Protocol):
    """配信オフセット変更後に open 予定枠の配信日を再構成する契約。"""

    def recompose_release_dates(
        self, reading_session: ReadingSession, from_business_date: date
    ) -> int:
        """Return the number of open planned readings whose release date changed."""
        ...


class ReadingUpsertRepository(Protocol):
    """planned_reading_id を自然キーとして検針結果を保存する repository。"""

    def upsert_reading(self, request: ReadingUpsertRequest) -> UpsertOutcome:
        """Persist a resolved reading submission with conflict resolution handled internally."""
        ...


class ReadingWriteService(ReadingUpsertRepository, Protocol):
    """共通書込経路を使った交換後の再計算契約。"""

    def recalculate_after_replacement(self, request: ReplacementUpsertRequest) -> None: ...


class HistoricalMeasuredReadingLookupRepository(Protocol):
    """usage_delta 計算用に直近 measured 読値を返す repository。"""

    def get_latest_measured_reading(
        self,
        measurement_definition_id: str,
        meter_id: str,
        *,
        before_scheduled_at: datetime,
        before_planned_reading_id: str | None = None,
        excluding_planned_reading_id: str | None = None,
    ) -> HistoricalMeasuredReadingRecord | None:
        """Return the latest prior measured reading with a decimal raw_reading."""
        ...

    def list_following_measured_readings(
        self,
        measurement_definition_id: str,
        meter_id: str,
        *,
        after_scheduled_at: datetime,
        after_planned_reading_id: str | None = None,
        excluding_planned_reading_id: str | None = None,
    ) -> list[HistoricalMeasuredReadingRecord]:
        """Return later measured readings in deterministic schedule order."""
        ...

    def list_measured_readings_on_or_after(
        self,
        measurement_definition_id: str,
        meter_id: str,
        *,
        from_scheduled_at: datetime,
    ) -> list[HistoricalMeasuredReadingRecord]:
        """Return measured readings at or after a replacement boundary."""
        ...


class ReadingPersistenceRepository(Protocol):
    """計算済み reading request を永続化する low-level repository。"""

    def upsert_reading(self, request: ReadingUpsertRequest) -> UpsertOutcome:
        """Persist a calculated reading submission with conflict resolution handled internally."""
        ...

    def save_calculated_usage(self, update: CalculatedUsageUpdate) -> None:
        """Persist calculated usage fields without changing audit metadata."""
        ...

    def get_reading_client_updated_at(self, planned_reading_id: str) -> datetime | None:
        """Return the stored conflict timestamp for PC correction sequencing."""
        ...


class ReplacementEventUpsertRepository(Protocol):
    """replacement_event_id を自然キーとして交換イベントを保存する repository。"""

    def upsert_replacement(self, request: ReplacementUpsertRequest) -> UpsertOutcome:
        """Persist a replacement event with conflict resolution handled internally."""
        ...


class ReplacementReflectionRepository(Protocol):
    """accepted replacement を業務状態へ反映する repository。"""

    def reflect_replacement(self, request: ReplacementUpsertRequest) -> None:
        """Apply accepted replacement side effects to assignments and planned readings."""
        ...


class ReplacementBoundaryLookupRepository(Protocol):
    """新メーター初回 measured の計算基準を返す repository。"""

    def get_replacement_boundary_for_new_meter_first_reading(
        self,
        measurement_definition_id: str,
        meter_id: str,
        *,
        before_scheduled_at: datetime,
        before_planned_reading_id: str | None = None,
        excluding_planned_reading_id: str | None = None,
    ) -> ReplacementBoundaryRecord | None:
        """Return the latest unconsumed boundary, including one without an initial reading."""
        ...


class ReplacementBoundaryMaintenanceRepository(Protocol):
    """交換境界の旧メーター基準値・使用量を維持する契約。"""

    def list_replacement_boundaries_for_event(
        self, replacement_event_id: str
    ) -> list[ReplacementBoundaryCalculationRecord]: ...

    def list_replacement_boundaries_for_old_meter(
        self, measurement_definition_id: str, old_meter_id: str
    ) -> list[ReplacementBoundaryCalculationRecord]: ...

    def update_replacement_boundary_calculation(
        self, update: ReplacementBoundaryCalculationUpdate
    ) -> None: ...


class MobileReadingImportRepository(
    PlannedReadingLookupRepository,
    MeasurementDefinitionLookupRepository,
    AssignmentCalculationLookupRepository,
    HistoricalMeasuredReadingLookupRepository,
    ReplacementBoundaryLookupRepository,
    Protocol,
):
    """一括取込の対象・履歴・割当・交換境界を読み取る契約。"""

    def get_mobile_reading_import_targets(
        self, planned_reading_ids: Collection[str]
    ) -> dict[str, MobileReadingImportTargetRecord]:
        """存在する予定枠だけを ID に対応付け、不存在の ID は含めない。"""
        ...

    def list_meter_assignments(
        self, measurement_definition_id: str
    ) -> list[MeterAssignmentRecord]: ...

    def list_replacement_boundaries_for_old_meter(
        self, measurement_definition_id: str, old_meter_id: str
    ) -> list[ReplacementBoundaryCalculationRecord]: ...

    def list_replacement_boundaries_for_event(
        self, replacement_event_id: str
    ) -> list[ReplacementBoundaryCalculationRecord]: ...

    def list_replacement_boundaries_for_new_meter(
        self,
        measurement_definition_id: str,
        new_meter_id: str,
        *,
        before_scheduled_at: datetime,
    ) -> list[ReplacementBoundaryCalculationRecord]:
        """指定日時以前の候補を新しい順に返し、保存済み実測では絞り込まない。"""
        ...


class MeterReplacementRepository(ReplacementEventUpsertRepository, Protocol):
    def list_assignments_spanning_meter(
        self, meter_id: str, replaced_at: datetime
    ) -> list[MeterAssignmentRecord]: ...

    def list_existing_meter_assignments_on_or_after(
        self, meter_id: str, at: datetime
    ) -> list[ExistingMeterAssignmentRecord]: ...

    def has_later_assignment_or_replacement(
        self, measurement_definition_id: str, replaced_at: datetime
    ) -> bool: ...

    def list_replacement_affected_slots(
        self, measurement_definition_id: str, meter_id: str, replaced_at: datetime
    ) -> list[ReplacementAffectedSlot]: ...

    def get_replacement_event(self, replacement_event_id: str) -> ReplacementEventRecord | None: ...

    def list_replacement_events(self, location_id: str) -> list[ReplacementEventRecord]: ...

    def reflect_verified_replacement(
        self, request: ReplacementUpsertRequest, terms: dict[str, AssignmentCalculationTerms]
    ) -> None: ...

    def correct_replacement_event(self, request: ReplacementUpsertRequest) -> None: ...


__all__ = [
    "AssignmentCalculationCorrectionRecord",
    "AssignmentCalculationLookupRepository",
    "AssignmentCalculationSettingsRepository",
    "AssignmentCalculationTerms",
    "AssignmentMeasuredReadingRecord",
    "AssignmentReviewFlagRecord",
    "CalculatedUsageUpdate",
    "DailySchedule",
    "EveryTwoMonthsSchedule",
    "MeasurementDefinitionCreateInput",
    "MeasurementDefinitionCreateRequest",
    "MeasurementDefinitionData",
    "MeasurementDefinitionLookupRepository",
    "MeasurementDefinitionManagementRepository",
    "MeasurementDefinitionQueryRepository",
    "MeasurementDefinitionRecord",
    "MeasurementDefinitionScheduleRecord",
    "MonthlyPlannedSlotRecord",
    "MonthlyReadingDateRecord",
    "MonthlyReadingDateRepository",
    "apply_monthly_reading_date_override",
    "HistoricalMeasuredReadingLookupRepository",
    "HistoricalMeasuredReadingRecord",
    "MeasurementDefinitionScheduleRepository",
    "MeasurementDefinitionUpdateRequest",
    "MeasurementDefinitionWithoutActiveAssignmentRecord",
    "MeasurementDefinitionWriteRepository",
    "MeterAssignmentRecord",
    "ExistingMeterAssignmentRecord",
    "MeterAssignmentRepository",
    "MeterLocationRecord",
    "MeterMasterCreateInput",
    "MeterMasterCreateRequest",
    "MeterMasterData",
    "MeterMasterQueryRepository",
    "MeterMasterRecord",
    "MeterMasterUpdateRequest",
    "MeterMasterUsageRecord",
    "MeterMasterWriteRepository",
    "MeterReplacementRepository",
    "MobileReadingImportRepository",
    "MobileReadingImportResultRecord",
    "MobileReadingImportTargetRecord",
    "MonthlySchedule",
    "MonthlyScheduleSelectorType",
    "MonthParity",
    "PC_DIRECT_DEVICE_ID",
    "PlannedReadingCloseReason",
    "PlannedReadingCreateRequest",
    "PlannedReadingGenerationDefinitionRecord",
    "PlannedReadingGenerationRepository",
    "PlannedReadingLogicalSlotRecord",
    "PlannedReadingLogicalSlotRepository",
    "PlannedReadingLookupRepository",
    "PlannedReadingRecompositionRecord",
    "PlannedReadingRecord",
    "PlannedReadingLifecycleRepository",
    "PlannedReadingRecompositionRepository",
    "PlannedReadingTask",
    "PlannedReadingTaskState",
    "PlannedReadingTaskQueryRepository",
    "ReadingConfirmationContext",
    "ManualReadingInput",
    "ReadingCycleScheduleDefaultRecord",
    "ReadingCycleScheduleDefaultsRepository",
    "ReadingLinkReconciliationRepository",
    "ReadingLinkRepository",
    "ReleaseDateCalculator",
    "ReadingPersistenceRepository",
    "ReadingOverviewRecord",
    "ReadingOverviewRepository",
    "ReadingSessionReleaseOffsetRecord",
    "ReadingSessionReleaseOffsetsRepository",
    "ReadingUpsertRepository",
    "ReadingWriteService",
    "ReadingUpsertRequest",
    "RecompositionCandidatesRepository",
    "ReplacementBoundaryLookupRepository",
    "ReplacementBoundaryCalculationRecord",
    "ReplacementBoundaryCalculationUpdate",
    "ReplacementBoundaryMaintenanceRepository",
    "ReplacementBoundaryRecord",
    "ReplacementReflectionRepository",
    "ReplacementEventUpsertRepository",
    "ReplacementEventRecord",
    "ReplacementAffectedSlot",
    "ReplacementDefinitionReading",
    "ReplacementUpsertRequest",
    "ResultSource",
    "ScheduleItem",
    "ScheduleSettings",
    "ScheduleSettingsRepository",
    "StaffRecord",
    "StaffRepository",
    "BusinessDateDependencyRepository",
    "WeeklySchedule",
    "UpsertDisposition",
    "UpsertOutcome",
]
