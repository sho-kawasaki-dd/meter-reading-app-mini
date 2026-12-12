from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from datetime import date
from decimal import Decimal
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
_PLAIN_DECIMAL = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?\Z")
_NONNEGATIVE_INTEGER = re.compile(r"(?:0|[1-9][0-9]*)\Z")


def _validate_seeded_data(connection: sqlite3.Connection) -> None:
    if connection.execute("SELECT COUNT(*) FROM shift_settings").fetchone() != (1,):
        raise ValueError("シフト設定が 1 件ではありません。")
    category_types = {
        str(row[0])
        for row in connection.execute("SELECT DISTINCT condition_type FROM employment_categories")
    }
    condition_count = connection.execute(
        "SELECT COUNT(*) FROM monthly_conditions WHERE employment_category_id IS NOT NULL"
    ).fetchone()
    if not {"regular", "part"}.issubset(category_types):
        raise ValueError("雇用区分が不足しています。")
    if (
        condition_count
        != connection.execute("SELECT COUNT(*) FROM employment_categories").fetchone()
    ):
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
        ("attributes", ("attribute_id",)),
    ):
        for (value,) in connection.execute(f"SELECT {columns[0]} FROM {table}"):
            if not isinstance(value, str) or _UUID.fullmatch(value) is None:
                raise ValueError(f"{table} の UUID が不正です。")
    if connection.execute(
        """
        SELECT COUNT(*) FROM constraint_rule_shift_types crst
        JOIN shift_types st ON st.shift_type_id = crst.shift_type_id
        WHERE (crst.role = 'previous' AND st.name IN ('宿直', '夜勤'))
           OR (crst.role = 'following' AND st.name IN ('明休', '明残', '日勤'))
        """
    ).fetchone() != (5,):
        raise ValueError("初期制約ルールの勤務種類参照が不正です。")
    _validate_master_values(connection)


def _validate_master_values(connection: sqlite3.Connection) -> None:
    settings = connection.execute(
        "SELECT fiscal_year_start_month, week_start_day, accounting_method, "
        "legal_holiday_mode, four_week_start_date, conversion_unit FROM shift_settings "
        "WHERE singleton = 1"
    ).fetchone()
    if settings is None:
        raise ValueError("シフト設定がありません。")
    if settings[3] == "four_in_four_weeks" or settings[4] is not None:
        _validate_iso_date(settings[4], "4 週 4 日の起算日")

    categories = {
        str(row[0]): str(row[1])
        for row in connection.execute(
            "SELECT employment_category_id, condition_type FROM employment_categories"
        )
    }
    for row in connection.execute(
        """
        SELECT employment_category_id, regular_hours_range_enabled, regular_hours_min,
               regular_hours_max, regular_hours_target_enabled, regular_hours_target,
               regular_hours_tolerance, regular_days_range_enabled, regular_days_min,
               regular_days_max, fixed_days_off_enabled, fixed_days_off, days_off_source,
               hours_target_source, condition_strength, public_work_auto_assignment,
               monthly_public_work_limit, part_method, part_monthly_hours_limit,
               part_weekly_hours_limit
        FROM monthly_conditions WHERE employment_category_id IS NOT NULL
        """
    ):
        category_id = str(row[0])
        condition_type = categories.get(category_id)
        if condition_type == "regular":
            _validate_candidate_regular_conditions(row)
        elif condition_type == "part":
            if any(value is not None for value in row[1:12]):
                raise ValueError("パート型の月間条件に正社員型の項目があります。")
            if (
                row[12] != "calendar"
                or row[13] != "calendar"
                or row[14] != "preferred"
                or row[15] != 0
                or row[16] is not None
            ):
                raise ValueError("パート型の月間条件に正社員型の項目があります。")
            if row[18] is not None:
                _validate_hours(row[18], "月間上限時間")
            if row[19] is not None:
                _validate_hours(row[19], "週間上限時間")
            if row[17] not in {"regular", "requested_days_only"}:
                raise ValueError("パートの勤務方式が不正です。")
        else:
            raise ValueError("月間条件が存在しない雇用区分を参照しています。")


def _validate_candidate_regular_conditions(row: tuple[object, ...]) -> None:
    def enabled(flag: object, lower: object, upper: object, label: str, *, hours: bool) -> None:
        if flag == 1:
            if hours:
                low = _validate_hours(lower, f"{label}の下限")
                high = _validate_hours(upper, f"{label}の上限")
            else:
                low = Decimal(_validate_nonnegative_integer(lower, f"{label}の下限"))
                high = Decimal(_validate_nonnegative_integer(upper, f"{label}の上限"))
            if low > high:
                raise ValueError(f"{label}の下限が上限を超えています。")
        elif lower is not None or upper is not None:
            raise ValueError(f"無効な{label}の値があります。")

    enabled(row[1], row[2], row[3], "就業時間", hours=True)
    if row[4] == 1:
        _validate_hours(row[5], "就業時間の目標")
        _validate_hours(row[6], "就業時間の許容幅")
    elif row[5] is not None or row[6] is not None:
        raise ValueError("無効な就業時間目標の値があります。")
    enabled(row[7], row[8], row[9], "就業日数", hours=False)
    if row[10] == 1:
        _validate_nonnegative_integer(row[11], "固定公休数")
    elif row[11] is not None:
        raise ValueError("無効な固定公休数があります。")
    if row[12] not in {"calendar", "fixed"} or row[13] not in {"calendar", "fixed"}:
        raise ValueError("月間条件の月別値参照方法が不正です。")
    if row[12] == "fixed" and row[10] != 1:
        raise ValueError("固定公休数の参照設定が矛盾しています。")
    if row[13] == "fixed" and row[4] != 1:
        raise ValueError("就業時間目標の参照設定が矛盾しています。")
    if row[14] not in {"required", "preferred"} or row[15] not in {0, 1}:
        raise ValueError("正社員型の月間条件設定が不正です。")
    if row[16] is not None and (type(row[16]) is not int or row[16] < 0):
        raise ValueError("月間公出上限は 0 以上の整数にしてください。")
    if any(value is not None for value in row[17:20]):
        raise ValueError("正社員型の月間条件にパート型の項目があります。")


def _validate_hours(value: object, label: str) -> Decimal:
    if not isinstance(value, str):
        raise ValueError(f"{label}がありません。")
    if _PLAIN_DECIMAL.fullmatch(value) is None:
        raise ValueError(f"{label}が通常の十進数表記ではありません。")
    number = Decimal(value)
    if not number.is_finite() or number < 0 or number * 60 != (number * 60).to_integral_value():
        raise ValueError(f"{label}は 0 以上で分単位に割り切れる数値にしてください。")
    return number


def _validate_nonnegative_integer(value: object, label: str) -> int:
    if type(value) is int and value >= 0:
        return value
    if not isinstance(value, str) or _NONNEGATIVE_INTEGER.fullmatch(value) is None:
        raise ValueError(f"{label}は 0 以上の整数にしてください。")
    return int(value)


def _validate_iso_date(value: object, label: str) -> None:
    if not isinstance(value, str):
        raise ValueError(f"{label}がありません。")
    try:
        if date.fromisoformat(value).isoformat() != value:
            raise ValueError
    except ValueError as error:
        raise ValueError(f"{label}が正しい YYYY-MM-DD 形式ではありません。") from error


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
