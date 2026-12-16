from __future__ import annotations

import json
from collections.abc import Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Protocol, TypeGuard
from zoneinfo import ZoneInfo

from building_manager_mini.core.timeutil import local_date_utc_range
from work_log_mini.core.contracts import (
    ClientRecord,
    JournalMeterItemRecord,
    JournalRecord,
    StoredIncidentRecord,
)
from work_log_mini.core.errors import WorkLogError
from work_log_mini.core.jma_daily_parser import WeatherField, WeatherQuality, WeatherValueStatus
from work_log_mini.core.jma_station_url import (
    JmaStationKind,
    JmaStationReference,
    build_jma_daily_url,
)
from work_log_mini.core.meter_values import METER_VALUE_KIND_LABELS, format_meter_value
from work_log_mini.core.output_contracts import JournalExportPhoto
from work_log_mini.core.output_photos import OutputPhoto, create_output_photo
from work_log_mini.core.shift_contracts import JournalShiftSnapshotRecord
from work_log_mini.core.shift_values import format_shift_snapshot
from work_log_mini.core.weather_contracts import (
    ClientWeatherStationAssignment,
    JournalWeatherItemRecord,
    WeatherStationRecord,
)

_UTC_FORMAT = "%Y-%m-%d %H:%M:%S"
_SUMMARY = frozenset({WeatherField.WEATHER_DAY, WeatherField.WEATHER_NIGHT})
_WEATHER_LABELS = {
    WeatherField.WEATHER_DAY: ("天気概況 (昼)", ""),
    WeatherField.WEATHER_NIGHT: ("天気概況 (夜)", ""),
    WeatherField.PRECIPITATION_TOTAL: ("降水量の合計", "mm"),
    WeatherField.PRECIPITATION_MAX_1H: ("1 時間降水量の最大", "mm"),
    WeatherField.TEMPERATURE_MAX: ("最高気温", "℃"),
    WeatherField.TEMPERATURE_AVERAGE: ("平均気温", "℃"),
    WeatherField.TEMPERATURE_MIN: ("最低気温", "℃"),
    WeatherField.HUMIDITY_AVERAGE: ("平均湿度", "%"),
    WeatherField.HUMIDITY_MINIMUM: ("最低湿度", "%"),
}
_QUALITY = {
    WeatherQuality.QUASI_NORMAL: (")", "準正常値"),
    WeatherQuality.INSUFFICIENT: ("]", "資料不足値"),
    WeatherQuality.MISSING: ("×", "欠測"),
    WeatherQuality.MISSING_OR_NOT_OBSERVED: ("///", "欠測または観測なし"),
    WeatherQuality.QUESTIONABLE: ("#", "疑問値"),
    WeatherQuality.NO_PHENOMENON: ("--", "該当現象なし"),
}
_STATUS = {
    WeatherValueStatus.BLANK: "空欄",
    WeatherValueStatus.NOT_OBSERVED: "観測項目外",
    WeatherValueStatus.UNRECOGNIZED: "未対応の表記",
}


@dataclass(frozen=True, slots=True)
class DocumentField:
    label: str
    input_type: str
    value: str
    note: str


@dataclass(frozen=True, slots=True)
class DocumentPhoto:
    image_data: bytes
    description: str


@dataclass(frozen=True, slots=True)
class DocumentIncident:
    period: str
    continuation: str
    content: str
    staff_names: tuple[str, ...]
    photos: tuple[DocumentPhoto, ...]


@dataclass(frozen=True, slots=True)
class DocumentItem:
    label: str
    value: str


@dataclass(frozen=True, slots=True)
class DocumentMeterItem:
    label: str
    value_kind: str
    value: str


@dataclass(frozen=True, slots=True)
class WeatherSource:
    station_name: str
    url: str


@dataclass(frozen=True, slots=True)
class JournalDocument:
    client_name: str
    business_date: date
    revision: int
    updated_at: str
    updated_by_name: str
    fields: tuple[DocumentField, ...]
    incidents: tuple[DocumentIncident, ...]
    meter_items: tuple[DocumentMeterItem, ...]
    weather_items: tuple[DocumentItem, ...]
    weather_legend: tuple[str, ...]
    weather_sources: tuple[WeatherSource, ...]
    shift_roster: str | None = None


