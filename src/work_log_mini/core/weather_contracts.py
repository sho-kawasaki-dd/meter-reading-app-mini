from __future__ import annotations

from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from threading import Event
from typing import Protocol

from work_log_mini.core.jma_daily_parser import JmaDailyPage, JmaWeatherValue, WeatherField
from work_log_mini.core.jma_station_url import JmaStationReference


@dataclass(frozen=True, slots=True)
class JournalWeatherItemRecord:
    item_id: WeatherField
    source: str
    value_json: str
    station_id: str | None
    jma_station_name: str | None
    station_kind: str | None = None
    prec_no: str | None = None
    block_no: str | None = None
    observed_date: str | None = None
    retrieved_at: str | None = None
    comparison_hash: str | None = None


class JournalWeatherComparisonState(StrEnum):
    MATCH = "match"
    CHANGED = "changed"
    RETRIEVAL_FAILED = "retrieval_failed"


@dataclass(frozen=True, slots=True)
class JournalWeatherItemReviewInput:
    item_id: WeatherField
    selection: str
    comparison_state: str
    reviewed_snapshot_hash: str
    reviewed_latest_hash: str


@dataclass(frozen=True, slots=True)
class JournalWeatherItemReviewRecord:
    review_number: int
    selection: str
    comparison_state: str
    reviewed_snapshot_hash: str
    reviewed_latest_hash: str
    staff_id: str
    staff_name: str
    reviewed_at: str


@dataclass(frozen=True, slots=True)
class JournalWeatherItemComparison:
    item: JournalWeatherItemRecord
    state: JournalWeatherComparisonState
    latest_item: JournalWeatherFetchedItem | None
    latest_value_json: str | None
    latest_comparison_hash: str | None
    detail: str | None
    error: str | None
    confirmed: bool


@dataclass(frozen=True, slots=True)
class WeatherStationRecord:
    station_id: str
    reference: JmaStationReference
    jma_station_name: str
    display_name: str
    observed_fields: frozenset[WeatherField]
    confirmed_at: str
    is_active: bool


@dataclass(frozen=True, slots=True)
class WeatherStationConfirmation:
    reference: JmaStationReference
    station_name: str
    year: int
    month: int
    observed_fields: frozenset[WeatherField]
    all_blank_fields: frozenset[WeatherField]


@dataclass(frozen=True, slots=True)
class WeatherStationFetchRequest:
    reference: JmaStationReference
    year: int
    month: int
    expected_station_name: str | None = None
    expected_observed_fields: tuple[WeatherField, ...] = ()


@dataclass(frozen=True, slots=True)
class ClientWeatherStationAssignment:
    client_id: str
    summary_station_id: str | None
    measurement_station_id: str | None


@dataclass(frozen=True, slots=True)
class JournalWeatherFetchTarget:
    station: WeatherStationRecord
    fields: tuple[WeatherField, ...]
    previous_items: tuple[JournalWeatherItemRecord, ...]


@dataclass(frozen=True, slots=True)
class JournalWeatherFetchPlan:
    journal_id: str
    business_date: date
    available_at: datetime
    settings_generation: int
    targets: tuple[JournalWeatherFetchTarget, ...]
    allow_replacement: bool
    compare_existing: bool = False
    include_manual_references: bool = False
    comparison_deferred: bool = False


@dataclass(frozen=True, slots=True)
class JournalWeatherFetchResult:
    target: JournalWeatherFetchTarget
    page: JmaDailyPage | None
    error: str | None
    reason_code: str | None
    attempted_at: str


@dataclass(frozen=True, slots=True)
class JournalWeatherFetchedItem:
    item_id: WeatherField
    value: JmaWeatherValue
    station: WeatherStationRecord
    business_date: date
    retrieved_at: str
    previous_item: JournalWeatherItemRecord | None
    allow_replacement: bool
    from_comparison: bool = False


@dataclass(frozen=True, slots=True)
class JournalWeatherFetchAttempt:
    station_role: str
    result: str
    reason_code: str
    attempted_at: str


