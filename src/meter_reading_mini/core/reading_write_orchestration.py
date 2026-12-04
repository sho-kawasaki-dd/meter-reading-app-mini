"""検針結果の計算・監査保存・後続再計算を束ねる service。"""

from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from meter_reading_mini.core.assignment_calculation import (
    calculate_boundary_usage,
    definition_with_assignment_conditions,
    resolve_planned_assignment,
    resolve_planned_calculation_context,
    validate_assignment_reading,
    validate_persisted_assignment_reading,
)
from meter_reading_mini.core.contract_models import ResultStatus
from meter_reading_mini.core.errors import (
    DomainError,
    InactiveMasterError,
    SupersededPlannedReadingError,
    ValidationError,
)
from meter_reading_mini.core.manual_reading_validation import resolve_manual_reading
from meter_reading_mini.core.meter_reading_sync_repositories import (
    PC_DIRECT_DEVICE_ID,
    AssignmentCalculationLookupRepository,
    CalculatedUsageUpdate,
    HistoricalMeasuredReadingLookupRepository,
    ManualReadingInput,
    MeasurementDefinitionLookupRepository,
    MeasurementDefinitionRecord,
    MeterAssignmentRecord,
    PlannedReadingLookupRepository,
    PlannedReadingRecord,
    PlannedReadingTaskState,
    ReadingLinkRepository,
    ReadingPersistenceRepository,
    ReadingUpsertRequest,
    ReplacementBoundaryCalculationRecord,
    ReplacementBoundaryLookupRepository,
    ReplacementBoundaryMaintenanceRepository,
    ReplacementUpsertRequest,
    ResultSource,
    StaffRepository,
    UpsertOutcome,
)
from meter_reading_mini.core.previous_reading import CalculationContext
from meter_reading_mini.core.reading_link import (
    list_linked_planned_readings,
    resolve_source_planned_reading,
    retarget_reading,
)
from meter_reading_mini.core.reading_preview import ManualReadingPreview, ReadingPreviewService
from meter_reading_mini.core.reading_signature import calculate_meter_reading_signature
from meter_reading_mini.core.timeutil import parse_utc, utc_now, utc_now_str
from meter_reading_mini.core.usage_delta_calculation import UsageDeltaCalculationService

logger = logging.getLogger(__name__)

TransactionFactory = Callable[[], AbstractContextManager[object]]


class ReadingWriteOrchestrationError(DomainError):
    """検針結果書込の業務処理を完了できなかったことを表す。"""


@dataclass(frozen=True, slots=True)
class CalculatedReading:
    """保存・競合判定の前に検証と使用量計算を済ませた結果。"""

    planned_reading: PlannedReadingRecord
    definition: MeasurementDefinitionRecord
    assignment: MeterAssignmentRecord
    context: CalculationContext
    request: ReadingUpsertRequest