@dataclass(frozen=True, slots=True)
class JournalDocumentSnapshot:
    client_name: str
    timezone: ZoneInfo
    journal: JournalRecord
    incidents: tuple[StoredIncidentRecord, ...]
    meter_items: tuple[JournalMeterItemRecord, ...]
    weather_items: tuple[JournalWeatherItemRecord, ...]
    hidden_weather: frozenset[WeatherField]
    summary_station: WeatherStationRecord | None
    measurement_station: WeatherStationRecord | None
    shift_roster: str | None = None


@dataclass(frozen=True, slots=True)
class DocumentBuildResult:
    document: JournalDocument
    photos: tuple[JournalExportPhoto, ...]


class DocumentRepository(Protocol):
    def transaction(self) -> AbstractContextManager[None]: ...

    def get_journal_by_id(self, journal_id: str) -> JournalRecord | None: ...

    def list_incidents(
        self, client_id: str, start_utc: str, end_utc: str
    ) -> list[StoredIncidentRecord]: ...

    def list_journal_meter_items(self, journal_id: str) -> list[JournalMeterItemRecord]: ...

    def list_journal_weather_items(self, journal_id: str) -> list[JournalWeatherItemRecord]: ...

    def list_journal_weather_hidden_items(self, journal_id: str) -> frozenset[WeatherField]: ...

    def get_client_weather_stations(self, client_id: str) -> ClientWeatherStationAssignment: ...

    def get_weather_station(self, station_id: str) -> WeatherStationRecord | None: ...

    def get_journal_shift_snapshot(self, journal_id: str) -> JournalShiftSnapshotRecord | None: ...


def read_document_snapshot(
    repository: DocumentRepository, journal_id: str, client: ClientRecord, timezone: ZoneInfo
) -> JournalDocumentSnapshot:
    return read_document_snapshots(repository, (journal_id,), client, timezone)[0]


def read_document_snapshots(
    repository: DocumentRepository,
    journal_ids: Sequence[str],
    client: ClientRecord,
    timezone: ZoneInfo,
) -> tuple[JournalDocumentSnapshot, ...]:
    with repository.transaction():
        return read_document_snapshots_in_transaction(repository, journal_ids, client, timezone)


def read_document_snapshots_in_transaction(
    repository: DocumentRepository,
    journal_ids: Sequence[str],
    client: ClientRecord,
    timezone: ZoneInfo,
) -> tuple[JournalDocumentSnapshot, ...]:
    """呼び出し側のトランザクション内で、比較計画と同じ時点の写しを読む。"""
    if not journal_ids or len(journal_ids) != len(set(journal_ids)):
        raise WorkLogError("出力する日誌の指定が不正です。")
    assignment = repository.get_client_weather_stations(client.client_id)
    summary = _station(repository, assignment.summary_station_id)
    measurement = _station(repository, assignment.measurement_station_id)
    snapshots: list[JournalDocumentSnapshot] = []
    for journal_id in journal_ids:
        journal = repository.get_journal_by_id(journal_id)
        if journal is None or journal.client_id != client.client_id:
            raise WorkLogError("日誌またはクライアントが見つかりません。")
        start, end = local_date_utc_range(journal.business_date, timezone)
        incidents = repository.list_incidents(
            journal.client_id, start.strftime(_UTC_FORMAT), end.strftime(_UTC_FORMAT)
        )
        snapshots.append(
            JournalDocumentSnapshot(
                client.display_name,
                timezone,
                journal,
                tuple(incidents),
                tuple(repository.list_journal_meter_items(journal_id)),
                tuple(repository.list_journal_weather_items(journal_id)),
                repository.list_journal_weather_hidden_items(journal_id),
                summary,
                measurement,
                _shift_roster(repository.get_journal_shift_snapshot(journal_id)),
            )
        )
    return tuple(snapshots)


