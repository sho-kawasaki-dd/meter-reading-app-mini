from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING

from building_manager_mini.core.timeutil import utc_now
from work_log_mini.core.content_hash import calculate_content_hash
from work_log_mini.core.shift_contracts import (
    ShiftApiDescription,
    ShiftReadDay,
    ShiftReader,
    ShiftReadError,
    ShiftReadErrorCode,
    ShiftReadResponse,
)

if TYPE_CHECKING:
    from shift_mini.public_api.contracts import ShiftPublicDay, ShiftPublicReadResponse
    from shift_mini.public_api.reader import ShiftPublicReader


class _ShiftReaderAdapter:
    def __init__(self, database_path: Path) -> None:
        self._database_path = database_path
        self._reader: ShiftPublicReader | None = None

    def _get_reader(self) -> ShiftPublicReader:
        if self._reader is None:
            from shift_mini.public_api import create_reader

            self._reader = create_reader(self._database_path)
        return self._reader

    def describe(self) -> ShiftApiDescription:
        from shift_mini.public_api.contracts import ShiftPublicApiError

        try:
            description = self._get_reader().describe()
        except Exception as error:
            if isinstance(error, ShiftPublicApiError):
                raise _convert_error(error) from error
            raise
        return ShiftApiDescription(description.schema_version, description.api_version)

    def read_days(self, start: date, end: date) -> ShiftReadResponse:
        from shift_mini.public_api.contracts import ShiftPublicApiError

        try:
            response = self._get_reader().read_days(start, end)
            days = tuple(_convert_day(response, day) for day in response.days)
        except Exception as error:
            if isinstance(error, ShiftPublicApiError):
                raise _convert_error(error) from error
            raise
        return ShiftReadResponse(
            ShiftApiDescription(
                response.description.schema_version,
                response.description.api_version,
            ),
            days,
        )


def create_shift_reader(database_path: Path) -> ShiftReader:
    return _ShiftReaderAdapter(database_path)


def _convert_day(response: ShiftPublicReadResponse, day: ShiftPublicDay) -> ShiftReadDay:
    normalized_json = day.normalized_json
    try:
        value = json.loads(normalized_json)
        canonical_json = json.dumps(
            value,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        digest = calculate_content_hash(value)
    except (TypeError, json.JSONDecodeError, ValueError) as error:
        raise ShiftReadError(
            ShiftReadErrorCode.DATA_INTEGRITY_ERROR,
            "シフト公開 API の正規化データを検証できません。",
        ) from error
    if canonical_json != normalized_json or digest != day.content_sha256:
        raise ShiftReadError(
            ShiftReadErrorCode.DATA_INTEGRITY_ERROR,
            "シフト公開 API の日別内容ハッシュが一致しません。",
        )
    supplement = day.supplement
    reason = (
        "no_month"
        if supplement.unconfirmed_reason is not None
        and supplement.unconfirmed_reason.value == "month_missing"
        else None
        if supplement.unconfirmed_reason is None
        else supplement.unconfirmed_reason.value
    )
    return ShiftReadDay(
        business_date=day.business_date,
        source_schema_version=response.description.schema_version,
        source_api_version=response.description.api_version,
        status=day.status.value,
        target_month=supplement.target_month,
        shift_month_id=supplement.shift_month_id,
        version=supplement.version,
        confirmed_at=supplement.confirmed_at,
        unconfirmed_reason=reason,
        value_json=normalized_json,
        daily_content_hash=digest,
        retrieved_at=utc_now().strftime("%Y-%m-%d %H:%M:%S"),
    )


def _convert_error(error: Exception) -> ShiftReadError:
    from shift_mini.public_api.contracts import ShiftPublicApiError

    if not isinstance(error, ShiftPublicApiError):
        raise TypeError("シフト公開 API のエラー型が不正です。")
    return ShiftReadError(ShiftReadErrorCode(error.code.value), str(error))
