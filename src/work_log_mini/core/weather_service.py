from __future__ import annotations

import json
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from threading import Event, Lock
from typing import Protocol

from work_log_mini.core.content_hash import calculate_weather_comparison_hash, is_content_hash
from work_log_mini.core.contracts import ClientRecord, JournalRecord, StaffRecord
from work_log_mini.core.errors import WeatherFetchError, WorkLogError
from work_log_mini.core.jma_daily_parser import (
    JmaDailyPage,
    JmaDailyPageError,
    JmaWeatherValue,
    WeatherField,
    WeatherValueStatus,
    normalize_weather_value,
)
from work_log_mini.core.jma_station_url import JmaStationKind, JmaStationReference
from work_log_mini.core.weather_contracts import (
    JournalWeatherComparisonState,
    JournalWeatherContext,
    JournalWeatherFetchAttempt,
    JournalWeatherFetchedItem,
    JournalWeatherFetchPlan,
    JournalWeatherFetchResult,
    JournalWeatherFetchTarget,
    JournalWeatherItemComparison,
    JournalWeatherItemRecord,
    JournalWeatherItemReviewRecord,
    WeatherPageFetcher,
    WeatherStationRecord,
    WeatherStationRepository,
)

_UTC_FORMAT = "%Y-%m-%d %H:%M:%S"
_WEATHER_SUMMARY_FIELDS = frozenset({WeatherField.WEATHER_DAY, WeatherField.WEATHER_NIGHT})


def _weather_role(field: WeatherField) -> str:
    return "summary" if field in _WEATHER_SUMMARY_FIELDS else "measurement"


@dataclass(frozen=True, slots=True)
class _WeatherPageCacheEntry:
    cached_at: float
    page: JmaDailyPage | None
    error: str | None
    reason_code: str | None


type _WeatherPageKey = tuple[str, str, str, int, int]
type _WeatherPageResult = tuple[JmaDailyPage | None, str | None, str | None]


class WeatherJournalRepository(Protocol):
    def transaction(self) -> AbstractContextManager[None]: ...

    def get_journal_by_id(self, journal_id: str) -> JournalRecord | None: ...

    def list_journal_weather_items(self, journal_id: str) -> list[JournalWeatherItemRecord]: ...

    def list_journal_weather_hidden_items(self, journal_id: str) -> frozenset[WeatherField]: ...

    def set_fetched_weather_item(
        self, journal_id: str, item: JournalWeatherFetchedItem, value_json: str, digest: str
    ) -> None: ...

    def list_weather_fetch_attempts(self, journal_id: str) -> list[JournalWeatherFetchAttempt]: ...

    def set_weather_fetch_attempt(
        self, journal_id: str, attempt: JournalWeatherFetchAttempt
    ) -> None: ...

    def clear_weather_fetch_attempt(self, journal_id: str, role: str) -> None: ...

    def get_latest_journal_weather_item_review(
        self, journal_id: str, item_id: WeatherField
    ) -> JournalWeatherItemReviewRecord | None: ...

    def create_journal_weather_item_review(
        self,
        journal_id: str,
        item_id: WeatherField,
        *,
        selection: str,
        comparison_state: str,
        reviewed_snapshot_hash: str,
        reviewed_latest_hash: str,
        staff_id: str,
        staff_name: str,
        reviewed_at: str,
    ) -> None: ...