def _station(repository: DocumentRepository, station_id: str | None) -> WeatherStationRecord | None:
    if station_id is None:
        return None
    station = repository.get_weather_station(station_id)
    if station is None:
        raise WorkLogError("割り当てられた天気の観測地点が見つかりません。")
    return station


def _shift_roster(snapshot: JournalShiftSnapshotRecord | None) -> str | None:
    return None if snapshot is None else format_shift_snapshot(snapshot.value_json)


def _local_time(value: str, timezone: ZoneInfo) -> datetime:
    try:
        return datetime.strptime(value, _UTC_FORMAT).replace(tzinfo=UTC).astimezone(timezone)
    except ValueError as error:
        raise WorkLogError("日誌の日時が不正です。") from error


def build_journal_document(snapshot: JournalDocumentSnapshot) -> DocumentBuildResult:
    return build_journal_documents((snapshot,))[0]


def build_journal_documents(
    snapshots: Sequence[JournalDocumentSnapshot],
) -> tuple[DocumentBuildResult, ...]:
    if not snapshots:
        raise WorkLogError("出力する日誌がありません。")
    cache: dict[bytes, OutputPhoto] = {}
    return tuple(_build_journal_document(snapshot, cache) for snapshot in snapshots)


def _build_journal_document(
    snapshot: JournalDocumentSnapshot, cache: dict[bytes, OutputPhoto]
) -> DocumentBuildResult:
    journal = snapshot.journal
    fields = tuple(
        DocumentField(
            field.label,
            field.input_type,
            field.value if field.value and field.value.strip() else "",
            field.note if field.note and field.note.strip() else "",
        )
        for field in sorted(journal.fields, key=lambda item: item.display_order)
        if (field.value and field.value.strip()) or (field.note and field.note.strip())
    )
    incidents: list[DocumentIncident] = []
    photo_history: list[JournalExportPhoto] = []
    _, day_end = local_date_utc_range(journal.business_date, snapshot.timezone)
    for incident in snapshot.incidents:
        start = _local_time(incident.starts_at_utc, snapshot.timezone)
        end = _local_time(incident.ends_at_utc, snapshot.timezone)
        continuation: list[str] = []
        if start.date() < journal.business_date:
            continuation.append("前日から継続")
        if end.astimezone(UTC) > day_end:
            continuation.append("翌日へ継続")
        photos: list[DocumentPhoto] = []
        selected = sorted(
            (photo for photo in incident.photos if photo.include_in_submission),
            key=lambda photo: photo.display_order,
        )
        for order, photo in enumerate(selected):
            image_data = photo.processed_photo.image_data
            output = cache.get(image_data)
            if output is None:
                output = create_output_photo(image_data)
                cache[image_data] = output
            photos.append(DocumentPhoto(output.image_data, photo.description))
            photo_history.append(
                JournalExportPhoto(
                    incident.incident_id,
                    photo.photo_id,
                    order,
                    photo.processed_photo.sha256,
                    output.sha256,
                )
            )
        incidents.append(
            DocumentIncident(
                f"{start:%Y-%m-%d %H:%M} ～ {end:%Y-%m-%d %H:%M}",
                "・".join(continuation),
                incident.content,
                tuple(staff.staff_name for staff in incident.staff),
                tuple(photos),
            )
        )
    meter_items: list[DocumentMeterItem] = []
    for item in sorted(snapshot.meter_items, key=lambda entry: entry.display_order):
        try:
            display = format_meter_value(item.value_json, item.value_kind, snapshot.timezone)
        except (ValueError, KeyError, TypeError) as error:
            raise WorkLogError("日誌の検針データが不正です。") from error
        if not display.startswith("検針日以外"):
            meter_items.append(
                DocumentMeterItem(item.label, METER_VALUE_KIND_LABELS[item.value_kind], display)
            )
    weather, legend, sources = _weather_document(
        journal.business_date,
        snapshot.weather_items,
        snapshot.hidden_weather,
        snapshot.summary_station,
        snapshot.measurement_station,
    )
    return DocumentBuildResult(
        JournalDocument(
            snapshot.client_name,
            journal.business_date,
            journal.revision,
            _local_time(journal.updated_at, snapshot.timezone).strftime(_UTC_FORMAT),
            journal.updated_by_name,
            fields,
            tuple(incidents),
            tuple(meter_items),
            weather,
            legend,
            sources,
            snapshot.shift_roster,
        ),
        tuple(photo_history),
    )


