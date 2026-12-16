from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from threading import Event
from typing import Protocol
from zoneinfo import ZoneInfo

from meter_reading_mini.public_api.contracts import (
    MeterPublicApiDescription,
    MeterPublicCatalog,
    MeterPublicReadRequest,
    MeterPublicReadResponse,
    MeterPublicValue,
)
from work_log_mini.core.jma_daily_parser import WeatherField
from work_log_mini.core.shift_contracts import (
    ClientShiftSettingRecord as ClientShiftSettingRecord,
)
from work_log_mini.core.shift_contracts import (
    JournalShiftReviewInput,
    JournalShiftSnapshotRecord,
    ShiftSettingsService,
)
from work_log_mini.core.weather_contracts import (
    JournalWeatherContext,
    JournalWeatherFetchedItem,
    JournalWeatherFetchPlan,
    JournalWeatherFetchResult,
    JournalWeatherItemComparison,
    JournalWeatherItemRecord,
    JournalWeatherItemReviewInput,
)


@dataclass(frozen=True, slots=True)
class ClientRecord:
    client_id: str
    display_name: str
    display_order: int
    is_active: bool


@dataclass(frozen=True, slots=True)
class JournalListRecord:
    journal_id: str
    business_date: date
    revision: int
    updated_at: str
    updated_by_name: str


@dataclass(frozen=True, slots=True)
class JournalSearchQuery:
    client_id: str
    start_date: date | None
    end_date: date | None
    search_text: str


@dataclass(frozen=True, slots=True)
class JournalSearchMatch:
    source_type: str
    display_name: str
    excerpt: str
    highlight_ranges: tuple[tuple[int, int], ...]


@dataclass(frozen=True, slots=True)
class JournalSearchHit:
    journal_id: str
    business_date: date
    revision: int
    updated_at: str
    updated_by_name: str
    matches: tuple[JournalSearchMatch, ...]


@dataclass(frozen=True, slots=True)
class JournalSearchSourceText:
    journal_id: str
    source_type: str
    display_name: str
    text: str
    order_key: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class JournalSearchIncidentPhoto:
    description: str
    include_in_submission: bool
    display_order: int


@dataclass(frozen=True, slots=True)
class JournalSearchIncidentRecord:
    incident_id: str
    starts_at_utc: str
    ends_at_utc: str
    content: str
    created_order: int
    photos: tuple[JournalSearchIncidentPhoto, ...]


@dataclass(frozen=True, slots=True)
class StaffRecord:
    staff_id: str
    display_name: str
    is_active: bool
    sender_address: str = ""


@dataclass(frozen=True, slots=True)
class TemplateFieldRecord:
    field_id: str
    label: str
    input_type: str
    display_order: int


@dataclass(frozen=True, slots=True)
class ClientMeterPermissionRecord:
    client_id: str
    source_series_id: str
    measurement_definition_id: str
    created_at: str


@dataclass(frozen=True, slots=True)
class ClientMeterItemRecord:
    item_id: str
    client_id: str
    source_series_id: str
    target_type: str
    target_id: str
    value_kind: str
    show_on_reading_days_only: bool
    label: str
    display_order: int


@dataclass(frozen=True, slots=True)
class ClientMeterSettings:
    permissions: tuple[ClientMeterPermissionRecord, ...]
    items: tuple[ClientMeterItemRecord, ...]
    description: MeterPublicApiDescription | None
    catalog: MeterPublicCatalog | None
    source_error: str | None
    item_warnings: tuple[tuple[str, str], ...] = ()
    permission_warnings: tuple[tuple[str, str, str], ...] = ()


class MeterCatalogReader(Protocol):
    def describe(self) -> MeterPublicApiDescription: ...

    def list_catalog(self) -> MeterPublicCatalog: ...

    def read_values(self, request: MeterPublicReadRequest) -> MeterPublicReadResponse: ...


@dataclass(frozen=True, slots=True)
class MeterImportPreviewItem:
    item: ClientMeterItemRecord
    description: MeterPublicApiDescription | None
    purpose: str | None
    value: MeterPublicValue | None
    error: str | None


