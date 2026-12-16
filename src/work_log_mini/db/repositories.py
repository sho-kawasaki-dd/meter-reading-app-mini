from __future__ import annotations

import json
import sqlite3
from collections.abc import Generator
from contextlib import contextmanager
from datetime import date
from uuid import uuid4

from work_log_mini.core.content_hash import build_incident_content
from work_log_mini.core.contracts import (
    ClientMeterItemRecord,
    ClientMeterPermissionRecord,
    HandoverHistoryRecord,
    HandoverNoteRecord,
    IncidentPhotoRecord,
    IncidentStaffRecord,
    JournalFieldRecord,
    JournalListRecord,
    JournalMeterItemRecord,
    JournalMeterItemReviewRecord,
    JournalMeterSource,
    JournalRecord,
    JournalSearchIncidentPhoto,
    JournalSearchIncidentRecord,
    JournalSearchSourceText,
    ProcessedPhoto,
    StoredIncidentRecord,
    TemplateFieldRecord,
)
from work_log_mini.core.errors import WorkLogError
from work_log_mini.core.jma_daily_parser import WeatherField
from work_log_mini.core.jma_station_url import JmaStationKind, JmaStationReference
from work_log_mini.core.output_contracts import (
    JournalExportRecord,
    LatestPdfExport,
)
from work_log_mini.core.shift_contracts import (
    JournalShiftReviewRecord,
    JournalShiftSnapshotRecord,
)
from work_log_mini.core.weather_contracts import (
    ClientWeatherStationAssignment,
    JournalWeatherFetchAttempt,
    JournalWeatherFetchedItem,
    JournalWeatherItemRecord,
    JournalWeatherItemReviewRecord,
    WeatherStationRecord,
)
from work_log_mini.db.connection import transaction

_WEATHER_FIELD_COLUMNS = (
    (WeatherField.WEATHER_DAY, "observes_weather_day"),
    (WeatherField.WEATHER_NIGHT, "observes_weather_night"),
    (WeatherField.PRECIPITATION_TOTAL, "observes_precipitation_total"),
    (WeatherField.PRECIPITATION_MAX_1H, "observes_precipitation_max_1h"),
    (WeatherField.TEMPERATURE_MAX, "observes_temperature_max"),
    (WeatherField.TEMPERATURE_AVERAGE, "observes_temperature_average"),
    (WeatherField.TEMPERATURE_MIN, "observes_temperature_min"),
    (WeatherField.HUMIDITY_AVERAGE, "observes_humidity_average"),
    (WeatherField.HUMIDITY_MINIMUM, "observes_humidity_minimum"),
)


def list_meter_content(connection: sqlite3.Connection, journal_id: str) -> list[dict[str, object]]:
    return [
        {
            "display_order": int(row[0]),
            "label": str(row[1]),
            "value_kind": str(row[2]),
            "target_type": str(row[3]),
            "purpose": str(row[4]),
            "period_start_date": str(row[5]),
            "period_end_date": str(row[6]),
            "show_on_reading_days_only": bool(row[7]),
            "value": json.loads(str(row[8])),
        }
        for row in connection.execute(
            "SELECT display_order, label, value_kind, target_type, purpose, "
            "period_start_date, period_end_date, show_on_reading_days_only, value_json "
            "FROM journal_meter_items WHERE journal_id = ? ORDER BY display_order",
            (journal_id,),
        )
    ]


def list_weather_content(
    connection: sqlite3.Connection, journal_id: str
) -> list[dict[str, object]]:
    result: list[dict[str, object]] = []
    for row in connection.execute(
        "SELECT item_id, source, value_json, station_kind, prec_no, block_no, jma_station_name "
        "FROM journal_weather_items WHERE journal_id = ? ORDER BY item_id",
        (journal_id,),
    ):
        item: dict[str, object] = {
            "item_id": str(row[0]),
            "source": str(row[1]),
            "value": json.loads(str(row[2])),
        }
        if row[1] == "fetched":
            item.update(
                {
                    "station_kind": str(row[3]),
                    "prec_no": str(row[4]),
                    "block_no": str(row[5]),
                    "jma_station_name": str(row[6]),
                }
            )
        result.append(item)
    return result


