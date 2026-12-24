"""`GET /api/work-packages/today` の業務オーケストレーションを担当する service。"""

from __future__ import annotations

import calendar
import logging
from collections.abc import Callable, Collection, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, tzinfo

from meter_reading_mini.core.contract_models import (
    PlannedReadingTask,
    ReadingCycle,
    ReadingSession,
    WorkPackageResponse,
    WorkPackageTaskGroups,
)
from meter_reading_mini.core.errors import DomainError
from meter_reading_mini.core.meter_reading_sync_repositories import (
    DailySchedule,
    MeasurementDefinitionQueryRepository,
    MeterMasterQueryRepository,
    MonthlySchedule,
    MonthlyScheduleSelectorType,
    MonthParity,
    PlannedReadingCloseReason,
    PlannedReadingCreateRequest,
    PlannedReadingGenerationRepository,
    PlannedReadingLifecycleRepository,
    PlannedReadingTaskQueryRepository,
    PlannedReadingTaskState,
    ReleaseDateCalculator,
    ScheduleSettings,
    WeeklySchedule,
)
from meter_reading_mini.core.reading_link import ReadingLinkReconciler
from meter_reading_mini.core.timezone_settings import (
    DEFAULT_APP_TIMEZONE,
    build_business_date_provider,
    build_current_datetime_provider,
    build_scheduled_at,
)

logger = logging.getLogger(__name__)

MAX_BACKFILL_DAYS_PER_REQUEST = 14
TASK_COUNT_WARN_THRESHOLD = 5000
MASTER_COUNT_WARN_THRESHOLD = 2000

BusinessDateProvider = Callable[[], date]
CurrentDateTimeProvider = Callable[[], datetime]
CutoffTimeProvider = Callable[[], time]


@dataclass(frozen=True, slots=True)
class MissingPlannedReadingLogicalSlot:
    """生成規則上は存在するが、まだ作成されていない論理枠。"""

    business_date: date
    reading_session: ReadingSession
    day_offset: int


def planned_reading_logical_slots_for_date(
    business_date: date,
    reading_cycle: ReadingCycle,
    schedule: ScheduleSettings,
) -> tuple[MissingPlannedReadingLogicalSlot, ...]:
    """生成規則から指定業務日の論理枠を純粋に算出する。"""

    return tuple(
        MissingPlannedReadingLogicalSlot(business_date, reading_session, day_offset)
        for reading_session, day_offset in resolve_schedule_items(
            reading_cycle, business_date, schedule
        )
    )


def missing_planned_reading_logical_slots(
    from_business_date: date,
    through_business_date: date,
    reading_cycle: ReadingCycle,
    schedules: Mapping[date, ScheduleSettings],
    existing_keys: Collection[tuple[date, ReadingSession]],
) -> tuple[MissingPlannedReadingLogicalSlot, ...]:
    """同じ生成規則と既存論理キーから、未生成の予定枠を純粋に算出する。"""

    if type(from_business_date) is not date or type(through_business_date) is not date:
        raise ValueError("予定枠の期間は日付で指定してください。")
    if from_business_date > through_business_date:
        return ()

    present = set(existing_keys)
    missing: list[MissingPlannedReadingLogicalSlot] = []
    current = from_business_date
    while current <= through_business_date:
        schedule = schedules.get(current)
        if schedule is not None:
            for slot in planned_reading_logical_slots_for_date(current, reading_cycle, schedule):
                key = (slot.business_date, slot.reading_session)
                if key not in present:
                    missing.append(slot)
        current += timedelta(days=1)
    return tuple(missing)


class WorkPackageDownloadServiceError(DomainError):
    """work package download path で扱う業務エラーの基底例外。"""


class FutureBusinessDateError(WorkPackageDownloadServiceError):
    """future business_date を要求したときに送出する。"""

    def __init__(self, target_business_date: date, current_business_date: date) -> None:
        super().__init__(
            "Future business_date is not supported: "
            f"{target_business_date.isoformat()} > {current_business_date.isoformat()}"
        )
        self.target_business_date = target_business_date
        self.current_business_date = current_business_date


