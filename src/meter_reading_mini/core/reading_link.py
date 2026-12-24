"""検針結果の連動先となる予定枠を解決する。"""

from __future__ import annotations

from collections.abc import Callable, Collection
from dataclasses import replace
from datetime import date
from typing import Any

from pydantic import TypeAdapter
from pydantic import ValidationError as PydanticValidationError

from meter_reading_mini.core.contract_models import ReadingSession
from meter_reading_mini.core.errors import ValidationError
from meter_reading_mini.core.meter_reading_sync_repositories import (
    PlannedReadingRecompositionRepository,
    PlannedReadingRecord,
    PlannedReadingTaskState,
    ReadingLinkReconciliationRepository,
    ReadingLinkRepository,
    ReadingUpsertRequest,
    RecompositionCandidatesRepository,
    UpsertOutcome,
)
from meter_reading_mini.core.reading_signature import calculate_meter_reading_signature


def _coordinates(planned: PlannedReadingRecord) -> tuple[date, ReadingSession]:
    if (
        planned.business_date is None
        or planned.reading_session is None
        or planned.scheduled_at is None
    ):
        raise ValidationError(
            f"予定枠の業務日・検針時間・予定日時がありません: {planned.planned_reading_id}"
        )
    return planned.business_date, planned.reading_session


def _check_scheduled_at(source: PlannedReadingRecord, linked: PlannedReadingRecord) -> None:
    if source.scheduled_at != linked.scheduled_at:
        raise ValidationError(
            "連動する予定枠の予定日時が一致しません: "
            f"{source.planned_reading_id}, {linked.planned_reading_id}"
        )


def resolve_source_planned_reading(
    repository: ReadingLinkRepository, planned: PlannedReadingRecord
) -> PlannedReadingRecord:
    business_date, session = _coordinates(planned)
    source_id = repository.get_link_source_definition(
        planned.measurement_definition_id, business_date
    )
    if source_id is None:
        return planned
    source = repository.get_active_planned_reading(source_id, business_date, session)
    if source is None:
        raise ValidationError(f"連動元の予定枠が見つかりません: {planned.planned_reading_id}")
    _check_scheduled_at(source, planned)
    return source


def list_linked_planned_readings(
    repository: ReadingLinkRepository, source: PlannedReadingRecord
) -> list[PlannedReadingRecord]:
    business_date, session = _coordinates(source)
    targets: list[PlannedReadingRecord] = []
    for definition_id in repository.list_linked_definition_ids(
        source.measurement_definition_id, business_date
    ):
        target = repository.get_active_planned_reading(definition_id, business_date, session)
        if target is not None:
            _check_scheduled_at(source, target)
            targets.append(target)
    return targets


def retarget_reading(
    request: ReadingUpsertRequest,
    target: PlannedReadingRecord,
    *,
    source_planned_reading_id: str | None,
) -> ReadingUpsertRequest:
    signature = calculate_meter_reading_signature(
        planned_reading_id=target.planned_reading_id,
        result_status=request.result_status,
        raw_reading=request.raw_reading,
        structured_payload_json=request.structured_payload_json,
        recorded_at=request.recorded_at,
        device_id=request.device_id,
    )
    return replace(
        request,
        planned_reading_id=target.planned_reading_id,
        measurement_definition_id=target.measurement_definition_id,
        signature=signature,
        last_reading=None,
        usage_delta=None,
        linked_source_planned_reading_id=source_planned_reading_id,
    )


class ReadingLinkReconciler:
    def __init__(
        self,
        repository: ReadingLinkReconciliationRepository,
        *,
        write_reading: Callable[[ReadingUpsertRequest], UpsertOutcome],
    ) -> None:
        self._repository = repository
        self._write_reading = write_reading

    def list_linked_definition_min_effective_dates(self) -> dict[str, date]:
        return self._repository.list_linked_definition_min_effective_dates()

    def reconcile(self, planned_ids: Collection[str], *, new_ids: Collection[str]) -> None:
        if not planned_ids or not self._repository.has_measurement_definition_links():
            return
        new = set(new_ids)
        for planned_id in sorted(set(planned_ids)):
            planned = self._repository.get_planned_reading(planned_id)
            if planned is None:
                raise ValidationError(f"予定枠が見つかりません: {planned_id}")
            if planned.task_state is PlannedReadingTaskState.SUPERSEDED:
                continue
            source = resolve_source_planned_reading(self._repository, planned)
            if source.planned_reading_id == planned_id or planned_id not in new:
                continue
            source_target = self._repository.get_mobile_reading_import_targets(
                [source.planned_reading_id]
            ).get(source.planned_reading_id)
            if source_target is None:
                raise ValidationError(
                    f"連動元の予定枠が見つかりません: {source.planned_reading_id}"
                )
            result = source_target.existing_result
            if result is None:
                continue
            payload: dict[str, Any] | None = None
            if result.structured_payload_json is not None:
                try:
                    payload = TypeAdapter(dict[str, Any]).validate_json(
                        result.structured_payload_json
                    )
                except PydanticValidationError as exc:
                    raise ValidationError("連動元の構造化値が不正です。") from exc
            source_request = ReadingUpsertRequest(
                planned_reading_id=source.planned_reading_id,
                measurement_definition_id=source.measurement_definition_id,
                result_status=result.result_status,
                recorded_at=result.recorded_at,
                client_updated_at=result.client_updated_at,
                raw_reading=result.raw_reading,
                structured_payload_json=payload,
                updated_by=result.updated_by,
                signature=result.signature,
                note=result.note,
                device_id=result.device_id,
                result_source=result.result_source,
            )
            request = retarget_reading(
                source_request, planned, source_planned_reading_id=source.planned_reading_id
            )
            if not self._write_reading(request).accepted:
                raise ValidationError(f"連動先への書き写しが採用されませんでした: {planned_id}")


class LinkAwareRecomposition:
    def __init__(
        self,
        repository: PlannedReadingRecompositionRepository,
        candidates: RecompositionCandidatesRepository,
        reconciler: ReadingLinkReconciler,
    ) -> None:
        self._repository = repository
        self._candidates = candidates
        self._reconciler = reconciler

    def recompose_future_planned_readings(
        self, measurement_definition_id: str, *, from_business_date: date
    ) -> tuple[int, int]:
        before = {
            slot.planned_reading_id: slot
            for slot in self._candidates.list_planned_reading_recomposition_candidates(
                measurement_definition_id, from_business_date
            )
        }
        counts = self._repository.recompose_future_planned_readings(
            measurement_definition_id, from_business_date=from_business_date
        )
        after = self._candidates.list_planned_reading_recomposition_candidates(
            measurement_definition_id, from_business_date
        )
        new_ids = [
            slot.planned_reading_id
            for slot in after
            if slot.task_state is PlannedReadingTaskState.OPEN
            and (
                slot.planned_reading_id not in before
                or before[slot.planned_reading_id].task_state is PlannedReadingTaskState.SUPERSEDED
            )
        ]
        self._reconciler.reconcile(new_ids, new_ids=new_ids)
        return counts
