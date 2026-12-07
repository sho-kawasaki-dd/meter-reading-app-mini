from __future__ import annotations

import json
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from datetime import UTC, date, datetime
from threading import Event
from typing import Protocol

from work_log_mini.core.content_hash import calculate_weather_comparison_hash
from work_log_mini.core.contracts import ClientRecord, JournalRecord
from work_log_mini.core.errors import WeatherFetchError, WorkLogError
from work_log_mini.core.jma_daily_parser import (
    JmaDailyPageError,
    JmaWeatherValue,
    WeatherField,
    WeatherValueStatus,
    normalize_weather_value,
)
from work_log_mini.core.jma_station_url import JmaStationKind
from work_log_mini.core.weather_contracts import (
    JournalWeatherContext,
    JournalWeatherFetchAttempt,
    JournalWeatherFetchedItem,
    JournalWeatherFetchPlan,
    JournalWeatherFetchResult,
    JournalWeatherFetchTarget,
    JournalWeatherItemRecord,
    WeatherPageFetcher,
    WeatherStationRepository,
)

_UTC_FORMAT = "%Y-%m-%d %H:%M:%S"
_WEATHER_SUMMARY_FIELDS = frozenset({WeatherField.WEATHER_DAY, WeatherField.WEATHER_NIGHT})


def _weather_role(field: WeatherField) -> str:
    return "summary" if field in _WEATHER_SUMMARY_FIELDS else "measurement"


class WeatherJournalRepository(Protocol):
    def transaction(self) -> AbstractContextManager[None]: ...

    def get_journal_by_id(self, journal_id: str) -> JournalRecord | None: ...

    def list_journal_weather_items(self, journal_id: str) -> list[JournalWeatherItemRecord]: ...

    def set_fetched_weather_item(
        self, journal_id: str, item: JournalWeatherFetchedItem, value_json: str, digest: str
    ) -> None: ...

    def list_weather_fetch_attempts(self, journal_id: str) -> list[JournalWeatherFetchAttempt]: ...

    def set_weather_fetch_attempt(
        self, journal_id: str, attempt: JournalWeatherFetchAttempt
    ) -> None: ...

    def clear_weather_fetch_attempt(self, journal_id: str, role: str) -> None: ...


class WeatherJournalServiceMixin[RepositoryT: WeatherJournalRepository](ABC):
    _journals: RepositoryT
    _weather_fetcher: WeatherPageFetcher | None
    _clock: Callable[[], datetime]
    _weather_settings_generation: int

    @abstractmethod
    def _require_active_client(self, client_id: str) -> ClientRecord: ...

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
        self, journal_id: str, fields: tuple[WeatherField, ...] | None = None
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
        repository = self._require_weather_repository()
        assignment = repository.get_client_weather_stations(journal.client_id)
        previous = {
            item.item_id: item for item in self._journals.list_journal_weather_items(journal_id)
        }
        selected = tuple(field for field in WeatherField if fields is None or field in fields)
        grouped: dict[str, list[WeatherField]] = {}
        for field in selected:
            if fields is None and field in previous:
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
        )

    def fetch_journal_weather(
        self, plan: JournalWeatherFetchPlan, *, cancel_event: Event | None = None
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
                page = self._weather_fetcher.fetch_daily_page(
                    target.station.reference,
                    plan.business_date.year,
                    plan.business_date.month,
                    expected_station_name=target.station.jma_station_name,
                    expected_observed_fields=tuple(target.station.observed_fields),
                    cancel_event=cancel_event,
                )
                if (
                    page.station_name != target.station.jma_station_name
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
        seen: set[WeatherField] = set()
        for item in items:
            field = item.item_id
            if (
                type(field) is not WeatherField
                or field in seen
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
            if station is None or station_id != item.station.station_id or station != item.station:
                raise WorkLogError("天気の取得後に観測地点の設定が変更されました。")
            if (
                field in _WEATHER_SUMMARY_FIELDS
                and station.reference.station_kind is not JmaStationKind.OBSERVATORY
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
                if field in station.observed_fields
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
            reference = station.reference
            digest = calculate_weather_comparison_hash(
                reference.station_kind.value,
                reference.prec_no,
                reference.block_no,
                field.value,
                value,
            )
            self._journals.set_fetched_weather_item(journal.journal_id, item, value_json, digest)
            self._journals.clear_weather_fetch_attempt(journal.journal_id, _weather_role(field))
