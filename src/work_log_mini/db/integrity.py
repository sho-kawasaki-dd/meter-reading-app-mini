from __future__ import annotations

import hashlib
import io
import json
import re
import sqlite3
import warnings
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import TypeGuard
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from PIL import Image

from building_manager_mini.core.timeutil import local_date_utc_range
from work_log_mini.core.content_hash import (
    build_incident_content,
    build_journal_content,
    calculate_content_hash,
    calculate_meter_comparison_hash,
    is_content_hash,
)
from work_log_mini.core.meter_values import validate_meter_value
from work_log_mini.db.connection import connect_readonly
from work_log_mini.db.migrations import SCHEMA_SPECS, validate_schema_version
from work_log_mini.db.repositories import list_meter_content

_DECIMAL = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?\Z")
_TIME = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]\Z")
_PHOTO_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_UTC_FORMAT = "%Y-%m-%d %H:%M:%S"
_METER_HASH = re.compile(r"[0-9a-f]{64}\Z")
_METER_DECIMAL_KEYS = frozenset(
    {
        "decimal",
        "decimal_value",
        "max_value",
        "maximum",
        "measured_value",
        "min_value",
        "minimum",
        "raw_value",
        "usage",
        "usage_delta",
        "value",
    }
)
type _JsonValue = str | int | float | bool | None | list[_JsonValue] | dict[str, _JsonValue]


def _is_json_object(value: _JsonValue) -> TypeGuard[dict[str, _JsonValue]]:
    return isinstance(value, dict)


def _is_json_array(value: _JsonValue) -> TypeGuard[list[_JsonValue]]:
    return isinstance(value, list)


def _read_schema_version(connection: sqlite3.Connection) -> int:
    row = connection.execute("PRAGMA user_version").fetchone()
    if row is None or type(row[0]) is not int:
        raise ValueError(f"業務日誌 DB のスキーマ版が不正です: {row}")
    return row[0]


def _parse_utc(value: object, label: str) -> datetime:
    if not isinstance(value, str):
        raise ValueError(f"{label} が不正です。")
    try:
        parsed = datetime.strptime(value, _UTC_FORMAT)
    except ValueError as error:
        raise ValueError(f"{label} が UTC 形式ではありません。") from error
    if parsed.strftime(_UTC_FORMAT) != value:
        raise ValueError(f"{label} が UTC 形式ではありません。")
    return parsed


def _validate_date(value: object, label: str) -> date:
    if not isinstance(value, str):
        raise ValueError(f"{label} が不正です。")
    try:
        parsed = date.fromisoformat(value)
    except ValueError as error:
        raise ValueError(f"{label} が YYYY-MM-DD 形式ではありません。") from error
    if parsed.isoformat() != value:
        raise ValueError(f"{label} が YYYY-MM-DD 形式ではありません。")
    return parsed


def _validate_field_value(input_type: str, value: object, field_id: str) -> None:
    if value is None:
        return
    if not isinstance(value, str):
        raise ValueError(f"日誌欄の値が文字列ではありません: {field_id}")
    if input_type == "time" and _TIME.fullmatch(value) is None:
        raise ValueError(f"日誌の時刻欄が不正です: {field_id}")
    if input_type == "number":
        if _DECIMAL.fullmatch(value) is None:
            raise ValueError(f"日誌の数値欄が plain decimal ではありません: {field_id}")
        if value.startswith("-") and value[1:].replace(".", "").strip("0") == "":
            raise ValueError(f"日誌の数値欄に負のゼロがあります: {field_id}")


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"検針値 JSON に有限でない数値があります: {value}")


def _validate_meter_json_value(value: _JsonValue, key: str | None = None) -> None:
    if isinstance(value, float):
        raise ValueError("検針値 JSON に浮動小数点数があります。")
    if _is_json_object(value):
        for child_key, child_value in value.items():
            _validate_meter_json_value(child_value, child_key)
    elif _is_json_array(value):
        for child_value in value:
            _validate_meter_json_value(child_value)
    elif isinstance(value, str):
        if key in _METER_DECIMAL_KEYS:
            if _DECIMAL.fullmatch(value) is None:
                raise ValueError("検針値 JSON の Decimal が plain decimal ではありません。")
            if value.startswith("-") and value[1:].replace(".", "").strip("0") == "":
                raise ValueError("検針値 JSON の Decimal に負のゼロがあります。")
        if key == "date" or (key is not None and key.endswith("_date")):
            _validate_date(value, "検針値 JSON の日付")
        if key in {"datetime", "timestamp"} or (
            key is not None and (key.endswith("_at") or key.endswith("_datetime"))
        ):
            _parse_utc(value, "検針値 JSON の日時")