class WeatherJournalServiceMixin[RepositoryT: WeatherJournalRepository](ABC):
    _journals: RepositoryT
    _weather_fetcher: WeatherPageFetcher | None
    _clock: Callable[[], datetime]
    _weather_settings_generation: int
    _weather_monotonic_clock: Callable[[], float]
    _weather_page_cache: dict[tuple[str, str, str, int, int], _WeatherPageCacheEntry]
    _weather_page_cache_lock: Lock

    @abstractmethod
    def _require_active_client(self, client_id: str) -> ClientRecord: ...

    @abstractmethod
    def _require_active_staff(self, staff_id: str) -> StaffRecord: ...

    @abstractmethod
    def _require_existing_client(self, client_id: str) -> ClientRecord: ...

    @abstractmethod
    def _require_weather_repository(self) -> WeatherStationRepository: ...

    @abstractmethod
    def weather_available_at(self, business_date: date) -> datetime: ...

    def get_journal_weather_items(self, journal_id: str) -> list[JournalWeatherItemRecord]:
        if self._journals.get_journal_by_id(journal_id) is None:
            raise WorkLogError("日誌が見つかりません。")
        return self._journals.list_journal_weather_items(journal_id)

    def get_journal_weather_hidden_items(self, journal_id: str) -> frozenset[WeatherField]:
        if self._journals.get_journal_by_id(journal_id) is None:
            raise WorkLogError("日誌が見つかりません。")
        return self._journals.list_journal_weather_hidden_items(journal_id)

    def get_journal_weather_fetch_attempts(
        self, journal_id: str
    ) -> list[JournalWeatherFetchAttempt]:
        if self._journals.get_journal_by_id(journal_id) is None:
            raise WorkLogError("日誌が見つかりません。")
        return self._journals.list_weather_fetch_attempts(journal_id)

    def get_journal_weather_context(self, journal_id: str) -> JournalWeatherContext:
        journal = self._journals.get_journal_by_id(journal_id)
        if journal is None:
            raise WorkLogError("日誌が見つかりません。")
        self._require_existing_client(journal.client_id)
        repository = self._require_weather_repository()
        assignment = repository.get_client_weather_stations(journal.client_id)
        summary = (
            repository.get_weather_station(assignment.summary_station_id)
            if assignment.summary_station_id is not None
            else None
        )
        measurement = (
            repository.get_weather_station(assignment.measurement_station_id)
            if assignment.measurement_station_id is not None
            else None
        )
        if (assignment.summary_station_id is not None and summary is None) or (
            assignment.measurement_station_id is not None and measurement is None
        ):
            raise WorkLogError("割り当てられた天気の観測地点が見つかりません。")
        available_at = self.weather_available_at(journal.business_date)
        now = self._clock()
        remaining = available_at - now
        microseconds = (
            remaining.days * 86_400_000_000 + remaining.seconds * 1_000_000 + remaining.microseconds
        )
        return JournalWeatherContext(
            available_at,
            now >= available_at,
            max(0, (microseconds + 999) // 1000),
            summary,
            measurement,
            tuple(self._journals.list_weather_fetch_attempts(journal_id)),
        )

    def prepare_journal_weather_fetch(
        self,
        journal_id: str,
        fields: tuple[WeatherField, ...] | None = None,
        *,
        include_manual_references: bool = False,
    ) -> JournalWeatherFetchPlan:
        journal = self._journals.get_journal_by_id(journal_id)
        if journal is None:
            raise WorkLogError("日誌が見つかりません。")
        self._require_active_client(journal.client_id)
        available_at = self.weather_available_at(journal.business_date)
        if self._clock() < available_at:
            raise WorkLogError("天気の取得可能時刻前です。")
        if fields is not None and (
            len(set(fields)) != len(fields)
            or any(type(field) is not WeatherField for field in fields)
        ):
            raise WorkLogError("天気の取得対象が不正です。")
        hidden = self._journals.list_journal_weather_hidden_items(journal_id)
        if fields is not None and any(field in hidden for field in fields):
            raise WorkLogError("この日誌で表示しない天気の項目は取得できません。")
        repository = self._require_weather_repository()
        assignment = repository.get_client_weather_stations(journal.client_id)
        previous = {
            item.item_id: item for item in self._journals.list_journal_weather_items(journal_id)
        }
        selected = tuple(
            field
            for field in WeatherField
            if (fields is None or field in fields) and field not in hidden
        )
        grouped: dict[str, list[WeatherField]] = {}
        for field in selected:
            if (
                fields is None
                and field in previous
                and (previous[field].source == "fetched" or not include_manual_references)
            ):
                continue
            station_id = (
                assignment.summary_station_id
                if field in _WEATHER_SUMMARY_FIELDS
                else assignment.measurement_station_id
            )
            if station_id is not None:
                grouped.setdefault(station_id, []).append(field)
        targets: list[JournalWeatherFetchTarget] = []
        for station_id, selected_fields in grouped.items():
            station = repository.get_weather_station(station_id)
            if station is None:
                raise WorkLogError("割り当てられた天気の観測地点が見つかりません。")
            targets.append(
                JournalWeatherFetchTarget(
                    station,
                    tuple(selected_fields),
                    tuple(previous[field] for field in selected_fields if field in previous),
                )
            )
        return JournalWeatherFetchPlan(
            journal_id,
            journal.business_date,
            available_at,
            self._weather_settings_generation,
            tuple(targets),
            fields is not None,
            False,
            include_manual_references,
        )

    def prepare_journal_weather_comparison(self, journal_id: str) -> JournalWeatherFetchPlan:
        journal = self._journals.get_journal_by_id(journal_id)
        if journal is None:
            raise WorkLogError("日誌が見つかりません。")
        self._require_existing_client(journal.client_id)
        available_at = self.weather_available_at(journal.business_date)
        if self._clock() < available_at:
            return JournalWeatherFetchPlan(
                journal_id,
                journal.business_date,
                available_at,
                self._weather_settings_generation,
                (),
                False,
                True,
                comparison_deferred=True,
            )

        grouped: dict[
            tuple[str, str, str],
            tuple[WeatherStationRecord, list[JournalWeatherItemRecord]],
        ] = {}
        hidden = self._journals.list_journal_weather_hidden_items(journal_id)
        for item in self._journals.list_journal_weather_items(journal_id):
            if item.source != "fetched" or item.item_id in hidden:
                continue
            if (
                item.station_id is None
                or item.station_kind is None
                or item.prec_no is None
                or item.block_no is None
                or item.jma_station_name is None
                or item.observed_date != journal.business_date.isoformat()
                or item.comparison_hash is None
            ):
                raise WorkLogError("取得した天気の地点情報または比較用ハッシュが不正です。")
            try:
                kind = JmaStationKind(item.station_kind)
            except ValueError as error:
                raise WorkLogError("取得した天気の地点種別が不正です。") from error
            key = (kind.value, item.prec_no, item.block_no)
            if key not in grouped:
                reference = JmaStationReference(kind, item.prec_no, item.block_no)
                station_repository = self._require_weather_repository()
                station = station_repository.get_weather_station(item.station_id)
                if station is None or station.reference != reference:
                    raise WorkLogError("取得した天気の観測地点が見つからないか識別情報が不正です。")
                grouped[key] = (station, [])
            station, snapshots = grouped[key]
            grouped[key] = (station, [*snapshots, item])

        targets = tuple(
            JournalWeatherFetchTarget(
                station,
                tuple(field for field in WeatherField if any(i.item_id is field for i in items)),
                tuple(items),
            )
            for station, items in grouped.values()
        )
        return JournalWeatherFetchPlan(
            journal_id,
            journal.business_date,
            available_at,
            self._weather_settings_generation,
            targets,
            False,
            True,
        )

    def fetch_journal_weather(
        self,
        plan: JournalWeatherFetchPlan,
        *,
        cancel_event: Event | None = None,
        force_refresh: bool = True,
    ) -> tuple[JournalWeatherFetchResult, ...]:
        return self._fetch_journal_weather(plan, cancel_event, force_refresh, None)

    def fetch_journal_weather_comparisons(
        self,
        plans: Sequence[JournalWeatherFetchPlan],
        *,
        cancel_event: Event | None = None,
    ) -> tuple[tuple[JournalWeatherFetchResult, ...] | None, ...]:
        cache: dict[_WeatherPageKey, _WeatherPageResult] = {}
        results: list[tuple[JournalWeatherFetchResult, ...] | None] = []
        for plan in plans:
            if not plan.compare_existing:
                raise WorkLogError("天気の比較計画が不正です。")
            if cancel_event is not None and cancel_event.is_set():
                raise WorkLogError("天気の取得を取り消しました。")
            if plan.comparison_deferred or self._clock() < plan.available_at:
                results.append(None)
                continue
            if not plan.targets:
                results.append(())
                continue
            results.append(self._fetch_journal_weather(plan, cancel_event, False, cache))
        return tuple(results)

    def _fetch_journal_weather(
        self,
        plan: JournalWeatherFetchPlan,
        cancel_event: Event | None,
        force_refresh: bool,
        confirmation_cache: dict[_WeatherPageKey, _WeatherPageResult] | None,
    ) -> tuple[JournalWeatherFetchResult, ...]:
        if self._weather_fetcher is None:
            raise WorkLogError("気象庁の日別値取得機能が設定されていません。")
        if self._clock() < plan.available_at:
            raise WorkLogError("天気の取得可能時刻前です。")
        results: list[JournalWeatherFetchResult] = []
        for target in plan.targets:
            if self._weather_settings_generation != plan.settings_generation:
                raise WorkLogError("天気の取得可能時刻が変更されました。")
            if self._clock() < plan.available_at:
                raise WorkLogError("天気の取得可能時刻前です。")
            if cancel_event is not None and cancel_event.is_set():
                raise WorkLogError("天気の取得を取り消しました。")
            attempted_at = self._clock().astimezone(UTC).strftime(_UTC_FORMAT)
            try:
                reference = target.station.reference
                key = (
                    reference.station_kind.value,
                    reference.prec_no,
                    reference.block_no,
                    plan.business_date.year,
                    plan.business_date.month,
                )
                cached = None if confirmation_cache is None else confirmation_cache.get(key)
                if cached is None:
                    cached = self._fetch_weather_page(
                        target,
                        plan,
                        cancel_event=cancel_event,
                        force_refresh=force_refresh,
                    )
                    if confirmation_cache is not None:
                        confirmation_cache[key] = cached
                page, cached_error, cached_reason = cached
                if page is None:
                    if cached_error is None or cached_reason is None:
                        raise WorkLogError("天気の取得結果がありません。")
                    results.append(
                        JournalWeatherFetchResult(
                            target, None, cached_error, cached_reason, attempted_at
                        )
                    )
                    continue
                if (
                    (
                        not plan.compare_existing
                        and page.station_name != target.station.jma_station_name
                    )
                    or page.station_kind != target.station.reference.station_kind
                    or (page.year, page.month)
                    != (plan.business_date.year, plan.business_date.month)
                    or not target.station.observed_fields.issubset(page.observed_fields)
                ):
                    raise JmaDailyPageError("取得したページの地点・年月・観測項目が一致しません。")
                results.append(JournalWeatherFetchResult(target, page, None, None, attempted_at))
            except WeatherFetchError as error:
                if cancel_event is not None and cancel_event.is_set():
                    raise WorkLogError("天気の取得を取り消しました。") from error
                if isinstance(error, JmaDailyPageError):
                    self._remember_weather_page_error(target, plan, error)
                results.append(
                    JournalWeatherFetchResult(
                        target,
                        None,
                        str(error),
                        "page_invalid" if isinstance(error, JmaDailyPageError) else "fetch_failed",
                        attempted_at,
                    )
                )
        if cancel_event is not None and cancel_event.is_set():
            raise WorkLogError("天気の取得を取り消しました。")
        return tuple(results)

    def _remember_weather_page_error(
        self,
        target: JournalWeatherFetchTarget,
        plan: JournalWeatherFetchPlan,
        error: JmaDailyPageError,
    ) -> None:
        reference = target.station.reference
        key = (
            reference.station_kind.value,
            reference.prec_no,
            reference.block_no,
            plan.business_date.year,
            plan.business_date.month,
        )
        with self._weather_page_cache_lock:
            self._weather_page_cache[key] = _WeatherPageCacheEntry(
                self._weather_monotonic_clock(), None, str(error), "page_invalid"
            )

    def _fetch_weather_page(
        self,
        target: JournalWeatherFetchTarget,
        plan: JournalWeatherFetchPlan,
        *,
        cancel_event: Event | None,
        force_refresh: bool,
    ) -> tuple[JmaDailyPage | None, str | None, str | None]:
        reference = target.station.reference
        key = (
            reference.station_kind.value,
            reference.prec_no,
            reference.block_no,
            plan.business_date.year,
            plan.business_date.month,
        )
        with self._weather_page_cache_lock:
            now = self._weather_monotonic_clock()
            cached = self._weather_page_cache.get(key)
            if not force_refresh and cached is not None:
                ttl = 60 if cached.error is not None else 600
                if now - cached.cached_at < ttl:
                    return cached.page, cached.error, cached.reason_code
            if cancel_event is not None and cancel_event.is_set():
                raise WorkLogError("天気の取得を取り消しました。")
            if self._weather_fetcher is None:
                raise WorkLogError("気象庁の日別値取得機能が設定されていません。")
            try:
                page = self._weather_fetcher.fetch_daily_page(
                    reference,
                    plan.business_date.year,
                    plan.business_date.month,
                    expected_station_name=(
                        None if plan.compare_existing else target.station.jma_station_name
                    ),
                    expected_observed_fields=tuple(
                        field for field in target.fields if field in target.station.observed_fields
                    ),
                    cancel_event=cancel_event,
                )
            except WeatherFetchError as error:
                if cancel_event is not None and cancel_event.is_set():
                    raise WorkLogError("天気の取得を取り消しました。") from error
                reason_code = (
                    "page_invalid" if isinstance(error, JmaDailyPageError) else "fetch_failed"
                )
                self._weather_page_cache[key] = _WeatherPageCacheEntry(
                    self._weather_monotonic_clock(), None, str(error), reason_code
                )
                return None, str(error), reason_code
            self._weather_page_cache[key] = _WeatherPageCacheEntry(
                self._weather_monotonic_clock(), page, None, None
            )
            return page, None, None

    def complete_journal_weather_comparison(
        self,
        plan: JournalWeatherFetchPlan,
        results: tuple[JournalWeatherFetchResult, ...],
    ) -> tuple[JournalWeatherItemComparison, ...]:
        journal = self._journals.get_journal_by_id(plan.journal_id)
        if journal is None or journal.business_date != plan.business_date:
            raise WorkLogError("対象の日誌が変更されています。")
        if self._weather_settings_generation != plan.settings_generation:
            raise WorkLogError("天気の取得可能時刻が変更されました。")
        if self._clock() < self.weather_available_at(journal.business_date):
            raise WorkLogError("天気の取得可能時刻前です。")
        if (
            not plan.compare_existing
            or plan.comparison_deferred
            or tuple(result.target for result in results) != plan.targets
        ):
            raise WorkLogError("天気の比較結果が要求と一致しません。")

        current = {
            item.item_id: item
            for item in self._journals.list_journal_weather_items(plan.journal_id)
        }
        comparisons: list[JournalWeatherItemComparison] = []
        for result in results:
            if result.page is None:
                for snapshot in result.target.previous_items:
                    self._require_comparison_snapshot(current, snapshot)
                    comparisons.append(
                        JournalWeatherItemComparison(
                            snapshot,
                            JournalWeatherComparisonState.RETRIEVAL_FAILED,
                            None,
                            None,
                            None,
                            None,
                            result.error or "天気を再取得できませんでした。",
                            False,
                        )
                    )
                continue
            day = result.page.day_result(plan.business_date.day)
            if day.record is None:
                for snapshot in result.target.previous_items:
                    self._require_comparison_snapshot(current, snapshot)
                    comparisons.append(
                        JournalWeatherItemComparison(
                            snapshot,
                            JournalWeatherComparisonState.RETRIEVAL_FAILED,
                            None,
                            None,
                            None,
                            None,
                            "対象日未掲載",
                            False,
                        )
                    )
                continue
            for snapshot in result.target.previous_items:
                self._require_comparison_snapshot(current, snapshot)
                value = (
                    day.record.values.get(snapshot.item_id)
                    if snapshot.item_id in result.page.observed_fields
                    else JmaWeatherValue(WeatherValueStatus.NOT_OBSERVED, None, None, "")
                )
                if value is None:
                    comparisons.append(
                        JournalWeatherItemComparison(
                            snapshot,
                            JournalWeatherComparisonState.RETRIEVAL_FAILED,
                            None,
                            None,
                            None,
                            None,
                            "取得ページに対象項目がありません。",
                            False,
                        )
                    )
                    continue
                value_json = json.dumps(
                    {
                        "status": value.status.value,
                        "value": value.value,
                        "quality": None if value.quality is None else value.quality.value,
                        "raw": value.raw,
                    },
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                )
                reference = result.target.station.reference
                latest_hash = calculate_weather_comparison_hash(
                    reference.station_kind.value,
                    reference.prec_no,
                    reference.block_no,
                    snapshot.item_id.value,
                    json.loads(value_json),
                )
                latest_item = JournalWeatherFetchedItem(
                    snapshot.item_id,
                    value,
                    result.target.station,
                    journal.business_date,
                    result.attempted_at,
                    snapshot,
                    True,
                    True,
                )
                review = self._journals.get_latest_journal_weather_item_review(
                    plan.journal_id, snapshot.item_id
                )
                state = (
                    JournalWeatherComparisonState.MATCH
                    if snapshot.comparison_hash == latest_hash
                    else JournalWeatherComparisonState.CHANGED
                )
                confirmed = bool(
                    state is JournalWeatherComparisonState.CHANGED
                    and review is not None
                    and review.selection == "kept"
                    and review.reviewed_snapshot_hash == snapshot.comparison_hash
                    and review.reviewed_latest_hash == latest_hash
                )
                comparisons.append(
                    JournalWeatherItemComparison(
                        snapshot,
                        state,
                        latest_item,
                        value_json,
                        latest_hash,
                        None,
                        None,
                        confirmed,
                    )
                )
        return tuple(comparisons)

    @staticmethod
    def _require_comparison_snapshot(
        current: Mapping[WeatherField, JournalWeatherItemRecord],
        snapshot: JournalWeatherItemRecord,
    ) -> None:
        if current.get(snapshot.item_id) != snapshot:
            raise WorkLogError("比較中に天気の写しが変更されました。")

    def keep_journal_weather_item(
        self,
        journal_id: str,
        comparison: JournalWeatherItemComparison,
        staff_id: str,
    ) -> None:
        journal = self._journals.get_journal_by_id(journal_id)
        if journal is None:
            raise WorkLogError("日誌が見つかりません。")
        self._require_active_client(journal.client_id)
        staff = self._require_active_staff(staff_id)
        current = next(
            (
                item
                for item in self._journals.list_journal_weather_items(journal_id)
                if item.item_id is comparison.item.item_id
            ),
            None,
        )
        latest_item = comparison.latest_item
        if (
            current is None
            or current != comparison.item
            or current.source != "fetched"
            or comparison.state is not JournalWeatherComparisonState.CHANGED
            or latest_item is None
            or latest_item.item_id is not current.item_id
            or latest_item.business_date != journal.business_date
            or latest_item.previous_item != current
            or not latest_item.from_comparison
            or comparison.latest_comparison_hash is None
            or not is_content_hash(comparison.latest_comparison_hash)
            or current.comparison_hash is None
        ):
            raise WorkLogError("差分のある取得天気だけ現状維持を確認できます。再確認してください。")
        latest_value = {
            "status": latest_item.value.status.value,
            "value": latest_item.value.value,
            "quality": (
                None if latest_item.value.quality is None else latest_item.value.quality.value
            ),
            "raw": latest_item.value.raw,
        }
        expected_hash = calculate_weather_comparison_hash(
            latest_item.station.reference.station_kind.value,
            latest_item.station.reference.prec_no,
            latest_item.station.reference.block_no,
            latest_item.item_id.value,
            latest_value,
        )
        if expected_hash != comparison.latest_comparison_hash:
            raise WorkLogError("天気の最新値または比較用ハッシュが不正です。再確認してください。")
        reviewed_at = self._clock().astimezone(UTC).strftime(_UTC_FORMAT)
        with self._journals.transaction():
            self._journals.create_journal_weather_item_review(
                journal_id,
                current.item_id,
                selection="kept",
                comparison_state=JournalWeatherComparisonState.CHANGED.value,
                reviewed_snapshot_hash=current.comparison_hash,
                reviewed_latest_hash=comparison.latest_comparison_hash,
                staff_id=staff.staff_id,
                staff_name=staff.display_name,
                reviewed_at=reviewed_at,
            )

    def stage_journal_weather(
        self, plan: JournalWeatherFetchPlan, results: tuple[JournalWeatherFetchResult, ...]
    ) -> tuple[JournalWeatherFetchedItem, ...]:
        journal = self._journals.get_journal_by_id(plan.journal_id)
        if journal is None or journal.business_date != plan.business_date:
            raise WorkLogError("対象の日誌が変更されています。")
        self._require_active_client(journal.client_id)
        if self._weather_settings_generation != plan.settings_generation:
            raise WorkLogError("天気の取得可能時刻が変更されました。")
        if self._clock() < self.weather_available_at(journal.business_date):
            raise WorkLogError("天気の取得可能時刻前です。")
        if tuple(result.target for result in results) != plan.targets:
            raise WorkLogError("天気の取得結果が要求と一致しません。")
        current_plan = self.prepare_journal_weather_fetch(
            plan.journal_id,
            tuple(field for target in plan.targets for field in target.fields)
            if plan.allow_replacement
            else None,
            include_manual_references=plan.include_manual_references,
        )
        if current_plan.targets != plan.targets:
            raise WorkLogError("取得中に天気の地点または日誌が変更されました。")
        staged: list[JournalWeatherFetchedItem] = []
        attempts: list[JournalWeatherFetchAttempt] = []
        for result in results:
            if (
                result.page is None
                and (not result.error or result.reason_code not in {"page_invalid", "fetch_failed"})
            ) or (
                result.page is not None
                and (result.error is not None or result.reason_code is not None)
            ):
                raise WorkLogError("天気の取得結果が不正です。")
            previous = {item.item_id: item for item in result.target.previous_items}
            day = None if result.page is None else result.page.day_result(plan.business_date.day)
            if day is None or day.record is None:
                reason = result.reason_code if day is None else "pending_unpublished"
                if reason is None:
                    raise WorkLogError("天気の取得失敗の理由がありません。")
                for role in {
                    _weather_role(field) for field in result.target.fields if field not in previous
                }:
                    attempts.append(
                        JournalWeatherFetchAttempt(
                            role,
                            "failed" if day is None else "pending_unpublished",
                            reason,
                            result.attempted_at,
                        )
                    )
                continue
            for field in result.target.fields:
                value = (
                    day.record.values[field]
                    if field in result.target.station.observed_fields
                    else JmaWeatherValue(WeatherValueStatus.NOT_OBSERVED, None, None, "")
                )
                staged.append(
                    JournalWeatherFetchedItem(
                        field,
                        value,
                        result.target.station,
                        plan.business_date,
                        result.attempted_at,
                        previous.get(field),
                        plan.allow_replacement,
                    )
                )
        if attempts:
            with self._journals.transaction():
                for attempt in attempts:
                    self._journals.set_weather_fetch_attempt(plan.journal_id, attempt)
        return tuple(staged)

    def _save_fetched_weather(
        self,
        journal: JournalRecord,
        items: Sequence[JournalWeatherFetchedItem],
        manual_inputs: Mapping[WeatherField, str | None] | None,
    ) -> None:
        if self._clock() < self.weather_available_at(journal.business_date):
            raise WorkLogError("天気の取得可能時刻前です。")
        repository = self._require_weather_repository()
        assignment = repository.get_client_weather_stations(journal.client_id)
        previous = {
            item.item_id: item
            for item in self._journals.list_journal_weather_items(journal.journal_id)
        }
        hidden = self._journals.list_journal_weather_hidden_items(journal.journal_id)
        seen: set[WeatherField] = set()
        for item in items:
            field = item.item_id
            if (
                type(field) is not WeatherField
                or field in seen
                or field in hidden
                or (manual_inputs is not None and field in manual_inputs)
                or item.business_date != journal.business_date
                or previous.get(field) != item.previous_item
                or (item.previous_item is not None and not item.allow_replacement)
            ):
                raise WorkLogError("天気の取得結果または保存前の状態が不正です。")
            seen.add(field)
            station_id = (
                assignment.summary_station_id
                if field in _WEATHER_SUMMARY_FIELDS
                else assignment.measurement_station_id
            )
            station = repository.get_weather_station(item.station.station_id)
            if item.from_comparison:
                valid_station = (
                    item.previous_item is not None
                    and item.previous_item.source == "fetched"
                    and station is not None
                    and station.reference == item.station.reference
                    and item.previous_item.station_id == item.station.station_id
                )
            else:
                valid_station = (
                    station is not None
                    and station_id == item.station.station_id
                    and station == item.station
                )
            if not valid_station or station is None:
                raise WorkLogError("天気の取得後に観測地点の設定が変更されました。")
            if (
                field in _WEATHER_SUMMARY_FIELDS
                and item.station.reference.station_kind is not JmaStationKind.OBSERVATORY
            ):
                raise WorkLogError("天気概況には官署の観測地点が必要です。")
            try:
                retrieved_at = datetime.strptime(item.retrieved_at, _UTC_FORMAT)
                if retrieved_at.strftime(_UTC_FORMAT) != item.retrieved_at:
                    raise ValueError
            except ValueError as error:
                raise WorkLogError("天気の取得日時が不正です。") from error
            expected = (
                normalize_weather_value(item.value.raw, field)
                if field in item.station.observed_fields
                else JmaWeatherValue(WeatherValueStatus.NOT_OBSERVED, None, None, "")
            )
            if item.value != expected:
                raise WorkLogError("天気の取得値が不正です。")
            value = {
                "status": item.value.status.value,
                "value": item.value.value,
                "quality": None if item.value.quality is None else item.value.quality.value,
                "raw": item.value.raw,
            }
            value_json = json.dumps(
                value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
            )
            reference = item.station.reference
            digest = calculate_weather_comparison_hash(
                reference.station_kind.value,
                reference.prec_no,
                reference.block_no,
                field.value,
                value,
            )
            self._journals.set_fetched_weather_item(journal.journal_id, item, value_json, digest)
            self._journals.clear_weather_fetch_attempt(journal.journal_id, _weather_role(field))
