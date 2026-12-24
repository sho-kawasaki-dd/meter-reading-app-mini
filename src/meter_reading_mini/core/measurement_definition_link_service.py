"""測定定義の連動履歴と遡及結果を管理する。"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from typing import Any, Protocol

from pydantic import TypeAdapter
from pydantic import ValidationError as PydanticValidationError

from meter_reading_mini.core.contract_models import (
    ReadingCycle,
    ReadingSession,
)
from meter_reading_mini.core.errors import DomainError, MasterInUseError, ValidationError
from meter_reading_mini.core.meter_reading_sync_repositories import (
    AssignmentCalculationLookupRepository,
    DailySchedule,
    HistoricalMeasuredReadingLookupRepository,
    ManualReadingInput,
    MeasurementDefinitionLinkRecord,
    MeasurementDefinitionLookupRepository,
    MeasurementDefinitionRecord,
    MeasurementDefinitionScheduleRecord,
    MeterAssignmentRecord,
    MobileReadingImportResultRecord,
    MobileReadingImportTargetRecord,
    PlannedReadingLogicalSlotRecord,
    PlannedReadingLookupRepository,
    PlannedReadingRecord,
    PlannedReadingTaskState,
    ReadingCycleScheduleDefaultRecord,
    ReadingLinkRepository,
    ReadingUpsertRequest,
    ReplacementBoundaryCalculationRecord,
    ReplacementBoundaryLookupRepository,
    ReplacementBoundaryMaintenanceRepository,
    ReplacementDefinitionReading,
    ScheduleItem,
    ScheduleSettings,
    StaffRepository,
)
from meter_reading_mini.core.reading_link import retarget_reading
from meter_reading_mini.core.reading_preview import ReadingPreviewService
from meter_reading_mini.core.reading_signature import calculate_meter_reading_signature
from meter_reading_mini.core.reading_write_orchestration import ReadingWriteOrchestrationService
from meter_reading_mini.core.schedule_containment import (
    ScheduleHistory,
    schedule_containment_violations,
)
from meter_reading_mini.core.schedule_settings import deserialize_schedule
from meter_reading_mini.core.timeutil import parse_utc, utc_now, utc_now_str

TransactionFactory = Callable[[], AbstractContextManager[object]]


class MeasurementDefinitionLinkRepository(
    PlannedReadingLookupRepository,
    MeasurementDefinitionLookupRepository,
    AssignmentCalculationLookupRepository,
    HistoricalMeasuredReadingLookupRepository,
    ReplacementBoundaryLookupRepository,
    ReplacementBoundaryMaintenanceRepository,
    ReadingLinkRepository,
    Protocol,
):
    def list_measurement_definition_link_history(
        self, linked_definition_id: str
    ) -> list[MeasurementDefinitionLinkRecord]: ...

    def append_measurement_definition_link(
        self, record: MeasurementDefinitionLinkRecord
    ) -> None: ...

    def get_measurement_definition(
        self, measurement_definition_id: str
    ) -> MeasurementDefinitionRecord | None: ...

    def list_measurement_definitions(
        self, *, show_inactive: bool = False
    ) -> list[MeasurementDefinitionRecord]: ...

    def list_meter_assignments(
        self, measurement_definition_id: str
    ) -> list[MeterAssignmentRecord]: ...

    def get_planned_reading(self, planned_reading_id: str) -> PlannedReadingRecord | None: ...

    def list_measurement_definition_schedule_history(
        self, measurement_definition_id: str
    ) -> list[MeasurementDefinitionScheduleRecord]: ...

    def list_reading_cycle_schedule_defaults(
        self, reading_cycle: ReadingCycle
    ) -> list[ReadingCycleScheduleDefaultRecord]: ...

    def list_planned_reading_logical_slots(
        self, measurement_definition_id: str, from_business_date: date, through_business_date: date
    ) -> list[PlannedReadingLogicalSlotRecord]: ...

    def get_mobile_reading_import_targets(
        self, planned_reading_ids: list[str]
    ) -> dict[str, MobileReadingImportTargetRecord]: ...

    def set_linked_source_planned_reading_id(
        self, planned_reading_id: str, source_planned_reading_id: str
    ) -> None: ...

    def list_replacement_boundaries_for_old_meter(
        self, measurement_definition_id: str, old_meter_id: str
    ) -> list[ReplacementBoundaryCalculationRecord]: ...

    def get_link_source_definition(
        self, linked_definition_id: str, business_date: date
    ) -> str | None: ...

    def list_linked_definition_ids(
        self, source_definition_id: str, business_date: date
    ) -> list[str]: ...


@dataclass(frozen=True, slots=True)
class MeasurementDefinitionLinkChange:
    linked_definition_id: str
    source_definition_id: str | None
    effective_from_date: date
    staff_id: str
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class MeasurementDefinitionLinkCandidate:
    definition: MeasurementDefinitionRecord
    excluded_reason: str | None


@dataclass(frozen=True, slots=True)
class MeasurementDefinitionLinkSlotAction:
    action: str
    source_planned_reading_id: str
    linked_planned_reading_id: str
    source_result: MobileReadingImportResultRecord | None
    linked_result: MobileReadingImportResultRecord | None
    error: str | None = None


@dataclass(frozen=True, slots=True)
class MeasurementDefinitionLinkPreview:
    change: MeasurementDefinitionLinkChange
    actions: tuple[MeasurementDefinitionLinkSlotAction, ...]
    issues: tuple[str, ...] = ()
    state_snapshot: tuple[object, ...] = ()

    @property
    def can_apply(self) -> bool:
        return not self.issues and all(action.error is None for action in self.actions)


class MeasurementDefinitionLinkService:
    """連動設定のプレビュー・確定と、連動グループ条件の検査を担う。"""

    _SOURCE_CYCLES = {
        ReadingCycle.DAILY_1X,
        ReadingCycle.DAILY_2X,
        ReadingCycle.DAILY_3X,
    }
    _LINKED_CYCLES = {
        ReadingCycle.DAILY_1X,
        ReadingCycle.WEEKLY,
        ReadingCycle.MONTHLY,
        ReadingCycle.EVERY_TWO_MONTHS,
    }

    def __init__(
        self,
        repository: MeasurementDefinitionLinkRepository,
        reading_writer: ReadingWriteOrchestrationService,
        *,
        staff_repository: StaffRepository,
        transaction_factory: TransactionFactory,
        current_business_date_provider: Callable[[], date],
        timezone_provider: Callable[[], tzinfo],
        ensure_generated_through: Callable[[date], object],
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._repository = repository
        self._writer = reading_writer
        self._staff = staff_repository
        self._transaction_factory = transaction_factory
        self._business_date = current_business_date_provider
        self._timezone = timezone_provider
        self._ensure_generated_through = ensure_generated_through
        self._clock = clock

    def list_history(self, linked_definition_id: str) -> list[MeasurementDefinitionLinkRecord]:
        return self._repository.list_measurement_definition_link_history(linked_definition_id)

    def get_source_definition_id(
        self, linked_definition_id: str, business_date: date
    ) -> str | None:
        return self._repository.get_link_source_definition(linked_definition_id, business_date)

    def list_linked_definition_ids(
        self, source_definition_id: str, business_date: date
    ) -> list[str]:
        return self._repository.list_linked_definition_ids(source_definition_id, business_date)

    def list_source_candidates(
        self, linked_definition_id: str, effective_from_date: date, staff_id: str | None
    ) -> list[MeasurementDefinitionLinkCandidate]:
        normalized_staff_id = staff_id.strip() if staff_id is not None else ""
        definitions = self._repository.list_measurement_definitions(show_inactive=True)
        excluded_reasons: dict[str, str] = {}
        eligible: list[MeasurementDefinitionRecord] = []
        for definition in definitions:
            definition_id = definition.measurement_definition_id
            if definition_id == linked_definition_id:
                excluded_reasons[definition_id] = "同じ定義です"
            elif not definition.is_active:
                excluded_reasons[definition_id] = "無効です"
            elif definition.reading_cycle not in self._SOURCE_CYCLES:
                excluded_reasons[definition_id] = "日次定義ではありません"
            elif not normalized_staff_id:
                excluded_reasons[definition_id] = "担当者を選択してください"
            else:
                eligible.append(definition)

        if not eligible:
            return [
                MeasurementDefinitionLinkCandidate(
                    definition, excluded_reasons.get(definition.measurement_definition_id)
                )
                for definition in definitions
            ]

        generation_error: DomainError | None = None
        try:
            with self._transaction_factory():
                today = self._business_date()
                try:
                    self._ensure_generated_through(today)
                except DomainError as exc:
                    generation_error = exc
                    raise
                for definition in eligible:
                    definition_id = definition.measurement_definition_id
                    change = MeasurementDefinitionLinkChange(
                        linked_definition_id,
                        definition_id,
                        effective_from_date,
                        normalized_staff_id,
                    )
                    try:
                        actions, issues, _snapshot_source_id = self._build_preview_details(
                            change, today
                        )
                    except DomainError as exc:
                        excluded_reasons[definition_id] = exc.message
                        continue
                    if issues:
                        excluded_reasons[definition_id] = " / ".join(issues)
                    elif any(action.error for action in actions):
                        excluded_reasons[definition_id] = (
                            next(action.error for action in actions if action.error)
                            or "設定条件を満たしません"
                        )
        except DomainError as exc:
            if exc is not generation_error:
                raise
            for definition in eligible:
                excluded_reasons[definition.measurement_definition_id] = exc.message

        return [
            MeasurementDefinitionLinkCandidate(
                definition, excluded_reasons.get(definition.measurement_definition_id)
            )
            for definition in definitions
        ]

    def preview(self, change: MeasurementDefinitionLinkChange) -> MeasurementDefinitionLinkPreview:
        normalized = self._normalize_change(change)
        with self._transaction_factory():
            today = self._business_date()
            self._ensure_generated_through(today)
            return self._build_preview(normalized, today)

    def configure(
        self,
        change: MeasurementDefinitionLinkChange,
        *,
        expected_preview: MeasurementDefinitionLinkPreview,
    ) -> MeasurementDefinitionLinkPreview:
        normalized = self._normalize_change(change)
        with self._transaction_factory():
            today = self._business_date()
            self._ensure_generated_through(today)
            preview = self._build_preview(normalized, today)
            if preview != expected_preview:
                raise ValidationError(
                    "連動のプレビュー後に対象が変更されました。再度プレビューしてください。"
                )
            if not preview.can_apply:
                raise ValidationError("連動を設定できません: " + "、".join(preview.issues))
            self._apply_actions(preview)
            self._append_history(normalized)
        return preview

    def unlink(
        self,
        change: MeasurementDefinitionLinkChange,
        *,
        expected_preview: MeasurementDefinitionLinkPreview,
    ) -> MeasurementDefinitionLinkPreview:
        if change.source_definition_id is not None:
            raise ValidationError("解除では主定義を指定できません。")
        return self.configure(change, expected_preview=expected_preview)

    def validate_all_schedules(self) -> None:
        """すべての連動期間で日付・検針時間の包含が保たれていることを検証する。"""
        definitions = {
            definition.measurement_definition_id: definition
            for definition in self._repository.list_measurement_definitions(show_inactive=True)
        }
        for linked_id in sorted(definitions):
            history = self._repository.list_measurement_definition_link_history(linked_id)
            for index, record in enumerate(history):
                if record.source_definition_id is None:
                    continue
                until = history[index + 1].effective_from_date if index + 1 < len(history) else None
                source = definitions.get(record.source_definition_id)
                linked = definitions[linked_id]
                if source is None:
                    raise ValidationError(
                        f"連動元の測定定義が見つかりません: {record.source_definition_id}"
                    )
                source_history = self._schedule_history(source)
                linked_history = self._schedule_history(linked)
                violations = schedule_containment_violations(
                    source_history,
                    linked_history,
                    record.effective_from_date,
                    until,
                    deserialize_schedule,
                )
                if violations:
                    detail = "、".join(
                        f"{item.from_date.isoformat()}〜"
                        f"{item.until_date.isoformat() if item.until_date else '継続'}: "
                        + ", ".join(
                            f"{slot.reading_session.value}(offset={slot.day_offset})"
                            for slot in sorted(
                                item.missing_items,
                                key=lambda slot: (slot.reading_session.value, slot.day_offset),
                            )
                        )
                        for item in violations
                    )
                    raise ValidationError(
                        f"連動スケジュールの包含が崩れています "
                        f"({record.source_definition_id} -> {linked_id}): {detail}"
                    )

    def validate_definition_active_change(
        self, measurement_definition_id: str, is_active: bool
    ) -> None:
        if is_active:
            definition = replace(
                self._require_definition(measurement_definition_id), is_active=True
            )
            for source_id, start, end in self._active_relationships_for_linked(
                measurement_definition_id, self._business_date()
            ):
                source = self._require_definition(source_id)
                self._validate_pair(source, definition, start, end)
            return
        today = self._business_date()
        for definition in self._repository.list_measurement_definitions(show_inactive=True):
            for record in self._repository.list_measurement_definition_link_history(
                definition.measurement_definition_id
            ):
                if record.source_definition_id == measurement_definition_id:
                    period_end = self._link_period_end(definition.measurement_definition_id, record)
                    if period_end is None or period_end > today:
                        raise MasterInUseError(
                            "連動元の測定定義は連動を解除してから無効化してください。"
                        )

    def validate_definition_update(
        self,
        measurement_definition_id: str,
        *,
        category: object | None,
        decimal_places: int | None,
    ) -> None:
        current = self._require_definition(measurement_definition_id)
        if category is None and decimal_places is None:
            return
        if (category is not None and category != current.category) or (
            decimal_places is not None and decimal_places != current.decimal_places
        ):
            today = self._business_date()
            if self._is_in_active_group(measurement_definition_id, today):
                raise ValidationError(
                    "連動中はカテゴリ・小数桁数を変更できません。先に連動を解除してください。"
                )

    def validate_replacement_readings(
        self,
        definition_readings: list[ReplacementDefinitionReading]
        | tuple[ReplacementDefinitionReading, ...],
        replaced_at: datetime,
    ) -> None:
        business_date = replaced_at.astimezone(self._timezone()).date()
        values = {
            item.measurement_definition_id: (
                item.old_final_reading,
                item.new_initial_reading,
            )
            for item in definition_readings
        }
        sources = {
            source_id
            for definition in self._repository.list_measurement_definitions(show_inactive=True)
            if (
                source_id := self._repository.get_link_source_definition(
                    definition.measurement_definition_id, business_date
                )
            )
            is not None
        }
        for source_id in sources:
            participants = [source_id] + self._repository.list_linked_definition_ids(
                source_id, business_date
            )
            missing = set(participants) - values.keys()
            if missing:
                raise ValidationError(
                    "交換対象に連動グループの測定定義が含まれていません: "
                    + ", ".join(sorted(missing))
                )
            readings = {values[item] for item in participants}
            if len(readings) != 1:
                raise ValidationError(
                    "連動グループの交換前最終読値・交換後初期読値を一致させてください: "
                    + ", ".join(sorted(participants))
                )

    def get_rollover_group_assignments(
        self, measurement_definition_id: str, assignment: MeterAssignmentRecord
    ) -> tuple[MeterAssignmentRecord, ...]:
        """指定割当と連動期間が重なる、同一物理メーターの割当を返す。"""
        related: dict[tuple[str, str, datetime], MeterAssignmentRecord] = {}
        definitions = self._repository.list_measurement_definitions(show_inactive=True)
        for linked_definition in definitions:
            history = self._repository.list_measurement_definition_link_history(
                linked_definition.measurement_definition_id
            )
            for index, record in enumerate(history):
                source_id = record.source_definition_id
                if source_id is None or measurement_definition_id not in {
                    source_id,
                    record.linked_definition_id,
                }:
                    continue
                end_date = (
                    history[index + 1].effective_from_date if index + 1 < len(history) else None
                )
                start = datetime.combine(
                    record.effective_from_date, time.min, tzinfo=self._timezone()
                ).astimezone(UTC)
                end = (
                    datetime.combine(end_date, time.min, tzinfo=self._timezone()).astimezone(UTC)
                    if end_date is not None
                    else None
                )
                assignment_end = assignment.effective_to
                if assignment.effective_from >= (end or datetime.max.replace(tzinfo=UTC)):
                    continue
                if assignment_end is not None and assignment_end <= start:
                    continue
                counterpart_id = (
                    record.linked_definition_id
                    if measurement_definition_id == source_id
                    else source_id
                )
                counterpart_assignments = self._repository.list_meter_assignments(counterpart_id)
                matches = [
                    item
                    for item in counterpart_assignments
                    if item.meter_id == assignment.meter_id
                    and item.effective_from < (end or datetime.max.replace(tzinfo=UTC))
                    and (item.effective_to is None or item.effective_to > start)
                    and (assignment_end is None or item.effective_from < assignment_end)
                    and (item.effective_to is None or item.effective_to > assignment.effective_from)
                ]
                if not matches:
                    raise ValidationError(
                        f"連動期間中の対応割当がありません: {counterpart_id}/{assignment.meter_id}"
                    )
                for item in matches:
                    key = (item.measurement_definition_id, item.meter_id, item.effective_from)
                    related[key] = item
        related.pop(
            (assignment.measurement_definition_id, assignment.meter_id, assignment.effective_from),
            None,
        )
        return tuple(
            sorted(
                related.values(),
                key=lambda item: (item.measurement_definition_id, item.effective_from),
            )
        )

    def _build_preview(
        self, change: MeasurementDefinitionLinkChange, today: date
    ) -> MeasurementDefinitionLinkPreview:
        actions, issues, snapshot_source_id = self._build_preview_details(change, today)
        return MeasurementDefinitionLinkPreview(
            change,
            actions,
            issues,
            self._state_snapshot(change, today, snapshot_source_id),
        )

    def _build_preview_details(
        self, change: MeasurementDefinitionLinkChange, today: date
    ) -> tuple[
        tuple[MeasurementDefinitionLinkSlotAction, ...],
        tuple[str, ...],
        str | None,
    ]:
        linked = self._require_definition(change.linked_definition_id)
        history = self._repository.list_measurement_definition_link_history(
            change.linked_definition_id
        )
        self._validate_change(change, linked, history, today)
        if change.source_definition_id is None:
            return (), (), history[-1].source_definition_id

        source = self._require_definition(change.source_definition_id)
        self._validate_pair(source, linked, change.effective_from_date, None)
        actions = self._plan_retroactive_actions(change)
        issues = tuple(
            f"{action.linked_planned_reading_id}: {action.error}"
            for action in actions
            if action.error is not None
        )
        return tuple(actions), issues, change.source_definition_id

    def _state_snapshot(
        self,
        change: MeasurementDefinitionLinkChange,
        today: date,
        source_id: str | None,
    ) -> tuple[object, ...]:
        definition_ids = {change.linked_definition_id}
        if source_id is not None:
            definition_ids.add(source_id)
        definitions = self._repository.list_measurement_definitions(show_inactive=True)
        link_history_snapshot = tuple(
            (
                definition.measurement_definition_id,
                tuple(
                    self._repository.list_measurement_definition_link_history(
                        definition.measurement_definition_id
                    )
                ),
            )
            for definition in definitions
        )
        pair_snapshot: list[object] = []
        for definition_id in sorted(definition_ids):
            definition = self._require_definition(definition_id)
            pair_snapshot.append(definition)
            pair_snapshot.append(tuple(self._repository.list_meter_assignments(definition_id)))
            pair_snapshot.append(self._schedule_history(definition))
            slots = self._repository.list_planned_reading_logical_slots(
                definition_id, change.effective_from_date, date.max
            )
            pair_snapshot.append(tuple(slots))
            pair_snapshot.append(
                tuple(
                    sorted(
                        self._repository.get_mobile_reading_import_targets(
                            [slot.planned_reading_id for slot in slots]
                        ).items()
                    )
                )
            )
        if source_id is not None:
            source = self._require_definition(source_id)
            linked = self._require_definition(change.linked_definition_id)
            offset = self._minimum_day_offset(source, linked, change.effective_from_date, None)
            boundary_start = datetime.combine(
                change.effective_from_date + timedelta(days=min(0, offset)),
                time.min,
                tzinfo=self._timezone(),
            ).astimezone(UTC)
            pair_snapshot.append(tuple(self._boundaries_after(source_id, boundary_start)))
            pair_snapshot.append(
                tuple(self._boundaries_after(change.linked_definition_id, boundary_start))
            )
        return (today, link_history_snapshot, *pair_snapshot)

    def _validate_change(
        self,
        change: MeasurementDefinitionLinkChange,
        linked: MeasurementDefinitionRecord,
        history: list[MeasurementDefinitionLinkRecord],
        today: date,
    ) -> None:
        staff = self._staff.get_staff(change.staff_id)
        if staff is None or not staff.is_active or not staff.display_name.strip():
            raise ValidationError("有効な担当者を指定してください。")
        latest = history[-1] if history else None
        if latest is not None and change.effective_from_date <= latest.effective_from_date:
            raise ValidationError("適用開始日は既存の連動履歴より後の日付にしてください。")
        if change.source_definition_id is None:
            if latest is None or latest.source_definition_id is None:
                raise ValidationError("連動中の測定定義だけ解除できます。")
            if change.effective_from_date < today:
                raise ValidationError("過去日を適用開始日とする解除はできません。")
            latest_result_date = self._latest_linked_result_date(change.linked_definition_id)
            if latest_result_date is not None and change.effective_from_date <= latest_result_date:
                raise ValidationError(
                    "書き写し済み結果の最終業務日より後の日付で解除してください。"
                )
            return
        source = self._require_definition(change.source_definition_id)
        if latest is not None and latest.source_definition_id is not None:
            raise ValidationError(
                "別の主定義へ直接付け替えることはできません。先に解除してください。"
            )
        if change.effective_from_date < (linked.generation_start_date or date.max):
            raise ValidationError("適用開始日は連動定義の生成開始日以降にしてください。")
        if (
            source.generation_start_date is None
            or source.generation_start_date > change.effective_from_date
        ):
            raise ValidationError("主定義の生成開始日は連動の適用開始日以前にしてください。")
        self._validate_role_separation(
            source.measurement_definition_id,
            linked.measurement_definition_id,
            change.effective_from_date,
        )

    def _validate_role_separation(
        self, source_id: str, linked_id: str, effective_from: date
    ) -> None:
        definitions = self._repository.list_measurement_definitions(show_inactive=True)
        for definition in definitions:
            history = self._repository.list_measurement_definition_link_history(
                definition.measurement_definition_id
            )
            for index, record in enumerate(history):
                if record.source_definition_id is None:
                    continue
                until = history[index + 1].effective_from_date if index + 1 < len(history) else None
                overlaps = until is None or until > effective_from
                if not overlaps:
                    continue
                if definition.measurement_definition_id == source_id:
                    raise ValidationError("主定義は他の定義の連動定義にできません。")
                if definition.measurement_definition_id == linked_id:
                    raise ValidationError("連動定義は他の定義の主定義にできません。")
                if record.source_definition_id == linked_id:
                    raise ValidationError("連動定義を他の定義の主定義にはできません。")

    def _validate_pair(
        self,
        source: MeasurementDefinitionRecord,
        linked: MeasurementDefinitionRecord,
        from_date: date,
        until_date: date | None,
    ) -> None:
        if not source.is_active or not linked.is_active:
            raise ValidationError("主定義・連動定義は有効である必要があります。")
        if source.measurement_definition_id == linked.measurement_definition_id:
            raise ValidationError("同じ測定定義を主定義と連動定義に指定できません。")
        if source.reading_cycle not in self._SOURCE_CYCLES:
            raise ValidationError("主定義は daily_1x / daily_2x / daily_3x にしてください。")
        if linked.reading_cycle not in self._LINKED_CYCLES:
            raise ValidationError("連動定義の検針周期は対象外です。")
        if (
            source.location_id != linked.location_id
            or source.category != linked.category
            or source.value_schema != linked.value_schema
            or source.calculation_method != linked.calculation_method
            or source.decimal_places != linked.decimal_places
        ):
            raise ValidationError(
                "主定義と連動定義の場所・カテゴリ・値形式・計算条件が一致しません。"
            )
        self._validate_assignments(source, linked, from_date, until_date)
        self._validate_boundaries(source, linked, from_date, until_date)
        violations = schedule_containment_violations(
            self._schedule_history(source),
            self._schedule_history(linked),
            from_date,
            until_date,
            deserialize_schedule,
        )
        if violations:
            raise ValidationError(
                "予定日時の包含条件を満たしません: "
                + ", ".join(item.from_date.isoformat() for item in violations)
            )

    def _validate_assignments(
        self,
        source: MeasurementDefinitionRecord,
        linked: MeasurementDefinitionRecord,
        from_date: date,
        until_date: date | None,
    ) -> None:
        source_assignments = self._repository.list_meter_assignments(
            source.measurement_definition_id
        )
        linked_assignments = self._repository.list_meter_assignments(
            linked.measurement_definition_id
        )
        offset = self._minimum_day_offset(source, linked, from_date, until_date)
        boundary_date = from_date + timedelta(days=min(0, offset))
        boundary = datetime.combine(boundary_date, time.min, tzinfo=self._timezone()).astimezone(
            UTC
        )
        source_at = _assignment_at(source_assignments, boundary)
        linked_at = _assignment_at(linked_assignments, boundary)
        if source_at is None or linked_at is None:
            raise ValidationError("連動開始時点で主定義・連動定義の割当が必要です。")
        if (
            source_at.meter_id != linked_at.meter_id
            or source_at.rollover_value != linked_at.rollover_value
            or source_at.effective_to != linked_at.effective_to
        ):
            raise ValidationError(
                "連動開始時点の物理メーター・ロールオーバー値・割当終了日時が一致しません。"
            )
        end = (
            datetime.combine(until_date, time.min, tzinfo=self._timezone()).astimezone(UTC)
            if until_date is not None
            else None
        )
        source_future = [
            item
            for item in source_assignments
            if item.effective_from > boundary and (end is None or item.effective_from < end)
        ]
        linked_future = [
            item
            for item in linked_assignments
            if item.effective_from > boundary and (end is None or item.effective_from < end)
        ]
        if [_assignment_signature(item) for item in source_future] != [
            _assignment_signature(item) for item in linked_future
        ]:
            raise ValidationError("連動期間中の交換後割当が一致しません。")

    def _validate_boundaries(
        self,
        source: MeasurementDefinitionRecord,
        linked: MeasurementDefinitionRecord,
        from_date: date,
        until_date: date | None,
    ) -> None:
        offset = self._minimum_day_offset(source, linked, from_date, until_date)
        start = datetime.combine(
            from_date + timedelta(days=min(0, offset)), time.min, tzinfo=self._timezone()
        ).astimezone(UTC)
        source_boundaries = self._boundaries_after(source.measurement_definition_id, start)
        linked_boundaries = self._boundaries_after(linked.measurement_definition_id, start)
        if until_date is not None:
            end = datetime.combine(until_date, time.min, tzinfo=self._timezone())
            source_boundaries = [item for item in source_boundaries if item.replaced_at < end]
            linked_boundaries = [item for item in linked_boundaries if item.replaced_at < end]
        source_values = {
            item.replacement_event_id: (item.old_final_reading, item.new_initial_reading)
            for item in source_boundaries
        }
        linked_values = {
            item.replacement_event_id: (item.old_final_reading, item.new_initial_reading)
            for item in linked_boundaries
        }
        if source_values != linked_values:
            raise ValidationError("連動期間中の交換境界または旧最終・新初期読値が一致しません。")

    def _boundaries_after(
        self, definition_id: str, from_datetime: datetime
    ) -> list[ReplacementBoundaryCalculationRecord]:
        assignments = self._repository.list_meter_assignments(definition_id)
        seen: dict[str, ReplacementBoundaryCalculationRecord] = {}
        for assignment in assignments:
            for boundary in self._repository.list_replacement_boundaries_for_old_meter(
                definition_id, assignment.meter_id
            ):
                if boundary.replaced_at >= from_datetime:
                    seen[boundary.replacement_event_id] = boundary
        return list(seen.values())

    def _minimum_day_offset(
        self,
        source: MeasurementDefinitionRecord,
        linked: MeasurementDefinitionRecord,
        from_date: date,
        until_date: date | None,
    ) -> int:
        offsets: list[int] = []
        for history in (self._schedule_history(source), self._schedule_history(linked)):
            boundaries = {from_date}
            for item in (*history.definition_history, *history.default_history):
                if item.effective_from_date > from_date and (
                    until_date is None or item.effective_from_date < until_date
                ):
                    boundaries.add(item.effective_from_date)
            for boundary in boundaries:
                schedule = _resolve_schedule(history, boundary)
                offsets.extend(item.day_offset for item in _schedule_items(schedule))
        return min(offsets, default=0)

    def _schedule_history(self, definition: MeasurementDefinitionRecord) -> ScheduleHistory:
        if definition.reading_cycle is None:
            raise ValidationError("測定定義の検針周期がありません。")
        return ScheduleHistory(
            definition.measurement_definition_id,
            definition.reading_cycle,
            tuple(
                self._repository.list_measurement_definition_schedule_history(
                    definition.measurement_definition_id
                )
            ),
            tuple(self._repository.list_reading_cycle_schedule_defaults(definition.reading_cycle)),
        )

    def _plan_retroactive_actions(
        self, change: MeasurementDefinitionLinkChange
    ) -> list[MeasurementDefinitionLinkSlotAction]:
        source_id = change.source_definition_id
        assert source_id is not None
        linked_slots = self._repository.list_planned_reading_logical_slots(
            change.linked_definition_id, change.effective_from_date, date.max
        )
        active_linked = [
            slot
            for slot in linked_slots
            if slot.task_state is not PlannedReadingTaskState.SUPERSEDED
        ]
        source_slots = self._repository.list_planned_reading_logical_slots(
            source_id, change.effective_from_date, date.max
        )
        by_coordinate: dict[tuple[date, ReadingSession], list[PlannedReadingLogicalSlotRecord]] = {}
        for slot in source_slots:
            by_coordinate.setdefault((slot.business_date, slot.reading_session), []).append(slot)
        linked_ids = [slot.planned_reading_id for slot in active_linked]
        source_ids = [
            slot.planned_reading_id
            for slot in source_slots
            if slot.task_state is not PlannedReadingTaskState.SUPERSEDED
        ]
        targets = self._repository.get_mobile_reading_import_targets(linked_ids + source_ids)
        actions: list[MeasurementDefinitionLinkSlotAction] = []
        for linked_slot in active_linked:
            matches = by_coordinate.get(
                (linked_slot.business_date, linked_slot.reading_session), []
            )
            active_sources = [
                slot
                for slot in matches
                if slot.task_state is not PlannedReadingTaskState.SUPERSEDED
            ]
            if not active_sources:
                raise ValidationError(
                    f"連動元の予定枠がありません: {linked_slot.planned_reading_id}"
                )
            if len(active_sources) != 1:
                raise ValidationError(
                    f"連動元の予定枠が一意ではありません: {linked_slot.planned_reading_id}"
                )
            source_slot = active_sources[0]
            linked_target = targets[linked_slot.planned_reading_id]
            source_target = targets[source_slot.planned_reading_id]
            if source_target.scheduled_at != linked_target.scheduled_at:
                raise ValidationError(
                    f"連動予定枠の予定日時が一致しません: {source_slot.planned_reading_id}, "
                    f"{linked_slot.planned_reading_id}"
                )
            source_result = source_target.existing_result
            linked_result = linked_target.existing_result
            action = "none"
            error = None
            if source_result is not None and linked_result is None:
                action = "copy_source_to_linked"
            elif source_result is not None and linked_result is not None:
                if not _same_business_value(source_result, linked_result):
                    error = "主定義と連動定義の既存結果が一致しません。先に訂正してください。"
                else:
                    action = "mark_linked_source"
            elif source_result is None and linked_result is not None:
                action = "copy_linked_to_source"
            if error is None and action in {"copy_source_to_linked", "copy_linked_to_source"}:
                try:
                    if action == "copy_source_to_linked":
                        source_request = _request_from_result(
                            source_slot.planned_reading_id, source_id, source_result
                        )
                        self._validate_reading_preview(
                            retarget_reading(
                                source_request,
                                linked_target_to_planned(linked_target),
                                source_planned_reading_id=source_slot.planned_reading_id,
                            )
                        )
                    else:
                        linked_request = _request_from_result(
                            linked_slot.planned_reading_id,
                            change.linked_definition_id,
                            linked_result,
                        )
                        self._validate_reading_preview(
                            retarget_reading(
                                linked_request,
                                source_target_to_planned(source_target),
                                source_planned_reading_id=None,
                            )
                        )
                except DomainError as exc:
                    error = str(exc)
            actions.append(
                MeasurementDefinitionLinkSlotAction(
                    action,
                    source_slot.planned_reading_id,
                    linked_slot.planned_reading_id,
                    source_result,
                    linked_result,
                    error,
                )
            )
        return actions

    def _validate_reading_preview(self, request: ReadingUpsertRequest) -> None:
        preview = ReadingPreviewService(
            self._repository,
            self._repository,
            self._repository,
            self._repository,
            self._repository,
            self._repository,
            now_provider=self._clock,
            link_repository=self._repository,
        ).preview_manual_reading(
            ManualReadingInput(
                planned_reading_id=request.planned_reading_id,
                result_status=request.result_status,
                recorded_at=request.recorded_at,
                raw_reading=request.raw_reading,
                structured_payload_json=request.structured_payload_json,
                note=request.note,
            )
        )
        if not preview.can_save:
            raise ValidationError(preview.error or "連動先の検針結果を再計算できません。")

    def _apply_actions(self, preview: MeasurementDefinitionLinkPreview) -> None:
        for action in preview.actions:
            if action.action == "copy_source_to_linked":
                assert action.source_result is not None
                request = _request_from_result(
                    action.source_planned_reading_id,
                    preview.change.source_definition_id or "",
                    action.source_result,
                )
                linked_planned = self._repository.get_planned_reading(
                    action.linked_planned_reading_id
                )
                if linked_planned is None:
                    raise ValidationError(
                        f"連動先の予定枠がありません: {action.linked_planned_reading_id}"
                    )
                linked_request = retarget_reading(
                    request,
                    linked_planned,
                    source_planned_reading_id=action.source_planned_reading_id,
                )
                self._writer.upsert_reading(linked_request)
            elif action.action == "copy_linked_to_source":
                assert action.linked_result is not None
                linked_request = _request_from_result(
                    action.linked_planned_reading_id,
                    preview.change.linked_definition_id,
                    action.linked_result,
                )
                source_planned = self._repository.get_planned_reading(
                    action.source_planned_reading_id
                )
                if source_planned is None:
                    raise ValidationError(
                        f"主定義の予定枠がありません: {action.source_planned_reading_id}"
                    )
                source_request = retarget_reading(
                    linked_request, source_planned, source_planned_reading_id=None
                )
                self._writer.upsert_reading(source_request)
                self._repository.set_linked_source_planned_reading_id(
                    action.linked_planned_reading_id, action.source_planned_reading_id
                )
            elif action.action == "mark_linked_source":
                self._repository.set_linked_source_planned_reading_id(
                    action.linked_planned_reading_id, action.source_planned_reading_id
                )

    def _append_history(self, change: MeasurementDefinitionLinkChange) -> None:
        staff = self._staff.get_staff(change.staff_id)
        if staff is None:
            raise ValidationError("担当者が見つかりません。")
        self._repository.append_measurement_definition_link(
            MeasurementDefinitionLinkRecord(
                linked_definition_id=change.linked_definition_id,
                effective_from_date=change.effective_from_date,
                source_definition_id=change.source_definition_id,
                staff_id=staff.staff_id,
                staff_name=staff.display_name.strip(),
                reason=change.reason,
                recorded_at=parse_utc(utc_now_str(self._clock())),
            )
        )

    def _latest_linked_result_date(self, linked_definition_id: str) -> date | None:
        slots = self._repository.list_planned_reading_logical_slots(
            linked_definition_id, date.min, date.max
        )
        targets = self._repository.get_mobile_reading_import_targets(
            [
                slot.planned_reading_id
                for slot in slots
                if slot.task_state is not PlannedReadingTaskState.SUPERSEDED
            ]
        )
        dates = [
            target.business_date
            for target in targets.values()
            if target.existing_result is not None
            and target.existing_result.linked_source_planned_reading_id is not None
        ]
        return max(dates, default=None)

    def _active_relationships_for_linked(
        self, linked_id: str, today: date
    ) -> list[tuple[str, date, date | None]]:
        records = self._repository.list_measurement_definition_link_history(linked_id)
        active: list[tuple[str, date, date | None]] = []
        for index, record in enumerate(records):
            end = records[index + 1].effective_from_date if index + 1 < len(records) else None
            if record.source_definition_id is not None and (end is None or end > today):
                active.append(
                    (record.source_definition_id, max(record.effective_from_date, today), end)
                )
        return active

    def _is_in_active_group(self, definition_id: str, today: date) -> bool:
        for definition in self._repository.list_measurement_definitions(show_inactive=True):
            if (
                definition.measurement_definition_id == definition_id
                and self._active_relationships_for_linked(definition_id, today)
            ):
                return True
            for source_id, _, _ in self._active_relationships_for_linked(
                definition.measurement_definition_id, today
            ):
                if source_id == definition_id:
                    return True
        return False

    def _link_period_end(
        self, linked_id: str, record: MeasurementDefinitionLinkRecord
    ) -> date | None:
        history = self._repository.list_measurement_definition_link_history(linked_id)
        for index, item in enumerate(history):
            if item == record:
                return history[index + 1].effective_from_date if index + 1 < len(history) else None
        return None

    def _require_definition(self, definition_id: str) -> MeasurementDefinitionRecord:
        definition = self._repository.get_measurement_definition(definition_id)
        if definition is None:
            raise ValidationError(f"測定定義が見つかりません: {definition_id}")
        return definition

    @staticmethod
    def _normalize_change(
        change: MeasurementDefinitionLinkChange,
    ) -> MeasurementDefinitionLinkChange:
        linked_id = change.linked_definition_id.strip()
        source_id = change.source_definition_id.strip() if change.source_definition_id else None
        staff_id = change.staff_id.strip()
        if (
            not linked_id
            or not staff_id
            or (change.source_definition_id is not None and not source_id)
        ):
            raise ValidationError("連動定義・主定義・担当者を指定してください。")
        reason = change.reason.strip() if change.reason is not None else None
        if change.reason is not None and not reason:
            raise ValidationError("理由は空白以外を入力してください。")
        return MeasurementDefinitionLinkChange(
            linked_id, source_id, change.effective_from_date, staff_id, reason
        )


def _assignment_at(
    assignments: list[MeterAssignmentRecord], at: datetime
) -> MeterAssignmentRecord | None:
    matches = [
        item
        for item in assignments
        if item.effective_from <= at and (item.effective_to is None or at < item.effective_to)
    ]
    return matches[0] if len(matches) == 1 else None


def _assignment_signature(assignment: MeterAssignmentRecord) -> tuple[object, ...]:
    return (
        assignment.effective_from,
        assignment.effective_to,
        assignment.meter_id,
        assignment.rollover_value,
    )


def _schedule_items(schedule: ScheduleSettings) -> tuple[ScheduleItem, ...]:
    if isinstance(schedule, DailySchedule):
        return schedule.reading_items
    return (ScheduleItem(schedule.reading_session, schedule.day_offset),)


def _resolve_schedule(history: ScheduleHistory, on_date: date) -> ScheduleSettings:
    from meter_reading_mini.core.schedule_containment import resolve_schedule_history

    return resolve_schedule_history(history, on_date, deserialize_schedule)


def _same_business_value(
    left: MobileReadingImportResultRecord, right: MobileReadingImportResultRecord
) -> bool:
    return (
        left.result_status is right.result_status
        and left.raw_reading == right.raw_reading
        and _parse_payload(left.structured_payload_json)
        == _parse_payload(right.structured_payload_json)
    )


def _parse_payload(value: str | None) -> dict[str, Any] | None:
    if value is None:
        return None
    try:
        return TypeAdapter(dict[str, Any]).validate_json(value)
    except PydanticValidationError as exc:
        raise ValidationError("既存の構造化検針値が不正です。") from exc


def _request_from_result(
    planned_reading_id: str,
    measurement_definition_id: str,
    result: MobileReadingImportResultRecord | None,
) -> ReadingUpsertRequest:
    if result is None:
        raise ValidationError("書き写し元の検針結果がありません。")
    payload = _parse_payload(result.structured_payload_json)
    signature = calculate_meter_reading_signature(
        planned_reading_id=planned_reading_id,
        result_status=result.result_status,
        raw_reading=result.raw_reading,
        structured_payload_json=payload,
        recorded_at=result.recorded_at,
        device_id=result.device_id,
    )
    return ReadingUpsertRequest(
        planned_reading_id=planned_reading_id,
        measurement_definition_id=measurement_definition_id,
        result_status=result.result_status,
        recorded_at=result.recorded_at,
        client_updated_at=result.client_updated_at,
        raw_reading=result.raw_reading,
        structured_payload_json=payload,
        updated_by=result.updated_by,
        signature=signature,
        note=result.note,
        device_id=result.device_id,
        result_source=result.result_source,
    )


def source_target_to_planned(target: MobileReadingImportTargetRecord) -> PlannedReadingRecord:
    return PlannedReadingRecord(
        planned_reading_id=target.planned_reading_id,
        measurement_definition_id=target.measurement_definition_id,
        meter_id=target.meter_id,
        scheduled_at=target.scheduled_at,
        business_date=target.business_date,
        reading_session=target.reading_session,
        task_state=target.task_state,
    )


def linked_target_to_planned(target: MobileReadingImportTargetRecord) -> PlannedReadingRecord:
    return source_target_to_planned(target)


__all__ = [
    "MeasurementDefinitionLinkCandidate",
    "MeasurementDefinitionLinkChange",
    "MeasurementDefinitionLinkPreview",
    "MeasurementDefinitionLinkService",
    "MeasurementDefinitionLinkSlotAction",
]