@dataclass(frozen=True, slots=True)
class JournalWeatherContext:
    available_at: datetime
    available: bool
    available_in_ms: int
    summary_station: WeatherStationRecord | None
    measurement_station: WeatherStationRecord | None
    attempts: tuple[JournalWeatherFetchAttempt, ...]


class WeatherPageFetcher(Protocol):
    def fetch_daily_page(
        self,
        station: JmaStationReference,
        year: int,
        month: int,
        *,
        expected_station_name: str | None = None,
        expected_observed_fields: tuple[WeatherField, ...] = (),
        cancel_event: Event | None = None,
    ) -> JmaDailyPage: ...


class WeatherStationRepository(Protocol):
    def transaction(self) -> AbstractContextManager[None]: ...

    def get_weather_available_time(self) -> str: ...

    def set_weather_available_time(self, value: str) -> None: ...

    def list_weather_stations(
        self, *, include_inactive: bool = True
    ) -> list[WeatherStationRecord]: ...

    def get_weather_station(self, station_id: str) -> WeatherStationRecord | None: ...

    def insert_weather_station(self, station: WeatherStationRecord) -> None: ...

    def update_weather_station_name(self, station_id: str, display_name: str) -> None: ...

    def update_weather_station_observations(
        self,
        station_id: str,
        station_name: str,
        observed_fields: frozenset[WeatherField],
        confirmed_at: str,
    ) -> None: ...

    def disable_weather_station(self, station_id: str) -> None: ...

    def get_client_weather_stations(self, client_id: str) -> ClientWeatherStationAssignment: ...

    def save_client_weather_stations(
        self,
        client_id: str,
        summary_station_id: str | None,
        measurement_station_id: str | None,
        updated_at: str,
    ) -> None: ...

    def get_client_weather_hidden_items(self, client_id: str) -> frozenset[WeatherField]: ...

    def save_client_weather_hidden_items(
        self, client_id: str, hidden_items: frozenset[WeatherField]
    ) -> None: ...


class WeatherStationSettingsService(Protocol):
    def get_weather_available_time(self) -> str: ...

    def set_weather_available_time(self, value: str) -> None: ...

    def list_weather_stations(
        self, *, include_inactive: bool = True
    ) -> list[WeatherStationRecord]: ...

    def get_client_weather_stations(self, client_id: str) -> ClientWeatherStationAssignment: ...

    def save_client_weather_stations(
        self,
        client_id: str,
        summary_station_id: str | None,
        measurement_station_id: str | None,
    ) -> None: ...

    def get_client_weather_hidden_items(self, client_id: str) -> frozenset[WeatherField]: ...

    def save_client_weather_hidden_items(
        self, client_id: str, hidden_items: frozenset[WeatherField]
    ) -> None: ...

    def preview_weather_station(
        self, url: str, *, cancel_event: Event | None = None
    ) -> WeatherStationConfirmation: ...

    def prepare_weather_station_preview(self, url: str) -> WeatherStationFetchRequest: ...

    def prepare_weather_station_reconfirmation(
        self, station: WeatherStationRecord
    ) -> WeatherStationFetchRequest: ...

    def fetch_weather_station_confirmation(
        self, request: WeatherStationFetchRequest, *, cancel_event: Event | None = None
    ) -> WeatherStationConfirmation: ...

    def register_weather_station(
        self,
        confirmation: WeatherStationConfirmation,
        display_name: str,
        excluded_fields: frozenset[WeatherField] = frozenset(),
    ) -> WeatherStationRecord: ...

    def update_weather_station_name(self, station_id: str, display_name: str) -> None: ...

    def reconfirm_weather_station(
        self, station_id: str, *, cancel_event: Event | None = None
    ) -> WeatherStationConfirmation: ...

    def update_weather_station_observations(
        self,
        station_id: str,
        confirmation: WeatherStationConfirmation,
        excluded_fields: frozenset[WeatherField] = frozenset(),
    ) -> None: ...

    def disable_weather_station(self, station_id: str) -> None: ...