def _default_cutoff_time_provider() -> time:
    """auto-close の既定 cutoff 時刻を返す。"""

    return time(hour=7, minute=0)


class PlannedReadingGeneratorService:
    """target business_date までの planned reading を backfill 生成する service。"""

    def __init__(
        self,
        repository: PlannedReadingGenerationRepository,
        *,
        release_date_calculator: ReleaseDateCalculator,
        scheduled_timezone_provider: Callable[[], tzinfo] | None = None,
        link_reconciler: ReadingLinkReconciler | None = None,
    ) -> None:
        self._repository = repository
        self._release_date_calculator = release_date_calculator
        self._link_reconciler = link_reconciler
        self._scheduled_timezone_provider = scheduled_timezone_provider or (
            lambda: DEFAULT_APP_TIMEZONE
        )

    def ensure_generated_through(self, target_business_date: date) -> None:
        """生成開始日から対象業務日までを14日単位で照合し、不足枠をすべて生成する。"""

        definitions = [
            definition
            for definition in self._repository.list_planned_reading_generation_definitions()
            if definition.generation_start_date <= target_business_date
        ]
        if not definitions:
            return

        first_business_date = min(definition.generation_start_date for definition in definitions)
        scheduled_tzinfo = self._scheduled_timezone_provider()
        schedule_resolvers = {
            definition.measurement_definition_id: (
                self._repository.load_planned_reading_generation_schedule_resolver(
                    definition.measurement_definition_id, definition.reading_cycle
                )
            )
            for definition in definitions
        }
        linked_min_effective_dates = (
            self._link_reconciler.list_linked_definition_min_effective_dates()
            if self._link_reconciler is not None
            else {}
        )
        chunk_start = first_business_date
        total_generated = 0

        while chunk_start <= target_business_date:
            chunk_end = min(
                chunk_start + timedelta(days=MAX_BACKFILL_DAYS_PER_REQUEST - 1),
                target_business_date,
            )
            planned_reading_requests: list[PlannedReadingCreateRequest] = []
            existing_ids: list[str] = []
            for definition in definitions:
                definition_start = max(chunk_start, definition.generation_start_date)
                if definition_start > chunk_end:
                    continue
                existing_slots = self._repository.list_planned_reading_logical_slots(
                    definition.measurement_definition_id,
                    definition_start,
                    chunk_end,
                )
                linked_min_effective_date = linked_min_effective_dates.get(
                    definition.measurement_definition_id
                )
                existing_keys = {
                    (slot.business_date, slot.reading_session)
                    for slot in existing_slots
                    if slot.task_state is not PlannedReadingTaskState.SUPERSEDED
                }
                if linked_min_effective_date is not None:
                    existing_ids.extend(
                        slot.planned_reading_id
                        for slot in existing_slots
                        if slot.task_state is not PlannedReadingTaskState.SUPERSEDED
                        and slot.business_date >= linked_min_effective_date
                    )
                schedules: dict[date, ScheduleSettings] = {}
                current_business_date = definition_start
                while current_business_date <= chunk_end:
                    schedules[current_business_date] = schedule_resolvers[
                        definition.measurement_definition_id
                    ](current_business_date)
                    current_business_date += timedelta(days=1)
                for slot in missing_planned_reading_logical_slots(
                    definition_start,
                    chunk_end,
                    definition.reading_cycle,
                    schedules,
                    existing_keys,
                ):
                    scheduled_at = build_scheduled_at(
                        slot.business_date,
                        slot.reading_session.value,
                        day_offset=slot.day_offset,
                        tzinfo=scheduled_tzinfo,
                    )
                    meter_id = self._repository.get_meter_id_for_planned_reading(
                        definition.measurement_definition_id, scheduled_at
                    )
                    effective_business_date = slot.business_date + timedelta(days=slot.day_offset)
                    release_date = self._release_date_calculator.compute_release_date(
                        effective_business_date, slot.reading_session
                    )
                    planned_reading_requests.append(
                        PlannedReadingCreateRequest(
                            planned_reading_id=_build_planned_reading_id(
                                definition.measurement_definition_id,
                                slot.business_date,
                                slot.reading_session,
                            ),
                            measurement_definition_id=definition.measurement_definition_id,
                            meter_id=meter_id,
                            location_id=definition.location_id,
                            business_date=slot.business_date,
                            release_date=release_date,
                            reading_session=slot.reading_session,
                            scheduled_at=scheduled_at,
                            day_offset=slot.day_offset,
                        )
                    )
            if planned_reading_requests:
                generated = self._repository.create_planned_readings_if_missing(
                    planned_reading_requests
                )
                if generated != len(planned_reading_requests):
                    raise WorkPackageDownloadServiceError(
                        "予定枠の補完を完了できません: "
                        f"要求 {len(planned_reading_requests)} 件、生成 {generated} 件"
                    )
                total_generated += generated
            if self._link_reconciler is not None:
                new_ids: list[str] = []
                for request in planned_reading_requests:
                    linked_min_effective_date = linked_min_effective_dates.get(
                        request.measurement_definition_id
                    )
                    if (
                        linked_min_effective_date is not None
                        and request.business_date >= linked_min_effective_date
                    ):
                        new_ids.append(request.planned_reading_id)
                self._link_reconciler.reconcile(existing_ids + new_ids, new_ids=new_ids)
            chunk_start = chunk_end + timedelta(days=1)

        logger.info(
            "予定枠補完を完了しました: from=%s through=%s generated=%d",
            first_business_date.isoformat(),
            target_business_date.isoformat(),
            total_generated,
        )


