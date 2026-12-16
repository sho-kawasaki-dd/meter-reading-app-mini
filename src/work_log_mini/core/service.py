from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Mapping, Sequence, Set
from contextlib import AbstractContextManager
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from threading import Event, Lock
from time import monotonic
from typing import Protocol, TypeGuard
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from building_manager_mini.core.timeutil import (
    local_date_utc_range,
    utc_now,
    wall_datetime_to_utc,
    wall_datetime_to_utc_or_next_valid,
)
from meter_reading_mini.public_api.contracts import (
    MeterPublicApiDescription,
    MeterPublicApiError,
    MeterPublicCalculationMethod,
    MeterPublicCatalog,
    MeterPublicDefinition,
    MeterPublicFormula,
    MeterPublicFormulaCycleGroup,
    MeterPublicReadingCycle,
    MeterPublicReadItem,
    MeterPublicReadRequest,
    MeterPublicTargetType,
    MeterPublicValue,
    MeterPublicValueKind,
    MeterPublicValueSchema,
)
from work_log_mini.core.content_hash import (
    build_journal_content,
    calculate_content_hash,
    calculate_meter_comparison_hash,
)
from work_log_mini.core.contracts import (
    ClientMeterItemRecord,
    ClientMeterPermissionRecord,
    ClientMeterSettings,
    ClientRecord,
    CommonSettingsReader,
    HandoverNoteRecord,
    IncidentInput,
    IncidentPhotoInput,
    IncidentPhotoRecord,
    IncidentRecord,
    IncidentStaffRecord,
    JournalFieldInput,
    JournalFieldRecord,
    JournalListRecord,
    JournalMeterComparisonPlan,
    JournalMeterComparisonState,
    JournalMeterItemComparison,
    JournalMeterItemRecord,
    JournalMeterItemReviewInput,
    JournalMeterItemReviewRecord,
    JournalRecord,
    JournalSearchHit,
    JournalSearchIncidentRecord,
    JournalSearchMatch,
    JournalSearchQuery,
    JournalSearchSourceText,
    MeterCatalogReader,
    MeterImportPreviewItem,
    StaffRecord,
    StoredIncidentRecord,
    TemplateFieldRecord,
)
from work_log_mini.core.errors import IncidentConfirmationRequired, WeatherFetchError, WorkLogError
from work_log_mini.core.jma_daily_parser import (
    WeatherField,
)
from work_log_mini.core.jma_station_url import (
    JmaStationKind,
    JmaStationUrlError,
    parse_jma_station_url,
)
from work_log_mini.core.journal_search import match_search_texts, parse_search_terms
from work_log_mini.core.meter_values import (
    format_meter_information,
    format_meter_value,
    serialize_meter_value,
    validate_meter_value,
)
from work_log_mini.core.shift_contracts import (
    ClientShiftSettingRecord,
    JournalShiftComparison,
    JournalShiftComparisonState,
    JournalShiftReviewInput,
    JournalShiftReviewRecord,
    JournalShiftSnapshotRecord,
    ShiftReadDay,
    ShiftReader,
    ShiftReadError,
    ShiftReadResponse,
)
from work_log_mini.core.shift_values import (
    format_shift_snapshot,
    normalize_shift_value_json,
    validate_shift_snapshot,
)
from work_log_mini.core.weather_contracts import (
    ClientWeatherStationAssignment,
    JournalWeatherFetchedItem,
    JournalWeatherItemRecord,
    JournalWeatherItemReviewInput,
    WeatherPageFetcher,
    WeatherStationConfirmation,
    WeatherStationFetchRequest,
    WeatherStationRecord,
    WeatherStationRepository,
)
from work_log_mini.core.weather_service import WeatherJournalRepository, WeatherJournalServiceMixin
from work_log_mini.core.weather_values import serialize_manual_weather_value

_DECIMAL = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?\Z")
_TIME = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]\Z")
_INPUT_TYPES = frozenset({"time", "text", "number"})
_UTC_FORMAT = "%Y-%m-%d %H:%M:%S"
_INCIDENT_CONFIRMATION_MESSAGE = "24 時間を超える個別対応事項を保存します。続行を確認してください。"


def _ignore_staff_selection(_staff_id: str | None) -> None:
    return


def _is_json_object(value: object) -> TypeGuard[dict[str, object]]:
    return isinstance(value, dict)


def _has_meter_submission_permission(
    item: JournalMeterItemRecord, permissions: Set[tuple[str, str]]
) -> bool:
    return bool(item.sources) and all(
        (item.source_series_id, source.measurement_definition_id) in permissions
        for source in item.sources
    )


class JournalRepository(WeatherJournalRepository, Protocol):
    def list_meter_content(self, journal_id: str) -> list[dict[str, object]]: ...

    def list_weather_content(self, journal_id: str) -> list[dict[str, object]]: ...

    def set_manual_weather_item(
        self, journal_id: str, item_id: WeatherField, value_json: str | None
    ) -> None: ...

    def list_journal_meter_items(self, journal_id: str) -> list[JournalMeterItemRecord]: ...

    def replace_journal_meter_items(
        self, journal_id: str, items: list[JournalMeterItemRecord]
    ) -> None: ...

    def get_latest_journal_meter_item_review(
        self, journal_meter_item_id: str
    ) -> JournalMeterItemReviewRecord | None: ...

    def create_journal_meter_item_review(
        self,
        journal_meter_item_id: str,
        *,
        selection: str,
        comparison_state: str,
        reviewed_latest_hash: str | None,
        staff_id: str,
        staff_name: str,
        reviewed_at: str,
    ) -> None: ...

    def list_journals(self, client_id: str) -> list[JournalListRecord]: ...

    def list_journal_search_data(
        self, client_id: str, start_date: date | None, end_date: date | None
    ) -> tuple[list[JournalListRecord], list[JournalSearchSourceText]]: ...

    def list_journal_search_meter_items(
        self, client_id: str, start_date: date | None, end_date: date | None
    ) -> list[tuple[str, int, str, str, str]]: ...

    def list_journal_search_weather_items(
        self, client_id: str, start_date: date | None, end_date: date | None
    ) -> list[tuple[str, str, str]]: ...

    def list_journal_search_shift_snapshots(
        self, client_id: str, start_date: date | None, end_date: date | None
    ) -> list[tuple[str, str]]: ...

    def list_client_shift_settings(self) -> dict[str, bool]: ...

    def save_client_shift_setting(self, client_id: str, enabled: bool, updated_at: str) -> None: ...

    def get_journal_shift_snapshot(self, journal_id: str) -> JournalShiftSnapshotRecord | None: ...

    def save_journal_shift_snapshot(self, snapshot: JournalShiftSnapshotRecord) -> None: ...

    def delete_journal_shift_snapshot(self, journal_id: str) -> None: ...

    def is_journal_shift_auto_import_opted_out(self, journal_id: str) -> bool: ...

    def set_journal_shift_auto_import_opt_out(self, journal_id: str, recorded_at: str) -> None: ...

    def clear_journal_shift_auto_import_opt_out(self, journal_id: str) -> None: ...

    def get_latest_journal_shift_review(
        self, journal_id: str
    ) -> JournalShiftReviewRecord | None: ...

    def create_journal_shift_review(
        self,
        journal_id: str,
        *,
        selection: str,
        comparison_state: str,
        reviewed_snapshot_hash: str,
        reviewed_latest_hash: str,
        staff_id: str,
        staff_name: str,
        reviewed_at: str,
    ) -> None: ...

    def list_journal_search_incidents(
        self, client_id: str, start_utc: str | None, end_utc: str | None
    ) -> list[JournalSearchIncidentRecord]: ...

    def list_template_fields(self, client_id: str) -> list[TemplateFieldRecord]: ...

    def replace_template_fields(
        self, client_id: str, fields: list[TemplateFieldRecord]
    ) -> None: ...

    def get_journal(self, client_id: str, business_date: date) -> JournalRecord | None: ...

    def get_journal_by_id(self, journal_id: str) -> JournalRecord | None: ...

    def list_content_incidents(
        self, client_id: str, start_utc: str, end_utc: str
    ) -> list[dict[str, object]]: ...

    def list_incidents(
        self, client_id: str, start_utc: str, end_utc: str
    ) -> list[StoredIncidentRecord]: ...

    def get_incident_by_id(self, incident_id: str) -> StoredIncidentRecord | None: ...

    def get_max_photo_count(self) -> int: ...

    def set_max_photo_count(self, count: int) -> None: ...

    def list_handover_notes(
        self,
        staff_id: str | None,
        *,
        include_completed: bool,
        search_text: str,
    ) -> list[HandoverNoteRecord]: ...

    def count_unread_handover_notes(self, staff_id: str) -> int: ...

    def get_handover_note(
        self, note_id: str, staff_id: str | None = None
    ) -> HandoverNoteRecord | None: ...

    def create_handover_note(
        self,
        *,
        note_id: str,
        content: str,
        due_date: date | None,
        staff_id: str,
        staff_name: str,
        changed_at: str,
    ) -> None: ...

    def update_handover_note(
        self,
        *,
        note_id: str,
        content: str,
        due_date: date | None,
        staff_id: str,
        staff_name: str,
        changed_at: str,
    ) -> None: ...

    def complete_handover_note(
        self, note_id: str, staff_id: str, staff_name: str, changed_at: str
    ) -> None: ...

    def reopen_handover_note(
        self, note_id: str, staff_id: str, staff_name: str, changed_at: str
    ) -> None: ...

    def delete_handover_note(
        self, note_id: str, staff_id: str, staff_name: str, changed_at: str
    ) -> None: ...

    def mark_handover_note_read(self, note_id: str, staff_id: str, read_at: str) -> None: ...

    def list_incident_photos(self, incident_id: str) -> tuple[IncidentPhotoRecord, ...]: ...

    def add_incident_photo(self, incident_id: str, photo: IncidentPhotoRecord) -> None: ...

    def update_incident_photo(self, incident_id: str, photo: IncidentPhotoRecord) -> None: ...

    def delete_incident_photo(self, incident_id: str, photo_id: str) -> None: ...

    def reorder_incident_photos(self, incident_id: str, photo_ids: tuple[str, ...]) -> None: ...

    def create_incident(
        self,
        *,
        incident_id: str,
        client_id: str,
        starts_at: str,
        ends_at: str,
        content: str,
        saved_by_staff_id: str,
        saved_by_name: str,
        saved_at: str,
        staff: tuple[IncidentStaffRecord, ...],
    ) -> None: ...

    def update_incident(
        self,
        *,
        incident_id: str,
        starts_at: str,
        ends_at: str,
        content: str,
        saved_by_staff_id: str,
        saved_by_name: str,
        saved_at: str,
        staff: tuple[IncidentStaffRecord, ...],
    ) -> None: ...

    def delete_incident(self, incident_id: str) -> None: ...

    def update_journal_for_incident(
        self,
        *,
        journal_id: str,
        saved_at: str,
        staff_id: str,
        staff_name: str,
        content_hash: str,
    ) -> None: ...

    def create_journal(
        self,
        *,
        journal_id: str,
        client_id: str,
        business_date: date,
        saved_at: str,
        staff_id: str,
        staff_name: str,
        content_hash: str,
        fields: list[JournalFieldRecord],
        hidden_weather_items: frozenset[WeatherField],
    ) -> None: ...

    def get_client_weather_hidden_items(self, client_id: str) -> frozenset[WeatherField]: ...

    def update_journal(
        self,
        *,
        journal_id: str,
        saved_at: str,
        staff_id: str,
        staff_name: str,
        content_hash: str,
        fields: list[JournalFieldRecord],
        reason: str = "journal_saved",
    ) -> None: ...


class MeterSettingsRepository(Protocol):
    def transaction(self) -> AbstractContextManager[None]: ...

    def list_client_meter_permissions(
        self, client_id: str
    ) -> list[ClientMeterPermissionRecord]: ...

    def list_client_meter_items(self, client_id: str) -> list[ClientMeterItemRecord]: ...

    def replace_client_meter_permissions(
        self,
        client_id: str,
        source_series_id: str,
        permissions: list[ClientMeterPermissionRecord],
    ) -> None: ...

    def replace_client_meter_items(
        self, client_id: str, items: list[ClientMeterItemRecord]
    ) -> None: ...

    def delete_client_meter_permission(
        self, client_id: str, source_series_id: str, measurement_definition_id: str
    ) -> None: ...

    def delete_client_meter_item(self, client_id: str, item_id: str) -> None: ...