@dataclass(frozen=True, slots=True)
class JournalMeterSource:
    measurement_definition_id: str
    formula_effective_from_date: str | None


@dataclass(frozen=True, slots=True)
class JournalMeterItemRecord:
    journal_meter_item_id: str
    client_meter_item_id: str
    display_order: int
    label: str
    value_kind: str
    target_type: str
    target_id: str
    purpose: str
    show_on_reading_days_only: bool
    source_series_id: str
    source_schema_version: int
    source_api_version: int
    period_start_date: str
    period_end_date: str
    retrieved_at: str
    value_json: str
    comparison_hash: str
    sources: tuple[JournalMeterSource, ...]


class JournalMeterComparisonState(StrEnum):
    MATCH = "一致"
    CHANGED = "差分あり"
    SOURCE_MISSING = "取得元で削除・無効化"
    RETRIEVAL_FAILED = "取得失敗"


@dataclass(frozen=True, slots=True)
class JournalMeterItemComparison:
    item: JournalMeterItemRecord
    state: JournalMeterComparisonState
    latest_item: JournalMeterItemRecord | None
    latest_value_json: str | None
    latest_comparison_hash: str | None
    detail: str | None
    error: str | None
    permission_revoked: bool
    can_update: bool
    confirmed: bool = False


@dataclass(frozen=True, slots=True)
class JournalMeterItemReviewInput:
    journal_meter_item_id: str
    selection: str
    comparison_state: str
    reviewed_latest_hash: str | None


@dataclass(frozen=True, slots=True)
class JournalMeterItemReviewRecord:
    review_number: int
    selection: str
    comparison_state: str
    reviewed_latest_hash: str | None
    staff_id: str
    staff_name: str
    reviewed_at: str


@dataclass(frozen=True, slots=True)
class JournalMeterComparisonPlan:
    journal: JournalRecord
    items: tuple[JournalMeterItemRecord, ...]
    permissions: frozenset[tuple[str, str]]
    reviews: tuple[JournalMeterItemReviewRecord | None, ...]
    timezone: ZoneInfo


@dataclass(frozen=True, slots=True)
class JournalFieldRecord:
    field_id: str
    label: str
    input_type: str
    display_order: int
    value: str | None
    note: str | None


@dataclass(frozen=True, slots=True)
class JournalRecord:
    journal_id: str
    client_id: str
    business_date: date
    revision: int
    content_hash: str
    updated_at: str
    updated_by_name: str
    fields: tuple[JournalFieldRecord, ...]


@dataclass(frozen=True, slots=True)
class JournalFieldInput:
    field_id: str
    value: str | None
    note: str | None


@dataclass(frozen=True, slots=True)
class IncidentStaffRecord:
    staff_id: str
    staff_name: str
    is_active: bool


@dataclass(frozen=True, slots=True)
class ProcessedPhoto:
    image_data: bytes
    width: int
    height: int
    sha256: str
    original_filename: str
    captured_at: str | None


@dataclass(frozen=True, slots=True)
class IncidentPhotoInput:
    processed_photo: ProcessedPhoto
    description: str = ""
    include_in_submission: bool = False
    display_order: int = 0
    photo_id: str | None = None


@dataclass(frozen=True, slots=True)
class IncidentPhotoRecord:
    photo_id: str
    processed_photo: ProcessedPhoto
    description: str
    include_in_submission: bool
    display_order: int


@dataclass(frozen=True, slots=True)
class IncidentRecord:
    incident_id: str
    starts_at: datetime
    ends_at: datetime
    content: str
    staff: tuple[IncidentStaffRecord, ...]
    photos: tuple[IncidentPhotoRecord, ...] = ()


@dataclass(frozen=True, slots=True)
class IncidentInput:
    starts_at: datetime
    ends_at: datetime
    content: str
    staff_ids: tuple[str, ...]
    photos: tuple[IncidentPhotoInput, ...] = ()