class PlannedReadingLifecycleService:
    """download 前に planned reading の internal lifecycle を整える service。"""

    def __init__(
        self,
        repository: PlannedReadingLifecycleRepository,
        *,
        current_datetime_provider: CurrentDateTimeProvider | None = None,
        cutoff_time_provider: CutoffTimeProvider | None = None,
    ) -> None:
        self._repository = repository
        self._current_datetime_provider = (
            current_datetime_provider or build_current_datetime_provider()
        )
        self._cutoff_time_provider = cutoff_time_provider or _default_cutoff_time_provider

    def reconcile_before_download(self) -> int:
        """現在業務日時と締め時刻に基づき、期限を過ぎた open 枠を自動クローズする。"""

        current_datetime = self._current_datetime_provider()
        through_business_date = resolve_auto_close_through_business_date(
            current_datetime=current_datetime,
            cutoff_time=self._cutoff_time_provider(),
        )
        closed_count = self._repository.auto_close_open_planned_readings(
            through_business_date,
            closed_at=current_datetime,
            close_reason=PlannedReadingCloseReason.CUTOFF_ELAPSED,
        )
        if closed_count:
            logger.info(
                "Auto-closed %d planned reading(s) through %s",
                closed_count,
                through_business_date.isoformat(),
            )
        return closed_count


