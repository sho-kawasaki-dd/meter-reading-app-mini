"""操作ごとに読取専用接続を開くシフト公開読取 API。"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Generator
from contextlib import closing, contextmanager
from datetime import date
from pathlib import Path
from typing import TypeVar

from shift_mini.core.month_snapshot import (
    MonthSnapshot,
    parse_month_snapshot,
    snapshot_sha256,
)
from shift_mini.db.boundary_repositories import read_latest_confirmed_month_version
from shift_mini.db.connection import connect_readonly
from shift_mini.db.migrations import SCHEMA_SPECS, SCHEMA_VERSION
from shift_mini.public_api.contracts import (
    SHIFT_PUBLIC_API_VERSION,
    SHIFT_PUBLIC_DAY_FORMAT_VERSION,
    ShiftPublicApiDescription,
    ShiftPublicApiError,
    ShiftPublicApiErrorCode,
    ShiftPublicDay,
    ShiftPublicDayStatus,
    ShiftPublicDaySupplement,
    ShiftPublicReadRequest,
    ShiftPublicReadResponse,
    ShiftPublicUnconfirmedReason,
)
from shift_mini.public_api.roster import RosterAssignment, build_daily_roster, normalized_day

_Result = TypeVar("_Result")
_SnapshotOperation = Callable[[sqlite3.Connection, ShiftPublicApiDescription], _Result]


@contextmanager
def _read_transaction(connection: sqlite3.Connection) -> Generator[None]:
    connection.execute("BEGIN")
    try:
        yield
    except BaseException as original_error:
        if connection.in_transaction:
            try:
                connection.execute("ROLLBACK")
            except BaseException as rollback_error:
                raise BaseExceptionGroup(
                    "シフト DB の読取トランザクションを終了できません。",
                    [original_error, rollback_error],
                ) from original_error
        raise
    else:
        connection.execute("COMMIT")


class ShiftPublicReader:
    def __init__(self, database_path: Path) -> None:
        self._database_path = database_path

    def describe(self) -> ShiftPublicApiDescription:
        return self._read_snapshot(lambda _connection, description: description)

    def read_days(self, start: date, end: date) -> ShiftPublicReadResponse:
        request = ShiftPublicReadRequest(start, end)
        _validate_request(request)
        return self._read_snapshot(
            lambda connection, description: ShiftPublicReadResponse(
                description=description,
                days=_read_days(connection, request),
            )
        )

    def _read_snapshot(self, operation: _SnapshotOperation[_Result]) -> _Result:
        try:
            if not self._database_path.is_file():
                raise ShiftPublicApiError(
                    ShiftPublicApiErrorCode.DATABASE_NOT_FOUND,
                    f"シフトデータベースがありません: {self._database_path}",
                )
            with (
                closing(connect_readonly(self._database_path)) as connection,
                _read_transaction(connection),
            ):
                description = _read_database_description(connection)
                return operation(connection, description)
        except ShiftPublicApiError:
            raise
        except FileNotFoundError as error:
            raise ShiftPublicApiError(
                ShiftPublicApiErrorCode.DATABASE_NOT_FOUND,
                f"シフトデータベースがありません: {self._database_path}",
            ) from error
        except (OSError, sqlite3.Error) as error:
            raise ShiftPublicApiError(
                ShiftPublicApiErrorCode.DATABASE_UNREADABLE,
                f"シフトデータベースを読み取れません: {error}",
            ) from error


def create_reader(database_path: Path) -> ShiftPublicReader:
    return ShiftPublicReader(database_path)


def _read_database_description(connection: sqlite3.Connection) -> ShiftPublicApiDescription:
    version_row = connection.execute("PRAGMA user_version").fetchone()
    if version_row is None or type(version_row[0]) is not int:
        raise ShiftPublicApiError(
            ShiftPublicApiErrorCode.UNSUPPORTED_SCHEMA_VERSION,
            "シフトデータベースのスキーマ版を確認できません。",
        )
    schema_version = version_row[0]
    if schema_version != SCHEMA_VERSION:
        if schema_version in SCHEMA_SPECS and schema_version < SCHEMA_VERSION:
            raise ShiftPublicApiError(
                ShiftPublicApiErrorCode.MIGRATION_REQUIRED,
                f"シフトデータベース v{schema_version} は v{SCHEMA_VERSION} への移行が必要です。",
            )
        raise ShiftPublicApiError(
            ShiftPublicApiErrorCode.UNSUPPORTED_SCHEMA_VERSION,
            f"対応するシフトデータベースは v{SCHEMA_VERSION} です: v{schema_version}",
        )
    return ShiftPublicApiDescription(
        schema_version=schema_version,
        api_version=SHIFT_PUBLIC_API_VERSION,
    )


def _validate_request(request: ShiftPublicReadRequest) -> None:
    if (
        type(request.start_date) is not date
        or type(request.end_date) is not date
        or request.start_date > request.end_date
        or (request.end_date - request.start_date).days >= 31
    ):
        raise ShiftPublicApiError(
            ShiftPublicApiErrorCode.INVALID_REQUEST,
            "取得期間は開始日以降の 31 日以内で指定してください。",
        )


def _read_days(
    connection: sqlite3.Connection,
    request: ShiftPublicReadRequest,
) -> tuple[ShiftPublicDay, ...]:
    snapshot_cache: dict[str, MonthSnapshot] = {}
    month_cache: dict[
        str,
        tuple[str | None, str | None, int | None, str | None, ShiftPublicUnconfirmedReason | None],
    ] = {}
    output: list[ShiftPublicDay] = []
    current = request.start_date
    while current <= request.end_date:
        target_month = f"{current.year:04d}-{current.month:02d}"
        if target_month not in month_cache:
            month_cache[target_month] = _read_month(connection, target_month, snapshot_cache)
        month_id, month_status, version, confirmed_at, reason = month_cache[target_month]
        if reason is None:
            if month_id is None or version is None or confirmed_at is None:
                raise ShiftPublicApiError(
                    ShiftPublicApiErrorCode.DATA_INTEGRITY_ERROR,
                    f"{target_month} の確定版情報が不足しています。",
                )
            snapshot = snapshot_cache[target_month]
            try:
                assignments = _read_assignments(connection, month_id, version, current)
                shift_types = build_daily_roster(snapshot, assignments)
            except (TypeError, ValueError) as error:
                raise ShiftPublicApiError(
                    ShiftPublicApiErrorCode.DATA_INTEGRITY_ERROR,
                    f"{target_month} の確定版を日報用に構成できません: {error}",
                ) from error
            status = ShiftPublicDayStatus.CONFIRMED
        else:
            shift_types = ()
            status = ShiftPublicDayStatus.UNCONFIRMED

        normalized_json, content_sha256 = normalized_day(current, status, shift_types)
        output.append(
            ShiftPublicDay(
                business_date=current,
                status=status,
                shift_types=shift_types,
                content_sha256=content_sha256,
                format_version=SHIFT_PUBLIC_DAY_FORMAT_VERSION,
                normalized_json=normalized_json,
                supplement=ShiftPublicDaySupplement(
                    target_month=target_month,
                    shift_month_id=month_id,
                    month_status=month_status,
                    version=version,
                    confirmed_at=confirmed_at,
                    unconfirmed_reason=reason,
                ),
            )
        )
        if current == request.end_date:
            break
        current = date.fromordinal(current.toordinal() + 1)
    return tuple(output)


def _read_month(
    connection: sqlite3.Connection,
    target_month: str,
    snapshot_cache: dict[str, MonthSnapshot],
) -> tuple[
    str | None,
    str | None,
    int | None,
    str | None,
    ShiftPublicUnconfirmedReason | None,
]:
    row = connection.execute(
        """
        SELECT shift_month_id, status
        FROM shift_months
        WHERE target_month = ?
        """,
        (target_month,),
    ).fetchone()
    if row is None:
        return None, None, None, None, ShiftPublicUnconfirmedReason.MONTH_MISSING
    month_id, month_status = row
    if not isinstance(month_id, str) or not isinstance(month_status, str):
        raise ShiftPublicApiError(
            ShiftPublicApiErrorCode.DATA_INTEGRITY_ERROR,
            f"{target_month} の月情報が不正です。",
        )
    if month_status == "preparing":
        return month_id, month_status, None, None, ShiftPublicUnconfirmedReason.PREPARING
    if month_status == "drafting":
        return month_id, month_status, None, None, ShiftPublicUnconfirmedReason.DRAFTING
    if month_status not in {"confirmed", "revising"}:
        raise ShiftPublicApiError(
            ShiftPublicApiErrorCode.DATA_INTEGRITY_ERROR,
            f"{target_month} の月状態が不正です: {month_status}",
        )

    try:
        latest = read_latest_confirmed_month_version(connection, target_month)
    except (TypeError, ValueError, OverflowError) as error:
        raise ShiftPublicApiError(
            ShiftPublicApiErrorCode.DATA_INTEGRITY_ERROR,
            f"{target_month} の確定版情報が不正です: {error}",
        ) from error
    if latest is None or latest.shift_month_id != month_id or latest.month_status != month_status:
        raise ShiftPublicApiError(
            ShiftPublicApiErrorCode.DATA_INTEGRITY_ERROR,
            f"{target_month} の確定版が見つからないか、月状態と一致しません。",
        )
    if snapshot_sha256(latest.month_snapshot_json) != latest.month_snapshot_sha256:
        raise ShiftPublicApiError(
            ShiftPublicApiErrorCode.DATA_INTEGRITY_ERROR,
            f"{target_month} の月の写しの SHA-256 が一致しません。",
        )
    if latest.month_snapshot_sha256 != latest.version_snapshot_sha256:
        raise ShiftPublicApiError(
            ShiftPublicApiErrorCode.DATA_INTEGRITY_ERROR,
            f"{target_month} の確定版と月の写しの SHA-256 が一致しません。",
        )
    try:
        snapshot = parse_month_snapshot(latest.month_snapshot_json)
    except (TypeError, ValueError, KeyError) as error:
        raise ShiftPublicApiError(
            ShiftPublicApiErrorCode.DATA_INTEGRITY_ERROR,
            f"{target_month} の月の写しを解析できません: {error}",
        ) from error
    if snapshot.target_month != target_month:
        raise ShiftPublicApiError(
            ShiftPublicApiErrorCode.DATA_INTEGRITY_ERROR,
            f"{target_month} の月の写しが別の対象月を示しています。",
        )
    snapshot_cache[target_month] = snapshot
    return month_id, month_status, latest.version, latest.confirmed_at, None


def _read_assignments(
    connection: sqlite3.Connection,
    month_id: str,
    version: int,
    business_date: date,
) -> tuple[RosterAssignment, ...]:
    rows = connection.execute(
        """
        SELECT target.shift_target_id, assignment.shift_type_id, target.staff_id,
               target.staff_name_snapshot, target.display_order
        FROM shift_version_assignments AS assignment
        JOIN shift_version_targets AS target
          ON target.shift_month_id = assignment.shift_month_id
         AND target.version = assignment.version
         AND target.shift_month_target_id = assignment.shift_month_target_id
        WHERE assignment.shift_month_id = ? AND assignment.version = ?
          AND assignment.assignment_date = ?
        ORDER BY target.display_order, target.shift_target_id
        """,
        (month_id, version, business_date.isoformat()),
    )
    assignments: list[RosterAssignment] = []
    for row in rows:
        shift_target_id, shift_type_id, staff_id, staff_name, display_order = row
        if (
            not isinstance(shift_target_id, str)
            or not isinstance(shift_type_id, str)
            or not isinstance(staff_id, str)
            or not isinstance(staff_name, str)
            or type(display_order) is not int
        ):
            raise ValueError("確定版の割当または対象者情報の型が不正です。")
        assignments.append(
            RosterAssignment(
                shift_target_id=shift_target_id,
                shift_type_id=shift_type_id,
                staff_id=staff_id,
                staff_name=staff_name,
                display_order=display_order,
            )
        )
    return tuple(assignments)