@dataclass(frozen=True, slots=True)
class StoredIncidentRecord:
    incident_id: str
    client_id: str
    starts_at_utc: str
    ends_at_utc: str
    content: str
    staff: tuple[IncidentStaffRecord, ...]
    photos: tuple[IncidentPhotoRecord, ...] = ()


@dataclass(frozen=True, slots=True)
class HandoverHistoryRecord:
    revision: int
    content: str
    state: str
    due_date: date | None
    changed_by_name: str
    changed_at: str


@dataclass(frozen=True, slots=True)
class HandoverNoteRecord:
    note_id: str
    content: str
    due_date: date | None
    state: str
    content_version: int
    created_by_name: str
    created_at: str
    completed_by_name: str | None
    completed_at: str | None
    deleted_by_name: str | None
    deleted_at: str | None
    read_at: str | None
    history: tuple[HandoverHistoryRecord, ...]


class CommonSettingsReader(Protocol):
    def list_clients(self, *, include_inactive: bool = False) -> list[ClientRecord]: ...

    def list_staff(self, *, include_inactive: bool = False) -> list[StaffRecord]: ...

    def get_timezone(self) -> str: ...


class JournalReader(Protocol):
    def list_journals(self, client_id: str) -> list[JournalListRecord]: ...

    def list_template_fields(self, client_id: str) -> list[TemplateFieldRecord]: ...

    def get_journal(self, client_id: str, business_date: date) -> JournalRecord | None: ...


class MeterSettingsService(Protocol):
    def get_client_meter_settings(self, client_id: str) -> ClientMeterSettings: ...

    def save_client_meter_settings(
        self,
        client_id: str,
        source_series_id: str,
        permission_ids: list[str],
        items: list[ClientMeterItemRecord],
    ) -> None: ...

    def delete_client_meter_permission(
        self, client_id: str, source_series_id: str, measurement_definition_id: str
    ) -> None: ...

    def delete_client_meter_item(self, client_id: str, item_id: str) -> None: ...