class WorkPackageDownloadService:
    """planned reading の生成と download response 組み立てをまとめる service。"""

    def __init__(
        self,
        planned_reading_generator: PlannedReadingGeneratorService,
        planned_reading_task_repository: PlannedReadingTaskQueryRepository,
        measurement_definition_repository: MeasurementDefinitionQueryRepository,
        meter_master_repository: MeterMasterQueryRepository,
        *,
        planned_reading_lifecycle_service: PlannedReadingLifecycleService | None = None,
        generation_look_ahead_days: int = 0,
        business_date_provider: BusinessDateProvider | None = None,
        transaction_factory: Callable[[], AbstractContextManager[object]],
    ) -> None:
        self._planned_reading_generator = planned_reading_generator
        self._planned_reading_task_repository = planned_reading_task_repository
        self._measurement_definition_repository = measurement_definition_repository
        self._meter_master_repository = meter_master_repository
        self._planned_reading_lifecycle_service = planned_reading_lifecycle_service
        self._generation_look_ahead_days = generation_look_ahead_days
        self._business_date_provider = business_date_provider or build_business_date_provider()
        self._transaction_factory = transaction_factory

    def download_today(self) -> WorkPackageResponse:
        """当日の work package を返す前に、必要な backfill 生成を済ませる。"""

        current_business_date = self._business_date_provider()
        return self._download_for_today(current_business_date=current_business_date)

    def download_for_business_date(self, target_business_date: date) -> WorkPackageResponse:
        """指定された business_date の work package を返す。"""

        current_business_date = self._business_date_provider()
        return self._download_for_business_date(
            target_business_date=target_business_date, current_business_date=current_business_date
        )

    def _download_for_today(self, *, current_business_date: date) -> WorkPackageResponse:
        """today path の共通処理。"""

        return self._download_for_business_date(
            target_business_date=current_business_date,
            current_business_date=current_business_date,
            generation_target_business_date=current_business_date
            + timedelta(days=self._generation_look_ahead_days),
            query_by_release_date=True,
        )

    def _download_for_business_date(
        self,
        *,
        target_business_date: date,
        current_business_date: date,
        generation_target_business_date: date | None = None,
        query_by_release_date: bool = False,
    ) -> WorkPackageResponse:
        """today と explicit business_date download の共通処理。"""

        if target_business_date > current_business_date:
            raise FutureBusinessDateError(target_business_date, current_business_date)

        if generation_target_business_date is None:
            generation_target_business_date = target_business_date
        with self._transaction_factory():
            self._planned_reading_generator.ensure_generated_through(
                generation_target_business_date
            )
            if self._planned_reading_lifecycle_service is not None:
                self._planned_reading_lifecycle_service.reconcile_before_download()
            task_query = self._planned_reading_task_repository
            if query_by_release_date:
                tasks = task_query.list_open_planned_reading_tasks_for_release_date(
                    target_business_date
                )
            else:
                tasks = task_query.list_open_planned_reading_tasks_for_business_date(
                    target_business_date
                )
            grouped_tasks = _group_tasks(tasks)

            task_count = (
                len(grouped_tasks.daily_tasks)
                + len(grouped_tasks.weekly_tasks)
                + len(grouped_tasks.monthly_tasks)
                + len(grouped_tasks.every_two_months_tasks)
            )
            meters = self._meter_master_repository.list_meter_master_data()
            measurement_definitions = (
                self._measurement_definition_repository.list_measurement_definition_data()
            )
            master_count = len(meters) + len(measurement_definitions)
            if task_count > TASK_COUNT_WARN_THRESHOLD:
                logger.warning(
                    "WorkPackage has high task count: %d (threshold: %d)",
                    task_count,
                    TASK_COUNT_WARN_THRESHOLD,
                )
            if master_count > MASTER_COUNT_WARN_THRESHOLD:
                logger.warning(
                    "WorkPackage has high master count: %d (threshold: %d)",
                    master_count,
                    MASTER_COUNT_WARN_THRESHOLD,
                )
            logger.info(
                "Delivering work package for %s: %d task(s)",
                target_business_date.isoformat(),
                task_count,
            )

            return WorkPackageResponse(
                meters=meters,
                measurement_definitions=measurement_definitions,
                work_package=grouped_tasks,
            )


def _resolve_auto_close_through_business_date(
    *,
    current_datetime: datetime,
    cutoff_time: time,
) -> date:
    """締め時刻と現在業務日時から auto-close の上限業務日を返す。"""

    current_business_date = current_datetime.date()
    cutoff_boundary = datetime.combine(
        current_business_date,
        cutoff_time,
        tzinfo=current_datetime.tzinfo,
    )
    closable_through_business_date = current_business_date - timedelta(days=1)
    if current_datetime < cutoff_boundary:
        closable_through_business_date = current_business_date - timedelta(days=2)
    return closable_through_business_date


def resolve_auto_close_through_business_date(
    *,
    current_datetime: datetime,
    cutoff_time: time,
) -> date:
    return _resolve_auto_close_through_business_date(
        current_datetime=current_datetime,
        cutoff_time=cutoff_time,
    )