class ReadingWriteOrchestrationService:
    """PC 直接入力・スマホ取込で共有する計算済み書込経路。"""

    def __init__(
        self,
        measurement_definition_repository: MeasurementDefinitionLookupRepository,
        historical_reading_repository: HistoricalMeasuredReadingLookupRepository,
        persistence_repository: ReadingPersistenceRepository,
        *,
        planned_reading_repository: PlannedReadingLookupRepository,
        assignment_repository: AssignmentCalculationLookupRepository,
        boundary_repository: ReplacementBoundaryLookupRepository,
        boundary_maintenance_repository: ReplacementBoundaryMaintenanceRepository,
        staff_repository: StaffRepository | None = None,
        transaction_factory: TransactionFactory | None = None,
        now_provider: Callable[[], datetime] = utc_now,
        calculation_service: UsageDeltaCalculationService | None = None,
        link_repository: ReadingLinkRepository | None = None,
    ) -> None:
        self._measurement_definition_repository = measurement_definition_repository
        self._historical_reading_repository = historical_reading_repository
        self._persistence_repository = persistence_repository
        self._planned_reading_repository = planned_reading_repository
        self._assignment_repository = assignment_repository
        self._boundary_repository = boundary_repository
        self._boundary_maintenance_repository = boundary_maintenance_repository
        self._staff_repository = staff_repository
        self._transaction_factory = transaction_factory
        self._now_provider = now_provider
        self._calculation_service = calculation_service or UsageDeltaCalculationService()
        self._link_repository = link_repository

    def upsert_reading(self, request: ReadingUpsertRequest) -> UpsertOutcome:
        """署名済み要求を計算・保存し、交換境界と後続実測値を再計算する。"""

        normalized = self.normalize_reading_request(request)
        return self.upsert_calculated_reading_with_links(self.calculate_reading(normalized))

    def normalize_reading_request(self, request: ReadingUpsertRequest) -> ReadingUpsertRequest:
        if self._link_repository is None or request.linked_source_planned_reading_id is not None:
            return request
        planned = self._get_planned_reading(request.planned_reading_id)
        if planned.measurement_definition_id != request.measurement_definition_id:
            raise ReadingWriteOrchestrationError("予定枠と検針結果の測定定義が一致しません。")
        if planned.task_state is PlannedReadingTaskState.SUPERSEDED:
            raise SupersededPlannedReadingError(planned.planned_reading_id)
        source = resolve_source_planned_reading(self._link_repository, planned)
        if source.planned_reading_id == planned.planned_reading_id:
            return request
        return retarget_reading(request, source, source_planned_reading_id=None)

    def upsert_calculated_reading_with_links(self, calculated: CalculatedReading) -> UpsertOutcome:
        outcome = self._upsert_calculated_reading(calculated)
        if (
            outcome.accepted
            and self._link_repository is not None
            and calculated.request.linked_source_planned_reading_id is None
        ):
            for target in list_linked_planned_readings(
                self._link_repository, calculated.planned_reading
            ):
                linked = retarget_reading(
                    calculated.request,
                    target,
                    source_planned_reading_id=calculated.planned_reading.planned_reading_id,
                )
                self._upsert_calculated_reading(self.calculate_reading(linked))
        return outcome

    def _upsert_calculated_reading(self, calculated: CalculatedReading) -> UpsertOutcome:
        planned_reading = calculated.planned_reading
        measurement_definition = calculated.definition
        outcome = self._persistence_repository.upsert_reading(calculated.request)
        if not outcome.accepted:
            return outcome

        self._refresh_old_meter_boundaries(
            measurement_definition,
            planned_reading,
        )
        assert planned_reading.scheduled_at is not None
        self._recalculate_following_measured_readings(
            measurement_definition,
            planned_reading,
            after_scheduled_at=planned_reading.scheduled_at,
        )
        logger.debug(
            "usage_delta for %s: %s (last_reading=%s)",
            calculated.request.planned_reading_id,
            calculated.request.usage_delta,
            calculated.request.last_reading,
        )
        return outcome

    def calculate_reading(self, request: ReadingUpsertRequest) -> CalculatedReading:
        """保存や競合判定より先に、対象枠自身の検証と使用量計算を行う。"""

        measurement_definition = self._get_measurement_definition(request.measurement_definition_id)
        planned_reading = self._get_planned_reading(request.planned_reading_id)
        if planned_reading.measurement_definition_id != request.measurement_definition_id:
            raise ReadingWriteOrchestrationError("予定枠と検針結果の測定定義が一致しません。")
        if planned_reading.task_state is PlannedReadingTaskState.SUPERSEDED:
            raise SupersededPlannedReadingError(planned_reading.planned_reading_id)

        assignment = resolve_planned_assignment(self._assignment_repository, planned_reading)
        if request.result_status is ResultStatus.MEASURED and request.raw_reading is not None:
            validate_assignment_reading(request.raw_reading, measurement_definition, assignment)
        scoped_definition = definition_with_assignment_conditions(
            measurement_definition, assignment
        )
        assert planned_reading.scheduled_at is not None
        context = self._get_calculation_context(
            planned_reading,
            excluding_planned_reading_id=request.planned_reading_id,
        )
        calculation = self._calculation_service.calculate(
            scoped_definition,
            request,
            context.previous,
            context.boundary,
            definition_initial_reading=context.definition_initial_reading,
        )
        calculated_request = replace(
            request,
            last_reading=calculation.last_reading,
            usage_delta=calculation.usage_delta,
        )
        return CalculatedReading(
            planned_reading=planned_reading,
            definition=measurement_definition,
            assignment=assignment,
            context=context,
            request=calculated_request,
        )

    def save_manual_reading(
        self,
        reading: ManualReadingInput,
        *,
        staff_id: str,
        expected_preview: ManualReadingPreview | None = None,
    ) -> UpsertOutcome:
        """確認済み入力を現在の DB 状態で再検証し、担当者で署名して確定する。"""

        if self._transaction_factory is None or self._staff_repository is None:
            raise RuntimeError("PC 直接入力にはトランザクションと担当者 Repository が必要です。")

        with self._transaction_factory():
            staff = self._staff_repository.get_staff(staff_id)
            if staff is None or not staff.is_active:
                raise InactiveMasterError(f"有効な担当者を指定してください: {staff_id}")
            updated_by = staff.display_name.strip()
            if not updated_by:
                raise InactiveMasterError("担当者名が空の担当者は指定できません。")

            if expected_preview is not None:
                current_preview = ReadingPreviewService(
                    self._planned_reading_repository,
                    self._measurement_definition_repository,
                    self._assignment_repository,
                    self._historical_reading_repository,
                    self._boundary_repository,
                    self._boundary_maintenance_repository,
                    now_provider=self._now_provider,
                    calculation_service=self._calculation_service,
                    link_repository=self._link_repository,
                ).preview_manual_reading(reading)
                if current_preview != expected_preview or not current_preview.can_save:
                    raise ValidationError("検針の状況が変わりました。再度プレビューしてください。")

            planned_reading = self._get_planned_reading(reading.planned_reading_id)
            if planned_reading.task_state is PlannedReadingTaskState.SUPERSEDED:
                raise SupersededPlannedReadingError(planned_reading.planned_reading_id)
            if self._link_repository is not None:
                planned_reading = resolve_source_planned_reading(
                    self._link_repository, planned_reading
                )
                reading = replace(reading, planned_reading_id=planned_reading.planned_reading_id)
            measurement_definition = self._get_measurement_definition(
                planned_reading.measurement_definition_id
            )
            assignment = resolve_planned_assignment(self._assignment_repository, planned_reading)
            now = self._now_provider()
            resolved = resolve_manual_reading(reading, measurement_definition, assignment, now=now)

            recorded_at = parse_utc(utc_now_str(resolved.recorded_at))
            current_client_time = parse_utc(utc_now_str(now))
            existing_client_time = self._persistence_repository.get_reading_client_updated_at(
                reading.planned_reading_id
            )
            next_client_time = (
                max(current_client_time, existing_client_time + timedelta(seconds=1))
                if existing_client_time is not None
                else current_client_time
            )
            signature = calculate_meter_reading_signature(
                planned_reading_id=resolved.planned_reading_id,
                result_status=resolved.result_status,
                raw_reading=resolved.raw_reading,
                structured_payload_json=resolved.structured_payload,
                recorded_at=recorded_at,
                device_id=PC_DIRECT_DEVICE_ID,
            )
            request = ReadingUpsertRequest(
                planned_reading_id=resolved.planned_reading_id,
                measurement_definition_id=resolved.measurement_definition_id,
                result_status=resolved.result_status,
                recorded_at=recorded_at,
                client_updated_at=next_client_time,
                raw_reading=resolved.raw_reading,
                structured_payload_json=resolved.structured_payload,
                updated_by=updated_by,
                signature=signature,
                note=resolved.note,
                device_id=PC_DIRECT_DEVICE_ID,
                result_source=ResultSource.MANUAL,
            )
            return self.upsert_reading(request)

    def recalculate_after_replacement(self, request: ReplacementUpsertRequest) -> None:
        """交換確定後に後続交換境界と実測値を時系列順に再計算する。"""

        boundaries = self._boundary_maintenance_repository.list_replacement_boundaries_for_event(
            request.replacement_event_id
        )
        for boundary in boundaries:
            definition = self._get_measurement_definition(boundary.measurement_definition_id)
            self._refresh_boundary(definition, boundary)
            self._recalculate_downstream_from_boundary(definition, boundary)

    def _get_calculation_context(
        self,
        planned_reading: PlannedReadingRecord,
        *,
        excluding_planned_reading_id: str,
    ) -> CalculationContext:
        if excluding_planned_reading_id != planned_reading.planned_reading_id:
            raise ValidationError("計算対象と除外する予定枠が一致しません。")
        definition = self._get_measurement_definition(planned_reading.measurement_definition_id)
        _, context = resolve_planned_calculation_context(
            self._assignment_repository,
            self._historical_reading_repository,
            self._boundary_repository,
            planned_reading,
            definition,
        )
        return context

    def _recalculate_following_measured_readings(
        self,
        measurement_definition: MeasurementDefinitionRecord,
        planned_reading: PlannedReadingRecord,
        *,
        after_scheduled_at: datetime,
    ) -> None:
        following = self._historical_reading_repository.list_following_measured_readings(
            measurement_definition.measurement_definition_id,
            planned_reading.meter_id,
            after_scheduled_at=after_scheduled_at,
            after_planned_reading_id=planned_reading.planned_reading_id,
        )
        for measured_reading in following:
            current_planned = self._get_planned_reading(measured_reading.planned_reading_id)
            assignment = resolve_planned_assignment(self._assignment_repository, current_planned)
            validate_persisted_assignment_reading(
                measured_reading.raw_reading, measurement_definition, assignment
            )
            scoped_definition = definition_with_assignment_conditions(
                measurement_definition, assignment
            )
            context = self._get_calculation_context(
                current_planned,
                excluding_planned_reading_id=measured_reading.planned_reading_id,
            )
            result = self._calculation_service.calculate_measured_reading(
                scoped_definition,
                measured_reading.raw_reading,
                context.previous,
                context.boundary,
                definition_initial_reading=context.definition_initial_reading,
            )
            self._persistence_repository.save_calculated_usage(
                CalculatedUsageUpdate(
                    planned_reading_id=measured_reading.planned_reading_id,
                    last_reading=result.last_reading,
                    usage_delta=result.usage_delta,
                )
            )

    def _refresh_old_meter_boundaries(
        self,
        measurement_definition: MeasurementDefinitionRecord,
        planned_reading: PlannedReadingRecord,
    ) -> None:
        boundaries = (
            self._boundary_maintenance_repository.list_replacement_boundaries_for_old_meter(
                measurement_definition.measurement_definition_id,
                planned_reading.meter_id,
            )
        )
        for boundary in boundaries:
            self._refresh_boundary(measurement_definition, boundary)
            self._recalculate_downstream_from_boundary(measurement_definition, boundary)

    def _recalculate_downstream_from_boundary(
        self,
        measurement_definition: MeasurementDefinitionRecord,
        boundary: ReplacementBoundaryCalculationRecord,
    ) -> None:
        meter_id = boundary.new_meter_id
        cursor = boundary.replaced_at
        seen_event_ids = {boundary.replacement_event_id}
        boundary_repository = self._boundary_maintenance_repository
        while True:
            later_boundaries = sorted(
                (
                    item
                    for item in boundary_repository.list_replacement_boundaries_for_old_meter(
                        measurement_definition.measurement_definition_id,
                        meter_id,
                    )
                    if item.replaced_at > cursor
                ),
                key=lambda item: (item.replaced_at, item.replacement_event_id),
            )
            next_boundary = later_boundaries[0] if later_boundaries else None
            self._recalculate_meter_readings(
                measurement_definition,
                meter_id,
                from_scheduled_at=cursor,
                before_scheduled_at=(
                    next_boundary.replaced_at if next_boundary is not None else None
                ),
            )
            if next_boundary is None:
                return
            if next_boundary.replacement_event_id in seen_event_ids:
                raise ValidationError("後続交換境界に循環があります。")
            seen_event_ids.add(next_boundary.replacement_event_id)
            self._refresh_boundary(measurement_definition, next_boundary)
            meter_id = next_boundary.new_meter_id
            cursor = next_boundary.replaced_at

    def _recalculate_meter_readings(
        self,
        measurement_definition: MeasurementDefinitionRecord,
        meter_id: str,
        *,
        from_scheduled_at: datetime,
        before_scheduled_at: datetime | None,
    ) -> None:
        measured_readings = self._historical_reading_repository.list_measured_readings_on_or_after(
            measurement_definition.measurement_definition_id,
            meter_id,
            from_scheduled_at=from_scheduled_at,
        )
        for measured_reading in measured_readings:
            planned = self._get_planned_reading(measured_reading.planned_reading_id)
            if planned.scheduled_at is None:
                raise ValidationError(
                    f"後続実測値の予定日時がありません: {measured_reading.planned_reading_id}"
                )
            if before_scheduled_at is not None and planned.scheduled_at >= before_scheduled_at:
                break
            assignment = resolve_planned_assignment(self._assignment_repository, planned)
            validate_persisted_assignment_reading(
                measured_reading.raw_reading, measurement_definition, assignment
            )
            scoped_definition = definition_with_assignment_conditions(
                measurement_definition, assignment
            )
            context = self._get_calculation_context(
                planned,
                excluding_planned_reading_id=measured_reading.planned_reading_id,
            )
            result = self._calculation_service.calculate_measured_reading(
                scoped_definition,
                measured_reading.raw_reading,
                context.previous,
                context.boundary,
                definition_initial_reading=context.definition_initial_reading,
            )
            self._persistence_repository.save_calculated_usage(
                CalculatedUsageUpdate(
                    planned_reading_id=measured_reading.planned_reading_id,
                    last_reading=result.last_reading,
                    usage_delta=result.usage_delta,
                )
            )

    def _refresh_boundary(
        self,
        measurement_definition: MeasurementDefinitionRecord,
        boundary: ReplacementBoundaryCalculationRecord,
    ) -> None:
        self._boundary_maintenance_repository.update_replacement_boundary_calculation(
            calculate_boundary_usage(
                measurement_definition,
                boundary,
                self._assignment_repository,
                self._historical_reading_repository,
                self._boundary_repository,
                self._calculation_service,
            )
        )

    def _get_measurement_definition(
        self, measurement_definition_id: str
    ) -> MeasurementDefinitionRecord:
        definition = self._measurement_definition_repository.get_measurement_definition(
            measurement_definition_id
        )
        if definition is None:
            raise ReadingWriteOrchestrationError(
                f"測定定義が見つかりません: {measurement_definition_id}"
            )
        return definition

    def _get_planned_reading(self, planned_reading_id: str) -> PlannedReadingRecord:
        planned = self._planned_reading_repository.get_planned_reading(planned_reading_id)
        if planned is None:
            raise ReadingWriteOrchestrationError(f"予定枠が見つかりません: {planned_reading_id}")
        return planned


__all__ = [
    "CalculatedReading",
    "ReadingWriteOrchestrationError",
    "ReadingWriteOrchestrationService",
]