class SQLiteJournalRepository:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    @contextmanager
    def transaction(self) -> Generator[None]:
        with transaction(self._connection):
            yield

    def record_export(self, export: JournalExportRecord) -> None:
        try:
            with transaction(self._connection):
                self.record_export_in_transaction(export)
        except sqlite3.DatabaseError as error:
            raise WorkLogError("出力履歴を保存できません。") from error

    def record_export_in_transaction(self, export: JournalExportRecord) -> None:
        if not export.entries:
            raise WorkLogError("出力履歴には 1 件以上の日誌が必要です。")
        if not self._connection.in_transaction:
            raise WorkLogError("出力履歴の保存にはトランザクションが必要です。")
        try:
            self._execute_write(
                "INSERT INTO journal_exports "
                "(export_id, client_id, export_type, period_start_date, period_end_date, "
                "exported_at, exported_by_staff_id, exported_by_name, file_name, byte_count, "
                "sha256, page_count, warnings_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    export.export_id,
                    export.client_id,
                    export.export_type,
                    export.period_start_date.isoformat(),
                    export.period_end_date.isoformat(),
                    export.exported_at,
                    export.exported_by_staff_id,
                    export.exported_by_name,
                    export.file_name,
                    export.byte_count,
                    export.sha256,
                    export.page_count,
                    export.warnings_json,
                ),
            )
            self._executemany_write(
                "INSERT INTO journal_export_entries "
                "(export_id, journal_id, business_date, revision, content_hash) "
                "VALUES (?, ?, ?, ?, ?)",
                [
                    (
                        export.export_id,
                        entry.journal_id,
                        entry.business_date.isoformat(),
                        entry.revision,
                        entry.content_hash,
                    )
                    for entry in export.entries
                ],
            )
            self._executemany_write(
                "INSERT INTO journal_export_photos "
                "(export_id, journal_id, incident_id, photo_id, display_order, "
                "source_sha256, output_sha256) VALUES (?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        export.export_id,
                        entry.journal_id,
                        photo.incident_id,
                        photo.photo_id,
                        photo.display_order,
                        photo.source_sha256,
                        photo.output_sha256,
                    )
                    for entry in export.entries
                    for photo in entry.photos
                ],
            )
        except sqlite3.DatabaseError as error:
            raise WorkLogError("出力履歴を保存できません。") from error

    def get_latest_pdf_export(self, journal_id: str) -> LatestPdfExport | None:
        try:
            row = self._connection.execute(
                "SELECT exports.export_id, exports.export_type, entries.revision, "
                "exports.exported_at FROM journal_export_entries AS entries "
                "JOIN journal_exports AS exports USING (export_id) "
                "LEFT JOIN mail_dispatches AS dispatch ON dispatch.export_id = exports.export_id "
                "WHERE entries.journal_id = ? "
                "AND exports.export_type IN ('daily_pdf', 'monthly_pdf') "
                "AND (dispatch.state IS NULL "
                "OR dispatch.state NOT IN ('launch_failed', 'not_sent')) "
                "ORDER BY exports.exported_at DESC, exports.rowid DESC LIMIT 1",
                (journal_id,),
            ).fetchone()
        except sqlite3.DatabaseError as error:
            raise WorkLogError("出力履歴の読み込みに失敗しました。") from error
        if row is None:
            return None
        if row[1] == "daily_pdf":
            export_type = "daily_pdf"
        elif row[1] == "monthly_pdf":
            export_type = "monthly_pdf"
        else:
            raise WorkLogError("出力履歴の PDF 種別が不正です。")
        return LatestPdfExport(
            export_id=str(row[0]),
            export_type=export_type,
            revision=self._integer(row[2]),
            exported_at=str(row[3]),
        )

    def list_meter_content(self, journal_id: str) -> list[dict[str, object]]:
        return list_meter_content(self._connection, journal_id)

    def list_weather_content(self, journal_id: str) -> list[dict[str, object]]:
        return list_weather_content(self._connection, journal_id)

    def list_journal_weather_items(self, journal_id: str) -> list[JournalWeatherItemRecord]:
        rows = self._weather_read(
            "SELECT item_id, source, value_json, station_id, jma_station_name, station_kind, "
            "prec_no, block_no, observed_date, retrieved_at, comparison_hash "
            "FROM journal_weather_items WHERE journal_id = ? ORDER BY item_id",
            (journal_id,),
        )
        try:
            return [
                JournalWeatherItemRecord(
                    WeatherField(self._weather_text(row[0])),
                    self._weather_text(row[1]),
                    self._weather_text(row[2]),
                    None if row[3] is None else self._weather_text(row[3]),
                    None if row[4] is None else self._weather_text(row[4]),
                    None if row[5] is None else self._weather_text(row[5]),
                    None if row[6] is None else self._weather_text(row[6]),
                    None if row[7] is None else self._weather_text(row[7]),
                    None if row[8] is None else self._weather_text(row[8]),
                    None if row[9] is None else self._weather_text(row[9]),
                    None if row[10] is None else self._weather_text(row[10]),
                )
                for row in rows
            ]
        except ValueError as error:
            raise WorkLogError("日誌の天気項目が不正です。") from error

    def set_manual_weather_item(
        self, journal_id: str, item_id: WeatherField, value_json: str | None
    ) -> None:
        if value_json is None:
            self._execute_write(
                "DELETE FROM journal_weather_items "
                "WHERE journal_id = ? AND item_id = ? AND source = 'manual'",
                (journal_id, item_id.value),
            )
        else:
            self._execute_write(
                "INSERT INTO journal_weather_items (journal_id, item_id, source, value_json) "
                "VALUES (?, ?, 'manual', ?) ON CONFLICT(journal_id, item_id) DO UPDATE SET "
                "source = 'manual', value_json = excluded.value_json, station_id = NULL, "
                "station_kind = NULL, prec_no = NULL, block_no = NULL, jma_station_name = NULL, "
                "observed_date = NULL, retrieved_at = NULL, comparison_hash = NULL",
                (journal_id, item_id.value, value_json),
            )

    def set_fetched_weather_item(
        self, journal_id: str, item: JournalWeatherFetchedItem, value_json: str, digest: str
    ) -> None:
        reference = item.station.reference
        self._execute_write(
            "INSERT INTO journal_weather_items "
            "(journal_id, item_id, source, value_json, station_id, station_kind, prec_no, "
            "block_no, jma_station_name, observed_date, retrieved_at, comparison_hash) "
            "VALUES (?, ?, 'fetched', ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(journal_id, item_id) DO UPDATE SET source = excluded.source, "
            "value_json = excluded.value_json, station_id = excluded.station_id, "
            "station_kind = excluded.station_kind, prec_no = excluded.prec_no, "
            "block_no = excluded.block_no, jma_station_name = excluded.jma_station_name, "
            "observed_date = excluded.observed_date, retrieved_at = excluded.retrieved_at, "
            "comparison_hash = excluded.comparison_hash",
            (
                journal_id,
                item.item_id.value,
                value_json,
                item.station.station_id,
                reference.station_kind.value,
                reference.prec_no,
                reference.block_no,
                item.station.jma_station_name,
                item.business_date.isoformat(),
                item.retrieved_at,
                digest,
            ),
        )

    def list_weather_fetch_attempts(self, journal_id: str) -> list[JournalWeatherFetchAttempt]:
        return [
            JournalWeatherFetchAttempt(*(self._weather_text(value) for value in row))
            for row in self._weather_read(
                "SELECT station_role, result, reason_code, attempted_at "
                "FROM journal_weather_fetch_attempts WHERE journal_id = ? ORDER BY station_role",
                (journal_id,),
            )
        ]

    def set_weather_fetch_attempt(
        self, journal_id: str, attempt: JournalWeatherFetchAttempt
    ) -> None:
        self._execute_write(
            "INSERT INTO journal_weather_fetch_attempts VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(journal_id, station_role) DO UPDATE SET result = excluded.result, "
            "reason_code = excluded.reason_code, attempted_at = excluded.attempted_at",
            (
                journal_id,
                attempt.station_role,
                attempt.result,
                attempt.reason_code,
                attempt.attempted_at,
            ),
        )

    def clear_weather_fetch_attempt(self, journal_id: str, role: str) -> None:
        self._execute_write(
            "DELETE FROM journal_weather_fetch_attempts WHERE journal_id = ? AND station_role = ?",
            (journal_id, role),
        )

    def get_latest_journal_weather_item_review(
        self, journal_id: str, item_id: WeatherField
    ) -> JournalWeatherItemReviewRecord | None:
        row = self._weather_read(
            "SELECT review_number, selection, comparison_state, reviewed_snapshot_hash, "
            "reviewed_latest_hash, staff_id, staff_name, reviewed_at "
            "FROM journal_weather_item_reviews WHERE journal_id = ? AND item_id = ? "
            "ORDER BY review_number DESC LIMIT 1",
            (journal_id, item_id.value),
        ).fetchone()
        if row is None:
            return None
        try:
            return JournalWeatherItemReviewRecord(
                self._weather_integer(row[0]),
                self._weather_text(row[1]),
                self._weather_text(row[2]),
                self._weather_text(row[3]),
                self._weather_text(row[4]),
                self._weather_text(row[5]),
                self._weather_text(row[6]),
                self._weather_text(row[7]),
            )
        except (TypeError, ValueError) as error:
            raise WorkLogError("天気の確認履歴が不正です。") from error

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
    ) -> None:
        self._execute_write(
            "INSERT INTO journal_weather_item_reviews "
            "(journal_id, item_id, review_number, selection, comparison_state, "
            "reviewed_snapshot_hash, reviewed_latest_hash, staff_id, staff_name, reviewed_at) "
            "SELECT ?, ?, COALESCE(MAX(review_number), 0) + 1, ?, ?, ?, ?, ?, ?, ? "
            "FROM journal_weather_item_reviews WHERE journal_id = ? AND item_id = ?",
            (
                journal_id,
                item_id.value,
                selection,
                comparison_state,
                reviewed_snapshot_hash,
                reviewed_latest_hash,
                staff_id,
                staff_name,
                reviewed_at,
                journal_id,
                item_id.value,
            ),
        )

    def list_journal_meter_items(self, journal_id: str) -> list[JournalMeterItemRecord]:
        rows = self._connection.execute(
            "SELECT journal_meter_item_id, client_meter_item_id, display_order, label, value_kind, "
            "target_type, target_id, purpose, show_on_reading_days_only, source_series_id, "
            "source_schema_version, source_api_version, period_start_date, period_end_date, "
            "retrieved_at, value_json, comparison_hash FROM journal_meter_items "
            "WHERE journal_id = ? ORDER BY display_order",
            (journal_id,),
        ).fetchall()
        return [
            JournalMeterItemRecord(
                str(row[0]),
                str(row[1]),
                self._integer(row[2]),
                str(row[3]),
                str(row[4]),
                str(row[5]),
                str(row[6]),
                str(row[7]),
                bool(row[8]),
                str(row[9]),
                self._integer(row[10]),
                self._integer(row[11]),
                str(row[12]),
                str(row[13]),
                str(row[14]),
                str(row[15]),
                str(row[16]),
                tuple(
                    JournalMeterSource(
                        str(source[0]), None if source[1] is None else str(source[1])
                    )
                    for source in self._connection.execute(
                        "SELECT measurement_definition_id, formula_effective_from_date "
                        "FROM journal_meter_item_sources WHERE journal_meter_item_id = ? "
                        "ORDER BY measurement_definition_id, formula_effective_from_date",
                        (row[0],),
                    )
                ),
            )
            for row in rows
        ]

    def replace_journal_meter_items(
        self, journal_id: str, items: list[JournalMeterItemRecord]
    ) -> None:
        existing = self.list_journal_meter_items(journal_id)
        retained = {item.journal_meter_item_id for item in items}
        for item in existing:
            if item.journal_meter_item_id not in retained:
                self._execute_write(
                    "DELETE FROM journal_meter_items "
                    "WHERE journal_id = ? AND journal_meter_item_id = ?",
                    (journal_id, item.journal_meter_item_id),
                )
        if existing:
            offset = max(item.display_order for item in existing) + len(items) + 1
            self._execute_write(
                "UPDATE journal_meter_items SET display_order = display_order + ? "
                "WHERE journal_id = ?",
                (offset, journal_id),
            )
        for item in items:
            cursor = self._execute_write(
                "INSERT INTO journal_meter_items "
                "(journal_meter_item_id, journal_id, client_meter_item_id, display_order, label, "
                "value_kind, target_type, target_id, purpose, show_on_reading_days_only, "
                "source_application, source_series_id, source_schema_version, source_api_version, "
                "period_start_date, period_end_date, retrieved_at, value_json, comparison_hash) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'meter-reading', ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(journal_meter_item_id) DO UPDATE SET "
                "client_meter_item_id=excluded.client_meter_item_id, "
                "display_order=excluded.display_order, label=excluded.label, "
                "value_kind=excluded.value_kind, target_type=excluded.target_type, "
                "target_id=excluded.target_id, purpose=excluded.purpose, "
                "show_on_reading_days_only=excluded.show_on_reading_days_only, "
                "source_series_id=excluded.source_series_id, "
                "source_schema_version=excluded.source_schema_version, "
                "source_api_version=excluded.source_api_version, "
                "period_start_date=excluded.period_start_date, "
                "period_end_date=excluded.period_end_date, retrieved_at=excluded.retrieved_at, "
                "value_json=excluded.value_json, comparison_hash=excluded.comparison_hash "
                "WHERE journal_meter_items.journal_id = excluded.journal_id",
                (
                    item.journal_meter_item_id,
                    journal_id,
                    item.client_meter_item_id,
                    item.display_order,
                    item.label,
                    item.value_kind,
                    item.target_type,
                    item.target_id,
                    item.purpose,
                    int(item.show_on_reading_days_only),
                    item.source_series_id,
                    item.source_schema_version,
                    item.source_api_version,
                    item.period_start_date,
                    item.period_end_date,
                    item.retrieved_at,
                    item.value_json,
                    item.comparison_hash,
                ),
            )
            if cursor.rowcount != 1:
                raise WorkLogError("別の日誌の検針データを更新できません。")
            self._execute_write(
                "DELETE FROM journal_meter_item_sources WHERE journal_meter_item_id = ?",
                (item.journal_meter_item_id,),
            )
            self._executemany_write(
                "INSERT INTO journal_meter_item_sources VALUES (?, ?, ?, ?)",
                [
                    (
                        str(uuid4()),
                        item.journal_meter_item_id,
                        source.measurement_definition_id,
                        source.formula_effective_from_date,
                    )
                    for source in item.sources
                ],
            )

    def get_latest_journal_meter_item_review(
        self, journal_meter_item_id: str
    ) -> JournalMeterItemReviewRecord | None:
        row = self._connection.execute(
            "SELECT review_number, selection, comparison_state, reviewed_latest_hash, staff_id, "
            "staff_name, reviewed_at FROM journal_meter_item_reviews "
            "WHERE journal_meter_item_id = ? ORDER BY review_number DESC LIMIT 1",
            (journal_meter_item_id,),
        ).fetchone()
        if row is None:
            return None
        return JournalMeterItemReviewRecord(
            self._integer(row[0]),
            str(row[1]),
            str(row[2]),
            None if row[3] is None else str(row[3]),
            str(row[4]),
            str(row[5]),
            str(row[6]),
        )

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
    ) -> None:
        row = self._connection.execute(
            "SELECT COALESCE(MAX(review_number), 0) + 1 "
            "FROM journal_meter_item_reviews WHERE journal_meter_item_id = ?",
            (journal_meter_item_id,),
        ).fetchone()
        if row is None or type(row[0]) is not int:
            raise WorkLogError("検針データの確認履歴番号を取得できません。")
        self._execute_write(
            "INSERT INTO journal_meter_item_reviews "
            "(journal_meter_item_id, review_number, selection, comparison_state, "
            "reviewed_latest_hash, staff_id, staff_name, reviewed_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                journal_meter_item_id,
                row[0],
                selection,
                comparison_state,
                reviewed_latest_hash,
                staff_id,
                staff_name,
                reviewed_at,
            ),
        )

    def list_journals(self, client_id: str) -> list[JournalListRecord]:
        rows = self._connection.execute(
            "SELECT journal_id, business_date, revision, updated_at, updated_by_name "
            "FROM journals WHERE client_id = ? ORDER BY business_date DESC",
            (client_id,),
        )
        return [
            JournalListRecord(
                journal_id=str(row[0]),
                business_date=date.fromisoformat(str(row[1])),
                revision=int(row[2]),
                updated_at=str(row[3]),
                updated_by_name=str(row[4]),
            )
            for row in rows
        ]

    def list_journal_search_data(
        self, client_id: str, start_date: date | None, end_date: date | None
    ) -> tuple[list[JournalListRecord], list[JournalSearchSourceText]]:
        if (start_date is None) != (end_date is None):
            raise WorkLogError("検索期間の開始日と終了日を両方指定してください。")
        start_text = None if start_date is None else start_date.isoformat()
        end_text = None if end_date is None else end_date.isoformat()
        rows = self._connection.execute(
            "SELECT j.journal_id, j.business_date, j.revision, j.updated_at, "
            "j.updated_by_name, f.label, f.display_order, f.value, f.note "
            "FROM journals AS j LEFT JOIN journal_fields AS f ON f.journal_id = j.journal_id "
            "WHERE j.client_id = ? AND (? IS NULL OR j.business_date >= ?) "
            "AND (? IS NULL OR j.business_date <= ?) "
            "ORDER BY j.business_date DESC, f.display_order, f.field_id",
            (client_id, start_text, start_text, end_text, end_text),
        )
        journals_by_id: dict[str, JournalListRecord] = {}
        sources: list[JournalSearchSourceText] = []
        for row in rows:
            journal_id = str(row[0])
            journals_by_id.setdefault(
                journal_id,
                JournalListRecord(
                    journal_id=journal_id,
                    business_date=date.fromisoformat(str(row[1])),
                    revision=self._integer(row[2]),
                    updated_at=str(row[3]),
                    updated_by_name=str(row[4]),
                ),
            )
            if row[5] is None or row[6] is None:
                continue
            label = str(row[5])
            display_order = self._integer(row[6])
            if row[7] is not None:
                sources.append(
                    JournalSearchSourceText(
                        journal_id,
                        "template_value",
                        f"テンプレート『{label}』の値",
                        str(row[7]),
                        (0, display_order, 0),
                    )
                )
            if row[8] is not None:
                sources.append(
                    JournalSearchSourceText(
                        journal_id,
                        "template_note",
                        f"テンプレート『{label}』の備考",
                        str(row[8]),
                        (0, display_order, 1),
                    )
                )
        return list(journals_by_id.values()), sources

    def list_journal_search_meter_items(
        self, client_id: str, start_date: date | None, end_date: date | None
    ) -> list[tuple[str, int, str, str, str]]:
        if (start_date is None) != (end_date is None):
            raise WorkLogError("検索期間の開始日と終了日を両方指定してください。")
        start = None if start_date is None else start_date.isoformat()
        end = None if end_date is None else end_date.isoformat()
        return [
            (str(row[0]), self._integer(row[1]), str(row[2]), str(row[3]), str(row[4]))
            for row in self._connection.execute(
                "SELECT m.journal_id, m.display_order, m.label, m.value_kind, m.value_json "
                "FROM journal_meter_items AS m JOIN journals AS j ON j.journal_id = m.journal_id "
                "WHERE j.client_id = ? AND (? IS NULL OR j.business_date >= ?) "
                "AND (? IS NULL OR j.business_date <= ?) "
                "ORDER BY j.business_date DESC, m.display_order",
                (client_id, start, start, end, end),
            )
        ]

    def list_journal_search_weather_items(
        self, client_id: str, start_date: date | None, end_date: date | None
    ) -> list[tuple[str, str, str]]:
        if (start_date is None) != (end_date is None):
            raise WorkLogError("検索期間の開始日と終了日を両方指定してください。")
        start = None if start_date is None else start_date.isoformat()
        end = None if end_date is None else end_date.isoformat()
        return [
            (str(row[0]), str(row[1]), str(row[2]))
            for row in self._connection.execute(
                "SELECT w.journal_id, w.item_id, w.value_json "
                "FROM journal_weather_items AS w JOIN journals AS j ON j.journal_id = w.journal_id "
                "WHERE j.client_id = ? AND (? IS NULL OR j.business_date >= ?) "
                "AND (? IS NULL OR j.business_date <= ?) "
                "AND w.item_id IN ('weather_day', 'weather_night') "
                "AND NOT EXISTS (SELECT 1 FROM journal_weather_hidden_items AS h "
                "WHERE h.journal_id = w.journal_id AND h.item_id = w.item_id) "
                "ORDER BY j.business_date DESC, w.item_id",
                (client_id, start, start, end, end),
            )
        ]

    def list_journal_search_shift_snapshots(
        self, client_id: str, start_date: date | None, end_date: date | None
    ) -> list[tuple[str, str]]:
        if (start_date is None) != (end_date is None):
            raise WorkLogError("検索期間の開始日と終了日を両方指定してください。")
        start = None if start_date is None else start_date.isoformat()
        end = None if end_date is None else end_date.isoformat()
        return [
            (str(row[0]), str(row[1]))
            for row in self._connection.execute(
                "SELECT s.journal_id, s.value_json "
                "FROM journal_shift_snapshots AS s "
                "JOIN journals AS j ON j.journal_id = s.journal_id "
                "WHERE j.client_id = ? AND (? IS NULL OR j.business_date >= ?) "
                "AND (? IS NULL OR j.business_date <= ?) "
                "ORDER BY j.business_date DESC",
                (client_id, start, start, end, end),
            )
        ]

    def list_client_shift_settings(self) -> dict[str, bool]:
        return {
            str(row[0]): self._integer(row[1]) == 1
            for row in self._connection.execute(
                "SELECT client_id, include_in_daily_report FROM client_shift_settings"
            )
        }

    def save_client_shift_setting(self, client_id: str, enabled: bool, updated_at: str) -> None:
        self._execute_write(
            "INSERT INTO client_shift_settings "
            "(client_id, include_in_daily_report, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(client_id) DO UPDATE SET "
            "include_in_daily_report = excluded.include_in_daily_report, "
            "updated_at = excluded.updated_at",
            (client_id, int(enabled), updated_at),
        )

    def get_journal_shift_snapshot(self, journal_id: str) -> JournalShiftSnapshotRecord | None:
        row = self._connection.execute(
            "SELECT source_schema_version, source_api_version, status, target_month, "
            "shift_month_id, version, confirmed_at, unconfirmed_reason, value_json, "
            "daily_content_hash, retrieved_at FROM journal_shift_snapshots "
            "WHERE journal_id = ?",
            (journal_id,),
        ).fetchone()
        if row is None:
            return None
        return JournalShiftSnapshotRecord(
            journal_id=journal_id,
            source_schema_version=self._integer(row[0]),
            source_api_version=self._integer(row[1]),
            status=str(row[2]),
            target_month=str(row[3]),
            shift_month_id=None if row[4] is None else str(row[4]),
            version=None if row[5] is None else self._integer(row[5]),
            confirmed_at=None if row[6] is None else str(row[6]),
            unconfirmed_reason=None if row[7] is None else str(row[7]),
            value_json=str(row[8]),
            daily_content_hash=str(row[9]),
            retrieved_at=str(row[10]),
        )

    def save_journal_shift_snapshot(self, snapshot: JournalShiftSnapshotRecord) -> None:
        self._execute_write(
            "INSERT INTO journal_shift_snapshots "
            "(journal_id, source_application, source_schema_version, source_api_version, "
            "status, target_month, shift_month_id, version, confirmed_at, "
            "unconfirmed_reason, value_json, daily_content_hash, retrieved_at) "
            "VALUES (?, 'shift', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(journal_id) DO UPDATE SET "
            "source_application = excluded.source_application, "
            "source_schema_version = excluded.source_schema_version, "
            "source_api_version = excluded.source_api_version, status = excluded.status, "
            "target_month = excluded.target_month, shift_month_id = excluded.shift_month_id, "
            "version = excluded.version, confirmed_at = excluded.confirmed_at, "
            "unconfirmed_reason = excluded.unconfirmed_reason, value_json = excluded.value_json, "
            "daily_content_hash = excluded.daily_content_hash, "
            "retrieved_at = excluded.retrieved_at",
            (
                snapshot.journal_id,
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
        )

    def delete_journal_shift_snapshot(self, journal_id: str) -> None:
        self._execute_write(
            "DELETE FROM journal_shift_snapshots WHERE journal_id = ?", (journal_id,)
        )

    def is_journal_shift_auto_import_opted_out(self, journal_id: str) -> bool:
        row = self._connection.execute(
            "SELECT EXISTS(SELECT 1 FROM journal_shift_auto_import_opt_outs WHERE journal_id = ?)",
            (journal_id,),
        ).fetchone()
        return row == (1,)

    def set_journal_shift_auto_import_opt_out(self, journal_id: str, recorded_at: str) -> None:
        self._execute_write(
            "INSERT INTO journal_shift_auto_import_opt_outs (journal_id, recorded_at) "
            "VALUES (?, ?) ON CONFLICT(journal_id) DO UPDATE SET "
            "recorded_at = excluded.recorded_at",
            (journal_id, recorded_at),
        )

    def clear_journal_shift_auto_import_opt_out(self, journal_id: str) -> None:
        self._execute_write(
            "DELETE FROM journal_shift_auto_import_opt_outs WHERE journal_id = ?", (journal_id,)
        )

    def get_latest_journal_shift_review(self, journal_id: str) -> JournalShiftReviewRecord | None:
        row = self._connection.execute(
            "SELECT review_number, selection, comparison_state, reviewed_snapshot_hash, "
            "reviewed_latest_hash, staff_id, staff_name, reviewed_at "
            "FROM journal_shift_reviews WHERE journal_id = ? "
            "ORDER BY review_number DESC LIMIT 1",
            (journal_id,),
        ).fetchone()
        if row is None:
            return None
        return JournalShiftReviewRecord(
            self._integer(row[0]),
            str(row[1]),
            str(row[2]),
            str(row[3]),
            str(row[4]),
            str(row[5]),
            str(row[6]),
            str(row[7]),
        )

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
    ) -> None:
        self._execute_write(
            "INSERT INTO journal_shift_reviews "
            "(journal_id, review_number, selection, comparison_state, "
            "reviewed_snapshot_hash, reviewed_latest_hash, staff_id, staff_name, reviewed_at) "
            "SELECT ?, COALESCE(MAX(review_number), 0) + 1, ?, ?, ?, ?, ?, ?, ? "
            "FROM journal_shift_reviews WHERE journal_id = ?",
            (
                journal_id,
                selection,
                comparison_state,
                reviewed_snapshot_hash,
                reviewed_latest_hash,
                staff_id,
                staff_name,
                reviewed_at,
                journal_id,
            ),
        )

    def list_journal_search_incidents(
        self, client_id: str, start_utc: str | None, end_utc: str | None
    ) -> list[JournalSearchIncidentRecord]:
        if (start_utc is None) != (end_utc is None):
            raise WorkLogError("検索期間の UTC 開始・終了を両方指定してください。")
        rows = self._connection.execute(
            "SELECT i.incident_id, i.starts_at, i.ends_at, i.content, i.created_order, "
            "p.description, p.include_in_submission, p.display_order "
            "FROM incidents AS i LEFT JOIN incident_photos AS p "
            "ON p.incident_id = i.incident_id "
            "WHERE i.client_id = ? AND (? IS NULL OR "
            "(i.starts_at < ? AND i.ends_at > ?)) "
            "ORDER BY i.starts_at, i.created_order, p.display_order",
            (client_id, start_utc, end_utc, start_utc),
        )
        incident_data: dict[
            str,
            tuple[str, str, str, int, list[JournalSearchIncidentPhoto]],
        ] = {}
        for row in rows:
            incident_id = str(row[0])
            data = incident_data.setdefault(
                incident_id,
                (str(row[1]), str(row[2]), str(row[3]), self._integer(row[4]), []),
            )
            if row[5] is not None:
                if type(row[6]) is not int or row[7] is None:
                    raise WorkLogError("検索対象の写真情報が不正です。")
                data[4].append(
                    JournalSearchIncidentPhoto(
                        description=str(row[5]),
                        include_in_submission=bool(row[6]),
                        display_order=self._integer(row[7]),
                    )
                )
        return [
            JournalSearchIncidentRecord(
                incident_id=incident_id,
                starts_at_utc=starts_at,
                ends_at_utc=ends_at,
                content=content,
                created_order=created_order,
                photos=tuple(photos),
            )
            for incident_id, (starts_at, ends_at, content, created_order, photos) in (
                incident_data.items()
            )
        ]

    def list_template_fields(self, client_id: str) -> list[TemplateFieldRecord]:
        rows = self._connection.execute(
            "SELECT field_id, label, input_type, display_order FROM client_template_fields "
            "WHERE client_id = ? ORDER BY display_order",
            (client_id,),
        )
        return [
            TemplateFieldRecord(str(row[0]), str(row[1]), str(row[2]), int(row[3])) for row in rows
        ]

    def replace_template_fields(self, client_id: str, fields: list[TemplateFieldRecord]) -> None:
        self._execute_write("DELETE FROM client_template_fields WHERE client_id = ?", (client_id,))
        self._executemany_write(
            "INSERT INTO client_template_fields "
            "(field_id, client_id, label, input_type, display_order) VALUES (?, ?, ?, ?, ?)",
            [
                (field.field_id, client_id, field.label, field.input_type, field.display_order)
                for field in fields
            ],
        )

    def list_client_meter_permissions(self, client_id: str) -> list[ClientMeterPermissionRecord]:
        rows = self._connection.execute(
            "SELECT client_id, source_series_id, measurement_definition_id, created_at "
            "FROM client_meter_permissions WHERE client_id = ? "
            "ORDER BY source_series_id, measurement_definition_id",
            (client_id,),
        )
        return [
            ClientMeterPermissionRecord(str(row[0]), str(row[1]), str(row[2]), str(row[3]))
            for row in rows
        ]

    def list_client_meter_items(self, client_id: str) -> list[ClientMeterItemRecord]:
        rows = self._connection.execute(
            "SELECT item_id, client_id, source_series_id, target_type, target_id, value_kind, "
            "show_on_reading_days_only, label, display_order "
            "FROM client_meter_items WHERE client_id = ? "
            "ORDER BY display_order, item_id",
            (client_id,),
        )
        return [
            ClientMeterItemRecord(
                item_id=str(row[0]),
                client_id=str(row[1]),
                source_series_id=str(row[2]),
                target_type=str(row[3]),
                target_id=str(row[4]),
                value_kind=str(row[5]),
                show_on_reading_days_only=bool(row[6]),
                label=str(row[7]),
                display_order=self._integer(row[8]),
            )
            for row in rows
        ]

    def replace_client_meter_permissions(
        self,
        client_id: str,
        source_series_id: str,
        permissions: list[ClientMeterPermissionRecord],
    ) -> None:
        self._execute_write(
            "DELETE FROM client_meter_permissions WHERE client_id = ? AND source_series_id = ?",
            (client_id, source_series_id),
        )
        self._executemany_write(
            "INSERT INTO client_meter_permissions "
            "(client_id, source_series_id, measurement_definition_id, created_at) "
            "VALUES (?, ?, ?, ?)",
            [
                (
                    item.client_id,
                    item.source_series_id,
                    item.measurement_definition_id,
                    item.created_at,
                )
                for item in permissions
            ],
        )

    def replace_client_meter_items(
        self, client_id: str, items: list[ClientMeterItemRecord]
    ) -> None:
        self._execute_write("DELETE FROM client_meter_items WHERE client_id = ?", (client_id,))
        self._executemany_write(
            "INSERT INTO client_meter_items "
            "(item_id, client_id, source_series_id, target_type, target_id, value_kind, "
            "show_on_reading_days_only, label, display_order) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    item.item_id,
                    item.client_id,
                    item.source_series_id,
                    item.target_type,
                    item.target_id,
                    item.value_kind,
                    int(item.show_on_reading_days_only),
                    item.label,
                    item.display_order,
                )
                for item in items
            ],
        )

    def delete_client_meter_permission(
        self, client_id: str, source_series_id: str, measurement_definition_id: str
    ) -> None:
        self._execute_write(
            "DELETE FROM client_meter_permissions "
            "WHERE client_id = ? AND source_series_id = ? AND measurement_definition_id = ?",
            (client_id, source_series_id, measurement_definition_id),
        )

    def delete_client_meter_item(self, client_id: str, item_id: str) -> None:
        self._execute_write(
            "DELETE FROM client_meter_items WHERE client_id = ? AND item_id = ?",
            (client_id, item_id),
        )

    def get_journal(self, client_id: str, business_date: date) -> JournalRecord | None:
        row = self._connection.execute(
            "SELECT journal_id, client_id, business_date, revision, content_hash, updated_at, "
            "updated_by_name "
            "FROM journals WHERE client_id = ? AND business_date = ?",
            (client_id, business_date.isoformat()),
        ).fetchone()
        return None if row is None else self._journal_from_row(row)

    def get_journal_by_id(self, journal_id: str) -> JournalRecord | None:
        row = self._connection.execute(
            "SELECT journal_id, client_id, business_date, revision, content_hash, updated_at, "
            "updated_by_name "
            "FROM journals WHERE journal_id = ?",
            (journal_id,),
        ).fetchone()
        return None if row is None else self._journal_from_row(row)

    def list_content_incidents(
        self, client_id: str, start_utc: str, end_utc: str
    ) -> list[dict[str, object]]:
        incidents: list[dict[str, object]] = []
        rows = self._connection.execute(
            "SELECT incident_id, starts_at, ends_at, content, created_order FROM incidents "
            "WHERE client_id = ? AND starts_at < ? AND ends_at > ? "
            "ORDER BY starts_at, created_order",
            (client_id, end_utc, start_utc),
        )
        for row in rows:
            staff_names = [
                str(staff_row[0])
                for staff_row in self._connection.execute(
                    "SELECT staff_name FROM incident_staff WHERE incident_id = ? "
                    "ORDER BY display_order",
                    (row[0],),
                )
            ]
            submitted_photos = [
                {
                    "sha256": str(photo_row[0]),
                    "description": str(photo_row[1]),
                    "display_order": order,
                }
                for order, photo_row in enumerate(
                    self._connection.execute(
                        "SELECT sha256, description FROM incident_photos "
                        "WHERE incident_id = ? AND include_in_submission = 1 "
                        "ORDER BY display_order",
                        (row[0],),
                    )
                )
            ]
            incidents.append(
                build_incident_content(
                    str(row[1]),
                    str(row[2]),
                    str(row[3]),
                    staff_names,
                    submitted_photos,
                )
            )
        return incidents

    def list_incidents(
        self, client_id: str, start_utc: str, end_utc: str
    ) -> list[StoredIncidentRecord]:
        rows = self._connection.execute(
            "SELECT incident_id, client_id, starts_at, ends_at, content FROM incidents "
            "WHERE client_id = ? AND starts_at < ? AND ends_at > ? "
            "ORDER BY starts_at, created_order",
            (client_id, end_utc, start_utc),
        )
        return [self._stored_incident_from_row(row) for row in rows]

    def get_incident_by_id(self, incident_id: str) -> StoredIncidentRecord | None:
        row = self._connection.execute(
            "SELECT incident_id, client_id, starts_at, ends_at, content FROM incidents "
            "WHERE incident_id = ?",
            (incident_id,),
        ).fetchone()
        return None if row is None else self._stored_incident_from_row(row)

    def list_incident_photos(self, incident_id: str) -> tuple[IncidentPhotoRecord, ...]:
        rows = self._connection.execute(
            "SELECT photo_id, image_data, width, height, sha256, original_filename, captured_at, "
            "description, include_in_submission, display_order FROM incident_photos "
            "WHERE incident_id = ? ORDER BY display_order",
            (incident_id,),
        )
        return tuple(self._incident_photo_from_row(row) for row in rows)

    def get_max_photo_count(self) -> int:
        row = self._connection.execute(
            "SELECT max_photo_count FROM work_log_settings WHERE singleton = 1"
        ).fetchone()
        if row is None or type(row[0]) is not int:
            raise WorkLogError("写真の上限枚数を取得できません。")
        return row[0]

    def get_weather_available_time(self) -> str:
        row = self._weather_read(
            "SELECT available_time FROM weather_settings WHERE singleton = 1"
        ).fetchone()
        if row is None or not isinstance(row[0], str):
            raise WorkLogError("天気の取得可能時刻を取得できません。")
        return row[0]

    def set_weather_available_time(self, value: str) -> None:
        cursor = self._execute_write(
            "UPDATE weather_settings SET available_time = ? WHERE singleton = 1",
            (value,),
        )
        if cursor.rowcount != 1:
            raise WorkLogError("天気の取得可能時刻を保存できません。")

    def list_weather_stations(self, *, include_inactive: bool = True) -> list[WeatherStationRecord]:
        columns = ", ".join(column for _, column in _WEATHER_FIELD_COLUMNS)
        rows = self._weather_read(
            "SELECT station_id, station_kind, prec_no, block_no, jma_station_name, "
            f"display_name, {columns}, confirmed_at, is_active FROM weather_stations "
            "WHERE (? = 1 OR is_active = 1) ORDER BY display_name, station_id",
            (int(include_inactive),),
        ).fetchall()
        records: list[WeatherStationRecord] = []
        for row in rows:
            try:
                reference = JmaStationReference(
                    JmaStationKind(self._weather_text(row[1])),
                    self._weather_text(row[2]),
                    self._weather_text(row[3]),
                )
                field_flags = tuple(
                    self._weather_integer(row[index])
                    for index, _ in enumerate(_WEATHER_FIELD_COLUMNS, start=6)
                )
                if any(flag not in (0, 1) for flag in field_flags):
                    raise ValueError
                observed_fields = frozenset(
                    field
                    for (field, _), flag in zip(_WEATHER_FIELD_COLUMNS, field_flags, strict=True)
                    if flag == 1
                )
                confirmed_at_index = 6 + len(_WEATHER_FIELD_COLUMNS)
                active = self._weather_integer(row[confirmed_at_index + 1])
                if active not in (0, 1):
                    raise ValueError
                records.append(
                    WeatherStationRecord(
                        self._weather_text(row[0]),
                        reference,
                        self._weather_text(row[4]),
                        self._weather_text(row[5]),
                        observed_fields,
                        self._weather_text(row[confirmed_at_index]),
                        bool(active),
                    )
                )
            except (IndexError, TypeError, ValueError) as error:
                raise WorkLogError("観測地点の登録内容が不正です。") from error
        return records

    def get_weather_station(self, station_id: str) -> WeatherStationRecord | None:
        return next(
            (
                station
                for station in self.list_weather_stations(include_inactive=True)
                if station.station_id == station_id
            ),
            None,
        )

    def insert_weather_station(self, station: WeatherStationRecord) -> None:
        field_columns = ", ".join(column for _, column in _WEATHER_FIELD_COLUMNS)
        placeholders = ", ".join("?" for _ in range(9 + len(_WEATHER_FIELD_COLUMNS)))
        columns = (
            "station_id, station_kind, prec_no, block_no, jma_station_name, display_name, "
            f"{field_columns}, confirmed_at, is_active, created_at"
        )
        values: tuple[object, ...] = (
            station.station_id,
            station.reference.station_kind.value,
            station.reference.prec_no,
            station.reference.block_no,
            station.jma_station_name,
            station.display_name,
            *(int(field in station.observed_fields) for field, _ in _WEATHER_FIELD_COLUMNS),
            station.confirmed_at,
            int(station.is_active),
            station.confirmed_at,
        )
        self._execute_write(
            f"INSERT INTO weather_stations ({columns}) VALUES ({placeholders})", values
        )

    def update_weather_station_name(self, station_id: str, display_name: str) -> None:
        cursor = self._execute_write(
            "UPDATE weather_stations SET display_name = ? WHERE station_id = ? AND is_active = 1",
            (display_name, station_id),
        )
        if cursor.rowcount != 1:
            raise WorkLogError("有効な観測地点が見つかりません。")

    def update_weather_station_observations(
        self,
        station_id: str,
        station_name: str,
        observed_fields: frozenset[WeatherField],
        confirmed_at: str,
    ) -> None:
        assignments = ", ".join(f"{column} = ?" for _, column in _WEATHER_FIELD_COLUMNS)
        values: tuple[object, ...] = (
            station_name,
            *(int(field in observed_fields) for field, _ in _WEATHER_FIELD_COLUMNS),
            confirmed_at,
            station_id,
        )
        cursor = self._execute_write(
            "UPDATE weather_stations SET jma_station_name = ?, "
            f"{assignments}, confirmed_at = ? WHERE station_id = ? AND is_active = 1",
            values,
        )
        if cursor.rowcount != 1:
            raise WorkLogError("有効な観測地点が見つかりません。")

    def disable_weather_station(self, station_id: str) -> None:
        exists = self._weather_read(
            "SELECT EXISTS(SELECT 1 FROM client_weather_stations "
            "WHERE summary_station_id = ? OR measurement_station_id = ?) "
            "OR EXISTS(SELECT 1 FROM journal_weather_items WHERE station_id = ?)",
            (station_id, station_id, station_id),
        ).fetchone()
        if exists is None or type(exists[0]) is not int:
            raise WorkLogError("観測地点の参照状態を確認できません。")
        if exists[0]:
            cursor = self._execute_write(
                "UPDATE weather_stations SET is_active = 0 WHERE station_id = ? AND is_active = 1",
                (station_id,),
            )
        else:
            cursor = self._execute_write(
                "DELETE FROM weather_stations WHERE station_id = ? AND is_active = 1",
                (station_id,),
            )
        if cursor.rowcount != 1:
            raise WorkLogError("有効な観測地点が見つかりません。")

    def get_client_weather_stations(self, client_id: str) -> ClientWeatherStationAssignment:
        row = self._weather_read(
            "SELECT summary_station_id, measurement_station_id FROM client_weather_stations "
            "WHERE client_id = ?",
            (client_id,),
        ).fetchone()
        return ClientWeatherStationAssignment(
            client_id,
            None if row is None or row[0] is None else self._weather_text(row[0]),
            None if row is None or row[1] is None else self._weather_text(row[1]),
        )

    def save_client_weather_stations(
        self,
        client_id: str,
        summary_station_id: str | None,
        measurement_station_id: str | None,
        updated_at: str,
    ) -> None:
        self._execute_write(
            "INSERT INTO client_weather_stations "
            "(client_id, summary_station_id, measurement_station_id, updated_at) "
            "VALUES (?, ?, ?, ?) ON CONFLICT(client_id) DO UPDATE SET "
            "summary_station_id = excluded.summary_station_id, "
            "measurement_station_id = excluded.measurement_station_id, "
            "updated_at = excluded.updated_at",
            (client_id, summary_station_id, measurement_station_id, updated_at),
        )

    def get_client_weather_hidden_items(self, client_id: str) -> frozenset[WeatherField]:
        rows = self._weather_read(
            "SELECT item_id FROM client_weather_hidden_items WHERE client_id = ?",
            (client_id,),
        )
        return self._weather_fields(rows)

    def save_client_weather_hidden_items(
        self, client_id: str, hidden_items: frozenset[WeatherField]
    ) -> None:
        self._execute_write(
            "DELETE FROM client_weather_hidden_items WHERE client_id = ?", (client_id,)
        )
        self._executemany_write(
            "INSERT INTO client_weather_hidden_items (client_id, item_id) VALUES (?, ?)",
            [(client_id, item.value) for item in sorted(hidden_items)],
        )

    def list_journal_weather_hidden_items(self, journal_id: str) -> frozenset[WeatherField]:
        rows = self._weather_read(
            "SELECT item_id FROM journal_weather_hidden_items WHERE journal_id = ?",
            (journal_id,),
        )
        return self._weather_fields(rows)

    def _weather_fields(self, rows: sqlite3.Cursor) -> frozenset[WeatherField]:
        try:
            return frozenset(WeatherField(self._weather_text(row[0])) for row in rows)
        except ValueError as error:
            raise WorkLogError("天気の表示設定の DB 値が不正です。") from error

    def set_max_photo_count(self, count: int) -> None:
        self._execute_write(
            "UPDATE work_log_settings SET max_photo_count = ? WHERE singleton = 1",
            (count,),
        )

    def list_handover_notes(
        self,
        staff_id: str | None,
        *,
        include_completed: bool,
        search_text: str,
    ) -> list[HandoverNoteRecord]:
        rows = self._connection.execute(
            "SELECT n.note_id, n.content, n.due_date, n.state, n.content_version, "
            "n.created_by_name, n.created_at, n.completed_by_name, n.completed_at, "
            "n.deleted_by_name, n.deleted_at, "
            "CASE WHEN r.read_content_version = n.content_version THEN r.read_at ELSE NULL END "
            "FROM handover_notes AS n LEFT JOIN handover_note_reads AS r "
            "ON r.note_id = n.note_id AND r.staff_id = ? "
            "WHERE (n.state = 'open' OR (n.state = 'completed' AND ? = 1)) "
            "AND instr(n.content, ?) > 0 "
            "ORDER BY CASE n.state WHEN 'open' THEN 0 ELSE 1 END, "
            "n.due_date IS NULL, n.due_date, n.created_at DESC",
            (staff_id, int(include_completed), search_text),
        )
        return [self._handover_from_row(row) for row in rows]

    def count_unread_handover_notes(self, staff_id: str) -> int:
        row = self._connection.execute(
            "SELECT COUNT(*) FROM handover_notes AS n "
            "LEFT JOIN handover_note_reads AS r "
            "ON r.note_id = n.note_id AND r.staff_id = ? "
            "WHERE n.state = 'open' "
            "AND (r.read_content_version IS NULL OR r.read_content_version != n.content_version)",
            (staff_id,),
        ).fetchone()
        if row is None or type(row[0]) is not int:
            raise WorkLogError("申し送りの未読件数を取得できません。")
        return row[0]

    def get_handover_note(
        self, note_id: str, staff_id: str | None = None
    ) -> HandoverNoteRecord | None:
        row = self._connection.execute(
            "SELECT n.note_id, n.content, n.due_date, n.state, n.content_version, "
            "n.created_by_name, n.created_at, n.completed_by_name, n.completed_at, "
            "n.deleted_by_name, n.deleted_at, "
            "CASE WHEN r.read_content_version = n.content_version THEN r.read_at ELSE NULL END "
            "FROM handover_notes AS n "
            "LEFT JOIN handover_note_reads AS r "
            "ON r.note_id = n.note_id AND r.staff_id = ? "
            "WHERE n.note_id = ?",
            (staff_id, note_id),
        ).fetchone()
        return None if row is None else self._handover_from_row(row)

    def create_handover_note(
        self,
        *,
        note_id: str,
        content: str,
        due_date: date | None,
        staff_id: str,
        staff_name: str,
        changed_at: str,
    ) -> None:
        due_date_text = None if due_date is None else due_date.isoformat()
        self._execute_write(
            "INSERT INTO handover_notes "
            "(note_id, content, due_date, state, content_version, created_by_staff_id, "
            "created_by_name, created_at) VALUES (?, ?, ?, 'open', 1, ?, ?, ?)",
            (note_id, content, due_date_text, staff_id, staff_name, changed_at),
        )
        self._append_handover_history(
            note_id,
            content,
            "open",
            due_date_text,
            staff_id,
            staff_name,
            changed_at,
            revision=1,
        )
        self._execute_write(
            "INSERT INTO handover_note_reads "
            "(note_id, staff_id, read_content_version, read_at) VALUES (?, ?, 1, ?)",
            (note_id, staff_id, changed_at),
        )

    def update_handover_note(
        self,
        *,
        note_id: str,
        content: str,
        due_date: date | None,
        staff_id: str,
        staff_name: str,
        changed_at: str,
    ) -> None:
        current = self._handover_current_values(note_id)
        if current is None or current[2] != "open":
            raise WorkLogError("未完了の申し送りが見つかりません。")
        self._append_handover_history(
            note_id, current[0], current[2], current[1], staff_id, staff_name, changed_at
        )
        self._execute_write(
            "UPDATE handover_notes SET content = ?, due_date = ?, "
            "content_version = content_version + CASE WHEN content != ? THEN 1 ELSE 0 END "
            "WHERE note_id = ? AND state = 'open'",
            (
                content,
                None if due_date is None else due_date.isoformat(),
                content,
                note_id,
            ),
        )

    def complete_handover_note(
        self, note_id: str, staff_id: str, staff_name: str, changed_at: str
    ) -> None:
        self._change_handover_state(
            note_id,
            "open",
            "completed",
            staff_id,
            staff_name,
            changed_at,
            completed=True,
        )

    def reopen_handover_note(
        self, note_id: str, staff_id: str, staff_name: str, changed_at: str
    ) -> None:
        self._change_handover_state(
            note_id,
            "completed",
            "open",
            staff_id,
            staff_name,
            changed_at,
            completed=False,
        )

    def delete_handover_note(
        self, note_id: str, staff_id: str, staff_name: str, changed_at: str
    ) -> None:
        current = self._handover_current_values(note_id)
        if current is None or current[2] == "deleted":
            raise WorkLogError("未削除の申し送りが見つかりません。")
        self._append_handover_history(
            note_id, current[0], current[2], current[1], staff_id, staff_name, changed_at
        )
        self._execute_write(
            "UPDATE handover_notes SET state = 'deleted', deleted_by_staff_id = ?, "
            "deleted_by_name = ?, deleted_at = ?, completed_by_staff_id = NULL, "
            "completed_by_name = NULL, completed_at = NULL WHERE note_id = ?",
            (staff_id, staff_name, changed_at, note_id),
        )

    def mark_handover_note_read(self, note_id: str, staff_id: str, read_at: str) -> None:
        current = self._handover_current_values(note_id)
        if current is None or current[2] != "open":
            raise WorkLogError("未完了の申し送りが見つかりません。")
        self._execute_write(
            "INSERT INTO handover_note_reads "
            "(note_id, staff_id, read_content_version, read_at) "
            "SELECT note_id, ?, content_version, ? FROM handover_notes "
            "WHERE note_id = ? AND state = 'open' "
            "ON CONFLICT(note_id, staff_id) DO UPDATE SET "
            "read_content_version = excluded.read_content_version, read_at = excluded.read_at",
            (staff_id, read_at, note_id),
        )

    def _change_handover_state(
        self,
        note_id: str,
        expected_state: str,
        new_state: str,
        staff_id: str,
        staff_name: str,
        changed_at: str,
        *,
        completed: bool,
    ) -> None:
        current = self._handover_current_values(note_id)
        if current is None or current[2] != expected_state:
            raise WorkLogError("申し送りの状態が変更されています。画面を再読み込みしてください。")
        self._append_handover_history(
            note_id, current[0], current[2], current[1], staff_id, staff_name, changed_at
        )
        if completed:
            self._execute_write(
                "UPDATE handover_notes SET state = ?, completed_by_staff_id = ?, "
                "completed_by_name = ?, completed_at = ? WHERE note_id = ?",
                (new_state, staff_id, staff_name, changed_at, note_id),
            )
        else:
            self._execute_write(
                "UPDATE handover_notes SET state = ?, completed_by_staff_id = NULL, "
                "completed_by_name = NULL, completed_at = NULL WHERE note_id = ?",
                (new_state, note_id),
            )

    def _handover_current_values(self, note_id: str) -> tuple[str, str | None, str, int] | None:
        row = self._connection.execute(
            "SELECT content, due_date, state, content_version FROM handover_notes "
            "WHERE note_id = ?",
            (note_id,),
        ).fetchone()
        if row is None:
            return None
        return (
            str(row[0]),
            None if row[1] is None else str(row[1]),
            str(row[2]),
            self._integer(row[3]),
        )

    def _append_handover_history(
        self,
        note_id: str,
        content: str,
        state: str,
        due_date: str | None,
        staff_id: str,
        staff_name: str,
        changed_at: str,
        *,
        revision: int | None = None,
    ) -> None:
        if revision is None:
            row = self._connection.execute(
                "SELECT COALESCE(MAX(revision), 0) + 1 FROM handover_note_history "
                "WHERE note_id = ?",
                (note_id,),
            ).fetchone()
            if row is None or type(row[0]) is not int:
                raise WorkLogError("申し送りの履歴を取得できません。")
            revision = row[0]
        self._execute_write(
            "INSERT INTO handover_note_history "
            "(note_id, revision, content, state, due_date, changed_by_staff_id, "
            "changed_by_name, changed_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                note_id,
                revision,
                content,
                state,
                due_date,
                staff_id,
                staff_name,
                changed_at,
            ),
        )

    def _handover_from_row(self, row: tuple[object, ...]) -> HandoverNoteRecord:
        note_id = str(row[0])
        history = tuple(
            HandoverHistoryRecord(
                revision=self._integer(history_row[0]),
                content=str(history_row[1]),
                state=str(history_row[2]),
                due_date=(
                    None if history_row[3] is None else date.fromisoformat(str(history_row[3]))
                ),
                changed_by_name=str(history_row[4]),
                changed_at=str(history_row[5]),
            )
            for history_row in self._connection.execute(
                "SELECT revision, content, state, due_date, changed_by_name, changed_at "
                "FROM handover_note_history WHERE note_id = ? ORDER BY revision",
                (note_id,),
            )
        )
        return HandoverNoteRecord(
            note_id=note_id,
            content=str(row[1]),
            due_date=None if row[2] is None else date.fromisoformat(str(row[2])),
            state=str(row[3]),
            content_version=self._integer(row[4]),
            created_by_name=str(row[5]),
            created_at=str(row[6]),
            completed_by_name=None if row[7] is None else str(row[7]),
            completed_at=None if row[8] is None else str(row[8]),
            deleted_by_name=None if row[9] is None else str(row[9]),
            deleted_at=None if row[10] is None else str(row[10]),
            read_at=None if row[11] is None else str(row[11]),
            history=history,
        )

    def add_incident_photo(self, incident_id: str, photo: IncidentPhotoRecord) -> None:
        row = self._connection.execute(
            "SELECT COALESCE(MAX(display_order), -1) + 1 FROM incident_photos "
            "WHERE incident_id = ?",
            (incident_id,),
        ).fetchone()
        if row is None or type(row[0]) is not int:
            raise WorkLogError("写真の表示順を取得できません。")
        self._execute_write(
            "INSERT INTO incident_photos "
            "(photo_id, incident_id, image_data, image_format, width, height, byte_count, "
            "sha256, original_filename, captured_at, description, include_in_submission, "
            "display_order) VALUES (?, ?, ?, 'jpeg', ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                photo.photo_id,
                incident_id,
                photo.processed_photo.image_data,
                photo.processed_photo.width,
                photo.processed_photo.height,
                len(photo.processed_photo.image_data),
                photo.processed_photo.sha256,
                photo.processed_photo.original_filename,
                photo.processed_photo.captured_at,
                photo.description,
                int(photo.include_in_submission),
                row[0],
            ),
        )

    def update_incident_photo(self, incident_id: str, photo: IncidentPhotoRecord) -> None:
        cursor = self._execute_write(
            "UPDATE incident_photos SET image_data = ?, image_format = 'jpeg', width = ?, "
            "height = ?, byte_count = ?, sha256 = ?, original_filename = ?, captured_at = ?, "
            "description = ?, include_in_submission = ? "
            "WHERE incident_id = ? AND photo_id = ?",
            (
                photo.processed_photo.image_data,
                photo.processed_photo.width,
                photo.processed_photo.height,
                len(photo.processed_photo.image_data),
                photo.processed_photo.sha256,
                photo.processed_photo.original_filename,
                photo.processed_photo.captured_at,
                photo.description,
                int(photo.include_in_submission),
                incident_id,
                photo.photo_id,
            ),
        )
        if cursor.rowcount != 1:
            raise WorkLogError("更新する写真が見つかりません。")

    def delete_incident_photo(self, incident_id: str, photo_id: str) -> None:
        cursor = self._execute_write(
            "DELETE FROM incident_photos WHERE incident_id = ? AND photo_id = ?",
            (incident_id, photo_id),
        )
        if cursor.rowcount != 1:
            raise WorkLogError("削除する写真が見つかりません。")

    def reorder_incident_photos(self, incident_id: str, photo_ids: tuple[str, ...]) -> None:
        current_ids = tuple(photo.photo_id for photo in self.list_incident_photos(incident_id))
        if len(set(photo_ids)) != len(photo_ids) or set(photo_ids) != set(current_ids):
            raise WorkLogError("写真の並べ替え対象が一致しません。")
        if not photo_ids:
            return
        max_order = max(photo.display_order for photo in self.list_incident_photos(incident_id))
        temporary_start = max_order + len(photo_ids) + 1
        for offset, photo_id in enumerate(current_ids):
            self._execute_write(
                "UPDATE incident_photos SET display_order = ? "
                "WHERE incident_id = ? AND photo_id = ?",
                (temporary_start + offset, incident_id, photo_id),
            )
        for display_order, photo_id in enumerate(photo_ids):
            self._execute_write(
                "UPDATE incident_photos SET display_order = ? "
                "WHERE incident_id = ? AND photo_id = ?",
                (display_order, incident_id, photo_id),
            )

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
    ) -> None:
        row = self._connection.execute(
            "SELECT COALESCE(MAX(created_order), 0) + 1 FROM incidents WHERE client_id = ?",
            (client_id,),
        ).fetchone()
        if row is None or type(row[0]) is not int:
            raise WorkLogError("個別対応事項の登録順を取得できません。")
        self._execute_write(
            "INSERT INTO incidents "
            "(incident_id, client_id, starts_at, ends_at, content, created_order, "
            "saved_by_staff_id, saved_by_name, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                incident_id,
                client_id,
                starts_at,
                ends_at,
                content,
                row[0],
                saved_by_staff_id,
                saved_by_name,
                saved_at,
                saved_at,
            ),
        )
        self._replace_incident_staff(incident_id, staff)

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
    ) -> None:
        self._execute_write(
            "UPDATE incidents SET starts_at = ?, ends_at = ?, content = ?, "
            "saved_by_staff_id = ?, saved_by_name = ?, updated_at = ? WHERE incident_id = ?",
            (
                starts_at,
                ends_at,
                content,
                saved_by_staff_id,
                saved_by_name,
                saved_at,
                incident_id,
            ),
        )
        self._replace_incident_staff(incident_id, staff)

    def delete_incident(self, incident_id: str) -> None:
        self._execute_write("DELETE FROM incidents WHERE incident_id = ?", (incident_id,))

    def update_journal_for_incident(
        self,
        *,
        journal_id: str,
        saved_at: str,
        staff_id: str,
        staff_name: str,
        content_hash: str,
    ) -> None:
        current = self._connection.execute(
            "SELECT revision FROM journals WHERE journal_id = ?", (journal_id,)
        ).fetchone()
        if current is None:
            raise WorkLogError("日誌が見つかりません。")
        revision = int(current[0]) + 1
        self._execute_write(
            "UPDATE journals SET revision = ?, content_hash = ?, content_hash_version = 1, "
            "updated_at = ?, updated_by_staff_id = ?, updated_by_name = ? "
            "WHERE journal_id = ?",
            (revision, content_hash, saved_at, staff_id, staff_name, journal_id),
        )
        self._execute_write(
            "INSERT INTO journal_revisions "
            "(journal_id, revision, saved_at, saved_by_staff_id, saved_by_name, "
            "content_hash, content_hash_version, reason) "
            "VALUES (?, ?, ?, ?, ?, ?, 1, 'incident_changed')",
            (journal_id, revision, saved_at, staff_id, staff_name, content_hash),
        )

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
    ) -> None:
        self._execute_write(
            "INSERT INTO journals "
            "(journal_id, client_id, business_date, revision, content_hash, "
            "content_hash_version, created_at, updated_at, updated_by_staff_id, updated_by_name) "
            "VALUES (?, ?, ?, 1, ?, 1, ?, ?, ?, ?)",
            (
                journal_id,
                client_id,
                business_date.isoformat(),
                content_hash,
                saved_at,
                saved_at,
                staff_id,
                staff_name,
            ),
        )
        self._executemany_write(
            "INSERT INTO journal_fields "
            "(journal_id, field_id, label, input_type, display_order, value, note) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    journal_id,
                    field.field_id,
                    field.label,
                    field.input_type,
                    field.display_order,
                    field.value,
                    field.note,
                )
                for field in fields
            ],
        )
        self._execute_write(
            "INSERT INTO journal_revisions "
            "(journal_id, revision, saved_at, saved_by_staff_id, saved_by_name, "
            "content_hash, content_hash_version, reason) "
            "VALUES (?, 1, ?, ?, ?, ?, 1, 'journal_saved')",
            (journal_id, saved_at, staff_id, staff_name, content_hash),
        )
        self._executemany_write(
            "INSERT INTO journal_weather_hidden_items (journal_id, item_id) VALUES (?, ?)",
            [(journal_id, item.value) for item in sorted(hidden_weather_items)],
        )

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
    ) -> None:
        current = self._connection.execute(
            "SELECT revision FROM journals WHERE journal_id = ?", (journal_id,)
        ).fetchone()
        if current is None:
            raise WorkLogError("日誌が見つかりません。")
        revision = int(current[0]) + 1
        self._execute_write("DELETE FROM journal_fields WHERE journal_id = ?", (journal_id,))
        self._executemany_write(
            "INSERT INTO journal_fields "
            "(journal_id, field_id, label, input_type, display_order, value, note) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    journal_id,
                    field.field_id,
                    field.label,
                    field.input_type,
                    field.display_order,
                    field.value,
                    field.note,
                )
                for field in fields
            ],
        )
        self._execute_write(
            "UPDATE journals SET revision = ?, content_hash = ?, content_hash_version = 1, "
            "updated_at = ?, updated_by_staff_id = ?, updated_by_name = ? "
            "WHERE journal_id = ?",
            (revision, content_hash, saved_at, staff_id, staff_name, journal_id),
        )
        self._execute_write(
            "INSERT INTO journal_revisions "
            "(journal_id, revision, saved_at, saved_by_staff_id, saved_by_name, "
            "content_hash, content_hash_version, reason) "
            "VALUES (?, ?, ?, ?, ?, ?, 1, ?)",
            (journal_id, revision, saved_at, staff_id, staff_name, content_hash, reason),
        )

    def _journal_from_row(self, row: tuple[object, ...]) -> JournalRecord:
        journal_id = str(row[0])
        fields = tuple(
            JournalFieldRecord(
                str(field_row[0]),
                str(field_row[1]),
                str(field_row[2]),
                self._integer(field_row[3]),
                None if field_row[4] is None else str(field_row[4]),
                None if field_row[5] is None else str(field_row[5]),
            )
            for field_row in self._connection.execute(
                "SELECT field_id, label, input_type, display_order, value, note "
                "FROM journal_fields WHERE journal_id = ? ORDER BY display_order",
                (journal_id,),
            )
        )
        return JournalRecord(
            journal_id=journal_id,
            client_id=str(row[1]),
            business_date=date.fromisoformat(str(row[2])),
            revision=self._integer(row[3]),
            content_hash=str(row[4]),
            updated_at=str(row[5]),
            updated_by_name=str(row[6]),
            fields=fields,
        )

    def _stored_incident_from_row(self, row: tuple[object, ...]) -> StoredIncidentRecord:
        incident_id = str(row[0])
        staff = tuple(
            IncidentStaffRecord(str(staff_row[0]), str(staff_row[1]), False)
            for staff_row in self._connection.execute(
                "SELECT staff_id, staff_name FROM incident_staff "
                "WHERE incident_id = ? ORDER BY display_order",
                (incident_id,),
            )
        )
        return StoredIncidentRecord(
            incident_id,
            str(row[1]),
            str(row[2]),
            str(row[3]),
            str(row[4]),
            staff,
            self.list_incident_photos(incident_id),
        )

    @staticmethod
    def _incident_photo_from_row(row: tuple[object, ...]) -> IncidentPhotoRecord:
        if not isinstance(row[1], bytes) or type(row[8]) is not int:
            raise WorkLogError("業務日誌 DB の写真データが不正です。")
        processed_photo = ProcessedPhoto(
            image_data=row[1],
            width=SQLiteJournalRepository._integer(row[2]),
            height=SQLiteJournalRepository._integer(row[3]),
            sha256=str(row[4]),
            original_filename=str(row[5]),
            captured_at=None if row[6] is None else str(row[6]),
        )
        return IncidentPhotoRecord(
            photo_id=str(row[0]),
            processed_photo=processed_photo,
            description=str(row[7]),
            include_in_submission=bool(row[8]),
            display_order=SQLiteJournalRepository._integer(row[9]),
        )

    def _replace_incident_staff(
        self, incident_id: str, staff: tuple[IncidentStaffRecord, ...]
    ) -> None:
        self._execute_write("DELETE FROM incident_staff WHERE incident_id = ?", (incident_id,))
        self._executemany_write(
            "INSERT INTO incident_staff (incident_id, staff_id, staff_name, display_order) "
            "VALUES (?, ?, ?, ?)",
            [
                (incident_id, item.staff_id, item.staff_name, order)
                for order, item in enumerate(staff)
            ],
        )

    @staticmethod
    def _integer(value: object) -> int:
        if type(value) is not int:
            raise WorkLogError("業務日誌 DB の数値が不正です。")
        return value

    def _weather_read(self, query: str, values: tuple[object, ...] = ()) -> sqlite3.Cursor:
        try:
            return self._connection.execute(query, values)
        except sqlite3.DatabaseError as error:
            raise WorkLogError("観測地点の DB 読み込みに失敗しました。") from error

    @staticmethod
    def _weather_text(value: object) -> str:
        if not isinstance(value, str):
            raise WorkLogError("観測地点の DB 文字列が不正です。")
        return value

    @staticmethod
    def _weather_integer(value: object) -> int:
        if type(value) is not int:
            raise WorkLogError("観測地点の DB 数値が不正です。")
        return value

    def _execute_write(self, query: str, values: tuple[object, ...]) -> sqlite3.Cursor:
        try:
            return self._connection.execute(query, values)
        except sqlite3.IntegrityError as error:
            raise WorkLogError(
                "業務日誌を保存できません。入力内容や重複を確認してください。"
            ) from error
        except sqlite3.DatabaseError as error:
            raise WorkLogError("業務日誌 DB の操作に失敗しました。") from error

    def _executemany_write(self, query: str, values: list[tuple[object, ...]]) -> None:
        try:
            self._connection.executemany(query, values)
        except sqlite3.IntegrityError as error:
            raise WorkLogError(
                "業務日誌を保存できません。入力内容や重複を確認してください。"
            ) from error
        except sqlite3.DatabaseError as error:
            raise WorkLogError("業務日誌 DB の操作に失敗しました。") from error