class WorkLogService(WeatherJournalServiceMixin[JournalRepository]):
    def __init__(
        self,
        common_settings: CommonSettingsReader,
        journals: JournalRepository,
        *,
        last_saved_staff_id: str | None = None,
        save_last_staff_id: Callable[[str | None], None] | None = None,
        last_viewed_staff_id: str | None = None,
        save_last_viewed_staff_id: Callable[[str | None], None] | None = None,
        meter_reader_factory: Callable[[ZoneInfo], MeterCatalogReader] | None = None,
        meter_settings_repository: MeterSettingsRepository | None = None,
        weather_repository: WeatherStationRepository | None = None,
        weather_fetcher: WeatherPageFetcher | None = None,
        shift_reader: ShiftReader | None = None,
        clock: Callable[[], datetime] = utc_now,
        weather_monotonic_clock: Callable[[], float] = monotonic,
    ) -> None:
        self._common_settings = common_settings
        self._journals = journals
        self._last_saved_staff_id = last_saved_staff_id
        self._save_last_staff_id = save_last_staff_id or _ignore_staff_selection
        self._last_viewed_staff_id = last_viewed_staff_id
        self._save_last_viewed_staff_id = save_last_viewed_staff_id or _ignore_staff_selection
        self._meter_reader_factory = meter_reader_factory
        self._meter_settings_repository = meter_settings_repository
        self._weather_repository = weather_repository
        self._weather_fetcher = weather_fetcher
        self._shift_reader = shift_reader
        self._clock = clock
        self._weather_settings_generation = 0
        self._weather_monotonic_clock = weather_monotonic_clock
        self._weather_page_cache = {}
        self._weather_page_cache_lock = Lock()

    def get_max_photo_count(self) -> int:
        count = self._journals.get_max_photo_count()
        if type(count) is not int or not 1 <= count <= 50:
            raise WorkLogError("写真の上限枚数設定が不正です。")
        return count

    def set_max_photo_count(self, count: int) -> None:
        if type(count) is not int or not 1 <= count <= 50:
            raise WorkLogError("写真の上限枚数は 1〜50 枚で設定してください。")
        with self._journals.transaction():
            self._journals.set_max_photo_count(count)

    def get_weather_available_time(self) -> str:
        value = self._require_weather_repository().get_weather_available_time()
        if _TIME.fullmatch(value) is None:
            raise WorkLogError("天気の取得可能時刻設定が不正です。")
        return value

    def set_weather_available_time(self, value: str) -> None:
        if type(value) is not str or _TIME.fullmatch(value) is None:
            raise WorkLogError("取得可能時刻は 00:00〜23:59 の形式で指定してください。")
        repository = self._require_weather_repository()
        with repository.transaction():
            repository.set_weather_available_time(value)
        self._weather_settings_generation += 1

    def weather_available_at(self, business_date: date) -> datetime:
        available_time = time.fromisoformat(self.get_weather_available_time())
        timezone = self._business_timezone()
        local_datetime = datetime.combine(business_date + timedelta(days=1), available_time)
        try:
            return wall_datetime_to_utc_or_next_valid(local_datetime, timezone)
        except ValueError as error:
            raise WorkLogError(f"取得可能時刻を算出できません: {error}") from error

    def list_weather_stations(self, *, include_inactive: bool = True) -> list[WeatherStationRecord]:
        return self._require_weather_repository().list_weather_stations(
            include_inactive=include_inactive
        )

    def get_client_weather_stations(self, client_id: str) -> ClientWeatherStationAssignment:
        self._require_existing_client(client_id)
        return self._require_weather_repository().get_client_weather_stations(client_id)

    def save_client_weather_stations(
        self,
        client_id: str,
        summary_station_id: str | None,
        measurement_station_id: str | None,
    ) -> None:
        self._require_active_client(client_id)
        repository = self._require_weather_repository()
        stations = {
            station.station_id: station
            for station in repository.list_weather_stations(include_inactive=True)
        }
        summary = self._active_weather_station(stations, summary_station_id)
        self._active_weather_station(stations, measurement_station_id)
        if summary is not None and summary.reference.station_kind is not JmaStationKind.OBSERVATORY:
            raise WorkLogError("天気概況には官署 (s1) の観測地点を指定してください。")
        with repository.transaction():
            repository.save_client_weather_stations(
                client_id,
                summary_station_id,
                measurement_station_id,
                self._clock().strftime(_UTC_FORMAT),
            )

    def get_client_weather_hidden_items(self, client_id: str) -> frozenset[WeatherField]:
        self._require_existing_client(client_id)
        return self._require_weather_repository().get_client_weather_hidden_items(client_id)

    def save_client_weather_hidden_items(
        self, client_id: str, hidden_items: frozenset[WeatherField]
    ) -> None:
        self._require_active_client(client_id)
        if any(type(item) is not WeatherField for item in hidden_items):
            raise WorkLogError("天気の表示設定の項目が不正です。")
        repository = self._require_weather_repository()
        with repository.transaction():
            repository.save_client_weather_hidden_items(client_id, frozenset(hidden_items))

    @property
    def shift_integration_enabled(self) -> bool:
        return self._shift_reader is not None

    def list_client_shift_settings(self) -> tuple[ClientShiftSettingRecord, ...]:
        configured = self._journals.list_client_shift_settings()
        clients = sorted(
            self._common_settings.list_clients(include_inactive=True),
            key=lambda item: (item.display_order, item.display_name, item.client_id),
        )
        return tuple(
            ClientShiftSettingRecord(
                client_id=client.client_id,
                client_name=client.display_name,
                is_active=client.is_active,
                include_in_daily_report=configured.get(client.client_id, False),
            )
            for client in clients
        )

    def get_client_shift_setting(self, client_id: str) -> bool:
        self._require_existing_client(client_id)
        return self._journals.list_client_shift_settings().get(client_id, False)

    def save_client_shift_settings(self, settings: Sequence[ClientShiftSettingRecord]) -> None:
        current = self._journals.list_client_shift_settings()
        normalized: dict[str, bool] = {}
        for setting in settings:
            if (
                type(setting) is not ClientShiftSettingRecord
                or type(setting.include_in_daily_report) is not bool
                or setting.client_id in normalized
            ):
                raise WorkLogError("クライアント別シフト設定が不正です。")
            client = self._require_existing_client(setting.client_id)
            if not client.is_active and setting.include_in_daily_report != current.get(
                setting.client_id, False
            ):
                raise WorkLogError("無効化済みクライアントのシフト設定は変更できません。")
            if client.is_active:
                normalized[setting.client_id] = setting.include_in_daily_report
        changed_at = self._clock().strftime(_UTC_FORMAT)
        with self._journals.transaction():
            for client_id, enabled in normalized.items():
                if current.get(client_id, False) != enabled:
                    self._journals.save_client_shift_setting(client_id, enabled, changed_at)

    def get_journal_shift_snapshot(self, journal_id: str) -> JournalShiftSnapshotRecord | None:
        return self._journals.get_journal_shift_snapshot(journal_id)

    def is_journal_shift_auto_import_opted_out(self, journal_id: str) -> bool:
        return self._journals.is_journal_shift_auto_import_opted_out(journal_id)

    def fetch_journal_shift_snapshot(self, journal_id: str) -> JournalShiftSnapshotRecord:
        if self._shift_reader is None:
            raise WorkLogError("シフト連携は利用できません。")
        journal = self._journals.get_journal_by_id(journal_id)
        if journal is None:
            raise WorkLogError("日誌が見つかりません。")
        try:
            response = self._shift_reader.read_days(journal.business_date, journal.business_date)
        except ShiftReadError as error:
            raise WorkLogError(f"シフトを取得できません: {error.message}") from error
        if len(response.days) != 1 or response.days[0].business_date != journal.business_date:
            raise WorkLogError("シフト公開 API の応答日が日誌と一致しません。")
        day = response.days[0]
        self._validate_shift_read_day(day, journal.business_date)
        return JournalShiftSnapshotRecord(
            journal_id=journal_id,
            source_schema_version=day.source_schema_version,
            source_api_version=day.source_api_version,
            status=day.status,
            target_month=day.target_month,
            shift_month_id=day.shift_month_id,
            version=day.version,
            confirmed_at=day.confirmed_at,
            unconfirmed_reason=day.unconfirmed_reason,
            value_json=day.value_json,
            daily_content_hash=day.daily_content_hash,
            retrieved_at=day.retrieved_at,
        )

    def read_shift_days(self, start: date, end: date) -> ShiftReadResponse:
        if self._shift_reader is None:
            raise WorkLogError("シフト連携は利用できません。")
        if start > end or (end - start).days >= 31:
            raise WorkLogError("シフト取得期間は両端を含めて 31 日以内にしてください。")
        try:
            response = self._shift_reader.read_days(start, end)
        except ShiftReadError as error:
            raise WorkLogError(f"シフトを取得できません: {error.message}") from error
        expected_dates = tuple(
            date.fromordinal(start.toordinal() + offset) for offset in range((end - start).days + 1)
        )
        if (
            len(response.days) != len(expected_dates)
            or tuple(day.business_date for day in response.days) != expected_dates
        ):
            raise WorkLogError("シフト公開 API の応答日または期間が不正です。")
        for day in response.days:
            self._validate_shift_read_day(day, day.business_date)
        return response

    @staticmethod
    def compare_journal_shift_snapshot(
        snapshot: JournalShiftSnapshotRecord,
        latest_day: ShiftReadDay,
        review: JournalShiftReviewRecord | None,
    ) -> JournalShiftComparison:
        WorkLogService._validate_shift_snapshot_record(snapshot, latest_day.business_date)
        WorkLogService._validate_shift_read_day(latest_day, latest_day.business_date)
        latest = JournalShiftSnapshotRecord(
            snapshot.journal_id,
            latest_day.source_schema_version,
            latest_day.source_api_version,
            latest_day.status,
            latest_day.target_month,
            latest_day.shift_month_id,
            latest_day.version,
            latest_day.confirmed_at,
            latest_day.unconfirmed_reason,
            latest_day.value_json,
            latest_day.daily_content_hash,
            latest_day.retrieved_at,
        )
        state = (
            JournalShiftComparisonState.MATCH
            if snapshot.daily_content_hash == latest.daily_content_hash
            else JournalShiftComparisonState.CHANGED
        )
        confirmed = (
            state is JournalShiftComparisonState.CHANGED
            and review is not None
            and review.selection == "kept"
            and review.comparison_state == JournalShiftComparisonState.CHANGED.value
            and review.reviewed_snapshot_hash == snapshot.daily_content_hash
            and review.reviewed_latest_hash == latest.daily_content_hash
        )
        return JournalShiftComparison(snapshot, state, latest, None, confirmed)

    @staticmethod
    def _validate_shift_snapshot_record(
        snapshot: JournalShiftSnapshotRecord, business_date: date
    ) -> None:
        WorkLogService._validate_shift_read_day(
            ShiftReadDay(
                business_date,
                snapshot.source_schema_version,
                snapshot.source_api_version,
                snapshot.status,
                snapshot.target_month,
                snapshot.shift_month_id,
                snapshot.version,
                snapshot.confirmed_at,
                snapshot.unconfirmed_reason,
                snapshot.value_json,
                snapshot.daily_content_hash,
                snapshot.retrieved_at,
            ),
            business_date,
        )

    def recompare_journal_shift_snapshot(self, journal_id: str) -> JournalShiftComparison:
        journal = self._journals.get_journal_by_id(journal_id)
        if journal is None:
            raise WorkLogError("日誌が見つかりません。")
        self._require_existing_client(journal.client_id)
        snapshot = self._journals.get_journal_shift_snapshot(journal_id)
        if snapshot is None:
            raise WorkLogError("比較するシフト写しがありません。")
        try:
            latest_snapshot = self.fetch_journal_shift_snapshot(journal_id)
        except WorkLogError as error:
            return JournalShiftComparison(
                snapshot,
                JournalShiftComparisonState.RETRIEVAL_FAILED,
                None,
                error.message,
                False,
            )
        state = (
            JournalShiftComparisonState.MATCH
            if snapshot.daily_content_hash == latest_snapshot.daily_content_hash
            else JournalShiftComparisonState.CHANGED
        )
        review = self._journals.get_latest_journal_shift_review(journal_id)
        confirmed = (
            state is JournalShiftComparisonState.CHANGED
            and review is not None
            and review.selection == "kept"
            and review.comparison_state == JournalShiftComparisonState.CHANGED.value
            and review.reviewed_snapshot_hash == snapshot.daily_content_hash
            and review.reviewed_latest_hash == latest_snapshot.daily_content_hash
        )
        return JournalShiftComparison(snapshot, state, latest_snapshot, None, confirmed)

    def stage_latest_shift_snapshot(
        self, journal_id: str, comparison: JournalShiftComparison
    ) -> tuple[JournalShiftSnapshotRecord, JournalShiftReviewInput]:
        journal = self._journals.get_journal_by_id(journal_id)
        if journal is None:
            raise WorkLogError("日誌が見つかりません。")
        self._require_active_client(journal.client_id)
        current = self._journals.get_journal_shift_snapshot(journal_id)
        if (
            type(comparison) is not JournalShiftComparison
            or comparison.state is not JournalShiftComparisonState.CHANGED
            or comparison.confirmed
            or comparison.latest_snapshot is None
            or comparison.error is not None
            or comparison.snapshot.journal_id != journal_id
            or comparison.latest_snapshot.journal_id != journal_id
            or comparison.snapshot.daily_content_hash
            == comparison.latest_snapshot.daily_content_hash
            or current != comparison.snapshot
        ):
            raise WorkLogError("最新値へ更新できるシフト差分ではありません。再確認してください。")
        latest = comparison.latest_snapshot
        self._validate_shift_snapshot_record(latest, journal.business_date)
        return latest, JournalShiftReviewInput(
            "updated",
            JournalShiftComparisonState.CHANGED.value,
            comparison.snapshot.daily_content_hash,
            latest.daily_content_hash,
        )

    def keep_journal_shift_snapshot(
        self, journal_id: str, comparison: JournalShiftComparison, staff_id: str
    ) -> None:
        journal = self._journals.get_journal_by_id(journal_id)
        if journal is None:
            raise WorkLogError("日誌が見つかりません。")
        self._require_active_client(journal.client_id)
        staff = self._require_active_staff(staff_id)
        if (
            type(comparison) is not JournalShiftComparison
            or comparison.state is not JournalShiftComparisonState.CHANGED
            or comparison.confirmed
            or comparison.latest_snapshot is None
            or comparison.error is not None
            or comparison.snapshot.journal_id != journal_id
            or comparison.latest_snapshot.journal_id != journal_id
            or comparison.snapshot.daily_content_hash
            == comparison.latest_snapshot.daily_content_hash
        ):
            raise WorkLogError("確認できるシフト差分がありません。再確認してください。")
        self._validate_shift_snapshot_record(comparison.latest_snapshot, journal.business_date)
        reviewed_at = utc_now().strftime(_UTC_FORMAT)
        with self._journals.transaction():
            if self._journals.get_journal_shift_snapshot(journal_id) != comparison.snapshot:
                raise WorkLogError("シフト写しが変更されています。再確認してください。")
            self._journals.create_journal_shift_review(
                journal_id,
                selection="kept",
                comparison_state=JournalShiftComparisonState.CHANGED.value,
                reviewed_snapshot_hash=comparison.snapshot.daily_content_hash,
                reviewed_latest_hash=comparison.latest_snapshot.daily_content_hash,
                staff_id=staff.staff_id,
                staff_name=staff.display_name,
                reviewed_at=reviewed_at,
            )

    @staticmethod
    def _validate_shift_read_day(day: ShiftReadDay, business_date: date) -> None:
        if (
            type(day.source_schema_version) is not int
            or day.source_schema_version < 1
            or type(day.source_api_version) is not int
            or day.source_api_version < 1
        ):
            raise WorkLogError("シフト公開 API の版情報が不正です。")
        try:
            value = validate_shift_snapshot(
                business_date=business_date.isoformat(),
                status=day.status,
                target_month=day.target_month,
                shift_month_id=day.shift_month_id,
                version=day.version,
                confirmed_at=day.confirmed_at,
                unconfirmed_reason=day.unconfirmed_reason,
                value_json=day.value_json,
                daily_content_hash=day.daily_content_hash,
            )
        except WorkLogError as error:
            raise WorkLogError(f"シフト公開 API の応答が不正です: {error.message}") from error
        if calculate_content_hash(value) != day.daily_content_hash:
            raise WorkLogError("シフト公開 API の日別内容ハッシュが一致しません。")

    def preview_weather_station(
        self, url: str, *, cancel_event: Event | None = None
    ) -> WeatherStationConfirmation:
        request = self.prepare_weather_station_preview(url)
        return self.fetch_weather_station_confirmation(request, cancel_event=cancel_event)

    def prepare_weather_station_preview(self, url: str) -> WeatherStationFetchRequest:
        try:
            reference = parse_jma_station_url(url)
        except JmaStationUrlError as error:
            raise WorkLogError(error.args[0]) from error
        timezone = self._business_timezone()
        current_date = self._clock().astimezone(timezone).date()
        year, month = self._previous_month(current_date)
        return WeatherStationFetchRequest(reference, year, month)

    def prepare_weather_station_reconfirmation(
        self, station: WeatherStationRecord
    ) -> WeatherStationFetchRequest:
        if not station.is_active:
            raise WorkLogError("有効な観測地点が見つかりません。")
        current_date = self._clock().astimezone(self._business_timezone()).date()
        year, month = self._previous_month(current_date)
        return WeatherStationFetchRequest(
            station.reference,
            year,
            month,
            station.jma_station_name,
            tuple(station.observed_fields),
        )

    def fetch_weather_station_confirmation(
        self,
        request: WeatherStationFetchRequest,
        *,
        cancel_event: Event | None = None,
    ) -> WeatherStationConfirmation:
        if self._weather_fetcher is None:
            raise WorkLogError("気象庁の日別値取得機能が設定されていません。")
        if cancel_event is not None and cancel_event.is_set():
            raise WorkLogError("観測地点の確認を取り消しました。")
        try:
            page = self._weather_fetcher.fetch_daily_page(
                request.reference,
                request.year,
                request.month,
                expected_station_name=request.expected_station_name,
                expected_observed_fields=request.expected_observed_fields,
                cancel_event=cancel_event,
            )
        except WeatherFetchError as error:
            raise WorkLogError(f"観測地点を確認できませんでした: {error}") from error
        if cancel_event is not None and cancel_event.is_set():
            raise WorkLogError("観測地点の確認を取り消しました。")
        return WeatherStationConfirmation(
            request.reference,
            page.station_name,
            page.year,
            page.month,
            page.observed_fields,
            page.all_blank_fields,
        )

    def register_weather_station(
        self,
        confirmation: WeatherStationConfirmation,
        display_name: str,
        excluded_fields: frozenset[WeatherField] = frozenset(),
    ) -> WeatherStationRecord:
        name = self._validate_weather_station_name(display_name)
        repository = self._require_weather_repository()
        duplicates = any(
            item.reference == confirmation.reference
            for item in repository.list_weather_stations(include_inactive=True)
        )
        if duplicates:
            raise WorkLogError("この観測地点はすでに登録されています。")
        observed_fields = self._confirmed_weather_fields(confirmation, excluded_fields)
        confirmed_at = self._clock().strftime(_UTC_FORMAT)
        station = WeatherStationRecord(
            str(uuid4()),
            confirmation.reference,
            confirmation.station_name,
            name,
            observed_fields,
            confirmed_at,
            True,
        )
        with repository.transaction():
            repository.insert_weather_station(station)
        return station

    def update_weather_station_name(self, station_id: str, display_name: str) -> None:
        name = self._validate_weather_station_name(display_name)
        repository = self._require_weather_repository()
        with repository.transaction():
            repository.update_weather_station_name(station_id, name)

    def reconfirm_weather_station(
        self, station_id: str, *, cancel_event: Event | None = None
    ) -> WeatherStationConfirmation:
        station = self._require_weather_repository().get_weather_station(station_id)
        if station is None or not station.is_active:
            raise WorkLogError("有効な観測地点が見つかりません。")
        request = self.prepare_weather_station_reconfirmation(station)
        return self.fetch_weather_station_confirmation(request, cancel_event=cancel_event)

    def update_weather_station_observations(
        self,
        station_id: str,
        confirmation: WeatherStationConfirmation,
        excluded_fields: frozenset[WeatherField] = frozenset(),
    ) -> None:
        repository = self._require_weather_repository()
        station = repository.get_weather_station(station_id)
        if station is None or not station.is_active:
            raise WorkLogError("有効な観測地点が見つかりません。")
        if station.reference != confirmation.reference:
            raise WorkLogError("確認結果が観測地点と一致しません。")
        observed_fields = self._confirmed_weather_fields(confirmation, excluded_fields)
        with repository.transaction():
            repository.update_weather_station_observations(
                station_id,
                confirmation.station_name,
                observed_fields,
                self._clock().strftime(_UTC_FORMAT),
            )

    def disable_weather_station(self, station_id: str) -> None:
        repository = self._require_weather_repository()
        with repository.transaction():
            repository.disable_weather_station(station_id)

    @staticmethod
    def _previous_month(current_date: date) -> tuple[int, int]:
        if current_date.month == 1:
            return current_date.year - 1, 12
        return current_date.year, current_date.month - 1

    @staticmethod
    def _validate_weather_station_name(value: str) -> str:
        if type(value) is not str or not value.strip() or len(value.strip()) > 100:
            raise WorkLogError("観測地点名は 1〜100 文字で指定してください。")
        return value.strip()

    @staticmethod
    def _confirmed_weather_fields(
        confirmation: WeatherStationConfirmation,
        excluded_fields: frozenset[WeatherField],
    ) -> frozenset[WeatherField]:
        observed_fields = confirmation.observed_fields
        if not observed_fields or not excluded_fields <= confirmation.all_blank_fields:
            raise WorkLogError("観測項目の確認内容が不正です。")
        if not confirmation.all_blank_fields <= observed_fields:
            raise WorkLogError("観測項目の空欄警告が確認内容と一致しません。")
        result = observed_fields - excluded_fields
        if confirmation.reference.station_kind is JmaStationKind.AMEDAS:
            result -= {WeatherField.WEATHER_DAY, WeatherField.WEATHER_NIGHT}
        return frozenset(result)

    @staticmethod
    def _active_weather_station(
        stations: dict[str, WeatherStationRecord], station_id: str | None
    ) -> WeatherStationRecord | None:
        if station_id is None:
            return None
        station = stations.get(station_id)
        if station is None or not station.is_active:
            raise WorkLogError("割当先に有効な観測地点を指定してください。")
        return station

    def _require_weather_repository(self) -> WeatherStationRepository:
        if self._weather_repository is None:
            raise WorkLogError("観測地点の設定機能がありません。")
        return self._weather_repository

    def get_client_meter_settings(self, client_id: str) -> ClientMeterSettings:
        self._require_existing_client(client_id)
        repository = self._require_meter_settings_repository()
        permissions = tuple(repository.list_client_meter_permissions(client_id))
        items = tuple(repository.list_client_meter_items(client_id))
        if self._meter_reader_factory is None:
            return ClientMeterSettings(
                permissions, items, None, None, "検針データの公開読取 API が設定されていません。"
            )
        try:
            reader = self._meter_reader_factory(self._business_timezone())
            description = reader.describe()
            catalog = reader.list_catalog()
        except MeterPublicApiError as error:
            return ClientMeterSettings(permissions, items, None, None, str(error))
        except WorkLogError as error:
            return ClientMeterSettings(permissions, items, None, None, error.message)

        permission_warnings = self._meter_permission_warnings(
            permissions, description.source_series_id, catalog
        )
        item_warnings = self._meter_item_warnings(
            items, permissions, description.source_series_id, catalog
        )
        return ClientMeterSettings(
            permissions,
            items,
            description,
            catalog,
            None,
            item_warnings,
            permission_warnings,
        )

    def preview_meter_import(self, journal_id: str) -> tuple[MeterImportPreviewItem, ...]:
        journal = self._journals.get_journal_by_id(journal_id)
        if journal is None:
            raise WorkLogError("日誌が見つかりません。")
        self._require_active_client(journal.client_id)
        timezone = self._business_timezone()
        if journal.business_date > utc_now().astimezone(timezone).date():
            raise WorkLogError("未来の業務日の検針値は取得できません。")
        repository = self._require_meter_settings_repository()
        items = repository.list_client_meter_items(journal.client_id)
        permissions = {
            (permission.source_series_id, permission.measurement_definition_id)
            for permission in repository.list_client_meter_permissions(journal.client_id)
        }
        if not items:
            return ()
        if self._meter_reader_factory is None:
            return tuple(
                MeterImportPreviewItem(item, None, None, None, "検針読取 API が未設定です。")
                for item in items
            )
        try:
            reader = self._meter_reader_factory(timezone)
            description = reader.describe()
            catalog = reader.list_catalog()
            definitions = {item.measurement_definition_id: item for item in catalog.definitions}
            formulas = {item.formula_id: item for item in catalog.formulas}
            preliminary_errors = {
                item.item_id: self._meter_import_target_error(
                    item, description.source_series_id, definitions, formulas
                )
                for item in items
            }
            eligible = [item for item in items if preliminary_errors[item.item_id] is None]
            response = (
                reader.read_values(
                    MeterPublicReadRequest(
                        journal.business_date,
                        tuple(
                            MeterPublicReadItem(
                                MeterPublicTargetType(item.target_type),
                                item.target_id,
                                MeterPublicValueKind(item.value_kind),
                                item.show_on_reading_days_only,
                            )
                            for item in eligible
                        ),
                    )
                )
                if eligible
                else None
            )
        except MeterPublicApiError as api_error:
            return tuple(
                MeterImportPreviewItem(item, None, None, None, f"取得失敗: {api_error}")
                for item in items
            )
        if response is not None:
            if response.description.source_series_id != description.source_series_id:
                return tuple(
                    MeterImportPreviewItem(
                        item, None, None, None, "取得中に検針 DB の系統が変更されました。"
                    )
                    for item in items
                )
            if len(response.values) != len(eligible):
                raise WorkLogError("検針値の応答件数が要求と一致しません。")
            description = response.description
            definitions = {
                item.measurement_definition_id: item for item in response.catalog.definitions
            }
            formulas = {item.formula_id: item for item in response.catalog.formulas}
        values = dict(
            zip(
                (item.item_id for item in eligible),
                response.values if response else (),
                strict=True,
            )
        )
        preview: list[MeterImportPreviewItem] = []
        for item in items:
            value = values.get(item.item_id)
            error = preliminary_errors[item.item_id]
            purpose: str | None = None
            if error is not None:
                pass
            elif value is None:
                raise WorkLogError("検針値の応答がありません。")
            elif (
                value.target_type.value != item.target_type
                or value.target_id != item.target_id
                or value.value_kind.value != item.value_kind
            ):
                raise WorkLogError("検針値の応答対象が要求と一致しません。")
            elif target_error := self._meter_import_target_error(
                item, description.source_series_id, definitions, formulas
            ):
                error = target_error
            elif item.target_type == "definition":
                definition = definitions.get(item.target_id)
                if definition is None:
                    raise WorkLogError("検針値の測定定義が見つかりません。")
                if value.used_measurement_definition_ids != (item.target_id,):
                    raise WorkLogError("検針値の使用元測定定義が不正です。")
                purpose = definition.purpose.value
            else:
                formula = formulas.get(item.target_id)
                if formula is None or not value.used_formula_versions:
                    error = "取得元で削除・無効化"
                else:
                    purpose = formula.purpose.value
                    version_ids = {
                        definition_id
                        for version in value.used_formula_versions
                        for definition_id in version.measurement_definition_ids
                    }
                    if (
                        any(
                            version.formula_id != item.target_id
                            for version in value.used_formula_versions
                        )
                        or version_ids != set(value.used_measurement_definition_ids)
                        or not version_ids
                    ):
                        raise WorkLogError("集計式の使用元測定定義が不正です。")
            if error is None and value is not None:
                unpermitted = sorted(
                    definition_id
                    for definition_id in value.used_measurement_definition_ids
                    if (item.source_series_id, definition_id) not in permissions
                )
                if unpermitted:
                    error = "未許可の測定定義: " + "、".join(unpermitted)
            preview.append(
                MeterImportPreviewItem(
                    item, description, purpose, value if error is None else None, error
                )
            )
        return tuple(preview)

    def get_journal_meter_items(self, journal_id: str) -> list[JournalMeterItemRecord]:
        journal = self._journals.get_journal_by_id(journal_id)
        if journal is None:
            raise WorkLogError("日誌が見つかりません。")
        self._require_existing_client(journal.client_id)
        return self._journals.list_journal_meter_items(journal_id)

    def recompare_journal_meter_items(
        self, journal_id: str
    ) -> tuple[JournalMeterItemComparison, ...]:
        plan = self.prepare_journal_meter_comparison(journal_id)
        return self.complete_journal_meter_comparison(
            plan, self.fetch_journal_meter_comparison(plan)
        )

    def prepare_journal_meter_comparison(self, journal_id: str) -> JournalMeterComparisonPlan:
        journal = self._journals.get_journal_by_id(journal_id)
        if journal is None:
            raise WorkLogError("日誌が見つかりません。")
        self._require_existing_client(journal.client_id)
        items = tuple(self._journals.list_journal_meter_items(journal_id))
        permissions: frozenset[tuple[str, str]] = frozenset()
        if items:
            repository = self._require_meter_settings_repository()
            permissions = frozenset(
                (permission.source_series_id, permission.measurement_definition_id)
                for permission in repository.list_client_meter_permissions(journal.client_id)
            )
        return JournalMeterComparisonPlan(
            journal,
            items,
            permissions,
            tuple(
                self._journals.get_latest_journal_meter_item_review(item.journal_meter_item_id)
                for item in items
            ),
            self._business_timezone(),
        )

    def get_revoked_journal_meter_items(
        self, journal_id: str
    ) -> tuple[JournalMeterItemRecord, ...]:
        plan = self.prepare_journal_meter_comparison(journal_id)
        return tuple(
            item
            for item in plan.items
            if not _has_meter_submission_permission(item, plan.permissions)
        )

    def fetch_journal_meter_comparison(
        self, plan: JournalMeterComparisonPlan
    ) -> tuple[JournalMeterItemComparison, ...]:
        items = plan.items
        if not items:
            return ()
        if self._meter_reader_factory is None:
            return tuple(
                self._failed_meter_comparison(item, "検針読取 API が未設定です。") for item in items
            )

        preliminary: dict[str, JournalMeterItemComparison] = {}
        try:
            reader = self._meter_reader_factory(plan.timezone)
            description = reader.describe()
            catalog = reader.list_catalog()
            definitions = {
                definition.measurement_definition_id: definition
                for definition in catalog.definitions
            }
            formulas = {formula.formula_id: formula for formula in catalog.formulas}
            requested: list[JournalMeterItemRecord] = []
            for item in items:
                if item.source_series_id != description.source_series_id:
                    preliminary[item.journal_meter_item_id] = self._missing_meter_comparison(
                        item, "別系統"
                    )
                elif (item.target_type == "definition" and item.target_id not in definitions) or (
                    item.target_type == "formula" and item.target_id not in formulas
                ):
                    preliminary[item.journal_meter_item_id] = self._missing_meter_comparison(item)
                else:
                    requested.append(item)

            response = (
                reader.read_values(
                    MeterPublicReadRequest(
                        plan.journal.business_date,
                        tuple(
                            MeterPublicReadItem(
                                MeterPublicTargetType(item.target_type),
                                item.target_id,
                                MeterPublicValueKind(item.value_kind),
                                item.show_on_reading_days_only,
                            )
                            for item in requested
                        ),
                    )
                )
                if requested
                else None
            )
        except MeterPublicApiError as error:
            return tuple(self._failed_meter_comparison(item, str(error)) for item in items)

        latest_by_id: dict[str, JournalMeterItemComparison] = dict(preliminary)
        if response is not None:
            if response.description.source_series_id != description.source_series_id:
                return tuple(
                    self._failed_meter_comparison(
                        item, "再比較中に検針 DB の系統が変更されました。"
                    )
                    for item in items
                )
            description = response.description
            if len(response.values) != len(requested):
                raise WorkLogError("検針値の応答件数が要求と一致しません。")
            definitions = {
                definition.measurement_definition_id: definition
                for definition in response.catalog.definitions
            }
            formulas = {formula.formula_id: formula for formula in response.catalog.formulas}
            values = dict(
                zip(
                    (item.journal_meter_item_id for item in requested),
                    response.values,
                    strict=True,
                )
            )
            for item in requested:
                value = values[item.journal_meter_item_id]
                if (item.target_type == "definition" and item.target_id not in definitions) or (
                    item.target_type == "formula" and item.target_id not in formulas
                ):
                    latest_by_id[item.journal_meter_item_id] = self._missing_meter_comparison(item)
                    continue
                if (
                    value.target_type.value != item.target_type
                    or value.target_id != item.target_id
                    or value.value_kind.value != item.value_kind
                ):
                    latest_by_id[item.journal_meter_item_id] = self._failed_meter_comparison(
                        item, "検針値の応答対象が要求と一致しません。"
                    )
                    continue
                latest_by_id[item.journal_meter_item_id] = self._build_meter_comparison(
                    item,
                    value,
                    description,
                    definitions.get(item.target_id),
                    formulas.get(item.target_id),
                    plan.permissions,
                )

        for item in items:
            latest_by_id.setdefault(
                item.journal_meter_item_id,
                self._failed_meter_comparison(item, "最新値を取得できませんでした。"),
            )
        return tuple(latest_by_id[item.journal_meter_item_id] for item in items)

    def complete_journal_meter_comparison(
        self,
        plan: JournalMeterComparisonPlan,
        comparisons: tuple[JournalMeterItemComparison, ...],
    ) -> tuple[JournalMeterItemComparison, ...]:
        if self.prepare_journal_meter_comparison(plan.journal.journal_id) != plan:
            raise WorkLogError("検針データまたは確認内容が変更されています。再確認してください。")
        if tuple(comparison.item for comparison in comparisons) != plan.items:
            raise WorkLogError("検針の比較結果が要求と一致しません。")
        return tuple(
            self._apply_latest_meter_review(comparison, review)
            for comparison, review in zip(comparisons, plan.reviews, strict=True)
        )

    @staticmethod
    def _failed_meter_comparison(
        item: JournalMeterItemRecord, error: str
    ) -> JournalMeterItemComparison:
        return JournalMeterItemComparison(
            item,
            JournalMeterComparisonState.RETRIEVAL_FAILED,
            None,
            None,
            None,
            None,
            error,
            False,
            False,
        )

    @staticmethod
    def _missing_meter_comparison(
        item: JournalMeterItemRecord, detail: str | None = None
    ) -> JournalMeterItemComparison:
        return JournalMeterItemComparison(
            item,
            JournalMeterComparisonState.SOURCE_MISSING,
            None,
            None,
            None,
            detail or "取得元で削除・無効化されています。",
            None,
            False,
            False,
        )

    def _build_meter_comparison(
        self,
        item: JournalMeterItemRecord,
        value: MeterPublicValue,
        description: MeterPublicApiDescription,
        definition: MeterPublicDefinition | None,
        formula: MeterPublicFormula | None,
        permissions: frozenset[tuple[str, str]],
    ) -> JournalMeterItemComparison:
        if item.target_type == "definition" and definition is None:
            return self._missing_meter_comparison(item)
        if item.target_type == "formula" and formula is None:
            return self._missing_meter_comparison(item)

        try:
            value_json, comparison_hash, sources = serialize_meter_value(value)
            validate_meter_value(json.loads(value_json), item.value_kind)
        except ValueError as error:
            return self._failed_meter_comparison(item, f"検針値を比較できません: {error}")
        if (
            value.period_start_date.isoformat() != item.period_start_date
            or value.period_end_date.isoformat() != item.period_end_date
        ):
            return self._failed_meter_comparison(item, "再比較の対象期間が写しと一致しません。")
        source_ids = {source.measurement_definition_id for source in sources}
        formula_has_active_version = True
        if item.target_type == "definition":
            assert definition is not None
            if value.used_measurement_definition_ids != (item.target_id,):
                return self._failed_meter_comparison(item, "測定定義の使用元が不正です。")
            source_missing = not definition.is_active
        else:
            assert formula is not None
            source_missing = not value.used_formula_versions
            formula_has_active_version = bool(value.used_formula_versions)
            if any(version.formula_id != item.target_id for version in value.used_formula_versions):
                return self._failed_meter_comparison(item, "集計式の使用版が不正です。")
            if source_ids != set(value.used_measurement_definition_ids):
                return self._failed_meter_comparison(item, "集計式の使用元が不正です。")

        permission_revoked = any(
            (item.source_series_id, source_id) not in permissions
            for source_id in source_ids
            | {source.measurement_definition_id for source in item.sources}
        )
        latest_item: JournalMeterItemRecord | None = None
        latest_hash: str | None = comparison_hash
        if source_missing:
            state = JournalMeterComparisonState.SOURCE_MISSING
            detail = "取得元で無効化されています。"
            if item.target_type == "formula" and not formula_has_active_version:
                latest_hash = None
        else:
            state = (
                JournalMeterComparisonState.MATCH
                if comparison_hash == item.comparison_hash
                else JournalMeterComparisonState.CHANGED
            )
            detail = None
        information = format_meter_information(value.information)
        if information:
            detail = f"{detail} / {information}" if detail else information

        if sources and formula_has_active_version:
            latest_item = replace(
                item,
                source_schema_version=description.schema_version,
                source_api_version=description.api_version,
                period_start_date=value.period_start_date.isoformat(),
                period_end_date=value.period_end_date.isoformat(),
                retrieved_at=utc_now().strftime(_UTC_FORMAT),
                value_json=value_json,
                comparison_hash=comparison_hash,
                sources=sources,
            )
        can_update = (
            latest_item is not None
            and state
            in {
                JournalMeterComparisonState.CHANGED,
                JournalMeterComparisonState.SOURCE_MISSING,
            }
            and not permission_revoked
            and formula_has_active_version
        )
        return JournalMeterItemComparison(
            item,
            state,
            latest_item,
            value_json,
            latest_hash,
            detail,
            None,
            permission_revoked,
            can_update,
        )

    @staticmethod
    def _apply_latest_meter_review(
        comparison: JournalMeterItemComparison, review: JournalMeterItemReviewRecord | None
    ) -> JournalMeterItemComparison:
        if comparison.state is JournalMeterComparisonState.RETRIEVAL_FAILED:
            return comparison
        confirmed = (
            review is not None
            and review.selection == "kept"
            and review.reviewed_latest_hash == comparison.latest_comparison_hash
            and comparison.state
            in {
                JournalMeterComparisonState.CHANGED,
                JournalMeterComparisonState.SOURCE_MISSING,
            }
        )
        return replace(comparison, confirmed=confirmed)

    def stage_latest_meter_item(
        self, journal_id: str, comparison: JournalMeterItemComparison
    ) -> tuple[JournalMeterItemRecord, JournalMeterItemReviewInput]:
        journal = self._journals.get_journal_by_id(journal_id)
        if journal is None:
            raise WorkLogError("日誌が見つかりません。")
        self._require_active_client(journal.client_id)
        if not comparison.can_update or comparison.latest_item is None:
            raise WorkLogError("最新値へ更新できない検針項目です。")
        current = next(
            (
                item
                for item in self._journals.list_journal_meter_items(journal_id)
                if item.journal_meter_item_id == comparison.item.journal_meter_item_id
            ),
            None,
        )
        if current is None or current != comparison.item:
            raise WorkLogError("検針データが変更されています。再確認してください。")
        self._validate_journal_meter_items(journal, [current], [comparison.latest_item])
        if comparison.latest_comparison_hash is None:
            raise WorkLogError("最新値の比較用ハッシュがありません。")
        return (
            comparison.latest_item,
            JournalMeterItemReviewInput(
                current.journal_meter_item_id,
                "updated",
                comparison.state.value,
                comparison.latest_comparison_hash,
            ),
        )

    def keep_journal_meter_item(
        self,
        journal_id: str,
        comparison: JournalMeterItemComparison,
        staff_id: str,
    ) -> None:
        journal = self._journals.get_journal_by_id(journal_id)
        if journal is None:
            raise WorkLogError("日誌が見つかりません。")
        self._require_active_client(journal.client_id)
        staff = self._require_active_staff(staff_id)
        if comparison.state not in {
            JournalMeterComparisonState.CHANGED,
            JournalMeterComparisonState.SOURCE_MISSING,
        }:
            raise WorkLogError("差分または取得元の無効化がある項目だけ確認できます。")
        current = next(
            (
                item
                for item in self._journals.list_journal_meter_items(journal_id)
                if item.journal_meter_item_id == comparison.item.journal_meter_item_id
            ),
            None,
        )
        if current is None or current != comparison.item:
            raise WorkLogError("検針データが変更されています。再確認してください。")
        reviewed_at = utc_now().strftime(_UTC_FORMAT)
        with self._journals.transaction():
            self._journals.create_journal_meter_item_review(
                current.journal_meter_item_id,
                selection="kept",
                comparison_state=comparison.state.value,
                reviewed_latest_hash=comparison.latest_comparison_hash,
                staff_id=staff.staff_id,
                staff_name=staff.display_name,
                reviewed_at=reviewed_at,
            )

    def format_meter_item(self, value_json: str, value_kind: str) -> str:
        return format_meter_value(value_json, value_kind, self._business_timezone())

    def format_meter_preview(self, preview: MeterImportPreviewItem) -> str:
        if preview.value is None:
            raise WorkLogError("表示する検針値がありません。")
        try:
            value_json, _, _ = serialize_meter_value(preview.value)
            display = self.format_meter_item(value_json, preview.item.value_kind)
            information = format_meter_information(preview.value.information)
            return f"{display} / {information}" if information else display
        except ValueError as error:
            raise WorkLogError(f"検針値を表示できません: {error}") from error

    def merge_meter_import(
        self,
        journal_id: str,
        current: list[JournalMeterItemRecord],
        selected: Sequence[MeterImportPreviewItem],
    ) -> list[JournalMeterItemRecord]:
        journal = self._journals.get_journal_by_id(journal_id)
        if journal is None:
            raise WorkLogError("日誌が見つかりません。")
        self._require_active_client(journal.client_id)
        merged = list(current)
        positions = {
            (item.source_series_id, item.target_type, item.target_id, item.value_kind): index
            for index, item in enumerate(merged)
        }
        selected_keys: set[tuple[str, str, str, str]] = set()
        retrieved_at = utc_now().strftime(_UTC_FORMAT)
        for preview in selected:
            item, description, value = preview.item, preview.description, preview.value
            if (
                preview.error is not None
                or description is None
                or value is None
                or preview.purpose is None
                or item.client_id != journal.client_id
                or item.source_series_id != description.source_series_id
                or (item.target_type, item.target_id, item.value_kind)
                != (value.target_type.value, value.target_id, value.value_kind.value)
            ):
                raise WorkLogError("選択できない検針項目が含まれています。")
            key = (item.source_series_id, item.target_type, item.target_id, item.value_kind)
            if key in selected_keys:
                raise WorkLogError("検針項目が重複しています。")
            selected_keys.add(key)
            index = positions.get(key)
            try:
                value_json, comparison_hash, sources = serialize_meter_value(value)
            except ValueError as error:
                raise WorkLogError(f"検針値を保存形式に変換できません: {error}") from error
            snapshot = JournalMeterItemRecord(
                journal_meter_item_id=(
                    merged[index].journal_meter_item_id if index is not None else str(uuid4())
                ),
                client_meter_item_id=item.item_id,
                display_order=index if index is not None else len(merged),
                label=item.label,
                value_kind=item.value_kind,
                target_type=item.target_type,
                target_id=item.target_id,
                purpose=preview.purpose,
                show_on_reading_days_only=item.show_on_reading_days_only,
                source_series_id=item.source_series_id,
                source_schema_version=description.schema_version,
                source_api_version=description.api_version,
                period_start_date=value.period_start_date.isoformat(),
                period_end_date=value.period_end_date.isoformat(),
                retrieved_at=retrieved_at,
                value_json=value_json,
                comparison_hash=comparison_hash,
                sources=sources,
            )
            if index is None:
                positions[key] = len(merged)
                merged.append(snapshot)
            else:
                merged[index] = snapshot
        return [replace(item, display_order=order) for order, item in enumerate(merged)]

    @staticmethod
    def _meter_import_target_error(
        item: ClientMeterItemRecord,
        source_series_id: str,
        definitions: dict[str, MeterPublicDefinition],
        formulas: dict[str, MeterPublicFormula],
    ) -> str | None:
        if item.source_series_id != source_series_id:
            return "取得元で削除・無効化 (別系統)"
        if item.target_type == MeterPublicTargetType.FORMULA:
            formula = formulas.get(item.target_id)
            if formula is None:
                return "取得元で削除・無効化"
            if (
                item.show_on_reading_days_only
                and formula.cycle_group is MeterPublicFormulaCycleGroup.DAILY
            ):
                return "日次の対象には検針日のみ表示を設定できません。"
            return None
        definition = definitions.get(item.target_id)
        if definition is None or not definition.is_active:
            return "取得元で削除・無効化"
        if item.show_on_reading_days_only and definition.reading_cycle in {
            MeterPublicReadingCycle.DAILY_1X,
            MeterPublicReadingCycle.DAILY_2X,
            MeterPublicReadingCycle.DAILY_3X,
        }:
            return "日次の対象には検針日のみ表示を設定できません。"
        if item.value_kind in (MeterPublicValueKind.PERIOD_TOTAL, MeterPublicValueKind.DAILY_USAGE):
            valid = (
                definition.calculation_method is MeterPublicCalculationMethod.DELTA
                and definition.value_schema is MeterPublicValueSchema.DECIMAL_STRING
            )
        elif item.value_kind == MeterPublicValueKind.DAY_READINGS:
            valid = True
        else:
            valid = definition.value_schema is MeterPublicValueSchema.DECIMAL_STRING and (
                definition.calculation_method is MeterPublicCalculationMethod.RAW_ONLY
                or (
                    definition.calculation_method is MeterPublicCalculationMethod.DELTA
                    and definition.reading_cycle
                    in {
                        MeterPublicReadingCycle.DAILY_1X,
                        MeterPublicReadingCycle.DAILY_2X,
                        MeterPublicReadingCycle.DAILY_3X,
                    }
                )
            )
        return None if valid else "検針対象と値の種類の組み合わせが変更されています。"

    def save_client_meter_settings(
        self,
        client_id: str,
        source_series_id: str,
        permission_ids: list[str],
        items: list[ClientMeterItemRecord],
    ) -> None:
        self._require_active_client(client_id)
        repository = self._require_meter_settings_repository()
        if self._meter_reader_factory is None:
            raise WorkLogError("検針 DB を読み取れないため、対象を追加・編集できません。")
        try:
            reader = self._meter_reader_factory(self._business_timezone())
            description = reader.describe()
            catalog = reader.list_catalog()
        except MeterPublicApiError as error:
            raise WorkLogError(f"検針 DB を読み取れないため保存できません: {error}") from error
        if description.source_series_id != source_series_id:
            raise WorkLogError("検針 DB の系統が変更されています。設定を再読み込みしてください。")
        if any(not item.strip() for item in permission_ids):
            raise WorkLogError("提出許可の測定定義が不正または重複しています。")
        if len(set(permission_ids)) != len(permission_ids):
            raise WorkLogError("提出許可の測定定義が不正または重複しています。")

        existing_permissions = repository.list_client_meter_permissions(client_id)
        current_permissions = {
            permission.measurement_definition_id: permission
            for permission in existing_permissions
            if permission.source_series_id == source_series_id
        }
        catalog_definition_ids = {
            definition.measurement_definition_id for definition in catalog.definitions
        }
        if any(
            definition_id not in catalog_definition_ids and definition_id not in current_permissions
            for definition_id in permission_ids
        ):
            raise WorkLogError("提出許可の測定定義が検針 DB の対象一覧にありません。")

        existing_items = repository.list_client_meter_items(client_id)
        normalized_items = self._normalize_client_meter_items(
            client_id, items, source_series_id, catalog, existing_items
        )
        saved_at = utc_now().strftime(_UTC_FORMAT)
        permissions = [
            ClientMeterPermissionRecord(
                client_id,
                source_series_id,
                measurement_definition_id,
                current_permissions.get(
                    measurement_definition_id,
                    ClientMeterPermissionRecord(
                        client_id, source_series_id, measurement_definition_id, saved_at
                    ),
                ).created_at,
            )
            for measurement_definition_id in permission_ids
        ]
        with repository.transaction():
            repository.replace_client_meter_permissions(client_id, source_series_id, permissions)
            repository.replace_client_meter_items(client_id, normalized_items)

    def delete_client_meter_permission(
        self, client_id: str, source_series_id: str, measurement_definition_id: str
    ) -> None:
        self._require_active_client(client_id)
        repository = self._require_meter_settings_repository()
        if not source_series_id or not measurement_definition_id:
            raise WorkLogError("削除する提出許可が不正です。")
        with repository.transaction():
            repository.delete_client_meter_permission(
                client_id, source_series_id, measurement_definition_id
            )

    def delete_client_meter_item(self, client_id: str, item_id: str) -> None:
        self._require_active_client(client_id)
        repository = self._require_meter_settings_repository()
        if not item_id:
            raise WorkLogError("削除する記載項目が不正です。")
        with repository.transaction():
            repository.delete_client_meter_item(client_id, item_id)

    def _require_meter_settings_repository(self) -> MeterSettingsRepository:
        if self._meter_settings_repository is None:
            raise WorkLogError("検針項目の設定を保存する Repository がありません。")
        return self._meter_settings_repository

    @staticmethod
    def _meter_permission_warnings(
        permissions: tuple[ClientMeterPermissionRecord, ...],
        current_series_id: str,
        catalog: MeterPublicCatalog,
    ) -> tuple[tuple[str, str, str], ...]:
        definitions = {item.measurement_definition_id: item for item in catalog.definitions}
        warnings: list[tuple[str, str, str]] = []
        for permission in permissions:
            if permission.source_series_id != current_series_id:
                message = "別系統"
            else:
                definition = definitions.get(permission.measurement_definition_id)
                message = (
                    "取得元で削除・無効化"
                    if definition is None
                    else "測定定義が無効"
                    if not definition.is_active
                    else ""
                )
            if message:
                warnings.append(
                    (
                        permission.source_series_id,
                        permission.measurement_definition_id,
                        message,
                    )
                )
        return tuple(warnings)

    @staticmethod
    def _meter_item_warnings(
        items: tuple[ClientMeterItemRecord, ...],
        permissions: tuple[ClientMeterPermissionRecord, ...],
        current_series_id: str,
        catalog: MeterPublicCatalog,
    ) -> tuple[tuple[str, str], ...]:
        definitions = {item.measurement_definition_id: item for item in catalog.definitions}
        formulas = {item.formula_id: item for item in catalog.formulas}
        permission_ids = {
            (permission.source_series_id, permission.measurement_definition_id)
            for permission in permissions
        }
        warnings: list[tuple[str, str]] = []
        for item in items:
            messages: list[str] = []
            if item.source_series_id != current_series_id:
                messages.append("別系統")
            elif item.target_type == MeterPublicTargetType.DEFINITION.value:
                definition = definitions.get(item.target_id)
                if definition is None:
                    messages.append("取得元で削除・無効化")
                elif not definition.is_active:
                    messages.append("測定定義が無効")
            else:
                formula = formulas.get(item.target_id)
                if formula is None:
                    messages.append("取得元で削除・無効化")
                else:
                    active_versions = [version for version in formula.versions if version.is_active]
                    latest_version = max(
                        formula.versions,
                        key=lambda version: version.effective_from_date,
                        default=None,
                    )
                    if latest_version is None or not latest_version.is_active:
                        messages.append("集計式が無効")
                    components = {
                        term.measurement_definition_id
                        for version in active_versions
                        for term in version.terms
                    }
                    unpermitted = sorted(
                        definition_id
                        for definition_id in components
                        if (item.source_series_id, definition_id) not in permission_ids
                    )
                    if unpermitted:
                        messages.append("未許可の構成項目: " + "、".join(unpermitted))
                    disabled = sorted(
                        definition_id
                        for definition_id in components
                        if definition_id not in definitions
                        or not definitions[definition_id].is_active
                    )
                    if disabled:
                        messages.append("削除・無効化された構成項目: " + "、".join(disabled))
            if messages:
                warnings.append((item.item_id, "、".join(messages)))
        return tuple(warnings)

    def _normalize_client_meter_items(
        self,
        client_id: str,
        items: list[ClientMeterItemRecord],
        source_series_id: str,
        catalog: MeterPublicCatalog,
        existing_items: list[ClientMeterItemRecord],
    ) -> list[ClientMeterItemRecord]:
        definitions = {item.measurement_definition_id: item for item in catalog.definitions}
        formulas = {item.formula_id: item for item in catalog.formulas}
        existing = {item.item_id: item for item in existing_items}
        item_ids: set[str] = set()
        targets: set[tuple[str, str, str, str]] = set()
        normalized: list[ClientMeterItemRecord] = []
        for order, item in enumerate(items):
            item_id = item.item_id.strip()
            label = item.label.strip()
            if (
                not item_id
                or item_id in item_ids
                or item.client_id != client_id
                or not item.source_series_id
                or not item.target_id.strip()
                or not label
                or type(item.show_on_reading_days_only) is not bool
            ):
                raise WorkLogError("検針の記載項目が不正または重複しています。")
            try:
                value_kind = MeterPublicValueKind(item.value_kind)
                target_type = MeterPublicTargetType(item.target_type)
            except ValueError as error:
                raise WorkLogError("検針の対象種別または値の種類が不正です。") from error
            key = (
                item.source_series_id,
                target_type.value,
                item.target_id.strip(),
                value_kind.value,
            )
            if key in targets:
                raise WorkLogError("同じ検針対象と値の種類を重複して設定できません。")
            targets.add(key)

            if item.source_series_id != source_series_id:
                previous = existing.get(item_id)
                if previous is None or previous.client_id != client_id:
                    raise WorkLogError("別系統の記載項目を新規追加できません。")
                if (
                    item.source_series_id,
                    item.target_type,
                    item.target_id,
                    item.value_kind,
                    item.show_on_reading_days_only,
                    item.label,
                ) != (
                    previous.source_series_id,
                    previous.target_type,
                    previous.target_id,
                    previous.value_kind,
                    previous.show_on_reading_days_only,
                    previous.label,
                ):
                    raise WorkLogError("別系統の記載項目は編集できません。")
            else:
                if target_type is MeterPublicTargetType.FORMULA:
                    formula = formulas.get(item.target_id)
                    if formula is None and item_id not in existing:
                        raise WorkLogError("集計式が検針 DB の対象一覧にありません。")
                    if value_kind not in {
                        MeterPublicValueKind.PERIOD_TOTAL,
                        MeterPublicValueKind.DAILY_USAGE,
                    }:
                        raise WorkLogError("集計式には期間使用量合計・当日使用量だけ設定できます。")
                    if formula is not None:
                        is_non_daily = formula.cycle_group is not MeterPublicFormulaCycleGroup.DAILY
                    else:
                        previous = existing.get(item_id)
                        is_non_daily = previous is not None and previous.show_on_reading_days_only
                else:
                    definition = definitions.get(item.target_id)
                    if definition is None and item_id not in existing:
                        raise WorkLogError("測定定義が検針 DB の対象一覧にありません。")
                    if definition is not None:
                        if (
                            value_kind
                            in {
                                MeterPublicValueKind.PERIOD_TOTAL,
                                MeterPublicValueKind.DAILY_USAGE,
                            }
                            and definition.calculation_method
                            is not MeterPublicCalculationMethod.DELTA
                        ):
                            raise WorkLogError(
                                "期間使用量合計・当日使用量には差分計算の測定定義だけ設定できます。"
                            )
                        if value_kind in {
                            MeterPublicValueKind.PERIOD_MAX,
                            MeterPublicValueKind.PERIOD_MIN,
                        } and not (
                            (
                                definition.calculation_method
                                is MeterPublicCalculationMethod.RAW_ONLY
                                and definition.value_schema is MeterPublicValueSchema.DECIMAL_STRING
                            )
                            or (
                                definition.calculation_method is MeterPublicCalculationMethod.DELTA
                                and definition.reading_cycle
                                in {
                                    MeterPublicReadingCycle.DAILY_1X,
                                    MeterPublicReadingCycle.DAILY_2X,
                                    MeterPublicReadingCycle.DAILY_3X,
                                }
                            )
                        ):
                            raise WorkLogError(
                                "期間最大値・最小値には実測値または日次使用量だけ設定できます。"
                            )
                        is_non_daily = definition.reading_cycle not in {
                            MeterPublicReadingCycle.DAILY_1X,
                            MeterPublicReadingCycle.DAILY_2X,
                            MeterPublicReadingCycle.DAILY_3X,
                        }
                    else:
                        previous = existing.get(item_id)
                        is_non_daily = previous is not None and previous.show_on_reading_days_only
                if item.show_on_reading_days_only and not is_non_daily:
                    raise WorkLogError("検針日のみ表示は週次・月次・隔月の対象にだけ設定できます。")
            item_ids.add(item_id)
            normalized.append(
                ClientMeterItemRecord(
                    item_id,
                    client_id,
                    item.source_series_id,
                    target_type.value,
                    item.target_id.strip(),
                    value_kind.value,
                    item.show_on_reading_days_only,
                    label,
                    order,
                )
            )
        return normalized

    def list_clients(self) -> list[ClientRecord]:
        return sorted(
            self._common_settings.list_clients(include_inactive=True),
            key=lambda client: (client.display_order, client.display_name, client.client_id),
        )

    def list_staff(self) -> list[StaffRecord]:
        return sorted(
            (staff for staff in self._common_settings.list_staff() if staff.is_active),
            key=lambda staff: (staff.display_name, staff.staff_id),
        )

    def list_handover_notes(
        self,
        staff_id: str | None = None,
        *,
        include_completed: bool = False,
        search_text: str = "",
    ) -> list[HandoverNoteRecord]:
        if staff_id is not None:
            self._require_active_staff(staff_id)
        if type(include_completed) is not bool:
            raise WorkLogError("申し送りの検索条件が不正です。")
        return self._journals.list_handover_notes(
            staff_id,
            include_completed=include_completed,
            search_text=search_text.strip(),
        )

    def count_unread_handover_notes(self, staff_id: str) -> int:
        self._require_active_staff(staff_id)
        count = self._journals.count_unread_handover_notes(staff_id)
        if type(count) is not int or count < 0:
            raise WorkLogError("申し送りの未読件数を取得できません。")
        return count

    def create_handover_note(
        self, content: str, due_date: date | None, staff_id: str
    ) -> HandoverNoteRecord:
        actor = self._require_active_staff(staff_id)
        normalized_content = self._validate_handover_content(content)
        self._validate_handover_due_date(due_date)
        note_id = str(uuid4())
        changed_at = utc_now().strftime(_UTC_FORMAT)
        with self._journals.transaction():
            self._journals.create_handover_note(
                note_id=note_id,
                content=normalized_content,
                due_date=due_date,
                staff_id=actor.staff_id,
                staff_name=actor.display_name,
                changed_at=changed_at,
            )
        note = self._journals.get_handover_note(note_id, actor.staff_id)
        if note is None:
            raise WorkLogError("登録した申し送りを読み込めません。")
        return note

    def update_handover_note(
        self, note_id: str, content: str, due_date: date | None, staff_id: str
    ) -> HandoverNoteRecord:
        actor = self._require_active_staff(staff_id)
        normalized_content = self._validate_handover_content(content)
        self._validate_handover_due_date(due_date)
        changed_at = utc_now().strftime(_UTC_FORMAT)
        with self._journals.transaction():
            current = self._require_handover_note(note_id)
            if current.state != "open":
                raise WorkLogError("完了済みの申し送りは編集できません。")
            if (normalized_content, due_date) != (current.content, current.due_date):
                self._journals.update_handover_note(
                    note_id=note_id,
                    content=normalized_content,
                    due_date=due_date,
                    staff_id=actor.staff_id,
                    staff_name=actor.display_name,
                    changed_at=changed_at,
                )
        updated = self._journals.get_handover_note(note_id, actor.staff_id)
        if updated is None:
            raise WorkLogError("更新した申し送りを読み込めません。")
        return updated

    def complete_handover_note(self, note_id: str, staff_id: str) -> None:
        self._change_handover_state(note_id, staff_id, "open", "complete")

    def reopen_handover_note(self, note_id: str, staff_id: str) -> None:
        self._change_handover_state(note_id, staff_id, "completed", "reopen")

    def delete_handover_note(self, note_id: str, staff_id: str) -> None:
        actor = self._require_active_staff(staff_id)
        changed_at = utc_now().strftime(_UTC_FORMAT)
        with self._journals.transaction():
            current = self._require_handover_note(note_id, staff_id)
            if current.state == "deleted":
                raise WorkLogError("申し送りは既に削除されています。")
            self._journals.delete_handover_note(
                note_id, actor.staff_id, actor.display_name, changed_at
            )

    def mark_handover_note_read(self, note_id: str, staff_id: str) -> None:
        self._require_active_staff(staff_id)
        with self._journals.transaction():
            current = self._require_handover_note(note_id, staff_id)
            if current.state != "open":
                raise WorkLogError("未完了の申し送りだけ既読にできます。")
            if current.read_at is None:
                self._journals.mark_handover_note_read(
                    note_id, staff_id, utc_now().strftime(_UTC_FORMAT)
                )

    def get_last_viewed_staff_id(self) -> str | None:
        if self._last_viewed_staff_id is not None and not any(
            staff.staff_id == self._last_viewed_staff_id and staff.is_active
            for staff in self._common_settings.list_staff(include_inactive=True)
        ):
            self._last_viewed_staff_id = None
            self._save_last_viewed_staff_id(None)
        return self._last_viewed_staff_id

    def set_last_viewed_staff_id(self, staff_id: str) -> None:
        staff = self._require_active_staff(staff_id)
        self._save_last_viewed_staff_id(staff.staff_id)
        self._last_viewed_staff_id = staff.staff_id

    def list_incident_staff(self) -> list[StaffRecord]:
        return sorted(
            self._common_settings.list_staff(include_inactive=True),
            key=lambda staff: (staff.display_name, staff.staff_id),
        )

    def list_journals(self, client_id: str) -> list[JournalListRecord]:
        if not client_id:
            raise WorkLogError("クライアントを選択してください。")
        return self._journals.list_journals(client_id)

    def search_journals(self, query: JournalSearchQuery) -> list[JournalSearchHit]:
        if not query.client_id:
            raise WorkLogError("クライアントを選択してください。")
        if (query.start_date is None) != (query.end_date is None):
            raise WorkLogError("検索期間の開始日と終了日を両方指定してください。")
        if query.start_date is not None and type(query.start_date) is not date:
            raise WorkLogError("検索期間の開始日が不正です。")
        if query.end_date is not None and type(query.end_date) is not date:
            raise WorkLogError("検索期間の終了日が不正です。")
        if (
            query.start_date is not None
            and query.end_date is not None
            and query.start_date > query.end_date
        ):
            raise WorkLogError("検索期間の開始日は終了日以前にしてください。")

        self._require_existing_client(query.client_id)
        terms = parse_search_terms(query.search_text)
        journals, template_sources = self._journals.list_journal_search_data(
            query.client_id, query.start_date, query.end_date
        )
        if not terms:
            return [
                JournalSearchHit(
                    journal.journal_id,
                    journal.business_date,
                    journal.revision,
                    journal.updated_at,
                    journal.updated_by_name,
                    (),
                )
                for journal in journals
            ]

        timezone = self._business_timezone()
        start_utc: datetime | None = None
        end_utc: datetime | None = None
        if query.start_date is not None and query.end_date is not None:
            try:
                start_utc = local_date_utc_range(query.start_date, timezone)[0]
                end_utc = local_date_utc_range(query.end_date, timezone)[1]
            except (OverflowError, ValueError) as error:
                raise WorkLogError("検索期間を業務タイムゾーンへ変換できません。") from error

        sources_by_journal: dict[str, list[JournalSearchSourceText]] = {
            journal.journal_id: [] for journal in journals
        }
        for source in template_sources:
            if source.journal_id in sources_by_journal:
                sources_by_journal[source.journal_id].append(source)

        for (
            journal_id,
            order,
            label,
            value_kind,
            value_json,
        ) in self._journals.list_journal_search_meter_items(
            query.client_id, query.start_date, query.end_date
        ):
            try:
                content: object = json.loads(value_json)
                if not _is_json_object(content):
                    raise ValueError("検針値がオブジェクトではありません。")
                validate_meter_value(content, value_kind)
                if content.get("status") == "検針日以外" or journal_id not in sources_by_journal:
                    continue
                text = format_meter_value(value_json, value_kind, timezone, for_search=True)
            except ValueError as error:
                raise WorkLogError("日誌の検針データが不正です。") from error
            sources_by_journal[journal_id].append(
                JournalSearchSourceText(
                    journal_id, "meter", f"検針『{label}』", f"{label} {text}", (1, 0, order)
                )
            )

        weather_labels = {
            "weather_day": ("天気概況 (昼)", 0),
            "weather_night": ("天気概況 (夜)", 1),
        }
        for journal_id, item_id, value_json in self._journals.list_journal_search_weather_items(
            query.client_id, query.start_date, query.end_date
        ):
            try:
                content: object = json.loads(value_json)
                if not _is_json_object(content):
                    raise ValueError("天気の値がオブジェクトではありません。")
                status = content.get("status")
                if not isinstance(status, str) or status not in {
                    "value",
                    "symbol_only",
                    "blank",
                    "not_observed",
                    "unrecognized",
                }:
                    raise ValueError("天気の状態が不正です。")
                if status != "value":
                    continue
                text = content.get("value")
                if not isinstance(text, str) or not text:
                    raise ValueError("天気概況の値が不正です。")
                label, order = weather_labels[item_id]
            except (ValueError, KeyError) as error:
                raise WorkLogError("日誌の天気データが不正です。") from error
            if journal_id in sources_by_journal:
                sources_by_journal[journal_id].append(
                    JournalSearchSourceText(journal_id, "weather", label, text, (1, 1, order))
                )

        for journal_id, value_json in self._journals.list_journal_search_shift_snapshots(
            query.client_id, query.start_date, query.end_date
        ):
            if journal_id in sources_by_journal:
                try:
                    text = format_shift_snapshot(value_json)
                except WorkLogError as error:
                    raise WorkLogError("日誌のシフト写しが不正です。") from error
                sources_by_journal[journal_id].append(
                    JournalSearchSourceText(journal_id, "shift", "勤務者 (シフト)", text, (1, 2, 0))
                )

        incidents = self._journals.list_journal_search_incidents(
            query.client_id,
            None if start_utc is None else start_utc.strftime(_UTC_FORMAT),
            None if end_utc is None else end_utc.strftime(_UTC_FORMAT),
        )
        self._append_incident_search_sources(incidents, journals, sources_by_journal, timezone)

        hits: list[JournalSearchHit] = []
        for journal in journals:
            sources = sorted(
                sources_by_journal[journal.journal_id], key=lambda source: source.order_key
            )
            matches = match_search_texts([source.text for source in sources], terms)
            if matches is None:
                continue
            hits.append(
                JournalSearchHit(
                    journal_id=journal.journal_id,
                    business_date=journal.business_date,
                    revision=journal.revision,
                    updated_at=journal.updated_at,
                    updated_by_name=journal.updated_by_name,
                    matches=tuple(
                        JournalSearchMatch(
                            source_type=sources[match.source_index].source_type,
                            display_name=sources[match.source_index].display_name,
                            excerpt=match.excerpt,
                            highlight_ranges=match.highlight_ranges,
                        )
                        for match in matches
                    ),
                )
            )
        return hits

    def list_template_fields(self, client_id: str) -> list[TemplateFieldRecord]:
        if not client_id:
            raise WorkLogError("クライアントを選択してください。")
        return self._journals.list_template_fields(client_id)

    def get_journal(self, client_id: str, business_date: date) -> JournalRecord | None:
        if not client_id:
            raise WorkLogError("クライアントを選択してください。")
        return self._journals.get_journal(client_id, business_date)

    def replace_template_fields(self, client_id: str, fields: list[TemplateFieldRecord]) -> None:
        self._require_active_client(client_id)
        normalized: list[TemplateFieldRecord] = []
        seen_ids: set[str] = set()
        for order, field in enumerate(fields):
            field_id = field.field_id.strip()
            label = field.label.strip()
            if not field_id or field_id in seen_ids:
                raise WorkLogError("テンプレート欄の識別子が不正または重複しています。")
            if not label:
                raise WorkLogError("テンプレート欄のラベルを入力してください。")
            if field.input_type not in _INPUT_TYPES:
                raise WorkLogError("テンプレート欄の入力型が不正です。")
            seen_ids.add(field_id)
            normalized.append(TemplateFieldRecord(field_id, label, field.input_type, order))
        with self._journals.transaction():
            self._journals.replace_template_fields(client_id, normalized)

    def create_journal(self, client_id: str, business_date: date, staff_id: str) -> JournalRecord:
        self._require_active_client(client_id)
        staff = self._require_active_staff(staff_id)
        timezone = self._business_timezone()
        journal_id = str(uuid4())
        saved_at = utc_now().strftime(_UTC_FORMAT)
        with self._journals.transaction():
            if self._journals.get_journal(client_id, business_date) is not None:
                raise WorkLogError("このクライアント・業務日の日誌は既にあります。")
            template = self._journals.list_template_fields(client_id)
            fields = [
                JournalFieldRecord(
                    field_id=field.field_id,
                    label=field.label,
                    input_type=field.input_type,
                    display_order=order,
                    value=None,
                    note=None,
                )
                for order, field in enumerate(template)
            ]
            content_hash = self._content_hash(client_id, business_date, fields, timezone)
            self._journals.create_journal(
                journal_id=journal_id,
                client_id=client_id,
                business_date=business_date,
                saved_at=saved_at,
                staff_id=staff.staff_id,
                staff_name=staff.display_name,
                content_hash=content_hash,
                fields=fields,
                hidden_weather_items=self._journals.get_client_weather_hidden_items(client_id),
            )
        record = self._journals.get_journal(client_id, business_date)
        if record is None:
            raise WorkLogError("作成した日誌を読み込めません。")
        return record

    def save_journal(
        self,
        journal_id: str,
        fields: list[JournalFieldInput],
        staff_id: str,
        meter_items: list[JournalMeterItemRecord] | None = None,
        meter_reviews: Sequence[JournalMeterItemReviewInput] = (),
        weather_inputs: Mapping[WeatherField, str | None] | None = None,
        fetched_weather: Sequence[JournalWeatherFetchedItem] = (),
        weather_reviews: Sequence[JournalWeatherItemReviewInput] = (),
        shift_snapshot: JournalShiftSnapshotRecord | None = None,
        remove_shift_snapshot: bool = False,
        shift_reviews: Sequence[JournalShiftReviewInput] = (),
    ) -> JournalRecord:
        if type(remove_shift_snapshot) is not bool or (
            shift_snapshot is not None and remove_shift_snapshot
        ):
            raise WorkLogError("シフトの保存内容が不正です。")
        staff = self._require_active_staff(staff_id)
        timezone = self._business_timezone()
        saved_at = utc_now().strftime(_UTC_FORMAT)
        with self._journals.transaction():
            current = self._journals.get_journal_by_id(journal_id)
            if current is None:
                raise WorkLogError("日誌が見つかりません。")
            self._require_active_client(current.client_id)
            previous_shift_snapshot = self._journals.get_journal_shift_snapshot(journal_id)
            if shift_snapshot is not None:
                if shift_snapshot.journal_id != journal_id:
                    raise WorkLogError("シフト写しの日誌 ID が一致しません。")
                try:
                    value = validate_shift_snapshot(
                        business_date=current.business_date.isoformat(),
                        status=shift_snapshot.status,
                        target_month=shift_snapshot.target_month,
                        shift_month_id=shift_snapshot.shift_month_id,
                        version=shift_snapshot.version,
                        confirmed_at=shift_snapshot.confirmed_at,
                        unconfirmed_reason=shift_snapshot.unconfirmed_reason,
                        value_json=shift_snapshot.value_json,
                        daily_content_hash=shift_snapshot.daily_content_hash,
                    )
                except WorkLogError as error:
                    raise WorkLogError(f"シフト写しを保存できません: {error.message}") from error
                if (
                    type(shift_snapshot.source_schema_version) is not int
                    or shift_snapshot.source_schema_version < 1
                    or type(shift_snapshot.source_api_version) is not int
                    or shift_snapshot.source_api_version < 1
                    or calculate_content_hash(value) != shift_snapshot.daily_content_hash
                ):
                    raise WorkLogError("シフト写しの取得元または内容ハッシュが不正です。")
                self._journals.save_journal_shift_snapshot(shift_snapshot)
                self._journals.clear_journal_shift_auto_import_opt_out(journal_id)
            elif remove_shift_snapshot:
                if not self.shift_integration_enabled:
                    raise WorkLogError("シフト連携が無効なため、写しを変更できません。")
                self._journals.delete_journal_shift_snapshot(journal_id)
                self._journals.set_journal_shift_auto_import_opt_out(journal_id, saved_at)
            current_shift_snapshot = self._journals.get_journal_shift_snapshot(journal_id)
            self._save_updated_shift_reviews(
                journal_id,
                previous_shift_snapshot,
                current_shift_snapshot,
                shift_reviews,
                staff,
            )
            shift_changed = (
                None
                if previous_shift_snapshot is None
                else previous_shift_snapshot.daily_content_hash
            ) != (
                None
                if current_shift_snapshot is None
                else current_shift_snapshot.daily_content_hash
            )
            current_fields = {field.field_id: field for field in current.fields}
            if len(fields) != len(current_fields) or {field.field_id for field in fields} != set(
                current_fields
            ):
                raise WorkLogError(
                    "日誌のテンプレート欄が変更されています。画面を再読み込みしてください。"
                )
            fields_by_id = {field.field_id: field for field in fields}
            normalized: list[JournalFieldRecord] = []
            for field in current.fields:
                value = fields_by_id[field.field_id].value or None
                note = fields_by_id[field.field_id].note or None
                self._validate_field_value(field.input_type, value, field.label)
                normalized.append(
                    JournalFieldRecord(
                        field.field_id,
                        field.label,
                        field.input_type,
                        field.display_order,
                        value,
                        note,
                    )
                )
            previous_items = self._journals.list_journal_meter_items(journal_id)
            meter_changed = False
            if meter_items is not None:
                normalized_items = [
                    replace(item, display_order=order) for order, item in enumerate(meter_items)
                ]
                self._validate_journal_meter_items(current, previous_items, normalized_items)
                meter_changed = normalized_items != previous_items
                if meter_changed:
                    self._journals.replace_journal_meter_items(journal_id, normalized_items)
            else:
                normalized_items = previous_items
            if meter_reviews and meter_items is None:
                raise WorkLogError("最新値の更新確認には検針項目の保存が必要です。")
            self._save_updated_meter_reviews(normalized_items, meter_reviews, staff)
            weather_changed = False
            previous_weather_content = self._journals.list_weather_content(journal_id)
            previous_weather_items = {
                item.item_id: item for item in self._journals.list_journal_weather_items(journal_id)
            }
            if fetched_weather:
                self._save_fetched_weather(current, fetched_weather, weather_inputs)
            if weather_inputs is not None:
                previous_weather = {
                    item.item_id: item
                    for item in self._journals.list_journal_weather_items(journal_id)
                }
                hidden_weather = self._journals.list_journal_weather_hidden_items(journal_id)
                for item_id, text in weather_inputs.items():
                    if type(item_id) is not WeatherField:
                        raise WorkLogError("天気の項目が不正です。")
                    if item_id in hidden_weather:
                        raise WorkLogError("この日誌で表示しない天気の項目は入力できません。")
                    previous = previous_weather.get(item_id)
                    if previous is not None and previous.source not in {"manual", "fetched"}:
                        raise WorkLogError("日誌の天気の出所が不正です。")
                    if text is None:
                        if previous is not None and previous.source != "manual":
                            raise WorkLogError("取得した天気の写しは消去できません。")
                        value_json = None
                    else:
                        value_json = serialize_manual_weather_value(item_id, text)
                    if previous is None and value_json is None:
                        continue
                    if (
                        previous is not None
                        and previous.source == "manual"
                        and previous.value_json == value_json
                    ):
                        continue
                    self._journals.set_manual_weather_item(journal_id, item_id, value_json)
            self._save_updated_weather_reviews(
                journal_id,
                previous_weather_items,
                fetched_weather,
                weather_reviews,
                staff,
            )
            weather_changed = previous_weather_content != self._journals.list_weather_content(
                journal_id
            )
            content_hash = self._content_hash(
                current.client_id, current.business_date, normalized, timezone, current.journal_id
            )
            if content_hash == current.content_hash:
                return current
            self._journals.update_journal(
                journal_id=journal_id,
                saved_at=saved_at,
                staff_id=staff.staff_id,
                staff_name=staff.display_name,
                content_hash=content_hash,
                fields=normalized,
                reason=(
                    "shift_imported"
                    if shift_changed
                    else "meter_imported"
                    if meter_changed
                    else "weather_updated"
                    if weather_changed
                    else "journal_saved"
                ),
            )
        updated = self._journals.get_journal_by_id(journal_id)
        if updated is None:
            raise WorkLogError("保存した日誌を読み込めません。")
        return updated

    def _save_updated_shift_reviews(
        self,
        journal_id: str,
        previous_snapshot: JournalShiftSnapshotRecord | None,
        current_snapshot: JournalShiftSnapshotRecord | None,
        reviews: Sequence[JournalShiftReviewInput],
        staff: StaffRecord,
    ) -> None:
        if not reviews:
            return
        if len(reviews) != 1 or previous_snapshot is None or current_snapshot is None:
            raise WorkLogError("シフトの最新値更新確認が不正です。")
        review = reviews[0]
        if (
            type(review) is not JournalShiftReviewInput
            or review.selection != "updated"
            or review.comparison_state != JournalShiftComparisonState.CHANGED.value
            or previous_snapshot.daily_content_hash != review.reviewed_snapshot_hash
            or current_snapshot.daily_content_hash != review.reviewed_latest_hash
            or review.reviewed_snapshot_hash == review.reviewed_latest_hash
            or re.fullmatch(r"[0-9a-f]{64}", review.reviewed_snapshot_hash) is None
            or re.fullmatch(r"[0-9a-f]{64}", review.reviewed_latest_hash) is None
        ):
            raise WorkLogError("シフトの最新値更新確認が不正です。")
        self._journals.create_journal_shift_review(
            journal_id,
            selection=review.selection,
            comparison_state=review.comparison_state,
            reviewed_snapshot_hash=review.reviewed_snapshot_hash,
            reviewed_latest_hash=review.reviewed_latest_hash,
            staff_id=staff.staff_id,
            staff_name=staff.display_name,
            reviewed_at=utc_now().strftime(_UTC_FORMAT),
        )

    def _save_updated_weather_reviews(
        self,
        journal_id: str,
        previous_items: Mapping[WeatherField, JournalWeatherItemRecord],
        fetched_items: Sequence[JournalWeatherFetchedItem],
        reviews: Sequence[JournalWeatherItemReviewInput],
        staff: StaffRecord,
    ) -> None:
        if not reviews:
            return
        fetched_by_id = {item.item_id: item for item in fetched_items}
        current_items = {
            item.item_id: item for item in self._journals.list_journal_weather_items(journal_id)
        }
        seen: set[WeatherField] = set()
        reviewed_at = utc_now().strftime(_UTC_FORMAT)
        for review in reviews:
            previous = previous_items.get(review.item_id)
            fetched = fetched_by_id.get(review.item_id)
            current = current_items.get(review.item_id)
            if (
                type(review.item_id) is not WeatherField
                or review.selection != "updated"
                or review.comparison_state != "changed"
                or review.item_id in seen
                or previous is None
                or previous.source != "fetched"
                or previous.comparison_hash != review.reviewed_snapshot_hash
                or fetched is None
                or not fetched.from_comparison
                or fetched.previous_item != previous
                or current is None
                or current.source != "fetched"
                or current.comparison_hash != review.reviewed_latest_hash
                or type(review.reviewed_snapshot_hash) is not str
                or type(review.reviewed_latest_hash) is not str
                or re.fullmatch(r"[0-9a-f]{64}", review.reviewed_snapshot_hash) is None
                or re.fullmatch(r"[0-9a-f]{64}", review.reviewed_latest_hash) is None
                or review.reviewed_snapshot_hash == review.reviewed_latest_hash
            ):
                raise WorkLogError("天気の最新値更新確認が不正です。")
            seen.add(review.item_id)
            self._journals.create_journal_weather_item_review(
                journal_id,
                review.item_id,
                selection=review.selection,
                comparison_state=review.comparison_state,
                reviewed_snapshot_hash=review.reviewed_snapshot_hash,
                reviewed_latest_hash=review.reviewed_latest_hash,
                staff_id=staff.staff_id,
                staff_name=staff.display_name,
                reviewed_at=reviewed_at,
            )

    def _save_updated_meter_reviews(
        self,
        items: list[JournalMeterItemRecord],
        reviews: Sequence[JournalMeterItemReviewInput],
        staff: StaffRecord,
    ) -> None:
        if not reviews:
            return
        items_by_id = {item.journal_meter_item_id: item for item in items}
        seen: set[str] = set()
        reviewed_at = utc_now().strftime(_UTC_FORMAT)
        for review in reviews:
            item = items_by_id.get(review.journal_meter_item_id)
            if (
                review.selection != "updated"
                or review.journal_meter_item_id in seen
                or review.comparison_state
                not in {
                    JournalMeterComparisonState.CHANGED.value,
                    JournalMeterComparisonState.SOURCE_MISSING.value,
                }
                or item is None
                or item.comparison_hash != review.reviewed_latest_hash
                or review.reviewed_latest_hash is None
                or re.fullmatch(r"[0-9a-f]{64}", review.reviewed_latest_hash) is None
            ):
                raise WorkLogError("検針データの更新確認が不正です。")
            seen.add(review.journal_meter_item_id)
            self._journals.create_journal_meter_item_review(
                review.journal_meter_item_id,
                selection=review.selection,
                comparison_state=review.comparison_state,
                reviewed_latest_hash=review.reviewed_latest_hash,
                staff_id=staff.staff_id,
                staff_name=staff.display_name,
                reviewed_at=reviewed_at,
            )

    def _validate_journal_meter_items(
        self,
        journal: JournalRecord,
        previous: list[JournalMeterItemRecord],
        items: list[JournalMeterItemRecord],
    ) -> None:
        old_by_id = {item.journal_meter_item_id: item for item in previous}
        ids: set[str] = set()
        targets: set[tuple[str, str, str, str]] = set()
        changed: list[JournalMeterItemRecord] = []
        for item in items:
            key = (item.source_series_id, item.target_type, item.target_id, item.value_kind)
            if (
                not item.journal_meter_item_id
                or item.journal_meter_item_id in ids
                or key in targets
            ):
                raise WorkLogError("日誌の検針項目が不正または重複しています。")
            ids.add(item.journal_meter_item_id)
            targets.add(key)
            original = old_by_id.get(item.journal_meter_item_id)
            if original is not None:
                old_key = (
                    original.source_series_id,
                    original.target_type,
                    original.target_id,
                    original.value_kind,
                )
                if old_key != key:
                    raise WorkLogError("日誌の検針項目の取得対象は変更できません。")
                if replace(item, display_order=original.display_order) == original:
                    continue
            changed.append(item)
        if not changed:
            return
        repository = self._require_meter_settings_repository()
        settings = {
            item.item_id: item for item in repository.list_client_meter_items(journal.client_id)
        }
        permissions = {
            (permission.source_series_id, permission.measurement_definition_id)
            for permission in repository.list_client_meter_permissions(journal.client_id)
        }
        for item in changed:
            setting = settings.get(item.client_meter_item_id)
            if setting is None or (
                setting.source_series_id,
                setting.target_type,
                setting.target_id,
                setting.value_kind,
            ) != (item.source_series_id, item.target_type, item.target_id, item.value_kind):
                raise WorkLogError("検針項目の設定が変更されています。再取込してください。")
            if not _has_meter_submission_permission(item, permissions):
                raise WorkLogError("検針の提出許可が変更されています。再取込してください。")
            source_keys = {
                (source.measurement_definition_id, source.formula_effective_from_date)
                for source in item.sources
            }
            if (
                len(source_keys) != len(item.sources)
                or not item.label.strip()
                or item.purpose not in {"operational", "billing", "audit"}
                or type(item.show_on_reading_days_only) is not bool
                or type(item.source_schema_version) is not int
                or item.source_schema_version < 1
                or type(item.source_api_version) is not int
                or item.source_api_version < 1
            ):
                raise WorkLogError("検針データの写しが不正です。")
            if item.target_type == "definition" and (
                len(item.sources) != 1
                or item.sources[0].measurement_definition_id != item.target_id
                or item.sources[0].formula_effective_from_date is not None
            ):
                raise WorkLogError("検針の使用元測定定義が不正です。")
            if item.target_type == "formula" and any(
                source.formula_effective_from_date is None for source in item.sources
            ):
                raise WorkLogError("集計式の使用版が不正です。")
            try:
                start = date.fromisoformat(item.period_start_date)
                end = date.fromisoformat(item.period_end_date)
                expected_start = (
                    journal.business_date.replace(day=1)
                    if item.value_kind in {"period_total", "period_max", "period_min"}
                    else journal.business_date
                )
                timestamp = datetime.strptime(item.retrieved_at, _UTC_FORMAT)
                if (
                    start.isoformat() != item.period_start_date
                    or end.isoformat() != item.period_end_date
                    or start != expected_start
                    or end != journal.business_date + timedelta(days=1)
                    or timestamp.strftime(_UTC_FORMAT) != item.retrieved_at
                ):
                    raise ValueError("検針期間または取得日時が不正です。")
                for source in item.sources:
                    if source.formula_effective_from_date is not None:
                        effective = date.fromisoformat(source.formula_effective_from_date)
                        if effective.isoformat() != source.formula_effective_from_date:
                            raise ValueError("集計式の適用日が不正です。")
                value: object = json.loads(item.value_json)
                canonical = json.dumps(
                    value,
                    ensure_ascii=False,
                    allow_nan=False,
                    sort_keys=True,
                    separators=(",", ":"),
                )
                source_data = [
                    {
                        "measurement_definition_id": source.measurement_definition_id,
                        "formula_effective_from_date": source.formula_effective_from_date,
                    }
                    for source in item.sources
                ]
                if (
                    not _is_json_object(value)
                    or canonical != item.value_json
                    or calculate_meter_comparison_hash(value, source_data) != item.comparison_hash
                ):
                    raise ValueError("比較用ハッシュまたは正規化形式が不正です。")
                validate_meter_value(value, item.value_kind)
            except (TypeError, ValueError, OverflowError) as error:
                raise WorkLogError(f"検針データの写しが不正です: {error}") from error

    def list_incidents(self, client_id: str, business_date: date) -> list[IncidentRecord]:
        self._require_existing_client(client_id)
        timezone = self._business_timezone()
        start, end = local_date_utc_range(business_date, timezone)
        stored = self._journals.list_incidents(
            client_id,
            start.strftime(_UTC_FORMAT),
            end.strftime(_UTC_FORMAT),
        )
        return [self._incident_view(item, timezone) for item in stored]

    @staticmethod
    def _append_incident_search_sources(
        incidents: Sequence[JournalSearchIncidentRecord],
        journals: Sequence[JournalListRecord],
        sources_by_journal: dict[str, list[JournalSearchSourceText]],
        timezone: ZoneInfo,
    ) -> None:
        journals_by_date = {journal.business_date: journal for journal in journals}
        utc_ranges: dict[date, tuple[datetime, datetime]] = {}

        for incident in incidents:
            try:
                starts_at = datetime.strptime(incident.starts_at_utc, _UTC_FORMAT).replace(
                    tzinfo=UTC
                )
                ends_at = datetime.strptime(incident.ends_at_utc, _UTC_FORMAT).replace(tzinfo=UTC)
            except ValueError as error:
                raise WorkLogError("検索対象の個別対応事項日時が不正です。") from error

            local_starts_at = starts_at.astimezone(timezone)
            local_ends_at = ends_at.astimezone(timezone)
            first_date = local_starts_at.date() - timedelta(days=1)
            last_date = local_ends_at.date() + timedelta(days=1)
            display_period = f"{local_starts_at:%Y-%m-%d %H:%M} ～ {local_ends_at:%Y-%m-%d %H:%M}"
            starts_order = (
                starts_at.toordinal() * 86400
                + starts_at.hour * 3600
                + starts_at.minute * 60
                + starts_at.second
            )

            business_date = first_date
            while business_date <= last_date:
                journal = journals_by_date.get(business_date)
                if journal is not None:
                    if business_date not in utc_ranges:
                        try:
                            utc_ranges[business_date] = local_date_utc_range(
                                business_date, timezone
                            )
                        except (OverflowError, ValueError) as error:
                            raise WorkLogError(
                                "検索対象の業務日を業務タイムゾーンへ変換できません。"
                            ) from error
                    day_start, day_end = utc_ranges[business_date]
                    if starts_at < day_end and ends_at > day_start:
                        sources = sources_by_journal[journal.journal_id]
                        sources.append(
                            JournalSearchSourceText(
                                journal_id=journal.journal_id,
                                source_type="incident",
                                display_name=f"個別対応事項 {display_period}",
                                text=incident.content,
                                order_key=(2, starts_order, incident.created_order, 0),
                            )
                        )
                        for photo in incident.photos:
                            submission_state = "提出" if photo.include_in_submission else "非提出"
                            sources.append(
                                JournalSearchSourceText(
                                    journal_id=journal.journal_id,
                                    source_type="incident_photo",
                                    display_name=(
                                        f"個別対応事項 {display_period} の写真 "
                                        f"{photo.display_order + 1} ({submission_state})"
                                    ),
                                    text=photo.description,
                                    order_key=(
                                        2,
                                        starts_order,
                                        incident.created_order,
                                        1,
                                        photo.display_order,
                                    ),
                                )
                            )
                business_date += timedelta(days=1)

    def create_incident(
        self,
        client_id: str,
        incident: IncidentInput,
        staff_id: str,
        *,
        confirm_long_duration: bool = False,
    ) -> IncidentRecord:
        self._require_active_client(client_id)
        saver = self._require_active_staff(staff_id)
        timezone = self._business_timezone()
        starts_at, ends_at, duration, participants = self._normalize_incident(
            incident, timezone, existing=None
        )
        photos = self._normalize_incident_photos(incident.photos, existing=None)
        self._require_incident_confirmation(duration, confirm_long_duration)
        incident_id = str(uuid4())
        saved_at = utc_now().strftime(_UTC_FORMAT)
        with self._journals.transaction():
            self._validate_photo_count(photos, existing=())
            affected = self._affected_journals(client_id, ((starts_at, ends_at),), timezone)
            self._journals.create_incident(
                incident_id=incident_id,
                client_id=client_id,
                starts_at=starts_at.strftime(_UTC_FORMAT),
                ends_at=ends_at.strftime(_UTC_FORMAT),
                content=incident.content.strip(),
                saved_by_staff_id=saver.staff_id,
                saved_by_name=saver.display_name,
                saved_at=saved_at,
                staff=participants,
            )
            self._save_incident_photos(incident_id, (), photos)
            self._update_affected_journal_revisions(affected, saver, saved_at, timezone)
        stored = self._journals.get_incident_by_id(incident_id)
        if stored is None:
            raise WorkLogError("保存した個別対応事項を読み込めません。")
        return self._incident_view(stored, timezone)

    def update_incident(
        self,
        incident_id: str,
        incident: IncidentInput,
        staff_id: str,
        *,
        confirm_long_duration: bool = False,
    ) -> IncidentRecord:
        saver = self._require_active_staff(staff_id)
        timezone = self._business_timezone()
        saved_at = utc_now().strftime(_UTC_FORMAT)
        with self._journals.transaction():
            current = self._journals.get_incident_by_id(incident_id)
            if current is None:
                raise WorkLogError("個別対応事項が見つかりません。")
            self._require_active_client(current.client_id)
            starts_at, ends_at, duration, participants = self._normalize_incident(
                incident, timezone, existing=current
            )
            photos = self._normalize_incident_photos(incident.photos, existing=current)
            self._validate_photo_count(photos, existing=current.photos)
            self._require_incident_confirmation(duration, confirm_long_duration)
            start_text, end_text = starts_at.strftime(_UTC_FORMAT), ends_at.strftime(_UTC_FORMAT)
            if (
                (start_text, end_text, incident.content.strip())
                == (current.starts_at_utc, current.ends_at_utc, current.content)
                and [(item.staff_id, item.staff_name) for item in participants]
                == [(item.staff_id, item.staff_name) for item in current.staff]
                and photos == current.photos
            ):
                return self._incident_view(current, timezone)

            old_client = current.client_id
            affected = self._affected_journals(
                old_client,
                (
                    (
                        datetime.strptime(current.starts_at_utc, _UTC_FORMAT).replace(tzinfo=UTC),
                        datetime.strptime(current.ends_at_utc, _UTC_FORMAT).replace(tzinfo=UTC),
                    ),
                ),
                timezone,
            )
            affected.update(self._affected_journals(old_client, ((starts_at, ends_at),), timezone))
            self._journals.update_incident(
                incident_id=incident_id,
                starts_at=start_text,
                ends_at=end_text,
                content=incident.content.strip(),
                saved_by_staff_id=saver.staff_id,
                saved_by_name=saver.display_name,
                saved_at=saved_at,
                staff=participants,
            )
            self._save_incident_photos(incident_id, current.photos, photos)
            self._update_affected_journal_revisions(affected, saver, saved_at, timezone)
        updated = self._journals.get_incident_by_id(incident_id)
        if updated is None:
            raise WorkLogError("保存した個別対応事項を読み込めません。")
        return self._incident_view(updated, timezone)

    def delete_incident(self, incident_id: str, staff_id: str) -> None:
        saver = self._require_active_staff(staff_id)
        timezone = self._business_timezone()
        saved_at = utc_now().strftime(_UTC_FORMAT)
        with self._journals.transaction():
            current = self._journals.get_incident_by_id(incident_id)
            if current is None:
                raise WorkLogError("個別対応事項が見つかりません。")
            client_id = current.client_id
            self._require_active_client(client_id)
            start = datetime.strptime(current.starts_at_utc, _UTC_FORMAT).replace(tzinfo=UTC)
            end = datetime.strptime(current.ends_at_utc, _UTC_FORMAT).replace(tzinfo=UTC)
            affected = self._affected_journals(client_id, ((start, end),), timezone)
            self._journals.delete_incident(incident_id)
            self._update_affected_journal_revisions(affected, saver, saved_at, timezone)

    def get_last_saved_staff_id(self) -> str | None:
        if self._last_saved_staff_id is not None and not any(
            staff.staff_id == self._last_saved_staff_id and staff.is_active
            for staff in self._common_settings.list_staff(include_inactive=True)
        ):
            self._last_saved_staff_id = None
            self._save_last_staff_id(None)
        return self._last_saved_staff_id

    def set_last_saved_staff_id(self, staff_id: str) -> None:
        staff = self._require_active_staff(staff_id)
        self._save_last_staff_id(staff.staff_id)
        self._last_saved_staff_id = staff.staff_id

    def business_date_today(self) -> date:
        return utc_now().astimezone(self._business_timezone()).date()

    def business_timezone_name(self) -> str:
        return self._business_timezone().key

    def _content_hash(
        self,
        client_id: str,
        business_date: date,
        fields: Sequence[JournalFieldRecord],
        timezone: ZoneInfo,
        journal_id: str | None = None,
    ) -> str:
        start, end = local_date_utc_range(business_date, timezone)
        content_fields: list[Mapping[str, object]] = [
            {
                "label": field.label,
                "input_type": field.input_type,
                "display_order": field.display_order,
                "value": field.value,
                "note": field.note,
            }
            for field in fields
        ]
        incidents = self._journals.list_content_incidents(
            client_id,
            start.strftime(_UTC_FORMAT),
            end.strftime(_UTC_FORMAT),
        )
        shift_snapshot = (
            self._journals.get_journal_shift_snapshot(journal_id)
            if journal_id is not None
            else None
        )
        return calculate_content_hash(
            build_journal_content(
                business_date.isoformat(),
                content_fields,
                incidents,
                self._journals.list_meter_content(journal_id) if journal_id is not None else (),
                self._journals.list_weather_content(journal_id) if journal_id is not None else (),
                normalize_shift_value_json(shift_snapshot.value_json)
                if shift_snapshot is not None
                else None,
            )
        )

    def _normalize_incident(
        self,
        incident: IncidentInput,
        timezone: ZoneInfo,
        *,
        existing: StoredIncidentRecord | None,
    ) -> tuple[datetime, datetime, timedelta, tuple[IncidentStaffRecord, ...]]:
        if (
            incident.starts_at.tzinfo is not None
            or incident.ends_at.tzinfo is not None
            or incident.starts_at.second != 0
            or incident.ends_at.second != 0
            or incident.starts_at.microsecond != 0
            or incident.ends_at.microsecond != 0
        ):
            raise WorkLogError("個別対応事項の日時は分単位で入力してください。")
        content = incident.content.strip()
        if not content:
            raise WorkLogError("個別対応事項の内容を入力してください。")
        if len(set(incident.staff_ids)) != len(incident.staff_ids):
            raise WorkLogError("担当者が重複しています。")
        if not incident.staff_ids:
            raise WorkLogError("個別対応事項の担当者を 1 名以上選択してください。")
        try:
            starts_at = wall_datetime_to_utc(incident.starts_at, timezone)
            ends_at = wall_datetime_to_utc(incident.ends_at, timezone)
        except ValueError as error:
            raise WorkLogError(f"個別対応事項の日時を保存できません: {error}") from error
        if starts_at >= ends_at:
            raise WorkLogError("終了日時は開始日時より後にしてください。")
        duration = ends_at - starts_at
        if duration > timedelta(days=31):
            raise WorkLogError("個別対応事項は 31 日以内で入力してください。")

        existing_staff = (
            {item.staff_id: item for item in existing.staff} if existing is not None else {}
        )
        current_staff = {
            item.staff_id: item for item in self._common_settings.list_staff(include_inactive=True)
        }
        participants: list[IncidentStaffRecord] = []
        for staff_id in incident.staff_ids:
            saved_participant = existing_staff.get(staff_id)
            if saved_participant is not None:
                current = current_staff.get(staff_id)
                participants.append(
                    IncidentStaffRecord(
                        staff_id,
                        saved_participant.staff_name,
                        current is not None and current.is_active,
                    )
                )
                continue
            current = current_staff.get(staff_id)
            if current is None or not current.is_active:
                raise WorkLogError("新しく追加する担当者は有効である必要があります。")
            participants.append(IncidentStaffRecord(current.staff_id, current.display_name, True))
        return starts_at, ends_at, duration, tuple(participants)

    @staticmethod
    def _require_incident_confirmation(duration: timedelta, confirmed: bool) -> None:
        if duration > timedelta(hours=24) and not confirmed:
            raise IncidentConfirmationRequired(_INCIDENT_CONFIRMATION_MESSAGE)

    def _incident_view(self, incident: StoredIncidentRecord, timezone: ZoneInfo) -> IncidentRecord:
        staff_status = {
            item.staff_id: item for item in self._common_settings.list_staff(include_inactive=True)
        }
        participants = tuple(
            IncidentStaffRecord(
                item.staff_id,
                item.staff_name,
                item.staff_id in staff_status and staff_status[item.staff_id].is_active,
            )
            for item in incident.staff
        )
        starts_at = datetime.strptime(incident.starts_at_utc, _UTC_FORMAT).replace(tzinfo=UTC)
        ends_at = datetime.strptime(incident.ends_at_utc, _UTC_FORMAT).replace(tzinfo=UTC)
        return IncidentRecord(
            incident.incident_id,
            starts_at.astimezone(timezone).replace(tzinfo=None),
            ends_at.astimezone(timezone).replace(tzinfo=None),
            incident.content,
            participants,
            incident.photos,
        )

    @staticmethod
    def _normalize_incident_photos(
        photos: tuple[IncidentPhotoInput, ...],
        *,
        existing: StoredIncidentRecord | None,
    ) -> tuple[IncidentPhotoRecord, ...]:
        existing_by_id = (
            {photo.photo_id: photo for photo in existing.photos} if existing is not None else {}
        )
        normalized: list[IncidentPhotoRecord] = []
        photo_ids: set[str] = set()
        orders: set[int] = set()
        for photo in photos:
            processed = photo.processed_photo
            if (
                type(processed.width) is not int
                or type(processed.height) is not int
                or processed.width <= 0
                or processed.height <= 0
                or hashlib.sha256(processed.image_data).hexdigest() != processed.sha256
            ):
                raise WorkLogError("変換済み写真の情報が一致しません。")
            if type(photo.display_order) is not int or photo.display_order < 0:
                raise WorkLogError("写真の表示順が不正です。")
            if type(photo.include_in_submission) is not bool:
                raise WorkLogError("写真の設定が不正です。")
            if photo.display_order in orders:
                raise WorkLogError("写真の表示順が重複しています。")
            orders.add(photo.display_order)
            photo_id = photo.photo_id
            if photo_id is None:
                photo_id = str(uuid4())
            elif photo_id not in existing_by_id:
                raise WorkLogError("更新対象の写真が個別対応事項にありません。")
            if photo_id in photo_ids:
                raise WorkLogError("写真が重複しています。")
            photo_ids.add(photo_id)
            normalized.append(
                IncidentPhotoRecord(
                    photo_id=photo_id,
                    processed_photo=processed,
                    description=photo.description,
                    include_in_submission=photo.include_in_submission,
                    display_order=photo.display_order,
                )
            )
        if orders != set(range(len(photos))):
            raise WorkLogError("写真の表示順が連続していません。")
        return tuple(sorted(normalized, key=lambda photo: photo.display_order))

    def _save_incident_photos(
        self,
        incident_id: str,
        existing: tuple[IncidentPhotoRecord, ...],
        desired: tuple[IncidentPhotoRecord, ...],
    ) -> None:
        existing_by_id = {photo.photo_id: photo for photo in existing}
        desired_by_id = {photo.photo_id: photo for photo in desired}
        for photo_id in existing_by_id.keys() - desired_by_id.keys():
            self._journals.delete_incident_photo(incident_id, photo_id)
        for photo in desired:
            previous = existing_by_id.get(photo.photo_id)
            if previous is None:
                self._journals.add_incident_photo(incident_id, photo)
            elif (
                previous.processed_photo != photo.processed_photo
                or previous.description != photo.description
                or previous.include_in_submission != photo.include_in_submission
            ):
                self._journals.update_incident_photo(incident_id, photo)
        self._journals.reorder_incident_photos(
            incident_id, tuple(photo.photo_id for photo in desired)
        )

    def _validate_photo_count(
        self,
        desired: tuple[IncidentPhotoRecord, ...],
        *,
        existing: tuple[IncidentPhotoRecord, ...],
    ) -> None:
        max_count = self._journals.get_max_photo_count()
        if type(max_count) is not int or not 1 <= max_count <= 50:
            raise WorkLogError("写真の上限枚数設定が不正です。")
        existing_ids = {photo.photo_id for photo in existing}
        has_additions = any(photo.photo_id not in existing_ids for photo in desired)
        if has_additions and len(desired) > max_count:
            raise WorkLogError(f"写真は 1 件の個別対応事項につき {max_count} 枚までです。")

    def _affected_journals(
        self,
        client_id: str,
        periods: Sequence[tuple[datetime, datetime]],
        timezone: ZoneInfo,
    ) -> set[str]:
        affected: set[str] = set()
        for journal in self._journals.list_journals(client_id):
            day_start, day_end = local_date_utc_range(journal.business_date, timezone)
            if any(start < day_end and end > day_start for start, end in periods):
                affected.add(journal.journal_id)
        return affected

    def _update_affected_journal_revisions(
        self,
        journal_ids: set[str],
        saver: StaffRecord,
        saved_at: str,
        timezone: ZoneInfo,
    ) -> None:
        for journal_id in sorted(journal_ids):
            journal = self._journals.get_journal_by_id(journal_id)
            if journal is None:
                raise WorkLogError("個別対応事項が関連する日誌を読み込めません。")
            content_hash = self._content_hash(
                journal.client_id,
                journal.business_date,
                journal.fields,
                timezone,
                journal.journal_id,
            )
            if content_hash != journal.content_hash:
                self._journals.update_journal_for_incident(
                    journal_id=journal.journal_id,
                    saved_at=saved_at,
                    staff_id=saver.staff_id,
                    staff_name=saver.display_name,
                    content_hash=content_hash,
                )

    def _require_existing_client(self, client_id: str) -> ClientRecord:
        client = next(
            (
                item
                for item in self._common_settings.list_clients(include_inactive=True)
                if item.client_id == client_id
            ),
            None,
        )
        if client is None:
            raise WorkLogError("クライアントが見つかりません。")
        return client

    def _require_active_client(self, client_id: str) -> ClientRecord:
        client = next(
            (
                item
                for item in self._common_settings.list_clients(include_inactive=True)
                if item.client_id == client_id
            ),
            None,
        )
        if client is None:
            raise WorkLogError("クライアントが見つかりません。")
        if not client.is_active:
            raise WorkLogError("無効化済みクライアントは閲覧専用です。")
        return client

    def _require_active_staff(self, staff_id: str) -> StaffRecord:
        if not staff_id:
            raise WorkLogError("保存担当者を選択してください。")
        staff = next(
            (
                item
                for item in self._common_settings.list_staff()
                if item.staff_id == staff_id and item.is_active
            ),
            None,
        )
        if staff is None:
            raise WorkLogError("担当者が無効、または存在しません。")
        return staff

    def _business_timezone(self) -> ZoneInfo:
        timezone_name = self._common_settings.get_timezone()
        try:
            return ZoneInfo(timezone_name)
        except (ValueError, ZoneInfoNotFoundError) as error:
            raise WorkLogError("共通設定の業務タイムゾーンが不正です。") from error

    @staticmethod
    def _validate_handover_content(content: str) -> str:
        if not content.strip():
            raise WorkLogError("申し送り内容を入力してください。")
        return content.strip()

    @staticmethod
    def _validate_handover_due_date(due_date: date | None) -> None:
        if due_date is not None and type(due_date) is not date:
            raise WorkLogError("申し送り期限が不正です。")

    def _require_handover_note(
        self, note_id: str, staff_id: str | None = None
    ) -> HandoverNoteRecord:
        note = self._journals.get_handover_note(note_id, staff_id)
        if note is None:
            raise WorkLogError("申し送りが見つかりません。")
        return note

    def _change_handover_state(
        self, note_id: str, staff_id: str, expected_state: str, operation: str
    ) -> None:
        actor = self._require_active_staff(staff_id)
        changed_at = utc_now().strftime(_UTC_FORMAT)
        with self._journals.transaction():
            current = self._require_handover_note(note_id)
            if current.state != expected_state:
                raise WorkLogError(
                    "申し送りの状態が変更されています。画面を再読み込みしてください。"
                )
            if operation == "complete":
                self._journals.complete_handover_note(
                    note_id, actor.staff_id, actor.display_name, changed_at
                )
            else:
                self._journals.reopen_handover_note(
                    note_id, actor.staff_id, actor.display_name, changed_at
                )

    @staticmethod
    def _validate_field_value(input_type: str, value: str | None, label: str) -> None:
        if value is None or input_type == "text":
            return
        if input_type == "time" and _TIME.fullmatch(value) is None:
            raise WorkLogError(f"「{label}」は 00:00〜23:59 の HH:MM で入力してください。")
        if input_type == "number":
            if _DECIMAL.fullmatch(value) is None:
                raise WorkLogError(f"「{label}」は有限の plain decimal で入力してください。")
            if value.startswith("-") and value[1:].replace(".", "").strip("0") == "":
                raise WorkLogError(f"「{label}」に負のゼロは入力できません。")