def _weather_document(
    business_date: date,
    items: Sequence[JournalWeatherItemRecord],
    hidden: frozenset[WeatherField],
    summary: WeatherStationRecord | None,
    measurement: WeatherStationRecord | None,
) -> tuple[tuple[DocumentItem, ...], tuple[str, ...], tuple[WeatherSource, ...]]:
    by_field = {item.item_id: item for item in items}
    displayed: list[DocumentItem] = []
    qualities: set[WeatherQuality] = set()
    sources: dict[tuple[str, str], WeatherSource] = {}
    for field in WeatherField:
        if field in hidden:
            continue
        label, unit = _WEATHER_LABELS[field]
        item = by_field.get(field)
        if item is None:
            station = summary if field in _SUMMARY else measurement
            text = (
                "観測項目外"
                if station is not None and field not in station.observed_fields
                else "未入力"
            )
        else:
            text, quality = _weather_value(item, unit)
            if quality is not None:
                qualities.add(quality)
            if item.source == "manual":
                text += " (手入力)"
            elif item.source == "fetched":
                try:
                    reference = JmaStationReference(
                        JmaStationKind(item.station_kind), item.prec_no or "", item.block_no or ""
                    )
                    observed = date.fromisoformat(item.observed_date or "")
                    if not item.jma_station_name or observed != business_date:
                        raise ValueError
                    url = build_jma_daily_url(reference, observed.year, observed.month)
                except ValueError as error:
                    raise WorkLogError("日誌の天気の出典が不正です。") from error
                sources[(item.jma_station_name, url)] = WeatherSource(item.jma_station_name, url)
            else:
                raise WorkLogError("日誌の天気の出所が不正です。")
        displayed.append(DocumentItem(label, text))
    legend = tuple(
        f"{symbol}: {meaning}"
        for quality, (symbol, meaning) in _QUALITY.items()
        if quality in qualities
    )
    return tuple(displayed), legend, tuple(sources.values())


def _is_object(value: object) -> TypeGuard[dict[str, object]]:
    return isinstance(value, dict)


def _weather_value(item: JournalWeatherItemRecord, unit: str) -> tuple[str, WeatherQuality | None]:
    try:
        value: object = json.loads(item.value_json)
        if (
            not _is_object(value)
            or set(value) != {"status", "value", "quality", "raw"}
            or not isinstance(value["raw"], str)
        ):
            raise ValueError
        status = WeatherValueStatus(value.get("status"))
        raw_quality = value.get("quality")
        quality = None if raw_quality is None else WeatherQuality(raw_quality)
        amount: object = value.get("value")
        if item.source == "manual" and (status != WeatherValueStatus.VALUE or quality is not None):
            raise ValueError
        if status == WeatherValueStatus.VALUE:
            if (
                not isinstance(amount, str)
                or not amount
                or quality not in {None, WeatherQuality.QUASI_NORMAL, WeatherQuality.INSUFFICIENT}
            ):
                raise ValueError
            suffix = f" {unit}" if unit else ""
            mark = f" {_QUALITY[quality][0]}" if quality is not None else ""
            return f"{amount}{suffix}{mark}", quality
        if amount is not None:
            raise ValueError
        if status == WeatherValueStatus.SYMBOL_ONLY:
            if quality is None or quality not in {
                WeatherQuality.MISSING,
                WeatherQuality.MISSING_OR_NOT_OBSERVED,
                WeatherQuality.QUESTIONABLE,
                WeatherQuality.NO_PHENOMENON,
            }:
                raise ValueError
            symbol, meaning = _QUALITY[quality]
            text = meaning if quality == WeatherQuality.QUESTIONABLE else f"{symbol} ({meaning})"
            return text, quality
        if quality is not None or status not in _STATUS:
            raise ValueError
        return _STATUS[status], None
    except (ValueError, TypeError, KeyError) as error:
        raise WorkLogError("日誌の天気データが不正です。") from error
