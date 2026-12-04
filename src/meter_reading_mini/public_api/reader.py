"""検針データ公開読取 API の SQLite 実装。"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import TypeVar
from uuid import UUID
from zoneinfo import ZoneInfo

from meter_reading_mini.core.timezone_settings import normalize_to_utc
from meter_reading_mini.db.connection import connect_readonly, read_transaction
from meter_reading_mini.db.migrations import SCHEMA_SPECS, SCHEMA_VERSION
from meter_reading_mini.public_api.contracts import (
    METER_PUBLIC_API_VERSION,
    MeterPublicApiDescription,
    MeterPublicApiError,
    MeterPublicApiErrorCode,
    MeterPublicCatalog,
    MeterPublicReadRequest,
    MeterPublicReadResponse,
)
from meter_reading_mini.public_api.value_reader import read_catalog as _read_catalog
from meter_reading_mini.public_api.value_reader import read_values as _read_values
from meter_reading_mini.public_api.value_reader import validate_request as _validate_request

_Result = TypeVar("_Result")
_SnapshotOperation = Callable[[sqlite3.Connection, MeterPublicApiDescription], _Result]


class MeterReadingPublicReader:
    """操作ごとに読取専用接続を開く検針データ読取器。"""

    def __init__(
        self,
        database_path: Path,
        business_timezone: ZoneInfo,
        clock: Callable[[], datetime],
    ) -> None:
        self._database_path = database_path
        self._business_timezone = business_timezone
        self._clock = clock

    def describe(self) -> MeterPublicApiDescription:
        """接続先の系統・スキーマ・公開 API の版を返す。"""

        return self._read_snapshot(lambda _connection, description: description)

    def list_catalog(self) -> MeterPublicCatalog:
        """提出対象にできる測定定義と集計式を返す。"""

        return self._read_snapshot(lambda connection, _description: _read_catalog(connection))

    def read_values(self, request: MeterPublicReadRequest) -> MeterPublicReadResponse:
        """指定された検針対象の値を一つの読取スナップショットから返す。"""
        _validate_request(request)
        current_time = normalize_to_utc(self._clock())
        today = current_time.astimezone(self._business_timezone).date()
        if request.business_date > today:
            raise MeterPublicApiError(
                MeterPublicApiErrorCode.FUTURE_BUSINESS_DATE,
                "未来の業務日の検針値は取得できません。",
            )
        return self._read_snapshot(
            lambda connection, description: _read_values(
                connection,
                description,
                request,
                today=today,
                timezone=self._business_timezone,
                clock=lambda: current_time,
            )
        )

    def _read_snapshot(self, operation: _SnapshotOperation[_Result]) -> _Result:
        try:
            with (
                closing(connect_readonly(self._database_path)) as connection,
                read_transaction(connection),
            ):
                description = _read_database_description(connection)
                return operation(connection, description)
        except FileNotFoundError as error:
            raise MeterPublicApiError(
                MeterPublicApiErrorCode.DATABASE_NOT_FOUND,
                f"検針データベースがありません: {self._database_path}",
            ) from error
        except sqlite3.Error as error:
            raise MeterPublicApiError(
                MeterPublicApiErrorCode.DATABASE_UNREADABLE,
                f"検針データベースを読み取れません: {error}",
            ) from error


def create_reader(
    database_path: Path,
    business_timezone: ZoneInfo,
    clock: Callable[[], datetime],
) -> MeterReadingPublicReader:
    """検針データベースの公開読取器を生成する。"""

    return MeterReadingPublicReader(database_path, business_timezone, clock)


def _read_database_description(connection: sqlite3.Connection) -> MeterPublicApiDescription:
    version_row = connection.execute("PRAGMA user_version").fetchone()
    if version_row is None or type(version_row[0]) is not int:
        raise MeterPublicApiError(
            MeterPublicApiErrorCode.UNSUPPORTED_SCHEMA_VERSION,
            "検針データベースのスキーマ版を確認できません。",
        )
    schema_version = version_row[0]
    if schema_version != SCHEMA_VERSION:
        if schema_version in SCHEMA_SPECS and schema_version < SCHEMA_VERSION:
            raise MeterPublicApiError(
                MeterPublicApiErrorCode.MIGRATION_REQUIRED,
                f"検針データベース v{schema_version} は v{SCHEMA_VERSION} への移行が必要です。",
            )
        raise MeterPublicApiError(
            MeterPublicApiErrorCode.UNSUPPORTED_SCHEMA_VERSION,
            f"対応する検針データベースは v{SCHEMA_VERSION} です: v{schema_version}",
        )

    metadata_row = connection.execute(
        "SELECT source_series_id FROM meter_app_metadata WHERE singleton = 1"
    ).fetchone()
    if metadata_row is None or not isinstance(metadata_row[0], str):
        raise MeterPublicApiError(
            MeterPublicApiErrorCode.DATABASE_UNREADABLE,
            "検針データベースの系統 UUID を確認できません。",
        )
    source_series_id = metadata_row[0]
    try:
        if str(UUID(source_series_id)) != source_series_id:
            raise ValueError
    except ValueError as error:
        raise MeterPublicApiError(
            MeterPublicApiErrorCode.DATABASE_UNREADABLE,
            "検針データベースの系統 UUID が不正です。",
        ) from error

    return MeterPublicApiDescription(
        source_series_id=source_series_id,
        schema_version=schema_version,
        api_version=METER_PUBLIC_API_VERSION,
    )