def resolve_schedule_items(
    reading_cycle: ReadingCycle,
    business_date: date,
    schedule: ScheduleSettings,
) -> tuple[tuple[ReadingSession, int], ...]:
    """reading_cycle と business_date から生成すべき schedule item 群を返す。"""

    if isinstance(schedule, DailySchedule):
        return tuple((item.reading_session, item.day_offset) for item in schedule.reading_items)

    if isinstance(schedule, WeeklySchedule):
        if business_date.weekday() != schedule.weekday:
            return ()
        return ((schedule.reading_session, schedule.day_offset),)

    if isinstance(schedule, MonthlySchedule):
        if not _matches_monthly_selector(business_date, schedule):
            return ()
        return ((schedule.reading_session, schedule.day_offset),)

    if not _matches_month_parity(business_date, schedule.month_parity):
        return ()
    monthly_proxy = MonthlySchedule(
        selector_type=schedule.selector_type,
        day_of_month=schedule.day_of_month,
        nth=schedule.nth,
        nth_weekday=schedule.nth_weekday,
        edge=schedule.edge,
        reading_session=schedule.reading_session,
    )
    if not _matches_monthly_selector(business_date, monthly_proxy):
        return ()
    return ((schedule.reading_session, schedule.day_offset),)


def _matches_monthly_selector(business_date: date, schedule: MonthlySchedule) -> bool:
    """business_date が monthly selector に合致するかを判定する。"""

    if schedule.selector_type is MonthlyScheduleSelectorType.DAY_OF_MONTH:
        assert schedule.day_of_month is not None
        _, last_day = calendar.monthrange(business_date.year, business_date.month)
        target_day = min(schedule.day_of_month, last_day)
        return business_date.day == target_day

    if schedule.selector_type is MonthlyScheduleSelectorType.NTH_WEEKDAY:
        assert schedule.nth is not None and schedule.nth_weekday is not None
        if business_date.weekday() != schedule.nth_weekday:
            return False
        # n 番目の該当曜日か判定
        week_number = (business_date.day - 1) // 7 + 1
        return week_number == schedule.nth

    if schedule.selector_type is MonthlyScheduleSelectorType.MONTH_EDGE:
        assert schedule.edge is not None
        if schedule.edge == "first":
            return business_date.day == 1
        if schedule.edge == "last":
            _, last_day = calendar.monthrange(business_date.year, business_date.month)
            return business_date.day == last_day

    return False  # pragma: no cover


def _matches_month_parity(business_date: date, month_parity: MonthParity) -> bool:
    """business_date の月が指定の偶奇に合致するかを判定する。"""

    if month_parity is MonthParity.ODD:
        return business_date.month % 2 == 1
    return business_date.month % 2 == 0


def _build_planned_reading_id(
    measurement_definition_id: str,
    business_date: date,
    reading_session: ReadingSession,
) -> str:
    """planned reading の stable identifier を決定的に組み立てる。"""

    return (
        f"plan-{measurement_definition_id}-{business_date.isoformat()}-"
        f"{reading_session.value.replace(':', '')}"
    )


def _group_tasks(tasks: list[PlannedReadingTask]) -> WorkPackageTaskGroups:
    """reading_cycle に基づいて UI 用 group へ分類する。"""

    sorted_tasks = sorted(
        tasks,
        key=lambda task: (
            task.business_date,
            task.reading_session.value,
            task.location_id,
            task.measurement_definition_id,
        ),
    )
    return WorkPackageTaskGroups(
        daily_tasks=[task for task in sorted_tasks if task.reading_cycle in _DAILY_READING_CYCLES],
        weekly_tasks=[task for task in sorted_tasks if task.reading_cycle is ReadingCycle.WEEKLY],
        monthly_tasks=[task for task in sorted_tasks if task.reading_cycle is ReadingCycle.MONTHLY],
        every_two_months_tasks=[
            task for task in sorted_tasks if task.reading_cycle is ReadingCycle.EVERY_TWO_MONTHS
        ],
    )


_DAILY_READING_CYCLES = frozenset(
    {
        ReadingCycle.DAILY_1X,
        ReadingCycle.DAILY_2X,
        ReadingCycle.DAILY_3X,
    }
)


__all__ = [
    "BusinessDateProvider",
    "CutoffTimeProvider",
    "CurrentDateTimeProvider",
    "FutureBusinessDateError",
    "PlannedReadingGeneratorService",
    "PlannedReadingLifecycleService",
    "WorkPackageDownloadServiceError",
    "WorkPackageDownloadService",
]