def _parse_canonical_meter_value(value_json: object, item_id: str) -> dict[str, _JsonValue]:
    if not isinstance(value_json, str):
        raise ValueError(f"検針値 JSON が文字列ではありません: {item_id}")
    try:
        value: _JsonValue = json.loads(value_json, parse_constant=_reject_json_constant)
    except (json.JSONDecodeError, ValueError) as error:
        raise ValueError(f"検針値 JSON の形式が不正です: {item_id}") from error
    if not _is_json_object(value):
        raise ValueError(f"検針値 JSON がオブジェクトではありません: {item_id}")
    _validate_meter_json_value(value)
    try:
        normalized = json.dumps(
            value,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    except (TypeError, ValueError) as error:
        raise ValueError(f"検針値 JSON を正規化できません: {item_id}") from error
    if normalized != value_json:
        raise ValueError(f"検針値 JSON が正規化形式ではありません: {item_id}")
    return value


def _validate_meter_tables(connection: sqlite3.Connection) -> None:
    valid_value_kinds = {
        "period_total",
        "daily_usage",
        "day_readings",
        "period_max",
        "period_min",
    }
    valid_target_types = {"definition", "formula"}

    for row in connection.execute(
        "SELECT client_id, source_series_id, measurement_definition_id, created_at "
        "FROM client_meter_permissions"
    ):
        if not all(isinstance(value, str) and value for value in row[:3]):
            raise ValueError("検針の提出許可に空の識別子があります。")
        _parse_utc(row[3], "検針の提出許可の登録日時")

    for row in connection.execute(
        "SELECT item_id, client_id, source_series_id, target_type, target_id, value_kind, "
        "show_on_reading_days_only, label, display_order FROM client_meter_items"
    ):
        item_id = str(row[0])
        if (
            not all(isinstance(value, str) and value for value in (row[0], row[1], row[2], row[4]))
            or row[3] not in valid_target_types
            or row[5] not in valid_value_kinds
            or (row[3] == "formula" and row[5] not in {"period_total", "daily_usage"})
            or type(row[6]) is not int
            or row[6] not in (0, 1)
            or not isinstance(row[7], str)
            or not row[7].strip()
            or type(row[8]) is not int
            or row[8] < 0
        ):
            raise ValueError(f"検針の記載項目が不正です: {item_id}")

    item_orders: dict[str, list[int]] = {}
    items: set[str] = set()
    item_rows = connection.execute(
        "SELECT journal_meter_item_id, journal_id, client_meter_item_id, value_kind, target_type, "
        "target_id, purpose, show_on_reading_days_only, source_application, source_series_id, "
        "source_schema_version, source_api_version, period_start_date, period_end_date, "
        "retrieved_at, value_json, comparison_hash, display_order, label "
        "FROM journal_meter_items"
    )
    for row in item_rows:
        item_id = str(row[0])
        if (
            not all(
                isinstance(value, str) and value
                for value in (row[0], row[1], row[2], row[5], row[9])
            )
            or row[3] not in valid_value_kinds
            or row[4] not in valid_target_types
            or (row[4] == "formula" and row[3] not in {"period_total", "daily_usage"})
            or row[6] not in {"operational", "billing", "audit"}
            or type(row[7]) is not int
            or row[7] not in (0, 1)
            or row[8] != "meter-reading"
            or type(row[10]) is not int
            or row[10] < 1
            or type(row[11]) is not int
            or row[11] < 1
            or type(row[17]) is not int
            or row[17] < 0
            or not isinstance(row[18], str)
            or not row[18].strip()
        ):
            raise ValueError(f"検針データの写しが不正です: {item_id}")
        period_start = _validate_date(row[12], "検針データの期間開始日")
        period_end = _validate_date(row[13], "検針データの期間終了日")
        if period_start >= period_end:
            raise ValueError(f"検針データの期間が不正です: {item_id}")
        _parse_utc(row[14], "検針データの取得日時")
        value = _parse_canonical_meter_value(row[15], item_id)
        validate_meter_value(value, str(row[3]))
        if not isinstance(row[16], str) or _METER_HASH.fullmatch(row[16]) is None:
            raise ValueError(f"検針データの比較用ハッシュが不正です: {item_id}")
        items.add(item_id)
        item_orders.setdefault(str(row[1]), []).append(row[17])
        sources = [
            {
                "measurement_definition_id": str(source[0]),
                "formula_effective_from_date": source[1],
            }
            for source in connection.execute(
                "SELECT measurement_definition_id, formula_effective_from_date "
                "FROM journal_meter_item_sources WHERE journal_meter_item_id = ?",
                (item_id,),
            )
        ]
        if not sources:
            raise ValueError(f"検針データの使用元測定定義がありません: {item_id}")
        for source in sources:
            if not source["measurement_definition_id"]:
                raise ValueError(f"検針データの使用元測定定義が不正です: {item_id}")
            effective_date = source["formula_effective_from_date"]
            if effective_date is not None:
                _validate_date(effective_date, "集計式の適用開始日")
        if calculate_meter_comparison_hash(value, sources) != row[16]:
            raise ValueError(f"検針データの比較用ハッシュが一致しません: {item_id}")
    for journal_id, orders in item_orders.items():
        if sorted(orders) != list(range(len(orders))):
            raise ValueError(f"検針データの表示順が連続していません: {journal_id}")

    reviews_by_item: dict[str, list[int]] = {}
    for row in connection.execute(
        "SELECT journal_meter_item_id, review_number, selection, comparison_state, "
        "reviewed_latest_hash, staff_id, staff_name, reviewed_at "
        "FROM journal_meter_item_reviews"
    ):
        item_id = str(row[0])
        if (
            item_id not in items
            or type(row[1]) is not int
            or row[1] < 1
            or row[2] not in {"kept", "updated"}
            or not isinstance(row[3], str)
            or not row[3]
            or (
                row[4] is not None
                and (not isinstance(row[4], str) or _METER_HASH.fullmatch(row[4]) is None)
            )
            or not isinstance(row[5], str)
            or not row[5]
            or not isinstance(row[6], str)
            or not row[6].strip()
        ):
            raise ValueError(f"検針データの確認記録が不正です: {item_id}")
        _parse_utc(row[7], "検針データの確認日時")
        reviews_by_item.setdefault(item_id, []).append(row[1])
    for item_id, review_numbers in reviews_by_item.items():
        if sorted(review_numbers) != list(range(1, len(review_numbers) + 1)):
            raise ValueError(f"検針データの確認記録番号が連続していません: {item_id}")


def _validate_photos(connection: sqlite3.Connection) -> None:
    incident_id: str | None = None
    expected_order = 0
    for row in connection.execute(
        "SELECT photo_id, incident_id, image_data, image_format, width, height, byte_count, "
        "sha256, captured_at, display_order FROM incident_photos "
        "ORDER BY incident_id, display_order"
    ):
        photo_id = str(row[0])
        current_incident_id = str(row[1])
        if current_incident_id != incident_id:
            incident_id = current_incident_id
            expected_order = 0
        if type(row[9]) is not int or row[9] != expected_order:
            raise ValueError(f"写真の表示順が連続していません: {photo_id}")
        expected_order += 1

        image_data = row[2]
        if not isinstance(image_data, bytes):
            raise ValueError(f"写真の画像データが不正です: {photo_id}")
        if type(row[6]) is not int or row[6] != len(image_data):
            raise ValueError(f"写真のバイト数が一致しません: {photo_id}")
        if (
            not isinstance(row[7], str)
            or _PHOTO_SHA256.fullmatch(row[7]) is None
            or hashlib.sha256(image_data).hexdigest() != row[7]
        ):
            raise ValueError(f"写真の SHA-256 が一致しません: {photo_id}")
        if row[3] != "jpeg":
            raise ValueError(f"写真の形式が不正です: {photo_id}")
        if type(row[4]) is not int or type(row[5]) is not int:
            raise ValueError(f"写真の寸法が不正です: {photo_id}")
        if row[4] <= 0 or row[5] <= 0 or max(row[4], row[5]) > 1600:
            raise ValueError(f"写真の寸法が上限を超えているか不正です: {photo_id}")
        if row[8] is not None:
            _parse_utc(row[8], f"写真の撮影日時 ({photo_id})")

        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", Image.DecompressionBombWarning)
                with Image.open(io.BytesIO(image_data)) as image:
                    if image.format != "JPEG":
                        raise ValueError(f"写真の実データが JPEG ではありません: {photo_id}")
                    if image.size != (row[4], row[5]):
                        raise ValueError(f"写真の寸法が実データと一致しません: {photo_id}")
                    image.load()
        except (Image.DecompressionBombError, Image.DecompressionBombWarning) as error:
            raise ValueError(f"写真の画素数が上限を超えています: {photo_id}") from error
        except (OSError, SyntaxError) as error:
            raise ValueError(f"写真の JPEG を読み込めません: {photo_id}") from error


def _validate_rows(connection: sqlite3.Connection, version: int) -> None:
    journals = {
        str(row[0]): row
        for row in connection.execute(
            "SELECT journal_id, business_date, revision, content_hash, content_hash_version "
            "FROM journals"
        )
    }
    for journal_id, row in journals.items():
        _validate_date(row[1], "日誌の業務日")
        if not is_content_hash(row[3]) or row[4] != 1:
            raise ValueError(f"日誌の内容ハッシュが不正です: {journal_id}")
        revisions = connection.execute(
            "SELECT revision, content_hash, content_hash_version FROM journal_revisions "
            "WHERE journal_id = ? ORDER BY revision",
            (journal_id,),
        ).fetchall()
        if [item[0] for item in revisions] != list(range(1, int(row[2]) + 1)):
            raise ValueError(f"日誌の版履歴が連続していません: {journal_id}")
        if not revisions or (revisions[-1][1], revisions[-1][2]) != (row[3], row[4]):
            raise ValueError(f"日誌の最新版と履歴が一致しません: {journal_id}")
        for revision in revisions:
            if not is_content_hash(revision[1]) or revision[2] != 1:
                raise ValueError(f"日誌の版履歴ハッシュが不正です: {journal_id}")

    for row in connection.execute(
        "SELECT journal_id, field_id, input_type, value FROM journal_fields"
    ):
        _validate_field_value(str(row[2]), row[3], str(row[1]))

    for row in connection.execute("SELECT incident_id, starts_at, ends_at FROM incidents"):
        start = _parse_utc(row[1], "個別対応事項の開始日時")
        end = _parse_utc(row[2], "個別対応事項の終了日時")
        if start >= end or end - start > timedelta(days=31):
            raise ValueError(f"個別対応事項の期間が不正です: {row[0]}")
        if (
            connection.execute(
                "SELECT 1 FROM incident_staff WHERE incident_id = ? LIMIT 1", (row[0],)
            ).fetchone()
            is None
        ):
            raise ValueError(f"個別対応事項の担当者がありません: {row[0]}")

    for row in connection.execute(
        "SELECT note_id, due_date, state, content_version FROM handover_notes"
    ):
        if row[1] is not None:
            _validate_date(row[1], "申し送り期限")
        if (
            connection.execute(
                "SELECT 1 FROM handover_note_reads "
                "WHERE note_id = ? AND read_content_version > ? LIMIT 1",
                (row[0], row[3]),
            ).fetchone()
            is not None
        ):
            raise ValueError(f"申し送りの既読版が不正です: {row[0]}")
        history = connection.execute(
            "SELECT revision FROM handover_note_history WHERE note_id = ? ORDER BY revision",
            (row[0],),
        ).fetchall()
        if not history or [item[0] for item in history] != list(range(1, len(history) + 1)):
            raise ValueError(f"申し送りの変更履歴が連続していません: {row[0]}")

    _validate_photos(connection)
    if version >= 2:
        _validate_meter_tables(connection)


def validate_database_version(path: Path, version: int) -> None:
    with closing(connect_readonly(path)) as connection:
        if version not in SCHEMA_SPECS:
            raise ValueError(f"業務日誌 DB のスキーマ版が未対応です: {version}")
        actual_version = _read_schema_version(connection)
        if actual_version != version:
            raise ValueError(
                "業務日誌 DB のスキーマ版が一致しません: "
                f"expected={version}, actual={actual_version}"
            )
        validate_schema_version(connection, version)
        _validate_rows(connection, version)


def validate_database(path: Path) -> None:
    with closing(connect_readonly(path)) as connection:
        version = _read_schema_version(connection)
        if version not in SCHEMA_SPECS:
            raise ValueError(f"業務日誌 DB のスキーマ版が未対応です: {version}")
        validate_schema_version(connection, version)
        _validate_rows(connection, version)


def _common_reference_values(common_path: Path) -> tuple[set[str], set[str], ZoneInfo]:
    uri = f"{common_path.resolve().as_uri()}?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, autocommit=True)) as connection:
        connection.execute("PRAGMA query_only = ON")
        staff_ids = {str(row[0]) for row in connection.execute("SELECT staff_id FROM staff")}
        client_ids = {str(row[0]) for row in connection.execute("SELECT client_id FROM clients")}
        timezone_row = connection.execute(
            "SELECT timezone FROM common_settings WHERE singleton = 1"
        ).fetchone()
    if timezone_row is None:
        raise ValueError("共通 DB の業務タイムゾーンがありません。")
    try:
        timezone = ZoneInfo(str(timezone_row[0]))
    except (ValueError, ZoneInfoNotFoundError) as error:
        raise ValueError("共通 DB の業務タイムゾーンが不正です。") from error
    return staff_ids, client_ids, timezone


def _used_ids(connection: sqlite3.Connection, query: str) -> set[str]:
    return {str(row[0]) for row in connection.execute(query) if row[0] is not None}


def _journal_content(
    connection: sqlite3.Connection, journal_id: str, business_date: date, timezone: ZoneInfo
) -> dict[str, object]:
    start, end = local_date_utc_range(business_date, timezone)
    start_text, end_text = start.strftime(_UTC_FORMAT), end.strftime(_UTC_FORMAT)
    fields = [
        {
            "label": str(row[0]),
            "input_type": str(row[1]),
            "display_order": int(row[2]),
            "value": row[3],
            "note": row[4],
        }
        for row in connection.execute(
            "SELECT label, input_type, display_order, value, note FROM journal_fields "
            "WHERE journal_id = ? ORDER BY display_order",
            (journal_id,),
        )
    ]
    client_row = connection.execute(
        "SELECT client_id FROM journals WHERE journal_id = ?", (journal_id,)
    ).fetchone()
    if client_row is None:
        raise ValueError(f"日誌が見つかりません: {journal_id}")
    incidents: list[dict[str, object]] = []
    for row in connection.execute(
        "SELECT incident_id, starts_at, ends_at, content, created_order FROM incidents "
        "WHERE client_id = ? AND starts_at < ? AND ends_at > ? "
        "ORDER BY starts_at, created_order",
        (client_row[0], end_text, start_text),
    ):
        staff = [
            str(staff_row[0])
            for staff_row in connection.execute(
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
                connection.execute(
                    "SELECT sha256, description FROM incident_photos "
                    "WHERE incident_id = ? AND include_in_submission = 1 "
                    "ORDER BY display_order",
                    (row[0],),
                )
            )
        ]
        incidents.append(
            build_incident_content(str(row[1]), str(row[2]), str(row[3]), staff, submitted_photos)
        )
    meter_items = (
        list_meter_content(connection, journal_id) if _read_schema_version(connection) >= 2 else ()
    )
    return build_journal_content(business_date.isoformat(), fields, incidents, meter_items)


def validate_against_common(
    work_log_path: Path, common_path: Path, *, expected_version: int | None = None
) -> None:
    if expected_version is None:
        validate_database(work_log_path)
    else:
        validate_database_version(work_log_path, expected_version)
    staff_ids, client_ids, timezone = _common_reference_values(common_path)
    with closing(connect_readonly(work_log_path)) as connection:
        work_log_version = _read_schema_version(connection)
        client_queries = (
            "SELECT client_id FROM client_template_fields",
            "SELECT client_id FROM journals",
            "SELECT client_id FROM incidents",
        )
        if work_log_version >= 2:
            client_queries += (
                "SELECT client_id FROM client_meter_permissions",
                "SELECT client_id FROM client_meter_items",
            )
        referenced_clients: set[str] = set()
        for query in client_queries:
            referenced_clients.update(_used_ids(connection, query))
        if missing := referenced_clients - client_ids:
            raise ValueError(
                f"業務日誌が存在しないクライアントを参照しています: {sorted(missing)[0]}"
            )

        staff_queries = (
            "SELECT updated_by_staff_id FROM journals",
            "SELECT saved_by_staff_id FROM journal_revisions",
            "SELECT saved_by_staff_id FROM incidents",
            "SELECT staff_id FROM incident_staff",
            "SELECT created_by_staff_id FROM handover_notes",
            "SELECT completed_by_staff_id FROM handover_notes",
            "SELECT deleted_by_staff_id FROM handover_notes",
            "SELECT changed_by_staff_id FROM handover_note_history",
            "SELECT staff_id FROM handover_note_reads",
        )
        if work_log_version >= 2:
            staff_queries += ("SELECT staff_id FROM journal_meter_item_reviews",)
        referenced_staff: set[str] = set()
        for query in staff_queries:
            referenced_staff.update(_used_ids(connection, query))
        if missing := referenced_staff - staff_ids:
            raise ValueError(f"業務日誌が存在しない担当者を参照しています: {sorted(missing)[0]}")

        for journal_id, date_text, content_hash in connection.execute(
            "SELECT journal_id, business_date, content_hash FROM journals"
        ):
            business_date = _validate_date(date_text, "日誌の業務日")
            content = _journal_content(connection, str(journal_id), business_date, timezone)
            if calculate_content_hash(content) != content_hash:
                raise ValueError(f"日誌の内容ハッシュを再計算できません: {journal_id}")
