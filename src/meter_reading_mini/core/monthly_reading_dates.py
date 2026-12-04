"""月別検針日の登録・取消と検証を扱う service。"""

from __future__ import annotations

import calendar
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from meter_reading_mini.core.contract_models import ReadingCycle
from meter_reading_mini.core.errors import ScheduleHistoryResolutionError, ValidationError
from meter_reading_mini.core.meter_reading_sync_repositories import (
    EveryTwoMonthsSchedule,
    MeasurementDefinitionRecord,
    MonthlyPlannedSlotRecord,
    MonthlyReadingDateRecord,
    MonthlyReadingDateRepository,
    MonthParity,
    PlannedReadingRecompositionRepository,
    PlannedReadingTaskState,
    StaffRepository,
    apply_monthly_reading_date_override,
)
from meter_reading_mini.core.timeutil import utc_now
from meter_reading_mini.core.timezone_settings import build_business_date_provider
from meter_reading_mini.core.work_package_download import resolve_schedule_items

CHANGE = "change"
UNCHANGED = "unchanged"
REJECTED = "rejected"

_MONTHLY_CYCLES = (ReadingCycle.MONTHLY, ReadingCycle.EVERY_TWO_MONTHS)


@dataclass(frozen=True, slots=True)
class MonthlyReadingDateRequest:
    measurement_definition_ids: tuple[str, ...]
    target_month: str
    reading_date: date | None
    staff_id: str
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class MonthlyReadingDatePreviewItem:
    measurement_definition_id: str
    change_kind: str
    current_revision: int | None
    current_override_date: date | None
    proposed_reading_date: date | None
    current_planned_date: date | None
    proposed_planned_date: date | None
    task_state_summary: tuple[str, ...] = ()
    issues: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class MonthlyReadingDatePreview:
    items: tuple[MonthlyReadingDatePreviewItem, ...]
    can_apply: bool


@dataclass(frozen=True, slots=True)
class MonthlyReadingDateRow:
    measurement_definition_id: str
    display_name: str
    location_id: str
    location_name: str
    reading_cycle: ReadingCycle
    is_active: bool
    applicable: bool
    regular_planned_date: date | None
    # 最新の履歴行。reading_date が None のときは取消済み
    latest_record: MonthlyReadingDateRecord | None
    current_planned_date: date | None
    task_state_summary: tuple[str, ...]
    can_register: bool
    can_cancel: bool
    unavailable_reason: str | None

    @property
    def override_date(self) -> date | None:
        return self.latest_record.reading_date if self.latest_record is not None else None


def _month_range(target_month: str) -> tuple[date, date]:
    if len(target_month) != 7 or target_month[4] != "-":
        raise ValueError(target_month)
    month_start = date.fromisoformat(target_month + "-01")
    month_end = date(
        month_start.year,
        month_start.month,
        calendar.monthrange(month_start.year, month_start.month)[1],
    )
    return month_start, month_end


def _is_processed(slot: MonthlyPlannedSlotRecord, business_date: date) -> bool:
    if slot.task_state in (PlannedReadingTaskState.COMPLETED, PlannedReadingTaskState.AUTO_CLOSED):
        return True
    return slot.task_state is PlannedReadingTaskState.OPEN and slot.business_date < business_date