class WorkLogPageService(ShiftSettingsService, Protocol):
    def get_journal_weather_items(self, journal_id: str) -> list[JournalWeatherItemRecord]: ...

    def get_journal_weather_hidden_items(self, journal_id: str) -> frozenset[WeatherField]: ...

    def get_journal_weather_context(self, journal_id: str) -> JournalWeatherContext: ...

    def prepare_journal_weather_fetch(
        self,
        journal_id: str,
        fields: tuple[WeatherField, ...] | None = None,
        *,
        include_manual_references: bool = False,
    ) -> JournalWeatherFetchPlan: ...

    def fetch_journal_weather(
        self,
        plan: JournalWeatherFetchPlan,
        *,
        cancel_event: Event | None = None,
        force_refresh: bool = True,
    ) -> tuple[JournalWeatherFetchResult, ...]: ...

    def prepare_journal_weather_comparison(self, journal_id: str) -> JournalWeatherFetchPlan: ...

    def complete_journal_weather_comparison(
        self,
        plan: JournalWeatherFetchPlan,
        results: tuple[JournalWeatherFetchResult, ...],
    ) -> tuple[JournalWeatherItemComparison, ...]: ...

    def keep_journal_weather_item(
        self,
        journal_id: str,
        comparison: JournalWeatherItemComparison,
        staff_id: str,
    ) -> None: ...

    def stage_journal_weather(
        self, plan: JournalWeatherFetchPlan, results: tuple[JournalWeatherFetchResult, ...]
    ) -> tuple[JournalWeatherFetchedItem, ...]: ...

    def business_timezone_name(self) -> str: ...

    def preview_meter_import(self, journal_id: str) -> tuple[MeterImportPreviewItem, ...]: ...

    def get_journal_meter_items(self, journal_id: str) -> list[JournalMeterItemRecord]: ...

    def recompare_journal_meter_items(
        self, journal_id: str
    ) -> tuple[JournalMeterItemComparison, ...]: ...

    def stage_latest_meter_item(
        self, journal_id: str, comparison: JournalMeterItemComparison
    ) -> tuple[JournalMeterItemRecord, JournalMeterItemReviewInput]: ...

    def keep_journal_meter_item(
        self, journal_id: str, comparison: JournalMeterItemComparison, staff_id: str
    ) -> None: ...

    def merge_meter_import(
        self,
        journal_id: str,
        current: list[JournalMeterItemRecord],
        selected: tuple[MeterImportPreviewItem, ...],
    ) -> list[JournalMeterItemRecord]: ...

    def format_meter_item(self, value_json: str, value_kind: str) -> str: ...

    def format_meter_preview(self, preview: MeterImportPreviewItem) -> str: ...

    def search_journals(self, query: JournalSearchQuery) -> list[JournalSearchHit]: ...

    def get_max_photo_count(self) -> int: ...

    def set_max_photo_count(self, count: int) -> None: ...

    def list_handover_notes(
        self,
        staff_id: str | None,
        *,
        include_completed: bool = False,
        search_text: str = "",
    ) -> list[HandoverNoteRecord]: ...

    def count_unread_handover_notes(self, staff_id: str) -> int: ...

    def create_handover_note(
        self, content: str, due_date: date | None, staff_id: str
    ) -> HandoverNoteRecord: ...

    def update_handover_note(
        self, note_id: str, content: str, due_date: date | None, staff_id: str
    ) -> HandoverNoteRecord: ...

    def complete_handover_note(self, note_id: str, staff_id: str) -> None: ...

    def reopen_handover_note(self, note_id: str, staff_id: str) -> None: ...

    def delete_handover_note(self, note_id: str, staff_id: str) -> None: ...

    def mark_handover_note_read(self, note_id: str, staff_id: str) -> None: ...

    def get_last_viewed_staff_id(self) -> str | None: ...

    def set_last_viewed_staff_id(self, staff_id: str) -> None: ...

    def list_clients(self) -> list[ClientRecord]: ...

    def list_staff(self) -> list[StaffRecord]: ...

    def list_incident_staff(self) -> list[StaffRecord]: ...

    def list_incidents(self, client_id: str, business_date: date) -> list[IncidentRecord]: ...

    def create_incident(
        self,
        client_id: str,
        incident: IncidentInput,
        staff_id: str,
        *,
        confirm_long_duration: bool = False,
    ) -> IncidentRecord: ...

    def update_incident(
        self,
        incident_id: str,
        incident: IncidentInput,
        staff_id: str,
        *,
        confirm_long_duration: bool = False,
    ) -> IncidentRecord: ...

    def delete_incident(self, incident_id: str, staff_id: str) -> None: ...

    def list_journals(self, client_id: str) -> list[JournalListRecord]: ...

    def list_template_fields(self, client_id: str) -> list[TemplateFieldRecord]: ...

    def get_journal(self, client_id: str, business_date: date) -> JournalRecord | None: ...

    def replace_template_fields(
        self, client_id: str, fields: list[TemplateFieldRecord]
    ) -> None: ...

    def create_journal(
        self, client_id: str, business_date: date, staff_id: str
    ) -> JournalRecord: ...

    def save_journal(
        self,
        journal_id: str,
        fields: list[JournalFieldInput],
        staff_id: str,
        meter_items: list[JournalMeterItemRecord] | None = None,
        meter_reviews: tuple[JournalMeterItemReviewInput, ...]
        | list[JournalMeterItemReviewInput] = (),
        weather_inputs: Mapping[WeatherField, str | None] | None = None,
        fetched_weather: Sequence[JournalWeatherFetchedItem] = (),
        weather_reviews: Sequence[JournalWeatherItemReviewInput] = (),
        shift_snapshot: JournalShiftSnapshotRecord | None = None,
        remove_shift_snapshot: bool = False,
        shift_reviews: Sequence[JournalShiftReviewInput] = (),
    ) -> JournalRecord: ...

    def get_last_saved_staff_id(self) -> str | None: ...

    def set_last_saved_staff_id(self, staff_id: str) -> None: ...

    def business_date_today(self) -> date: ...
