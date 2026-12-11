from __future__ import annotations

import re
import sqlite3
import uuid
from contextlib import closing
from pathlib import Path

from shift_mini.db.connection import connect_readonly
from shift_mini.db.migrations import validate_schema_version

_SEEDED_TABLES = frozenset(
    {
        "shift_settings",
        "employment_categories",
        "monthly_conditions",
        "day_types",
        "shift_types",
        "constraint_rules",
        "constraint_rule_shift_types",
        "labor_law_warning_rules",
    }
)
_UNIMPLEMENTED_TABLES = frozenset(
    {
        "attributes",
        "shift_type_breaks",
        "shift_targets",
        "shift_target_attributes",
        "shift_target_shift_types",
        "shift_target_availability",
        "fiscal_years",
        "calendar_weekday_rules",
        "calendar_days",
        "calendar_monthly_values",
        "staffing_requirements",
        "staffing_attribute_requirements",
        "staffing_date_overrides",
        "staffing_date_attribute_overrides",
        "support_slots",
        "support_slot_attributes",
        "constraint_rule_attributes",
    }
)
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")


def _validate_seeded_data(connection: sqlite3.Connection) -> None:
    if connection.execute("SELECT COUNT(*) FROM shift_settings").fetchone() != (1,):
        raise ValueError("シフト設定が 1 件ではありません。")
    if connection.execute(
        "SELECT COUNT(*) FROM employment_categories WHERE is_active = 1"
    ).fetchone() != (2,):
        raise ValueError("初期雇用区分が不正です。")
    if connection.execute(
        "SELECT COUNT(*) FROM monthly_conditions WHERE employment_category_id IS NOT NULL"
    ).fetchone() != (2,):
        raise ValueError("雇用区分の月間条件が不正です。")
    if connection.execute("SELECT COUNT(*) FROM day_types WHERE is_active = 1").fetchone() != (2,):
        raise ValueError("初期日区分が不正です。")
    if connection.execute("SELECT COUNT(*) FROM shift_types").fetchone() != (13,):
        raise ValueError("初期勤務種類が不正です。")
    if connection.execute(
        "SELECT COUNT(*) FROM shift_types WHERE is_default_holiday = 1 AND is_active = 1"
    ).fetchone() != (1,):
        raise ValueError("既定の休日種別が 1 件ではありません。")
    if connection.execute("SELECT COUNT(*) FROM constraint_rules").fetchone() != (5,):
        raise ValueError("初期制約ルールが不正です。")
    if connection.execute("SELECT COUNT(*) FROM labor_law_warning_rules").fetchone() != (3,):
        raise ValueError("初期労働基準法警告が不正です。")

    for table, columns in (
        ("employment_categories", ("employment_category_id",)),
        ("monthly_conditions", ("monthly_condition_id",)),
        ("day_types", ("day_type_id",)),
        ("shift_types", ("shift_type_id",)),
        ("constraint_rules", ("constraint_rule_id",)),
    ):
        for (value,) in connection.execute(f"SELECT {columns[0]} FROM {table}"):
            if not isinstance(value, str) or _UUID.fullmatch(value) is None:
                raise ValueError(f"{table} の UUID が不正です。")
            if str(uuid.UUID(value)) != value:
                raise ValueError(f"{table} の UUID が正規化されていません。")

    if connection.execute(
        """
        SELECT COUNT(*) FROM constraint_rule_shift_types crst
        JOIN shift_types st ON st.shift_type_id = crst.shift_type_id
        WHERE (crst.role = 'previous' AND st.name IN ('宿直', '夜勤'))
           OR (crst.role = 'following' AND st.name IN ('明休', '明残', '日勤'))
        """
    ).fetchone() != (5,):
        raise ValueError("初期制約ルールの勤務種類参照が不正です。")


def _validate_candidate_base(connection: sqlite3.Connection) -> None:
    version = connection.execute("PRAGMA user_version").fetchone()
    if version is None or type(version[0]) is not int:
        raise ValueError(f"シフト DB のスキーマ版が不正です: {version}")
    validate_schema_version(connection, version[0])
    _validate_seeded_data(connection)


def _reject_unimplemented_data(connection: sqlite3.Connection) -> None:
    for table in sorted(_UNIMPLEMENTED_TABLES):
        if connection.execute(f"SELECT EXISTS(SELECT 1 FROM {table})").fetchone() != (0,):
            raise ValueError(f"未対応の表にデータがあります: {table}")


def validate_database(path: Path) -> None:
    with closing(connect_readonly(path)) as connection:
        _validate_candidate_base(connection)
        _reject_unimplemented_data(connection)


def validate_against_common(candidate_path: Path, common_path: Path) -> None:
    with closing(connect_readonly(candidate_path)) as candidate:
        _validate_candidate_base(candidate)
        staff_ids = {
            str(row[0]) for row in candidate.execute("SELECT DISTINCT staff_id FROM shift_targets")
        }
        if staff_ids:
            with closing(connect_readonly(common_path)) as common:
                available_staff_ids = {
                    str(row[0]) for row in common.execute("SELECT staff_id FROM staff")
                }
            missing = sorted(staff_ids - available_staff_ids)
            if missing:
                raise ValueError(
                    f"共通 DB に存在しない担当者 UUID を参照しています: {', '.join(missing)}"
                )
        _reject_unimplemented_data(candidate)