class MonthlyReadingDateService:
    def __init__(
        self,
        repository: MonthlyReadingDateRepository,
        staff_repository: StaffRepository,
        recomposition_repository: PlannedReadingRecompositionRepository,
        *,
        transaction_factory: Callable[[], AbstractContextManager[object]],
        current_business_date_provider: Callable[[], date] | None = None,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._repository = repository
        self._staff_repository = staff_repository
        self._recomposition_repository = recomposition_repository
        self._transaction_factory = transaction_factory
        self._current_business_date_provider = (
            current_business_date_provider or build_business_date_provider()
        )
        self._clock = clock

    def list_history(
        self, measurement_definition_id: str, target_month: str
    ) -> list[MonthlyReadingDateRecord]:
        return self._repository.list_monthly_reading_date_history(
            measurement_definition_id, target_month
        )

    def load_month(
        self, target_month: str, *, include_inactive: bool = False
    ) -> list[MonthlyReadingDateRow]:
        _, month_end = _month_range(target_month)
        today = self._current_business_date_provider()
        location_names = {
            location.location_id: location.location_name
            for location in self._repository.list_meter_locations()
        }
        rows: list[MonthlyReadingDateRow] = []
        for definition in self._repository.list_measurement_definitions(
            show_inactive=include_inactive
        ):
            cycle = definition.reading_cycle
            if cycle is None or cycle not in _MONTHLY_CYCLES:
                continue
            location_id = definition.location_id or ""
            latest = self._repository.get_current_monthly_reading_date(
                definition.measurement_definition_id, target_month
            )
            override_date = latest.reading_date if latest is not None else None
            slots = self._repository.list_monthly_reading_date_planned_slots(
                definition.measurement_definition_id, target_month
            )
            regular_date: date | None = None
            current_date: date | None = None
            applicable = True
            reason: str | None = None
            try:
                regular_date = self._planned_date(definition, target_month, None)
                current_date = self._planned_date(definition, target_month, override_date)
                applicable = self._is_applicable_month(definition, target_month, override_date)
            except ScheduleHistoryResolutionError as error:
                reason = f"スケジュール履歴を解決できません: {error}"

            can_register = can_cancel = False
            if reason is None:
                if month_end < today:
                    reason = "過去の月は閲覧のみです。"
                elif any(_is_processed(slot, today) for slot in slots):
                    reason = "対象月に処理済みの予定枠があります。"
                elif current_date is not None and current_date < today:
                    reason = "現在の予定日が現在業務日より前です。"
                else:
                    can_cancel = override_date is not None and (
                        definition.is_active or override_date >= today
                    )
                    if not definition.is_active:
                        reason = "無効な測定定義には検針日を指定・変更できません。"
                    elif not applicable:
                        reason = "隔月の対象外の月です。"
                    else:
                        can_register = True
            rows.append(
                MonthlyReadingDateRow(
                    measurement_definition_id=definition.measurement_definition_id,
                    display_name=definition.display_name or definition.measurement_definition_id,
                    location_id=location_id,
                    location_name=location_names.get(location_id, location_id),
                    reading_cycle=cycle,
                    is_active=definition.is_active,
                    applicable=applicable,
                    regular_planned_date=regular_date,
                    latest_record=latest,
                    current_planned_date=current_date,
                    task_state_summary=tuple(slot.task_state.value for slot in slots),
                    can_register=can_register,
                    can_cancel=can_cancel,
                    unavailable_reason=reason,
                )
            )
        rows.sort(
            key=lambda row: (row.location_name, row.display_name, row.measurement_definition_id)
        )
        return rows

    def preview(self, request: MonthlyReadingDateRequest) -> MonthlyReadingDatePreview:
        today = self._current_business_date_provider()
        staff = self._staff_repository.get_staff(request.staff_id)
        request_issues: list[str] = []
        if staff is None or not staff.is_active:
            request_issues.append("有効な担当者を選択してください。")
        if request.reason is not None and not request.reason.strip():
            request_issues.append("理由は空白だけにはできません。")
        items = tuple(
            self._preview_item(definition_id, request, today, tuple(request_issues))
            for definition_id in request.measurement_definition_ids
        )
        can_apply = (
            bool(items)
            and not any(item.issues for item in items)
            and any(item.change_kind == CHANGE for item in items)
        )
        return MonthlyReadingDatePreview(items=items, can_apply=can_apply)

    def apply(
        self,
        request: MonthlyReadingDateRequest,
        *,
        expected_preview: MonthlyReadingDatePreview | None = None,
    ) -> None:
        with self._transaction_factory():
            preview = self.preview(request)
            staff = self._staff_repository.get_staff(request.staff_id)
            if not preview.can_apply or staff is None:
                raise ValidationError(
                    "変更できる項目がないか、入力に拒否事項があります。"
                    + "".join(
                        f" {item.measurement_definition_id}: {'、'.join(item.issues)}"
                        for item in preview.items
                        if item.issues
                    )
                )
            if expected_preview is not None and expected_preview != preview:
                raise ValidationError(
                    "プレビュー後に状態が変わったため、再度プレビューしてください。"
                )
            now = self._clock()
            month_start, _ = _month_range(request.target_month)
            for item in preview.items:
                if item.change_kind != CHANGE:
                    continue
                self._repository.append_monthly_reading_date(
                    MonthlyReadingDateRecord(
                        measurement_definition_id=item.measurement_definition_id,
                        target_month=request.target_month,
                        revision=(item.current_revision or 0) + 1,
                        reading_date=request.reading_date,
                        staff_id=staff.staff_id,
                        staff_name=staff.display_name,
                        reason=request.reason,
                        recorded_at=now,
                    )
                )
                self._recomposition_repository.recompose_future_planned_readings(
                    item.measurement_definition_id,
                    from_business_date=max(self._current_business_date_provider(), month_start),
                )

    def _preview_item(
        self,
        definition_id: str,
        request: MonthlyReadingDateRequest,
        today: date,
        request_issues: tuple[str, ...],
    ) -> MonthlyReadingDatePreviewItem:
        definition = self._repository.get_measurement_definition(definition_id)
        current = self._repository.get_current_monthly_reading_date(
            definition_id, request.target_month
        )
        current_date = current.reading_date if current is not None else None
        issues = list(request_issues)
        change_kind = (
            UNCHANGED
            if current_date == request.reading_date
            or (request.reading_date is None and current is None)
            else CHANGE
        )

        def build(
            current_planned: date | None = None,
            proposed_planned: date | None = None,
            states: tuple[str, ...] = (),
        ) -> MonthlyReadingDatePreviewItem:
            return MonthlyReadingDatePreviewItem(
                measurement_definition_id=definition_id,
                change_kind=REJECTED if issues else change_kind,
                current_revision=current.revision if current is not None else None,
                current_override_date=current_date,
                proposed_reading_date=request.reading_date,
                current_planned_date=current_planned,
                proposed_planned_date=proposed_planned,
                task_state_summary=states,
                issues=tuple(issues),
            )

        if definition is None:
            issues.append("測定定義が存在しません。")
            return build()
        if definition.reading_cycle not in _MONTHLY_CYCLES:
            issues.append("月次・隔月の測定定義だけ指定できます。")
            return build()
        try:
            month_start, month_end = _month_range(request.target_month)
        except ValueError:
            issues.append("対象月が不正です。")
            return build()

        if request.reading_date is not None:
            if not definition.is_active:
                issues.append("無効な測定定義には検針日を指定・変更できません。")
            if not month_start <= request.reading_date <= month_end:
                issues.append("検針日は対象月の中の日付で指定してください。")
            elif (
                definition.generation_start_date is not None
                and request.reading_date < definition.generation_start_date
            ):
                issues.append("検針日は測定定義の生成開始日以降で指定してください。")
        elif not definition.is_active and current_date is not None and current_date < today:
            issues.append("無効な測定定義の現在業務日より前の月別検針日は取消できません。")

        slots = self._repository.list_monthly_reading_date_planned_slots(
            definition_id, request.target_month
        )
        states = tuple(slot.task_state.value for slot in slots)
        if (
            request.reading_date is not None
            and not month_start <= request.reading_date <= month_end
        ):
            return build(states=states)

        try:
            if (
                request.reading_date is not None
                and definition.reading_cycle is ReadingCycle.EVERY_TWO_MONTHS
                and not self._is_applicable_month(
                    definition, request.target_month, request.reading_date
                )
            ):
                issues.append("隔月の対象外の月には検針日を指定できません。")
            current_planned = self._planned_date(definition, request.target_month, current_date)
            proposed_planned = self._planned_date(
                definition, request.target_month, request.reading_date
            )
        except ScheduleHistoryResolutionError as error:
            issues.append(f"スケジュール履歴を解決できません: {error}")
            return build(states=states)

        if change_kind == CHANGE:
            if request.reading_date is not None and request.reading_date < today:
                issues.append("現在業務日より前の検針日は指定できません。")
            if current_planned is not None and current_planned < today:
                issues.append("現在の予定日が現在業務日より前のため変更できません。")
            if proposed_planned is not None and proposed_planned < today:
                issues.append("変更後の予定日が現在業務日より前になるため変更できません。")
            if any(_is_processed(slot, today) for slot in slots):
                issues.append("対象月に処理済みの予定枠があるため変更できません。")
        return build(current_planned, proposed_planned, states)

    def _is_applicable_month(
        self,
        definition: MeasurementDefinitionRecord,
        target_month: str,
        reference_date: date | None,
    ) -> bool:
        """隔月の定義で、対象月が登録日 (なければ月内の最初の生成日) の奇偶月に該当するか。"""

        if definition.reading_cycle is not ReadingCycle.EVERY_TWO_MONTHS:
            return True
        month_start, month_end = _month_range(target_month)
        reference = reference_date or max(
            month_start, definition.generation_start_date or month_start
        )
        schedule = self._repository.get_regular_planned_reading_generation_schedule(
            definition.measurement_definition_id,
            ReadingCycle.EVERY_TWO_MONTHS,
            min(reference, month_end),
        )
        if not isinstance(schedule, EveryTwoMonthsSchedule):
            return True
        parity = MonthParity.ODD if month_start.month % 2 == 1 else MonthParity.EVEN
        return parity is schedule.month_parity

    def _planned_date(
        self,
        definition: MeasurementDefinitionRecord,
        target_month: str,
        override: date | None,
    ) -> date | None:
        """生成規則 (月別検針日を含む) を対象月へ適用して得られる予定日を返す。"""

        cycle = definition.reading_cycle
        if cycle is None:
            return None
        month_start, month_end = _month_range(target_month)
        start = max(month_start, definition.generation_start_date or month_start)
        if start > month_end:
            return None
        if override is not None:
            if not start <= override <= month_end:
                return None
            schedule = apply_monthly_reading_date_override(
                self._repository.get_regular_planned_reading_generation_schedule(
                    definition.measurement_definition_id, cycle, override
                ),
                override,
            )
            return override if resolve_schedule_items(cycle, override, schedule) else None
        day = start
        while day <= month_end:
            schedule = self._repository.get_regular_planned_reading_generation_schedule(
                definition.measurement_definition_id, cycle, day
            )
            if resolve_schedule_items(cycle, day, schedule):
                return day
            if day == month_end:
                break
            day += timedelta(days=1)
        return None


__all__ = [
    "MonthlyReadingDatePreview",
    "MonthlyReadingDatePreviewItem",
    "MonthlyReadingDateRequest",
    "MonthlyReadingDateRow",
    "MonthlyReadingDateService",
]
