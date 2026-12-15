from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from calendar import monthrange
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import TypeGuard, cast

from shift_mini.core.confirmation_contracts import (
    VersionReference,
    VersionSupportSlot,
    VersionTarget,
)
from shift_mini.core.month_contracts import ShiftAssignment, ShiftRequest
from shift_mini.core.month_snapshot import MonthSnapshot, parse_month_snapshot, snapshot_json
from shift_mini.core.support_contracts import SupportSlot
from shift_mini.core.version_content import canonical_json, version_content_sha256
from shift_mini.db.connection import connect_readonly
from shift_mini.db.migrations import SCHEMA_VERSION, validate_schema_version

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
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")
_PLAIN_DECIMAL = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?\Z")
_NONNEGATIVE_INTEGER = re.compile(r"(?:0|[1-9][0-9]*)\Z")
_COLOR = re.compile(r"#[0-9A-Fa-f]{6}\Z")
_OBJECTIVE_TERMS = (
    "staffing_shortage",
    "changed_cells",
    "public_work",
    "monthly_condition_deviation",
    "soft_rule_violation",
    "day_off_preference_high",
    "work_hour_balance_range",
    "day_off_preference_medium",
    "day_off_preference_low",
    "shift_type_want_high",
    "shift_type_want_medium",
    "shift_type_want_low",
    "shift_type_avoid_high",
    "shift_type_avoid_medium",
    "shift_type_avoid_low",
    "shift_avoidance",
    "staffing_excess",
)
_OBJECTIVE_QUANTITY_UPPER_BOUNDS = (
    5_952,
    930,
    930,
    55_800,
    4_464_000,
    930,
    90_000,
    930,
    930,
    930,
    930,
    930,
    930,
    930,
    930,
    930,
    44_640,
)


@dataclass(frozen=True, slots=True)
class _CandidateRequest:
    request_date: str
    request_type: str
    shift_type_id: str | None
    start_minute: int | None
    end_minute: int | None
    ends_next_day: bool
    is_full_day: bool
    day_offset: int


def _validate_seeded_data(connection: sqlite3.Connection, version: int = SCHEMA_VERSION) -> None:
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
    if connection.execute("SELECT COUNT(*) FROM day_types WHERE is_active = 1").fetchone()[
        0
    ] < 2 and connection.execute("SELECT EXISTS(SELECT 1 FROM fiscal_years)").fetchone() == (0,):
        raise ValueError("有効な日区分が 2 種類未満です。")
    if connection.execute("SELECT COUNT(*) FROM shift_types").fetchone()[0] < 13:
        raise ValueError("初期勤務種類が不正です。")
    if connection.execute(
        "SELECT COUNT(*) FROM shift_types WHERE is_default_holiday = 1 AND is_active = 1"
    ).fetchone() != (1,):
        raise ValueError("既定の休日種別が 1 件ではありません。")
    if connection.execute("SELECT COUNT(*) FROM constraint_rules").fetchone()[0] < 5:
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
    _validate_master_values(connection, version)
    _validate_target_values(connection, version)
    _validate_calendar_and_staffing_data(connection)
    _validate_support_slots(connection)
    _validate_constraint_data(connection)
    _validate_warning_rules(connection)


def _validate_master_values(connection: sqlite3.Connection, version: int = SCHEMA_VERSION) -> None:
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
    mode_column = "monthly_public_work_limit_mode" if version >= 2 else "NULL"
    for row in connection.execute(
        f"""
        SELECT employment_category_id, regular_hours_range_enabled, regular_hours_min,
               regular_hours_max, regular_hours_target_enabled, regular_hours_target,
               regular_hours_tolerance, regular_days_range_enabled, regular_days_min,
               regular_days_max, fixed_days_off_enabled, fixed_days_off, days_off_source,
               hours_target_source, condition_strength, public_work_auto_assignment,
               monthly_public_work_limit, part_method, part_monthly_hours_limit,
               part_weekly_hours_limit, {mode_column}
        FROM monthly_conditions WHERE employment_category_id IS NOT NULL
        """
    ):
        if row[20] is not None:
            raise ValueError("雇用区分の月間条件に個人用の公出上限方法があります。")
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
    _validate_shift_type_values(connection, version)


def _validate_target_values(connection: sqlite3.Connection, version: int = SCHEMA_VERSION) -> None:
    target_rows = tuple(
        connection.execute(
            """
            SELECT shift_target_id, staff_id, staff_name_snapshot, employment_category_id,
                   employment_start_date, employment_end_date, display_order, is_active
            FROM shift_targets
            """
        )
    )
    category_types = {
        str(row[0]): str(row[1])
        for row in connection.execute(
            "SELECT employment_category_id, condition_type FROM employment_categories"
        )
    }
    if connection.execute(
        "SELECT COUNT(*) FROM monthly_conditions WHERE shift_target_id IS NOT NULL"
    ).fetchone() != (len(target_rows),):
        raise ValueError("対象者の月間条件上書きが不正です。")
    target_ids: set[str] = set()
    for row in target_rows:
        target_id, staff_id, snapshot, category_id, start_date, end_date, order, active = row
        if not isinstance(target_id, str) or _UUID.fullmatch(target_id) is None:
            raise ValueError("対象者の UUID が不正です。")
        if not isinstance(staff_id, str) or _UUID.fullmatch(staff_id) is None:
            raise ValueError("対象者の担当者 UUID が不正です。")
        target_ids.add(target_id)
        if not isinstance(snapshot, str) or not snapshot.strip():
            raise ValueError("対象者の氏名の写しが不正です。")
        if category_id not in category_types:
            raise ValueError("対象者が存在しない雇用区分を参照しています。")
        if start_date is not None:
            _validate_iso_date(start_date, "在籍開始日")
        if end_date is not None:
            _validate_iso_date(end_date, "在籍終了日")
        if start_date is not None and end_date is not None and start_date > end_date:
            raise ValueError("在籍期間の開始日が終了日を超えています。")
        if type(order) is not int or order < 0 or active not in {0, 1}:
            raise ValueError("対象者の表示順または状態が不正です。")

    mode_column = (
        "mc.monthly_public_work_limit_mode"
        if version >= 2
        else "CASE WHEN ec.condition_type = 'regular' THEN "
        "CASE WHEN mc.monthly_public_work_limit IS NULL THEN 'inherit' ELSE 'fixed' END "
        "ELSE NULL END"
    )
    for row in connection.execute(
        f"""
        SELECT st.shift_target_id, ec.condition_type, mc.regular_hours_range_enabled,
               mc.regular_hours_min, mc.regular_hours_max,
               mc.regular_hours_target_enabled, mc.regular_hours_target,
               mc.regular_hours_tolerance, mc.regular_days_range_enabled,
               mc.regular_days_min, mc.regular_days_max, mc.fixed_days_off_enabled,
               mc.fixed_days_off, mc.days_off_source, mc.hours_target_source,
               mc.condition_strength, mc.public_work_auto_assignment,
               mc.monthly_public_work_limit, mc.part_method,
               mc.part_monthly_hours_limit, mc.part_weekly_hours_limit,
               {mode_column}
        FROM shift_targets st
        JOIN employment_categories ec USING (employment_category_id)
        JOIN monthly_conditions mc USING (shift_target_id)
        """
    ):
        _validate_candidate_target_monthly_conditions(row)

    positions: dict[str, int] = {}
    for target_id, attribute_id, attribute_type in connection.execute(
        """
        SELECT sta.shift_target_id, sta.attribute_id, a.attribute_type
        FROM shift_target_attributes sta JOIN attributes a USING (attribute_id)
        """
    ):
        if target_id not in target_ids:
            raise ValueError("対象者属性が存在しない対象者を参照しています。")
        if _UUID.fullmatch(attribute_id) is None:
            raise ValueError("対象者属性の UUID が不正です。")
        if attribute_type == "position":
            positions[target_id] = positions.get(target_id, 0) + 1
            if positions[target_id] > 1:
                raise ValueError("対象者に複数の役職が設定されています。")

    for target_id, shift_type_id, preference in connection.execute(
        """
        SELECT shift_target_id, shift_type_id, preference FROM shift_target_shift_types
        """
    ):
        if target_id not in target_ids:
            raise ValueError("対象者の勤務種類設定が存在しない対象者を参照しています。")
        if _UUID.fullmatch(shift_type_id) is None or preference not in {
            "preferred",
            "normal",
            "avoid",
        }:
            raise ValueError("対象者の勤務種類設定が不正です。")

    availability_by_target: dict[str, list[tuple[int, int]]] = {}
    for row in connection.execute(
        """
        SELECT sta.availability_id, sta.shift_target_id, sta.weekday, sta.start_time,
               sta.end_time, sta.ends_next_day, sta.display_order,
               ec.condition_type, mc.part_method, defaults.part_method
        FROM shift_target_availability sta
        JOIN shift_targets st USING (shift_target_id)
        JOIN employment_categories ec USING (employment_category_id)
        JOIN monthly_conditions mc ON mc.shift_target_id = st.shift_target_id
        JOIN monthly_conditions defaults
          ON defaults.employment_category_id = st.employment_category_id
        """
    ):
        (
            availability_id,
            target_id,
            weekday,
            start_time,
            end_time,
            ends_next_day,
            display_order,
            condition_type,
            override_method,
            default_method,
        ) = row
        if _UUID.fullmatch(availability_id) is None:
            raise ValueError("勤務可能時間帯の UUID が不正です。")
        if condition_type != "part" or (override_method or default_method) != "regular":
            raise ValueError("常設の勤務可能時間帯がパートの常設方式以外にあります。")
        if type(weekday) is not int or not 0 <= weekday <= 6:
            raise ValueError("勤務可能時間帯の曜日が不正です。")
        if type(display_order) is not int or display_order < 0:
            raise ValueError("勤務可能時間帯の表示順が不正です。")
        if ends_next_day not in {0, 1}:
            raise ValueError("勤務可能時間帯の日付またぎ設定が不正です。")
        start = _validate_candidate_time(start_time, "勤務可能時間帯の開始時刻")
        end = _validate_candidate_time(end_time, "勤務可能時間帯の終了時刻")
        duration = end + (1440 if ends_next_day else 0) - start
        if not 1 <= duration <= 1440:
            raise ValueError("勤務可能時間帯は 1 分以上 24 時間以下にしてください。")
        interval_start = weekday * 1440 + start
        interval_end = interval_start + duration
        week_minutes = 7 * 1440
        segments = (
            [(interval_start, interval_end)]
            if interval_end <= week_minutes
            else [(interval_start, week_minutes), (0, interval_end - week_minutes)]
        )
        availability_by_target.setdefault(target_id, []).extend(segments)
    for intervals in availability_by_target.values():
        intervals.sort()
        if any(
            current[0] < previous[1]
            for previous, current in zip(intervals, intervals[1:], strict=False)
        ):
            raise ValueError("対象者の勤務可能時間帯が重複しています。")


def _validate_candidate_target_monthly_conditions(row: tuple[object, ...]) -> None:
    condition_type = row[1]
    if condition_type == "regular":
        if any(value is not None for value in row[18:21]):
            raise ValueError("正社員型の対象者にパート型の月間条件上書きがあります。")
        _validate_candidate_optional_range(
            row[2], row[3], row[4], "就業時間の下限・上限", hours=True
        )
        _validate_candidate_optional_range(
            row[8], row[9], row[10], "就業日数の下限・上限", hours=False
        )
        if row[5] is None:
            if row[6] is not None or row[7] is not None:
                raise ValueError("就業時間目標は使用設定と一緒に上書きしてください。")
        elif row[5] == 1:
            _validate_hours(row[6], "就業時間の目標")
            _validate_hours(row[7], "就業時間の許容幅")
        elif row[5] == 0:
            if row[6] is not None or row[7] is not None:
                raise ValueError("無効な就業時間目標の上書き値があります。")
        else:
            raise ValueError("就業時間目標の上書き設定が不正です。")
        if row[11] is None:
            if row[12] is not None:
                raise ValueError("固定公休数は使用設定と一緒に上書きしてください。")
        elif row[11] == 1:
            _validate_nonnegative_integer(row[12], "固定公休数")
        elif row[11] == 0:
            if row[12] is not None:
                raise ValueError("無効な固定公休数の上書き値があります。")
        else:
            raise ValueError("固定公休数の上書き設定が不正です。")
        if row[13] not in {None, "calendar", "fixed"}:
            raise ValueError("公休数の参照方法が不正です。")
        if row[14] not in {None, "calendar", "fixed"}:
            raise ValueError("就業時間目標の参照方法が不正です。")
        if row[13] == "fixed" and row[11] == 0:
            raise ValueError("固定公休数を参照する上書きが矛盾しています。")
        if row[14] == "fixed" and row[5] == 0:
            raise ValueError("固定就業時間を参照する上書きが矛盾しています。")
        if row[15] not in {None, "required", "preferred"}:
            raise ValueError("月間条件の強制力が不正です。")
        if row[16] not in {None, 0, 1}:
            raise ValueError("公出の自動割当の上書きが不正です。")
        if row[21] not in {"inherit", "unlimited", "fixed"}:
            raise ValueError("個人の月間公出上限の上書き方法が不正です。")
        if row[21] == "fixed":
            _validate_nonnegative_integer(row[17], "月間公出上限")
        elif row[17] is not None:
            raise ValueError("継承または上限なしの公出上限に数値があります。")
    elif condition_type == "part":
        if any(value is not None for value in row[2:18]) or row[21] is not None:
            raise ValueError("パート型の対象者に正社員型の月間条件上書きがあります。")
        if row[18] not in {None, "regular", "requested_days_only"}:
            raise ValueError("パートの勤務方式が不正です。")
        for value, label in ((row[19], "月間上限時間"), (row[20], "週間上限時間")):
            if value is not None:
                _validate_hours(value, label)
    else:
        raise ValueError("対象者の月間条件が雇用区分と一致しません。")


def _validate_candidate_optional_range(
    enabled: object,
    minimum: object,
    maximum: object,
    label: str,
    *,
    hours: bool,
) -> None:
    if enabled is None:
        if minimum is not None or maximum is not None:
            raise ValueError(f"{label}は使用設定と一緒に上書きしてください。")
        return
    if enabled == 0:
        if minimum is not None or maximum is not None:
            raise ValueError(f"無効な{label}の上書き値があります。")
        return
    if enabled != 1:
        raise ValueError(f"{label}の上書き設定が不正です。")
    if hours:
        low = _validate_hours(minimum, f"{label}の下限")
        high = _validate_hours(maximum, f"{label}の上限")
    else:
        low = Decimal(_validate_nonnegative_integer(minimum, f"{label}の下限"))
        high = Decimal(_validate_nonnegative_integer(maximum, f"{label}の上限"))
    if low > high:
        raise ValueError(f"{label}の下限が上限を超えています。")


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


def _validate_shift_type_values(
    connection: sqlite3.Connection, version: int = SCHEMA_VERSION
) -> None:
    settings = connection.execute(
        "SELECT conversion_unit FROM shift_settings WHERE singleton = 1"
    ).fetchone()
    if settings is None:
        raise ValueError("シフト設定がありません。")
    conversion_unit = Decimal(str(settings[0]))
    for row in connection.execute(
        "SELECT abbreviation, category, display_color, display_order FROM shift_types"
    ):
        abbreviation, category, display_color, display_order = row
        if (
            not isinstance(abbreviation, str)
            or not 1 <= len(abbreviation) <= 2
            or abbreviation.strip() != abbreviation
        ):
            raise ValueError("勤務種類の略号が不正です。")
        if category not in {"work", "after_night", "day_off", "leave"}:
            raise ValueError("勤務種類の分類が不正です。")
        if not isinstance(display_color, str) or _COLOR.fullmatch(display_color) is None:
            raise ValueError("勤務種類の表示色が不正です。")
        if type(display_order) is not int or display_order < 0:
            raise ValueError("勤務種類の表示順が不正です。")
    if version >= 7:
        for (paid_leave_half_units,) in connection.execute(
            "SELECT paid_leave_half_units FROM shift_types"
        ):
            if type(paid_leave_half_units) is not int or paid_leave_half_units not in {0, 1, 2}:
                raise ValueError("勤務種類の有休取得日数の設定が不正です。")
    shift_types = {
        str(row[0]): row
        for row in connection.execute(
            """
            SELECT shift_type_id, has_working_hours, start_time, end_time, ends_next_day,
                   credited_hours_start, credited_hours_next_day, conversion_value
            FROM shift_types
            """
        )
    }
    for shift_type_id, row in shift_types.items():
        if _UUID.fullmatch(shift_type_id) is None:
            raise ValueError("勤務種類の UUID が不正です。")
        conversion = _validate_plain_decimal(row[7], "勤務日数換算値")
        if conversion > 2 or conversion % conversion_unit != 0:
            raise ValueError("勤務日数換算値が範囲外または最小単位の倍数ではありません。")
        _validate_candidate_shift_hours(row)
        _validate_candidate_shift_breaks(connection, shift_type_id, row)


def _validate_candidate_shift_hours(row: tuple[object, ...]) -> None:
    has_hours, start_time, end_time, ends_next_day, credited_start, credited_next = row[1:7]
    next_credit = _validate_hours(credited_next, "翌日分の計上時間")
    if next_credit > 24:
        raise ValueError("翌日分の計上時間が 24 時間を超えています。")
    if has_hours == 0:
        if start_time is not None or end_time is not None or ends_next_day != 0 or next_credit != 0:
            raise ValueError("拘束時間なしの勤務種類に時刻・翌日分があります。")
        if credited_start is not None and _validate_hours(credited_start, "計上時間") > 24:
            raise ValueError("計上時間が 24 時間を超えています。")
        return
    if (start_time is None) != (end_time is None):
        raise ValueError("勤務種類の開始・終了時刻が不完全です。")
    if start_time is None:
        if credited_start is not None or ends_next_day != 0 or next_credit != 0:
            raise ValueError("時刻未設定の勤務種類に計上時間が設定されています。")
        return
    start = _validate_candidate_time(start_time, "勤務開始時刻")
    end = _validate_candidate_time(end_time, "勤務終了時刻")
    duration = end + (1440 if ends_next_day == 1 else 0) - start
    if not 1 <= duration <= 1440:
        raise ValueError("勤務拘束時間が 1 分以上 24 時間以下ではありません。")
    start_credit = _validate_hours(credited_start, "開始日分の計上時間")
    if start_credit > 24:
        raise ValueError("開始日分の計上時間が 24 時間を超えています。")
    if ends_next_day == 1:
        if start_credit + next_credit > 24:
            raise ValueError("日付またぎ勤務の計上時間の合計が 24 時間を超えています。")
    elif next_credit != 0:
        raise ValueError("日付またぎでない勤務の翌日分が 0 ではありません。")


def _validate_candidate_shift_breaks(
    connection: sqlite3.Connection,
    shift_type_id: str,
    shift_type: tuple[object, ...],
) -> None:
    rows = tuple(
        connection.execute(
            """
            SELECT shift_type_break_id, break_type, start_time, start_next_day,
                   end_time, end_next_day, counts_for_staffing, display_order
            FROM shift_type_breaks WHERE shift_type_id = ?
            ORDER BY start_next_day, start_time
            """,
            (shift_type_id,),
        )
    )
    if not rows:
        return
    if shift_type[1] != 1 or shift_type[2] is None or shift_type[3] is None:
        raise ValueError("勤務時刻が未設定の勤務種類に休憩・仮眠があります。")
    work_start = _validate_candidate_time(shift_type[2], "勤務開始時刻")
    work_end = _validate_candidate_time(shift_type[3], "勤務終了時刻") + (
        1440 if shift_type[4] == 1 else 0
    )
    intervals: list[tuple[int, int]] = []
    for item in rows:
        if not isinstance(item[0], str) or _UUID.fullmatch(item[0]) is None:
            raise ValueError("休憩・仮眠の UUID が不正です。")
        if item[1] not in {"break", "nap"} or item[6] not in {0, 1}:
            raise ValueError("休憩・仮眠の項目が不正です。")
        if type(item[7]) is not int or item[7] < 0:
            raise ValueError("休憩・仮眠の表示順が不正です。")
        start = _validate_candidate_time(item[2], "休憩・仮眠の開始時刻") + (
            1440 if item[3] == 1 else 0
        )
        end = _validate_candidate_time(item[4], "休憩・仮眠の終了時刻") + (
            1440 if item[5] == 1 else 0
        )
        if not work_start <= start < end <= work_end:
            raise ValueError("休憩・仮眠が勤務時間内にありません。")
        intervals.append((start, end))
    intervals.sort()
    if any(
        current[0] < previous[1]
        for previous, current in zip(intervals, intervals[1:], strict=False)
    ):
        raise ValueError("休憩・仮眠の時間帯が重複しています。")


def _validate_calendar_and_staffing_data(connection: sqlite3.Connection) -> None:
    day_types = {
        str(row[0]): row
        for row in connection.execute(
            "SELECT day_type_id, name, display_order, is_active FROM day_types"
        )
    }
    for day_type_id, name, display_order, is_active in day_types.values():
        if _UUID.fullmatch(day_type_id) is None:
            raise ValueError("日区分の UUID が不正です。")
        if not isinstance(name, str) or not name.strip() or name.strip() != name:
            raise ValueError("日区分の名称が不正です。")
        if type(display_order) is not int or display_order < 0 or is_active not in {0, 1}:
            raise ValueError("日区分の表示順または状態が不正です。")

    settings = connection.execute(
        "SELECT fiscal_year_start_month FROM shift_settings WHERE singleton = 1"
    ).fetchone()
    if settings is None:
        raise ValueError("シフト設定がありません。")
    start_month = int(settings[0])
    fiscal_years: dict[str, tuple[int, date, date]] = {}
    periods: list[tuple[date, date]] = []
    for (
        fiscal_year_id,
        identification_year,
        start_value,
        end_value,
        _created_at,
    ) in connection.execute(
        """
            SELECT fiscal_year_id, identification_year, start_date, end_date, created_at
            FROM fiscal_years
            """
    ):
        if not isinstance(fiscal_year_id, str) or _UUID.fullmatch(fiscal_year_id) is None:
            raise ValueError("年度カレンダーの UUID が不正です。")
        if type(identification_year) is not int or not 1 <= identification_year <= 9998:
            raise ValueError("年度カレンダーの識別年が不正です。")
        _validate_iso_date(start_value, "年度開始日")
        _validate_iso_date(end_value, "年度終了日")
        start = date.fromisoformat(start_value)
        end = date.fromisoformat(end_value)
        expected_start = date(identification_year, start_month, 1)
        next_start = date(identification_year + 1, start_month, 1)
        expected_end = date.fromordinal(next_start.toordinal() - 1)
        if start != expected_start or end != expected_end:
            raise ValueError("年度カレンダーの期間が年度開始月と一致しません。")
        if start > end:
            raise ValueError("年度カレンダーの期間が不正です。")
        periods.append((start, end))
        fiscal_years[fiscal_year_id] = (identification_year, start, end)
    periods.sort()
    if any(
        current[0] <= previous[1] for previous, current in zip(periods, periods[1:], strict=False)
    ):
        raise ValueError("年度カレンダーの期間が重複しています。")

    weekday_rules: dict[str, dict[tuple[str, int], str]] = {}
    for (fiscal_year_id,) in connection.execute("SELECT fiscal_year_id FROM fiscal_years"):
        rules = tuple(
            connection.execute(
                """
                SELECT rule_type, weekday, day_type_id FROM calendar_weekday_rules
                WHERE fiscal_year_id = ?
                """,
                (fiscal_year_id,),
            )
        )
        keys = {(row[0], row[1]) for row in rules}
        expected_keys = {("weekday", weekday) for weekday in range(7)} | {("holiday", -1)}
        if len(rules) != 8 or keys != expected_keys:
            raise ValueError("年度カレンダーの曜日規則が不足または重複しています。")
        mapping: dict[tuple[str, int], str] = {}
        for rule_type, weekday, day_type_id in rules:
            if day_type_id not in day_types:
                raise ValueError("曜日規則が存在しない日区分を参照しています。")
            mapping[(str(rule_type), int(weekday))] = str(day_type_id)
        weekday_rules[str(fiscal_year_id)] = mapping

    seen_dates: set[str] = set()
    days_by_year: dict[str, set[str]] = {item: set() for item in fiscal_years}
    for row in connection.execute(
        """
        SELECT calendar_day_id, fiscal_year_id, calendar_date, day_type_id, is_holiday,
               holiday_name, is_day_type_overridden
        FROM calendar_days
        """
    ):
        (
            calendar_day_id,
            fiscal_year_id,
            date_value,
            day_type_id,
            is_holiday,
            holiday_name,
            override,
        ) = row
        if not isinstance(calendar_day_id, str) or _UUID.fullmatch(calendar_day_id) is None:
            raise ValueError("カレンダー日付の UUID が不正です。")
        if fiscal_year_id not in fiscal_years or day_type_id not in day_types:
            raise ValueError("カレンダー日付が存在しない年度または日区分を参照しています。")
        _validate_iso_date(date_value, "カレンダー日付")
        day = date.fromisoformat(date_value)
        _, start, end = fiscal_years[str(fiscal_year_id)]
        if not start <= day <= end or date_value in seen_dates:
            raise ValueError("カレンダー日付が年度期間外または重複しています。")
        seen_dates.add(str(date_value))
        days_by_year[str(fiscal_year_id)].add(str(date_value))
        if is_holiday not in {0, 1} or override not in {0, 1}:
            raise ValueError("カレンダー日付の状態が不正です。")
        if (
            is_holiday == 1
            and (
                not isinstance(holiday_name, str)
                or not holiday_name.strip()
                or holiday_name.strip() != holiday_name
            )
        ) or (is_holiday == 0 and holiday_name is not None):
            raise ValueError("祝日名と祝日状態が一致しません。")
        rule = weekday_rules[str(fiscal_year_id)][
            ("holiday", -1) if is_holiday else ("weekday", day.weekday())
        ]
        if override == 0 and day_type_id != rule:
            raise ValueError("曜日規則と日区分の上書き状態が一致しません。")
    for fiscal_year_id, (_, start, end) in fiscal_years.items():
        expected_dates = {
            date.fromordinal(ordinal).isoformat()
            for ordinal in range(start.toordinal(), end.toordinal() + 1)
        }
        if days_by_year[fiscal_year_id] != expected_dates:
            raise ValueError("年度カレンダーが期間内の全日を網羅していません。")

    categories = {
        str(row[0]): str(row[1])
        for row in connection.execute(
            "SELECT employment_category_id, condition_type FROM employment_categories"
        )
    }
    for fiscal_year_id, month, category_id, days_off, hours in connection.execute(
        """
        SELECT fiscal_year_id, month, employment_category_id, prescribed_days_off,
               prescribed_work_hours FROM calendar_monthly_values
        """
    ):
        if fiscal_year_id not in fiscal_years or categories.get(category_id) != "regular":
            raise ValueError("月別値が存在しない年度または正社員型以外の雇用区分を参照しています。")
        if type(month) is not int or not 1 <= month <= 12 or type(days_off) is not int:
            raise ValueError("月別値の月または所定公休数が不正です。")
        _, start, end = fiscal_years[str(fiscal_year_id)]
        months = {start.month}
        current = start
        while current <= end:
            months.add(current.month)
            current = date(current.year + (current.month == 12), current.month % 12 + 1, 1)
        if month not in months or days_off < 0:
            raise ValueError("月別値の月または所定公休数が範囲外です。")
        _validate_hours(hours, "所定労働時間")

    _validate_staffing_data(connection, day_types)


def _validate_staffing_data(
    connection: sqlite3.Connection,
    day_types: dict[str, tuple[object, ...]],
) -> None:
    general_intervals: dict[str, set[int]] = {}
    for day_type_id, interval, minimum, maximum in connection.execute(
        """
        SELECT day_type_id, interval_index, minimum_staff, maximum_staff
        FROM staffing_requirements
        """
    ):
        if day_type_id not in day_types or type(interval) is not int or not 0 <= interval <= 47:
            raise ValueError("必要人員の区分または 30 分区間が不正です。")
        if type(minimum) is not int or not 0 <= minimum <= 99:
            raise ValueError("必要人員の最低人数は 0〜99 人にしてください。")
        if maximum is not None and (type(maximum) is not int or not minimum <= maximum <= 99):
            raise ValueError("必要人員の上限人数が最低人数以上、99 人以下ではありません。")
        general_intervals.setdefault(str(day_type_id), set()).add(interval)
    if any(intervals != set(range(48)) for intervals in general_intervals.values()):
        raise ValueError("基準必要人員は日区分ごとに 48 区間を指定してください。")

    attributes = {str(row[0]) for row in connection.execute("SELECT attribute_id FROM attributes")}
    attribute_intervals: dict[tuple[str, str], set[int]] = {}
    for day_type_id, attribute_id, interval, minimum in connection.execute(
        """
        SELECT day_type_id, attribute_id, interval_index, minimum_staff
        FROM staffing_attribute_requirements
        """
    ):
        if (
            day_type_id not in day_types
            or attribute_id not in attributes
            or type(interval) is not int
            or not 0 <= interval <= 47
            or type(minimum) is not int
            or not 0 <= minimum <= 99
        ):
            raise ValueError("属性別必要人員の区分・属性・区間または人数が不正です。")
        attribute_intervals.setdefault((str(day_type_id), str(attribute_id)), set()).add(interval)
    if any(intervals != set(range(48)) for intervals in attribute_intervals.values()):
        raise ValueError("属性別必要人員は日区分・属性ごとに 48 区間を指定してください。")

    date_override_ids: set[str] = set()
    for calendar_day_id, raw in connection.execute(
        "SELECT calendar_day_id, requirements_json FROM staffing_date_overrides"
    ):
        date_override_ids.add(str(calendar_day_id))
        try:
            values: object = json.loads(raw)
        except (json.JSONDecodeError, TypeError) as error:
            raise ValueError("日付別必要人員の JSON が不正です。") from error
        if not _is_object_list(values) or len(values) != 48:
            raise ValueError("日付別必要人員は 48 区間すべて指定してください。")
        for raw_item in values:
            if not _is_object_list(raw_item) or len(raw_item) != 2:
                raise ValueError("日付別必要人員の値または上限が不正です。")
            pair = raw_item
            if type(pair[0]) is not int or not 0 <= pair[0] <= 99:
                raise ValueError("日付別必要人員の値または上限が不正です。")
            if pair[1] is not None and (type(pair[1]) is not int or not pair[0] <= pair[1] <= 99):
                raise ValueError("日付別必要人員の値または上限が不正です。")
    for calendar_day_id, attribute_id, raw in connection.execute(
        """
        SELECT calendar_day_id, attribute_id, requirements_json
        FROM staffing_date_attribute_overrides
        """
    ):
        if calendar_day_id not in date_override_ids or attribute_id not in attributes:
            raise ValueError("日付別属性必要人員が存在しない上書きまたは属性を参照しています。")
        try:
            values: object = json.loads(raw)
        except (json.JSONDecodeError, TypeError) as error:
            raise ValueError("日付別属性必要人員の JSON が不正です。") from error
        if not _is_object_list(values) or len(values) != 48:
            raise ValueError("日付別属性必要人員は 0〜99 人の 48 区間で指定してください。")
        for value in values:
            if type(value) is not int or not 0 <= value <= 99:
                raise ValueError("日付別属性必要人員は 0〜99 人の 48 区間で指定してください。")


def _validate_support_slots(connection: sqlite3.Connection) -> None:
    attributes = {str(row[0]) for row in connection.execute("SELECT attribute_id FROM attributes")}
    for row in connection.execute(
        """
        SELECT support_slot_id, slot_date, start_time, end_time, staff_count,
               source_name, staff_name, notes, status, created_at, updated_at
        FROM support_slots
        """
    ):
        (
            slot_id,
            slot_date,
            start_time,
            end_time,
            staff_count,
            source_name,
            staff_name,
            notes,
            status,
            created_at,
            updated_at,
        ) = row
        if not isinstance(slot_id, str) or _UUID.fullmatch(slot_id) is None:
            raise ValueError("受入応援枠の UUID が不正です。")
        _validate_iso_date(slot_date, "受入応援枠の日付")
        start = _validate_candidate_time(start_time, "受入応援枠の開始時刻")
        end = (
            1440
            if end_time == "24:00"
            else _validate_candidate_time(end_time, "受入応援枠の終了時刻")
        )
        if start >= end or start % 30 or end % 30:
            raise ValueError("受入応援枠の時間帯は 30 分単位で開始 < 終了にしてください。")
        if type(staff_count) is not int or not 1 <= staff_count <= 99:
            raise ValueError("受入応援枠の人数は 1〜99 人にしてください。")
        if (
            not isinstance(source_name, str)
            or not source_name.strip()
            or source_name != source_name.strip()
        ):
            raise ValueError("受入応援枠の派遣元が不正です。")
        if staff_name is not None and not isinstance(staff_name, str):
            raise ValueError("受入応援枠の氏名が不正です。")
        if not isinstance(notes, str) or status not in {"unconfirmed", "confirmed", "cancelled"}:
            raise ValueError("受入応援枠の備考または状態が不正です。")
        for timestamp in (created_at, updated_at):
            if not isinstance(timestamp, str):
                raise ValueError("受入応援枠の記録時刻が不正です。")
            try:
                parsed = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
            except ValueError as error:
                raise ValueError("受入応援枠の記録時刻が不正です。") from error
            if parsed.tzinfo is None or parsed.utcoffset() != UTC.utcoffset(parsed):
                raise ValueError("受入応援枠の記録時刻は UTC にしてください。")
    for slot_id, attribute_id in connection.execute(
        "SELECT support_slot_id, attribute_id FROM support_slot_attributes"
    ):
        if (
            not isinstance(slot_id, str)
            or _UUID.fullmatch(slot_id) is None
            or not isinstance(attribute_id, str)
            or _UUID.fullmatch(attribute_id) is None
            or attribute_id not in attributes
        ):
            raise ValueError("受入応援枠が不正な属性を参照しています。")


def _validate_constraint_data(connection: sqlite3.Connection) -> None:
    categories = {
        str(row[0])
        for row in connection.execute("SELECT employment_category_id FROM employment_categories")
    }
    has_regular_category = connection.execute(
        "SELECT EXISTS(SELECT 1 FROM employment_categories WHERE condition_type = 'regular')"
    ).fetchone() == (1,)
    targets = {
        str(row[0]) for row in connection.execute("SELECT shift_target_id FROM shift_targets")
    }
    attribute_types = {
        str(attribute_id): str(attribute_type)
        for attribute_id, attribute_type in connection.execute(
            "SELECT attribute_id, attribute_type FROM attributes"
        )
    }
    shift_types = {
        str(row[0]) for row in connection.execute("SELECT shift_type_id FROM shift_types")
    }
    rules: dict[str, tuple[object, ...]] = {}
    for row in connection.execute(
        """
        SELECT constraint_rule_id, rule_type, target_scope, target_id, strength, priority,
               is_active, display_order, argument_integer, argument_decimal
        FROM constraint_rules
        """
    ):
        identifier = row[0]
        if not isinstance(identifier, str) or _UUID.fullmatch(identifier) is None:
            raise ValueError("制約ルールの UUID が不正です。")
        rules[identifier] = row

    shift_refs: dict[str, dict[str, list[str]]] = {}
    for rule_id, shift_type_id, role in connection.execute(
        """
        SELECT constraint_rule_id, shift_type_id, role FROM constraint_rule_shift_types
        """
    ):
        if rule_id not in rules or shift_type_id not in shift_types or not isinstance(role, str):
            raise ValueError("制約ルールが不正な勤務種類参照を持っています。")
        if _UUID.fullmatch(shift_type_id) is None:
            raise ValueError("制約ルールの勤務種類 UUID が不正です。")
        shift_refs.setdefault(str(rule_id), {}).setdefault(role, []).append(str(shift_type_id))

    attribute_refs: dict[str, dict[str, list[str]]] = {}
    for rule_id, attribute_id, role in connection.execute(
        """
        SELECT constraint_rule_id, attribute_id, role FROM constraint_rule_attributes
        """
    ):
        if rule_id not in rules or attribute_id not in attribute_types or not isinstance(role, str):
            raise ValueError("制約ルールが不正な属性参照を持っています。")
        if _UUID.fullmatch(attribute_id) is None:
            raise ValueError("制約ルールの属性 UUID が不正です。")
        attribute_refs.setdefault(str(rule_id), {}).setdefault(role, []).append(str(attribute_id))

    for identifier, row in rules.items():
        (
            _,
            rule_type,
            target_scope,
            target_id,
            strength,
            priority,
            is_active,
            display_order,
            argument_integer,
            argument_decimal,
        ) = row
        if rule_type not in {
            "max_consecutive_days",
            "sequence",
            "sequence_forbidden",
            "max_consecutive_shift_type",
            "qualification",
            "combination_exclude",
            "combination_include",
            "work_hours_balance",
            "preference_fulfillment_balance",
            "preference",
        }:
            raise ValueError("制約ルールの種類が不正です。")
        if target_scope not in {"all", "employment_category", "attribute", "individual"}:
            raise ValueError("制約ルールの対象が不正です。")
        legacy_nullable_target = (
            target_scope == "employment_category"
            and target_id is None
            and rule_type in {"work_hours_balance", "preference_fulfillment_balance"}
            and strength == "preferred"
            and has_regular_category
        )
        if (
            target_scope == "all"
            and target_id is not None
            or target_scope == "employment_category"
            and target_id not in categories
            and not legacy_nullable_target
            or target_scope == "attribute"
            and target_id not in attribute_types
            or target_scope == "individual"
            and target_id not in targets
        ):
            raise ValueError("制約ルールが存在しない対象を参照しています。")
        if target_id is not None and (
            not isinstance(target_id, str) or _UUID.fullmatch(target_id) is None
        ):
            raise ValueError("制約ルールの対象 UUID が不正です。")
        if strength == "required":
            valid_strength = priority is None
        else:
            valid_strength = (
                strength == "preferred" and type(priority) is int and 1 <= priority <= 3
            )
        if (
            not valid_strength
            or type(is_active) is not int
            or is_active not in {0, 1}
            or type(display_order) is not int
            or display_order < 0
            or argument_decimal is not None
        ):
            raise ValueError("制約ルールの状態・優先度・引数が不正です。")

        shifts = shift_refs.get(identifier, {})
        attrs = attribute_refs.get(identifier, {})
        if rule_type == "max_consecutive_days":
            _validate_rule_integer(argument_integer)
            _require_candidate_refs(shifts, attrs)
        elif rule_type in {"sequence", "sequence_forbidden"}:
            step_roles = {
                int(role.removeprefix("step_")): identifiers
                for role, identifiers in shifts.items()
                if role.startswith("step_") and role.removeprefix("step_").isdigit()
            }
            valid_steps = (
                2 <= len(step_roles) <= 31
                and set(step_roles) == set(range(len(step_roles)))
                and all(step_roles.values())
                and (len(shifts) == len(step_roles))
            )
            valid_legacy = (
                set(shifts) == {"previous", "following"}
                and len(shifts["previous"]) == 1
                and bool(shifts["following"])
            )
            if not (valid_steps or valid_legacy) or attrs or argument_integer is not None:
                raise ValueError("制約ルールの勤務種類参照 (続き) が不正です。")
        elif rule_type == "max_consecutive_shift_type":
            _validate_rule_integer(argument_integer)
            if set(shifts) != {"shift_type"} or len(shifts["shift_type"]) != 1 or attrs:
                raise ValueError("制約ルールの勤務種類参照が不正です。")
        elif rule_type == "qualification":
            _require_candidate_roles(shifts, {"shift_type": 1})
            _require_candidate_roles(attrs, {"attribute": 1})
            if (
                argument_integer is not None
                or attribute_types[attrs["attribute"][0]] != "qualification"
            ):
                raise ValueError("資格要件の引数が不正です。")
        elif rule_type == "combination_exclude":
            _validate_rule_integer(argument_integer)
            if set(attrs) != {"member"} or not attrs["member"] or shifts:
                raise ValueError("制約ルールの同席禁止参照が不正です。")
        elif rule_type == "combination_include":
            if (
                shifts
                or set(attrs) != {"source", "required"}
                or len(attrs["source"]) != 1
                or len(attrs["required"]) != 1
                or attrs["source"][0] == attrs["required"][0]
                or argument_integer is not None
            ):
                raise ValueError("制約ルールの同席必須参照が不正です。")
        elif shifts or attrs or argument_integer is not None:
            raise ValueError("制約ルールに不要な参照または引数があります。")


def _require_candidate_refs(
    shifts: dict[str, list[str]],
    attrs: dict[str, list[str]],
) -> None:
    if shifts or attrs:
        raise ValueError("制約ルールに不要な勤務種類または属性参照があります。")


def _require_candidate_roles(
    refs: dict[str, list[str]],
    expected: dict[str, int],
) -> None:
    if set(refs) != set(expected) or any(
        len(refs[role]) != count for role, count in expected.items()
    ):
        raise ValueError("制約ルールの勤務種類参照または属性参照の数・役割が不正です。")


def _validate_rule_integer(value: object) -> None:
    if type(value) is not int or not 1 <= value <= 99:
        raise ValueError("制約ルールの日数・人数は 1〜99 の整数にしてください。")


def _validate_warning_rules(connection: sqlite3.Connection) -> None:
    expected = {
        "variable_working_hours_total",
        "weekly_legal_holiday",
        "part_weekly_hours",
    }
    rows = {
        str(rule_type): (is_active, threshold)
        for rule_type, is_active, threshold in connection.execute(
            """
            SELECT rule_type, is_active, threshold_decimal FROM labor_law_warning_rules
            """
        )
    }
    if set(rows) != expected:
        raise ValueError("初期労働基準法警告が不正です。")
    for rule_type, (is_active, threshold) in rows.items():
        if type(is_active) is not int or is_active not in {0, 1}:
            raise ValueError("労働基準法警告の有効状態が不正です。")
        if rule_type == "weekly_legal_holiday":
            if threshold is not None:
                raise ValueError("週の法定休日警告の基準値が不正です。")
            continue
        hours = _validate_hours(threshold, "労働基準法警告の基準値")
        if hours <= 0 or hours > 168:
            raise ValueError("労働基準法警告の基準値が範囲外です。")


def _is_object_list(value: object) -> TypeGuard[list[object]]:
    return isinstance(value, list)


def _validate_candidate_time(value: object, label: str) -> int:
    pattern = r"(?:[01][0-9]|2[0-3]):[0-5][0-9]"
    if not isinstance(value, str) or re.fullmatch(pattern, value) is None:
        raise ValueError(f"{label}が HH:MM 形式ではありません。")
    hours, minutes = value.split(":")
    return int(hours) * 60 + int(minutes)


def _validate_plain_decimal(value: object, label: str) -> Decimal:
    if not isinstance(value, str) or _PLAIN_DECIMAL.fullmatch(value) is None:
        raise ValueError(f"{label}が通常の十進数表記ではありません。")
    number = Decimal(value)
    if not number.is_finite() or number < 0:
        raise ValueError(f"{label}が不正です。")
    return number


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


def _validate_candidate_base(
    connection: sqlite3.Connection, expected_version: int | None = None
) -> None:
    version = connection.execute("PRAGMA user_version").fetchone()
    if version is None or type(version[0]) is not int:
        raise ValueError(f"シフト DB のスキーマ版が不正です: {version}")
    if expected_version is not None and version[0] != expected_version:
        raise ValueError(
            f"シフト DB のスキーマ版が一致しません: "
            f"expected={expected_version}, actual={version[0]}"
        )
    validate_schema_version(connection, version[0])
    foreign_key_error = connection.execute("PRAGMA foreign_key_check").fetchone()
    if foreign_key_error is not None:
        raise ValueError(f"シフト DB の外部キー参照が不正です: {foreign_key_error}")
    _validate_seeded_data(connection, version[0])
    if version[0] >= 3:
        _validate_months(connection, version[0])
    if version[0] >= 4:
        _validate_generation_data(connection, version[0])
    if version[0] >= 6:
        _validate_confirmations(connection)


def _validate_generation_data(
    connection: sqlite3.Connection, version: int = SCHEMA_VERSION
) -> None:
    for is_default, auto_assignable in connection.execute(
        "SELECT is_default_holiday, auto_assignable FROM shift_types"
    ):
        if (
            type(is_default) is not int
            or is_default not in {0, 1}
            or type(auto_assignable) is not int
            or auto_assignable not in {0, 1}
            or is_default == 1
            and auto_assignable != 1
        ):
            raise ValueError("勤務種類の自動生成割当設定が不正です。")
    stored_weights = connection.execute(
        "SELECT objective_term, weight FROM shift_objective_weights ORDER BY objective_term"
    ).fetchall()
    weights = {str(term): weight for term, weight in stored_weights}
    if (
        len(weights) != len(_OBJECTIVE_TERMS)
        or set(weights) != set(_OBJECTIVE_TERMS)
        or any(type(weight) is not int or weight <= 0 for weight in weights.values())
        or sum(
            _OBJECTIVE_QUANTITY_UPPER_BOUNDS[index] * weights[term]
            for index, term in enumerate(_OBJECTIVE_TERMS)
        )
        >= 1 << 62
    ):
        raise ValueError("ソルバー設定の評価項目または重みが不正です。")

    month_rows = {
        str(row[0]): (str(row[1]), str(row[2]), parse_month_snapshot(str(row[3])))
        for row in connection.execute(
            "SELECT shift_month_id, target_month, snapshot_sha256, snapshot_json FROM shift_months"
        )
    }
    snapshot_column = "snapshot_json" if version >= 5 else "NULL"
    for row in connection.execute(
        f"""
        SELECT generation_run_id, shift_month_id, started_at, finished_at, input_sha256,
               input_format_version, snapshot_sha256, start_date, minimize_changes,
               time_limit_seconds, configured_worker_count, worker_count, random_seed,
               objective_weights_json, status, stop_reason, objective_value,
               objective_breakdown_json, assignments_json, build_ms, solve_ms, changed_cells,
               previous_month_confirmed, evaluator_mismatch, infeasibility_candidates_json,
               adoption_status, adoption_decided_at, {snapshot_column}
        FROM shift_generation_runs
        """
    ):
        (
            run_id,
            month_id,
            started_at,
            finished_at,
            input_hash,
            format_version,
            snapshot_hash,
            start_date,
            minimize_changes,
            time_limit,
            configured_workers,
            workers,
            random_seed,
            weights_json,
            status,
            stop_reason,
            objective_value,
            breakdown_json,
            assignments_json,
            build_ms,
            solve_ms,
            changed_cells,
            previous_confirmed,
            evaluator_mismatch,
            candidates_json,
            adoption_status,
            adoption_at,
            historical_snapshot_json,
        ) = row
        if not isinstance(run_id, str) or _UUID.fullmatch(run_id) is None:
            raise ValueError("生成履歴の UUID が不正です。")
        month_data = month_rows.get(str(month_id))
        if month_data is None:
            raise ValueError("生成履歴が存在しない月を参照しています。")
        target_month, expected_snapshot_hash, current_snapshot = month_data
        if (
            not isinstance(started_at, str)
            or not isinstance(input_hash, str)
            or re.fullmatch(r"[0-9a-f]{64}", input_hash) is None
            or format_version != 1
            or not isinstance(snapshot_hash, str)
            or re.fullmatch(r"[0-9a-f]{64}", snapshot_hash) is None
            or type(minimize_changes) is not int
            or minimize_changes not in {0, 1}
            or type(time_limit) is not int
            or time_limit < 1
            or type(configured_workers) is not int
            or configured_workers < 1
            or type(workers) is not int
            or not 1 <= workers <= configured_workers
            or type(random_seed) is not int
            or random_seed < 0
            or type(previous_confirmed) is not int
            or previous_confirmed not in {0, 1}
        ):
            raise ValueError("生成履歴の入力またはパラメータが不正です。")
        snapshot: MonthSnapshot | None = None
        if historical_snapshot_json is not None:
            if (
                not isinstance(historical_snapshot_json, str)
                or hashlib.sha256(historical_snapshot_json.encode("utf-8")).hexdigest()
                != snapshot_hash
            ):
                raise ValueError("生成履歴の写しの SHA-256 が不正です。")
            snapshot = parse_month_snapshot(historical_snapshot_json)
            if (
                snapshot.target_month != target_month
                or snapshot_json(snapshot) != historical_snapshot_json
                or not snapshot.targets
            ):
                raise ValueError("生成履歴の写しが不正です。")
        elif snapshot_hash == expected_snapshot_hash:
            snapshot = current_snapshot
        _validate_utc_timestamp(started_at, "生成開始時刻")
        if not isinstance(start_date, str):
            raise ValueError("生成履歴の対象開始日が不正です。")
        _validate_iso_date(start_date, "生成履歴の対象開始日")
        if not target_month <= start_date[:7] <= target_month:
            raise ValueError("生成履歴の対象開始日が月と一致しません。")

        params = _parse_normalized_json(weights_json, "生成履歴の重み設定")
        parsed_weights = _validate_weight_json(params)
        status_value = status if isinstance(status, str) else ""
        if status_value == "running":
            if (
                any(
                    value is not None
                    for value in (
                        finished_at,
                        stop_reason,
                        objective_value,
                        breakdown_json,
                        assignments_json,
                        build_ms,
                        solve_ms,
                        changed_cells,
                        evaluator_mismatch,
                        candidates_json,
                        adoption_at,
                    )
                )
                or adoption_status != "pending"
            ):
                raise ValueError("実行中の生成履歴の状態が不正です。")
            continue

        if status_value in {"optimal", "feasible"}:
            if (
                finished_at is None
                or stop_reason not in {"completed", "time_limit", "user_stop"}
                or type(objective_value) is not int
                or objective_value < 0
                or any(
                    type(value) is not int or value < 0
                    for value in (build_ms, solve_ms, changed_cells)
                )
                or type(evaluator_mismatch) is not int
                or evaluator_mismatch not in {0, 1}
                or adoption_status not in {"pending", "adopted", "discarded"}
                or (adoption_status == "pending") != (adoption_at is None)
            ):
                raise ValueError("完了した生成履歴の状態が不正です。")
            _validate_utc_timestamp(str(finished_at), "生成終了時刻")
            breakdown = _parse_normalized_json(breakdown_json, "生成評価内訳")
            quantities = _validate_objective_breakdown(breakdown)
            if (
                sum(quantities[term] * parsed_weights[term] for term in _OBJECTIVE_TERMS)
                != objective_value
            ):
                raise ValueError("生成履歴の評価値と内訳が一致しません。")
            assignments = _parse_normalized_json(assignments_json, "生成割当結果")
            _validate_generation_assignments(assignments, snapshot)
            if candidates_json is not None:
                _validate_infeasibility_candidates(
                    _parse_normalized_json(candidates_json, "生成矛盾候補"), snapshot
                )
            if adoption_at is not None:
                _validate_utc_timestamp(str(adoption_at), "採否の決定時刻")
            continue

        if status_value in {"infeasible", "unknown"}:
            if (
                finished_at is None
                or stop_reason not in {"completed", "time_limit", "user_stop"}
                or objective_value is not None
                or breakdown_json is not None
                or assignments_json is not None
                or type(build_ms) is not int
                or build_ms < 0
                or type(solve_ms) is not int
                or solve_ms < 0
                or changed_cells is not None
                or evaluator_mismatch is not None
                or adoption_status != "no_solution"
                or adoption_at is not None
                or (status_value == "unknown" and candidates_json is not None)
            ):
                raise ValueError("解なしの生成履歴の状態が不正です。")
            _validate_utc_timestamp(str(finished_at), "生成終了時刻")
            if candidates_json is not None:
                _validate_infeasibility_candidates(
                    _parse_normalized_json(candidates_json, "生成矛盾候補"), snapshot
                )
            continue

        if status_value == "error":
            if (
                finished_at is None
                or stop_reason not in {None, "completed", "user_stop"}
                or objective_value is not None
                or breakdown_json is not None
                or assignments_json is not None
                or any(
                    value is not None and (type(value) is not int or value < 0)
                    for value in (build_ms, solve_ms)
                )
                or changed_cells is not None
                or evaluator_mismatch is not None
                or candidates_json is not None
                or adoption_status != "no_solution"
                or adoption_at is not None
            ):
                raise ValueError("異常終了した生成履歴の状態が不正です。")
            _validate_utc_timestamp(str(finished_at), "生成終了時刻")
            continue
        raise ValueError("生成履歴の状態が不正です。")


def _validate_weight_json(value: object) -> dict[str, int]:
    if not isinstance(value, list):
        raise ValueError("生成履歴の重み JSON が不正です。")
    weights: dict[str, int] = {}
    for raw_item in cast(list[object], value):
        if not isinstance(raw_item, list):
            raise ValueError("生成履歴の重み JSON が不正です。")
        item = cast(list[object], raw_item)
        if (
            len(item) != 2
            or not isinstance(item[0], str)
            or type(item[1]) is not int
            or item[1] <= 0
            or item[0] in weights
        ):
            raise ValueError("生成履歴の重み JSON が不正です。")
        weights[item[0]] = item[1]
    if set(weights) != set(_OBJECTIVE_TERMS):
        raise ValueError("生成履歴の重み項目が不足しています。")
    if (
        sum(
            _OBJECTIVE_QUANTITY_UPPER_BOUNDS[index] * weights[term]
            for index, term in enumerate(_OBJECTIVE_TERMS)
        )
        >= 1 << 62
    ):
        raise ValueError("生成履歴の評価値上界が 2^62 以上です。")
    return weights


def _validate_objective_breakdown(value: object) -> dict[str, int]:
    if not isinstance(value, list):
        raise ValueError("生成評価内訳の JSON が不正です。")
    quantities: dict[str, int] = {}
    for raw_item in cast(list[object], value):
        if not isinstance(raw_item, list):
            raise ValueError("生成評価内訳の JSON が不正です。")
        item = cast(list[object], raw_item)
        if (
            len(item) != 2
            or not isinstance(item[0], str)
            or item[0] not in _OBJECTIVE_TERMS
            or type(item[1]) is not int
            or item[1] < 0
            or item[0] in quantities
        ):
            raise ValueError("生成評価内訳の JSON が不正です。")
        quantities[item[0]] = item[1]
    if set(quantities) != set(_OBJECTIVE_TERMS):
        raise ValueError("生成評価内訳の項目が不足しています。")
    return quantities


def _validate_generation_assignments(value: object, snapshot: MonthSnapshot | None) -> None:
    if not isinstance(value, list):
        raise ValueError("生成割当結果の JSON が不正です。")
    target_ids = None if snapshot is None else {item.shift_target_id for item in snapshot.targets}
    shift_ids = None if snapshot is None else {item.shift_type_id for item in snapshot.shift_types}
    for raw_item in cast(list[object], value):
        if not isinstance(raw_item, list):
            raise ValueError("生成割当結果の内容が不正です。")
        item = cast(list[object], raw_item)
        if (
            len(item) != 5
            or not isinstance(item[0], str)
            or _UUID.fullmatch(item[0]) is None
            or target_ids is not None
            and item[0] not in target_ids
            or not isinstance(item[1], str)
            or not isinstance(item[2], str)
            or _UUID.fullmatch(item[2]) is None
            or shift_ids is not None
            and item[2] not in shift_ids
            or type(item[3]) is not bool
            or type(item[4]) is not bool
        ):
            raise ValueError("生成割当結果の内容が不正です。")
        _validate_iso_date(item[1], "生成割当日")


def _validate_infeasibility_candidates(value: object, snapshot: MonthSnapshot | None) -> None:
    if not isinstance(value, list):
        raise ValueError("生成矛盾候補の JSON が不正です。")
    targets = None if snapshot is None else {item.shift_target_id for item in snapshot.targets}
    scopes = {"rule_target_date", "rule_target", "rule_date", "target_date"}
    for raw_item in cast(list[object], value):
        if not isinstance(raw_item, list):
            raise ValueError("生成矛盾候補の内容が不正です。")
        item = cast(list[object], raw_item)
        if (
            len(item) != 5
            or not isinstance(item[0], str)
            or not item[0]
            or item[1] is not None
            and not isinstance(item[1], str)
            or not isinstance(item[2], str)
            or item[2] not in scopes
            or item[3] is not None
            and (
                not isinstance(item[3], str)
                or _UUID.fullmatch(item[3]) is None
                or targets is not None
                and item[3] not in targets
            )
            or item[4] is not None
            and not isinstance(item[4], str)
        ):
            raise ValueError("生成矛盾候補の内容が不正です。")
        if item[4] is not None:
            _validate_iso_date(item[4], "矛盾候補の日付")
        scope_fields = {
            "rule_target_date": (item[1] is not None, item[3] is not None, item[4] is not None),
            "rule_target": (item[1] is not None, item[3] is not None, item[4] is None),
            "rule_date": (item[1] is not None, item[3] is None, item[4] is not None),
            "target_date": (item[1] is None, item[3] is not None, item[4] is not None),
        }
        if not all(scope_fields[str(item[2])]):
            raise ValueError("生成矛盾候補の表示単位が不正です。")


def _parse_normalized_json(value: object, label: str) -> object:
    if not isinstance(value, str):
        raise ValueError(f"{label}の JSON がありません。")

    def reject_duplicates(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, item in pairs:
            if key in result:
                raise ValueError(f"{label}の JSON に重複したキーがあります。")
            result[key] = item
        return result

    try:
        parsed: object = json.loads(value, object_pairs_hook=reject_duplicates)
    except (json.JSONDecodeError, RecursionError) as error:
        raise ValueError(f"{label}の JSON が不正です。") from error
    if json.dumps(parsed, ensure_ascii=False, sort_keys=True, separators=(",", ":")) != value:
        raise ValueError(f"{label}の JSON が正規化されていません。")
    return parsed


def _validate_utc_timestamp(value: str, label: str) -> None:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise ValueError(f"{label}が不正です。") from error
    if parsed.tzinfo is None or parsed.utcoffset() != UTC.utcoffset(parsed):
        raise ValueError(f"{label}は UTC にしてください。")


def _validate_months(connection: sqlite3.Connection, version: int = SCHEMA_VERSION) -> None:
    targets_by_month: dict[str, set[tuple[str, str, str, int]]] = {}
    target_rows_by_month: dict[str, dict[str, str]] = {}
    for row in connection.execute(
        """
        SELECT shift_month_target_id, shift_month_id, shift_target_id, staff_id,
               staff_name_snapshot, display_order
        FROM shift_month_targets
        """
    ):
        target_row_id, month_id, target_id, staff_id, staff_name, display_order = row
        if (
            not isinstance(target_row_id, str)
            or _UUID.fullmatch(target_row_id) is None
            or not isinstance(month_id, str)
            or _UUID.fullmatch(month_id) is None
            or not isinstance(target_id, str)
            or _UUID.fullmatch(target_id) is None
            or not isinstance(staff_id, str)
            or _UUID.fullmatch(staff_id) is None
            or not isinstance(staff_name, str)
            or not staff_name.strip()
            or type(display_order) is not int
            or display_order < 0
        ):
            raise ValueError("月の対象者の識別子または表示情報が不正です。")
        targets_by_month.setdefault(month_id, set()).add(
            (target_id, staff_id, staff_name, display_order)
        )
        target_rows_by_month.setdefault(month_id, {})[target_row_id] = target_id

    month_ids: set[str] = set()
    revision_started_column = "revision_started_at" if version >= 6 else "NULL"
    for row in connection.execute(
        f"""
        SELECT shift_month_id, target_month, status, snapshot_json,
               snapshot_format_version, snapshot_sha256, drafting_started_at,
               {revision_started_column}
        FROM shift_months
        """
    ):
        (
            month_id,
            target_month,
            status,
            raw_snapshot,
            format_version,
            expected_hash,
            drafting_started_at,
            revision_started_at,
        ) = row
        if (
            not isinstance(month_id, str)
            or _UUID.fullmatch(month_id) is None
            or month_id in month_ids
        ):
            raise ValueError("月の UUID が不正または重複しています。")
        month_ids.add(month_id)
        if (
            not isinstance(target_month, str)
            or re.fullmatch(r"[0-9]{4}-(?:0[1-9]|1[0-2])", target_month) is None
        ):
            raise ValueError("対象月の形式が不正です。")
        try:
            year, month = (int(value) for value in target_month.split("-"))
            date(year, month, 1)
        except ValueError as error:
            raise ValueError("対象月が実在する年月ではありません。") from error
        statuses = (
            {"preparing", "drafting", "confirmed", "revising"}
            if version >= 6
            else {"preparing", "drafting"}
        )
        if status not in statuses:
            raise ValueError("月の状態が不正です。")
        if (status == "preparing") != (drafting_started_at is None):
            raise ValueError("月の作成開始時刻と状態が一致しません。")
        if version >= 6 and (status == "revising") != (revision_started_at is not None):
            raise ValueError("月の変更編集開始時刻と状態が一致しません。")
        if drafting_started_at is not None:
            _validate_utc_timestamp(drafting_started_at, "月の作成開始時刻")
        if revision_started_at is not None:
            _validate_utc_timestamp(revision_started_at, "月の変更編集開始時刻")
        if (
            not isinstance(raw_snapshot, str)
            or type(format_version) is not int
            or format_version not in ({1, 2, 3} if version >= 7 else {1, 2})
            or not isinstance(expected_hash, str)
            or re.fullmatch(r"[0-9a-f]{64}", expected_hash) is None
            or hashlib.sha256(raw_snapshot.encode("utf-8")).hexdigest() != expected_hash
        ):
            raise ValueError("月の写しの形式版または SHA-256 が不正です。")
        snapshot = parse_month_snapshot(raw_snapshot)
        if (
            snapshot.format_version != format_version
            or snapshot.target_month != target_month
            or snapshot_json(snapshot) != raw_snapshot
            or not snapshot.targets
        ):
            raise ValueError("月と正規化された写しが一致しません。")
        snapshot_targets = {
            (
                target.shift_target_id,
                target.staff_id,
                target.staff_name_snapshot,
                target.display_order,
            )
            for target in snapshot.targets
        }
        if targets_by_month.pop(month_id, set()) != snapshot_targets:
            raise ValueError("月の対象者と写しが一致しません。")
        month_target_rows = target_rows_by_month.pop(month_id, {})
        _validate_month_requests(
            connection,
            month_id,
            target_month,
            snapshot,
            month_target_rows,
        )
        _validate_month_assignments(
            connection,
            month_id,
            target_month,
            status,
            snapshot,
            month_target_rows,
        )
    if targets_by_month:
        raise ValueError("月の対象者が存在しない月を参照しています。")
    if target_rows_by_month:
        raise ValueError("月の対象者が存在しない月を参照しています。")


def _validate_confirmations(connection: sqlite3.Connection) -> None:
    months = {
        str(month_id): (str(target_month), str(status), str(snapshot_hash), str(snapshot))
        for month_id, target_month, status, snapshot_hash, snapshot in connection.execute(
            """
            SELECT shift_month_id, target_month, status, snapshot_sha256, snapshot_json
            FROM shift_months
            """
        )
    }
    versions_by_month: dict[str, list[int]] = {}
    version_set: set[tuple[str, int]] = set()
    for row in connection.execute(
        """
        SELECT shift_month_id, version, confirmed_at, confirmed_by_staff_id,
               confirmed_by_name_snapshot, change_reason, required_violation_reason,
               unconfirmed_support_reason, snapshot_sha256, content_sha256,
               evaluation_json, required_violation_count, warning_count,
               shortage_interval_count, previous_month_id, previous_version,
               next_month_id, next_version
        FROM shift_month_versions
        ORDER BY shift_month_id, version
        """
    ):
        (
            month_id,
            version,
            confirmed_at,
            operator_id,
            operator_name,
            change_reason,
            required_reason,
            unconfirmed_reason,
            snapshot_hash,
            content_hash,
            raw_evaluation,
            required_count,
            warning_count,
            shortage_count,
            previous_id,
            previous_version,
            next_id,
            next_version,
        ) = row
        key = (str(month_id), int(version))
        month = months.get(key[0])
        if (
            month is None
            or type(version) is not int
            or version < 1
            or key in version_set
            or not isinstance(operator_id, str)
            or _UUID.fullmatch(operator_id) is None
            or not isinstance(operator_name, str)
            or not operator_name.strip()
            or not isinstance(snapshot_hash, str)
            or snapshot_hash != month[2]
            or not isinstance(content_hash, str)
            or re.fullmatch(r"[0-9a-f]{64}", content_hash) is None
            or type(required_count) is not int
            or type(warning_count) is not int
            or type(shortage_count) is not int
            or min(required_count, warning_count, shortage_count) < 0
        ):
            raise ValueError("確定版の識別子・写し・件数が不正です。")
        _validate_utc_timestamp(confirmed_at, "確定日時")
        if version == 1:
            if change_reason is not None:
                raise ValueError("版 1 に変更理由は設定できません。")
        elif not _valid_optional_reason(change_reason):
            raise ValueError("版 2 以降の変更理由が不正です。")

        evaluation_value = _parse_normalized_json(raw_evaluation, "確定版の評価結果")
        if not isinstance(evaluation_value, dict):
            raise ValueError("確定版の評価結果の形式が不正です。")
        evaluation = cast(dict[str, object], evaluation_value)
        if set(evaluation) != {
            "format_version",
            "issues",
            "staffing",
            "individuals",
            "balances",
        }:
            raise ValueError("確定版の評価結果の形式が不正です。")
        issue_groups = evaluation["issues"]
        if not isinstance(issue_groups, dict):
            raise ValueError("確定版の評価区分が不正です。")
        parsed_issue_groups = cast(dict[str, object], issue_groups)
        if (
            evaluation["format_version"] != 1
            or set(parsed_issue_groups) != {"required", "preferred", "warning"}
            or any(
                not isinstance(parsed_issue_groups[key], list)
                for key in ("required", "preferred", "warning")
            )
            or not isinstance(evaluation["staffing"], list)
            or not isinstance(evaluation["individuals"], list)
            or not isinstance(evaluation["balances"], list)
            or len(cast(list[object], parsed_issue_groups["required"])) != required_count
            or len(cast(list[object], parsed_issue_groups["warning"])) != warning_count
        ):
            raise ValueError("確定版の評価結果と件数が一致しません。")
        if (required_count > 0 and not _valid_optional_reason(required_reason)) or (
            required_count == 0 and required_reason is not None
        ):
            raise ValueError("必須条件違反の件数と理由が一致しません。")
        support_unconfirmed = connection.execute(
            """
            SELECT EXISTS(
                SELECT 1 FROM shift_version_support_slots
                WHERE shift_month_id = ? AND version = ? AND status = 'unconfirmed'
            )
            """,
            key,
        ).fetchone()
        has_unconfirmed_support = support_unconfirmed == (1,)
        if (
            support_unconfirmed not in {(0,), (1,)}
            or (has_unconfirmed_support and not _valid_optional_reason(unconfirmed_reason))
            or (not has_unconfirmed_support and unconfirmed_reason is not None)
        ):
            raise ValueError("未確定応援の有無と理由が一致しません。")
        staffing = cast(list[object], evaluation["staffing"])
        if _shortage_count_from_json(staffing) != shortage_count:
            raise ValueError("確定版の不足区間数が評価結果と一致しません。")

        previous = _version_reference(previous_id, previous_version)
        following = _version_reference(next_id, next_version)
        _validate_adjacent_reference(connection, key[0], previous, previous=True)
        _validate_adjacent_reference(connection, key[0], following, previous=False)
        if key in version_set:
            raise ValueError("確定版が重複しています。")
        version_set.add(key)
        versions_by_month.setdefault(key[0], []).append(key[1])

        targets = _version_targets(connection, key[0], key[1])
        assignments = _version_assignments(connection, key[0], key[1])
        requests = _version_requests(connection, key[0], key[1])
        support_slots = _version_support_slots(connection, key[0], key[1])
        computed_hash = version_content_sha256(
            snapshot_sha256=snapshot_hash,
            targets=targets,
            assignments=assignments,
            requests=requests,
            support_slots=support_slots,
            previous_reference=_reference_hash_value(previous),
            next_reference=_reference_hash_value(following),
        )
        if computed_hash != content_hash:
            raise ValueError("確定版の内容ハッシュが一致しません。")

        target_month, status, _, snapshot_json_value = month
        snapshot = parse_month_snapshot(snapshot_json_value)
        _validate_version_content(
            connection,
            key[0],
            key[1],
            target_month,
            snapshot,
            targets,
            assignments,
            requests,
            support_slots,
        )

    for month_id, (target_month, status, _, _) in months.items():
        versions = versions_by_month.get(month_id, [])
        if status in {"preparing", "drafting"}:
            if versions:
                raise ValueError("未確定の月に確定版があります。")
        elif not versions or versions != list(range(1, len(versions) + 1)):
            raise ValueError("確定版の番号が 1 から連続していません。")
        if status == "confirmed":
            latest = versions[-1]
            _validate_confirmed_working_copy(connection, month_id, latest, target_month)
        _validate_version_changes(connection, month_id, versions)
    _validate_export_history(connection, months, version_set)


def _version_reference(month_id: object, version: object) -> VersionReference | None:
    if month_id is None and version is None:
        return None
    if (
        not isinstance(month_id, str)
        or _UUID.fullmatch(month_id) is None
        or type(version) is not int
        or version < 1
    ):
        raise ValueError("隣接月の版参照が不正です。")
    return VersionReference(month_id, version)


def _reference_hash_value(reference: VersionReference | None) -> tuple[str, int] | None:
    return None if reference is None else (reference.shift_month_id, reference.version)


def _validate_adjacent_reference(
    connection: sqlite3.Connection,
    month_id: str,
    reference: VersionReference | None,
    *,
    previous: bool,
) -> None:
    if reference is None:
        return
    source = connection.execute(
        "SELECT target_month FROM shift_months WHERE shift_month_id = ?", (month_id,)
    ).fetchone()
    target = connection.execute(
        """
        SELECT target_month, status FROM shift_months
        WHERE shift_month_id = ?
        """,
        (reference.shift_month_id,),
    ).fetchone()
    if source is None or target is None:
        raise ValueError("隣接月の参照先が存在しません。")
    adjacent = _adjacent_month(str(source[0]), previous=previous)
    if target[0] != adjacent or target[1] not in {"confirmed", "revising"}:
        raise ValueError("隣接月の参照先が前月 / 翌月の確定版ではありません。")


def _adjacent_month(target_month: str, *, previous: bool) -> str:
    year, month = (int(value) for value in target_month.split("-"))
    if previous:
        return f"{year - (month == 1):04d}-{12 if month == 1 else month - 1:02d}"
    return f"{year + (month == 12):04d}-{1 if month == 12 else month + 1:02d}"


def _valid_optional_reason(value: object) -> bool:
    return isinstance(value, str) and value == value.strip() and 1 <= len(value) <= 2000


def _shortage_count_from_json(staffing: object) -> int:
    if not isinstance(staffing, list):
        raise ValueError("評価結果の充足詳細が不正です。")
    keys: set[tuple[object, object, object]] = set()
    for raw_item in cast(list[object], staffing):
        item = cast(dict[str, object], raw_item) if isinstance(raw_item, dict) else None
        if not isinstance(item, dict):
            raise ValueError("評価結果の充足詳細が不正です。")
        shortage = item.get("shortage")
        if type(shortage) is not int or shortage < 0:
            raise ValueError("評価結果の不足人数が不正です。")
        if shortage > 0:
            keys.add((item.get("date"), item.get("interval_index"), item.get("attribute_id")))
    return len(keys)


def _version_targets(
    connection: sqlite3.Connection, month_id: str, version: int
) -> tuple[VersionTarget, ...]:
    return tuple(
        VersionTarget(str(row[0]), str(row[1]), str(row[2]), str(row[3]), int(row[4]))
        for row in connection.execute(
            """
            SELECT shift_month_target_id, shift_target_id, staff_id,
                   staff_name_snapshot, display_order
            FROM shift_version_targets
            WHERE shift_month_id = ? AND version = ?
            ORDER BY shift_month_target_id
            """,
            (month_id, version),
        )
    )


def _version_assignments(
    connection: sqlite3.Connection, month_id: str, version: int
) -> tuple[ShiftAssignment, ...]:
    return tuple(
        ShiftAssignment(str(row[0]), str(row[1]), str(row[2]), bool(row[3]), "")
        for row in connection.execute(
            """
            SELECT shift_month_target_id, assignment_date, shift_type_id, is_fixed
            FROM shift_version_assignments
            WHERE shift_month_id = ? AND version = ?
            ORDER BY shift_month_target_id, assignment_date
            """,
            (month_id, version),
        )
    )


def _version_requests(
    connection: sqlite3.Connection, month_id: str, version: int
) -> tuple[ShiftRequest, ...]:
    return tuple(
        ShiftRequest(
            str(row[0]),
            str(row[1]),
            str(row[2]),
            str(row[3]),
            None if row[4] is None else str(row[4]),
            None if row[5] is None else str(row[5]),
            None if row[6] is None else str(row[6]),
            bool(row[7]),
            None if row[8] is None else str(row[8]),
            str(row[9]),
            str(row[10]),
            str(row[11]),
        )
        for row in connection.execute(
            """
            SELECT shift_request_id, shift_month_target_id, request_date, request_type,
                   shift_type_id, start_time, end_time, ends_next_day, priority,
                   entered_by_staff_id, entered_by_name_snapshot, entered_at
            FROM shift_version_requests
            WHERE shift_month_id = ? AND version = ?
            ORDER BY shift_request_id
            """,
            (month_id, version),
        )
    )


def _version_support_slots(
    connection: sqlite3.Connection, month_id: str, version: int
) -> tuple[VersionSupportSlot, ...]:
    values: list[VersionSupportSlot] = []
    for row in connection.execute(
        """
        SELECT support_slot_id, slot_date, start_time, end_time, staff_count,
               source_name, staff_name, notes, status, attributes_json
        FROM shift_version_support_slots
        WHERE shift_month_id = ? AND version = ?
        ORDER BY support_slot_id
        """,
        (month_id, version),
    ):
        attributes_value = _parse_normalized_json(row[9], "版の応援枠属性")
        if not isinstance(attributes_value, list):
            raise ValueError("版の応援枠属性写しが不正です。")
        attributes_list: list[tuple[str, str]] = []
        for raw_attribute in cast(list[object], attributes_value):
            if not isinstance(raw_attribute, list):
                raise ValueError("版の応援枠属性写しが不正です。")
            attribute = cast(list[object], raw_attribute)
            if (
                len(attribute) != 2
                or not isinstance(attribute[0], str)
                or not isinstance(attribute[1], str)
            ):
                raise ValueError("版の応援枠属性写しが不正です。")
            attributes_list.append((attribute[0], attribute[1]))
        attributes = tuple(attributes_list)
        values.append(
            VersionSupportSlot(
                SupportSlot(
                    str(row[0]),
                    str(row[1]),
                    str(row[2]),
                    str(row[3]),
                    int(row[4]),
                    str(row[5]),
                    None if row[6] is None else str(row[6]),
                    str(row[7]),
                    str(row[8]),
                    tuple(item[0] for item in attributes),
                    "",
                    "",
                ),
                attributes,
            )
        )
    return tuple(values)


def _validate_version_content(
    connection: sqlite3.Connection,
    month_id: str,
    version: int,
    target_month: str,
    snapshot: MonthSnapshot,
    targets: tuple[VersionTarget, ...],
    assignments: tuple[ShiftAssignment, ...],
    requests: tuple[ShiftRequest, ...],
    support_slots: tuple[VersionSupportSlot, ...],
) -> None:
    current_targets = {
        (str(row[0]), str(row[1]), str(row[2]), int(row[3]))
        for row in connection.execute(
            """
            SELECT shift_month_target_id, shift_target_id, staff_id, display_order
            FROM shift_month_targets WHERE shift_month_id = ?
            """,
            (month_id,),
        )
    }
    version_target_set = {
        (
            item.shift_month_target_id,
            item.shift_target_id,
            item.staff_id,
            item.display_order,
        )
        for item in targets
    }
    snapshot_targets = {item.shift_target_id: item for item in snapshot.targets}
    if (
        current_targets != version_target_set
        or any(not item.staff_name_snapshot.strip() for item in targets)
        or {item.shift_target_id for item in targets} != set(snapshot_targets)
    ):
        raise ValueError("確定版の対象者写しが月の対象者と一致しません。")
    first = date.fromisoformat(f"{target_month}-01")
    last = date(first.year, first.month, monthrange(first.year, first.month)[1])
    shift_types = {item.shift_type_id for item in snapshot.shift_types}
    request_sets: dict[str, list[_CandidateRequest]] = {}
    assignment_keys: set[tuple[str, str]] = set()
    target_by_row = {item.shift_month_target_id: item.shift_target_id for item in targets}
    for item in assignments:
        target = snapshot_targets.get(target_by_row.get(item.shift_month_target_id, ""))
        if target is None:
            raise ValueError("確定版の割当対象者が写しにありません。")
        _validate_iso_date(item.assignment_date, "確定版の割当日")
        assigned_date = date.fromisoformat(item.assignment_date)
        if (
            assigned_date < first
            or assigned_date > last
            or item.shift_type_id not in shift_types
            or (
                target.employment_start_date and item.assignment_date < target.employment_start_date
            )
            or (target.employment_end_date and item.assignment_date > target.employment_end_date)
        ):
            raise ValueError("確定版の割当が写し・対象期間と一致しません。")
        assignment_keys.add((item.shift_month_target_id, item.assignment_date))
    for target in targets:
        snapshot_target = snapshot_targets[target.shift_target_id]
        start = max(
            first,
            date.fromisoformat(snapshot_target.employment_start_date)
            if snapshot_target.employment_start_date
            else first,
        )
        end = min(
            last,
            date.fromisoformat(snapshot_target.employment_end_date)
            if snapshot_target.employment_end_date
            else last,
        )
        for offset in range(max(0, (end - start).days + 1)):
            if (
                target.shift_month_target_id,
                (start + timedelta(days=offset)).isoformat(),
            ) not in assignment_keys:
                raise ValueError("確定版に在籍期間内の未割当があります。")

    for request in requests:
        snapshot_target = snapshot_targets.get(target_by_row.get(request.shift_month_target_id, ""))
        _validate_iso_date(request.request_date, "確定版の希望日")
        request_date = date.fromisoformat(request.request_date)
        if (
            _UUID.fullmatch(request.shift_request_id) is None
            or snapshot_target is None
            or request_date.year != first.year
            or request_date.month != first.month
            or (
                snapshot_target.employment_start_date is not None
                and request.request_date < snapshot_target.employment_start_date
            )
            or (
                snapshot_target.employment_end_date is not None
                and request.request_date > snapshot_target.employment_end_date
            )
            or (request.shift_type_id is not None and request.shift_type_id not in shift_types)
            or _UUID.fullmatch(request.entered_by_staff_id) is None
            or not request.entered_by_name_snapshot.strip()
            or request.entered_by_name_snapshot.strip() != request.entered_by_name_snapshot
        ):
            raise ValueError("確定版の希望写しが不正です。")
        _validate_utc_timestamp(request.entered_at, "確定版の希望入力日時")
        if request.request_type not in {
            "fixed_leave",
            "unavailable",
            "part_available",
            "day_off",
            "shift_type_want",
            "shift_type_avoid",
        }:
            raise ValueError("確定版の希望種類が不正です。")
        requires_shift = request.request_type in {
            "fixed_leave",
            "shift_type_want",
            "shift_type_avoid",
        }
        requires_priority = request.request_type in {
            "day_off",
            "shift_type_want",
            "shift_type_avoid",
        }
        requires_time = request.request_type == "part_available" or (
            request.request_type == "unavailable" and request.start_time is not None
        )
        if (request.shift_type_id is not None) != requires_shift or (
            request.priority is not None
        ) != requires_priority:
            raise ValueError("確定版の希望列が希望種類と一致しません。")
        if request.priority not in {None, "high", "medium", "low"}:
            raise ValueError("確定版の希望優先度が不正です。")
        if (
            request.request_type == "fixed_leave"
            and not next(
                item for item in snapshot.shift_types if item.shift_type_id == request.shift_type_id
            ).fixed_preference
        ):
            raise ValueError("確定版の固定希望勤務種類に固定希望フラグがありません。")
        if (
            request.request_type == "part_available"
            and snapshot_target.monthly_conditions.conditions.part_method != "requested_days_only"
        ):
            raise ValueError("確定版の勤務可能時間帯が希望日のみ方式以外に登録されています。")
        if requires_time:
            if request.start_time is None or request.end_time is None:
                raise ValueError("確定版の希望時間帯が不完全です。")
            start_minute = _request_time_minutes(request.start_time, "希望開始時刻")
            end_minute = _request_time_minutes(request.end_time, "希望終了時刻")
            if not 1 <= end_minute + (1440 if request.ends_next_day else 0) - start_minute <= 1440:
                raise ValueError("確定版の希望時間帯は 1 分以上 24 時間以下にしてください。")
        elif (
            request.start_time is not None or request.end_time is not None or request.ends_next_day
        ):
            raise ValueError("確定版の希望に不要な時間列があります。")
        else:
            start_minute = end_minute = None
        request_sets.setdefault(request.shift_month_target_id, []).append(
            _CandidateRequest(
                request.request_date,
                request.request_type,
                request.shift_type_id,
                start_minute,
                end_minute,
                request.ends_next_day,
                request.request_type == "unavailable" and request.start_time is None,
                (request_date - first).days,
            )
        )
    for candidate_requests in request_sets.values():
        _validate_candidate_request_combinations(candidate_requests)

    for item in support_slots:
        slot = item.slot
        _validate_iso_date(slot.slot_date, "確定版の応援枠日")
        slot_date = date.fromisoformat(slot.slot_date)
        if (
            slot_date.year != first.year
            or slot_date.month != first.month
            or slot.status not in {"unconfirmed", "confirmed", "cancelled"}
            or len({attribute_id for attribute_id, _ in item.attributes}) != len(item.attributes)
        ):
            raise ValueError("確定版の応援枠写しが不正です。")
        if connection.execute(
            "SELECT EXISTS(SELECT 1 FROM support_slots WHERE support_slot_id = ?)",
            (slot.support_slot_id,),
        ).fetchone() != (1,):
            raise ValueError("確定版の応援枠が存在しません。")


def _validate_confirmed_working_copy(
    connection: sqlite3.Connection, month_id: str, version: int, target_month: str
) -> None:
    working_assignments = {
        (str(row[0]), str(row[1]), str(row[2]), int(row[3]))
        for row in connection.execute(
            """
            SELECT assignment.shift_month_target_id, assignment.assignment_date,
                   assignment.shift_type_id, assignment.is_fixed
            FROM shift_assignments AS assignment
            JOIN shift_month_targets AS target USING (shift_month_target_id)
            WHERE target.shift_month_id = ?
            """,
            (month_id,),
        )
    }
    version_assignments = {
        (str(row[0]), str(row[1]), str(row[2]), int(row[3]))
        for row in connection.execute(
            """
            SELECT shift_month_target_id, assignment_date, shift_type_id, is_fixed
            FROM shift_version_assignments
            WHERE shift_month_id = ? AND version = ?
            """,
            (month_id, version),
        )
    }
    if working_assignments != version_assignments:
        raise ValueError("確定済みの作業中割当が最新版と一致しません。")
    first = date.fromisoformat(f"{target_month}-01")
    next_month = date(
        first.year + (first.month == 12), 1 if first.month == 12 else first.month + 1, 1
    )
    current = {
        str(slot_id): canonical_json(_support_row_content(connection, str(slot_id)))
        for (slot_id,) in connection.execute(
            "SELECT support_slot_id FROM support_slots WHERE slot_date >= ? AND slot_date < ?",
            (first.isoformat(), next_month.isoformat()),
        )
    }
    versioned = {
        str(row[0]): canonical_json(
            _version_support_content(
                row[1:],
                _parse_normalized_json(row[9], "版の応援枠属性"),
            )
        )
        for row in connection.execute(
            """
            SELECT support_slot_id, slot_date, start_time, end_time, staff_count,
                   source_name, staff_name, notes, status, attributes_json
            FROM shift_version_support_slots
            WHERE shift_month_id = ? AND version = ?
            """,
            (month_id, version),
        )
    }
    if current != versioned:
        raise ValueError("確定済みの作業中受入応援枠が最新版と一致しません。")


def _support_row_content(connection: sqlite3.Connection, support_slot_id: str) -> dict[str, object]:
    row = connection.execute(
        """
        SELECT slot_date, start_time, end_time, staff_count, source_name,
               staff_name, notes, status
        FROM support_slots WHERE support_slot_id = ?
        """,
        (support_slot_id,),
    ).fetchone()
    if row is None:
        raise ValueError("受入応援枠が存在しません。")
    attributes = tuple(
        (str(attribute_id), str(name))
        for attribute_id, name in connection.execute(
            """
            SELECT slot_attribute.attribute_id, attribute.name
            FROM support_slot_attributes AS slot_attribute
            JOIN attributes AS attribute USING (attribute_id)
            WHERE slot_attribute.support_slot_id = ?
            ORDER BY slot_attribute.attribute_id
            """,
            (support_slot_id,),
        )
    )
    return {
        "slot_date": row[0],
        "start_time": row[1],
        "end_time": row[2],
        "staff_count": row[3],
        "source_name": row[4],
        "staff_name": row[5],
        "notes": row[6],
        "status": row[7],
        "attributes": [list(item) for item in attributes],
    }


def _version_support_content(
    slot_values: tuple[object, ...], attributes: object
) -> dict[str, object]:
    if not isinstance(attributes, list):
        raise ValueError("版の応援枠属性写しが不正です。")
    names: dict[str, str] = {}
    for raw_attribute in cast(list[object], attributes):
        if not isinstance(raw_attribute, list):
            raise ValueError("版の応援枠属性写しが不正です。")
        attribute = cast(list[object], raw_attribute)
        if (
            len(attribute) != 2
            or not isinstance(attribute[0], str)
            or not isinstance(attribute[1], str)
        ):
            raise ValueError("版の応援枠属性写しが不正です。")
        names[attribute[0]] = attribute[1]
    values = slot_values
    return {
        "slot_date": values[0],
        "start_time": values[1],
        "end_time": values[2],
        "staff_count": values[3],
        "source_name": values[4],
        "staff_name": values[5],
        "notes": values[6],
        "status": values[7],
        "attributes": [[key, names[key]] for key in sorted(names)],
    }


def _validate_version_changes(
    connection: sqlite3.Connection, month_id: str, versions: list[int]
) -> None:
    for version in versions[1:]:
        previous = {
            (str(row[0]), str(row[1])): str(row[2])
            for row in connection.execute(
                """
                SELECT shift_month_target_id, assignment_date, shift_type_id
                FROM shift_version_assignments
                WHERE shift_month_id = ? AND version = ?
                """,
                (month_id, version - 1),
            )
        }
        current = {
            (str(row[0]), str(row[1])): str(row[2])
            for row in connection.execute(
                """
                SELECT shift_month_target_id, assignment_date, shift_type_id
                FROM shift_version_assignments
                WHERE shift_month_id = ? AND version = ?
                """,
                (month_id, version),
            )
        }
        expected = {
            (target_id, assignment_date): (
                previous.get((target_id, assignment_date)),
                current.get((target_id, assignment_date)),
            )
            for target_id, assignment_date in previous.keys() | current.keys()
            if previous.get((target_id, assignment_date))
            != current.get((target_id, assignment_date))
        }
        actual = {
            (str(row[0]), str(row[1])): (row[2], row[3])
            for row in connection.execute(
                """
                SELECT shift_month_target_id, assignment_date,
                       before_shift_type_id, after_shift_type_id
                FROM shift_version_assignment_changes
                WHERE shift_month_id = ? AND version = ?
                """,
                (month_id, version),
            )
        }
        if actual != expected:
            raise ValueError("版の割当変更履歴が前版との差分と一致しません。")
        previous_support = _version_support_content_map(connection, month_id, version - 1)
        current_support = _version_support_content_map(connection, month_id, version)
        expected_support: dict[str, tuple[str, str | None, str]] = {}
        for support_id in previous_support.keys() | current_support.keys():
            before = previous_support.get(support_id)
            after = current_support.get(support_id)
            if before == after:
                continue
            if after is None:
                raise ValueError("版の応援枠写しから確定済みの枠が削除されています。")
            kind = (
                "added"
                if before is None
                else "cancelled"
                if cast(dict[str, object], after[0]["slot"]).get("status") == "cancelled"
                else "updated"
            )
            expected_support[support_id] = (
                kind,
                None if before is None else before[1],
                after[1],
            )
        actual_support: dict[str, tuple[str, str | None, str]] = {}
        for row in connection.execute(
            """
            SELECT support_slot_id, change_type, before_json, after_json
            FROM shift_version_support_changes
            WHERE shift_month_id = ? AND version = ?
            """,
            (month_id, version),
        ):
            support_id, kind, before_json, after_json = row
            before = (
                None
                if before_json is None
                else canonical_json(_parse_normalized_json(before_json, "応援枠変更前"))
            )
            after = canonical_json(_parse_normalized_json(after_json, "応援枠変更後"))
            actual_support[str(support_id)] = (str(kind), before, after)
        if actual_support != expected_support:
            raise ValueError("版の応援枠変更履歴が前版との差分と一致しません。")


def _version_support_content_map(
    connection: sqlite3.Connection, month_id: str, version: int
) -> dict[str, tuple[dict[str, object], str]]:
    values: dict[str, tuple[dict[str, object], str]] = {}
    for row in connection.execute(
        """
        SELECT support_slot_id, slot_date, start_time, end_time, staff_count,
               source_name, staff_name, notes, status, attributes_json
        FROM shift_version_support_slots
        WHERE shift_month_id = ? AND version = ?
        """,
        (month_id, version),
    ):
        support_id = str(row[0])
        raw_attributes = _parse_normalized_json(row[9], "版の応援枠属性")
        if not isinstance(raw_attributes, list):
            raise ValueError("版の応援枠属性写しが不正です。")
        attributes = cast(list[object], raw_attributes)
        attribute_ids: list[str] = []
        for raw_attribute in attributes:
            if not isinstance(raw_attribute, list):
                raise ValueError("版の応援枠属性写しが不正です。")
            attribute = cast(list[object], raw_attribute)
            if len(attribute) != 2 or not isinstance(attribute[0], str):
                raise ValueError("版の応援枠属性写しが不正です。")
            attribute_ids.append(attribute[0])
        content: dict[str, object] = {
            "slot": {
                "support_slot_id": support_id,
                "slot_date": row[1],
                "start_time": row[2],
                "end_time": row[3],
                "staff_count": row[4],
                "source_name": row[5],
                "staff_name": row[6],
                "notes": row[7],
                "status": row[8],
                "attribute_ids": attribute_ids,
            },
            "attributes": attributes,
        }
        values[support_id] = (content, canonical_json(content))
    return values


def _validate_export_history(
    connection: sqlite3.Connection,
    months: dict[str, tuple[str, str, str, str]],
    version_set: set[tuple[str, int]],
) -> None:
    for row in connection.execute(
        """
        SELECT export_id, shift_month_id, export_kind, version, format, content_sha256,
               file_name, byte_count, file_sha256, page_count, exported_by_staff_id,
               exported_by_name_snapshot, exported_at
        FROM shift_exports
        """
    ):
        (
            export_id,
            month_id,
            kind,
            version,
            export_format,
            content_hash,
            file_name,
            byte_count,
            file_hash,
            page_count,
            operator_id,
            operator_name,
            exported_at,
        ) = row
        if (
            not isinstance(export_id, str)
            or _UUID.fullmatch(export_id) is None
            or month_id not in months
            or kind not in {"confirmed", "draft"}
            or export_format not in {"csv", "xlsx", "pdf"}
            or (kind == "confirmed" and type(version) is not int)
            or (kind == "draft" and version is not None and type(version) is not int)
            or (version is not None and (str(month_id), version) not in version_set)
            or not isinstance(content_hash, str)
            or re.fullmatch(r"[0-9a-f]{64}", content_hash) is None
            or not isinstance(file_hash, str)
            or re.fullmatch(r"[0-9a-f]{64}", file_hash) is None
            or not isinstance(file_name, str)
            or not file_name
            or any(character in file_name for character in "/\\")
            or any(ord(character) < 32 or ord(character) == 127 for character in file_name)
            or type(byte_count) is not int
            or byte_count < 0
            or not isinstance(operator_id, str)
            or _UUID.fullmatch(operator_id) is None
            or not isinstance(operator_name, str)
            or not operator_name.strip()
        ):
            raise ValueError("出力履歴の内容が不正です。")
        _validate_utc_timestamp(exported_at, "出力日時")
        if (export_format == "pdf") != (type(page_count) is int and page_count >= 1):
            raise ValueError("出力履歴のページ数が形式と一致しません。")


def _validate_month_requests(
    connection: sqlite3.Connection,
    month_id: str,
    target_month: str,
    snapshot: MonthSnapshot,
    target_row_targets: dict[str, str],
) -> None:
    snapshot_targets = {item.shift_target_id: item for item in snapshot.targets}
    shift_types = {item.shift_type_id: item for item in snapshot.shift_types}
    first = date.fromisoformat(f"{target_month}-01")
    request_sets: dict[str, list[_CandidateRequest]] = {}
    rows = connection.execute(
        """
        SELECT request.shift_request_id, request.shift_month_target_id,
               request.request_date, request.request_type, request.shift_type_id,
               request.start_time, request.end_time, request.ends_next_day,
               request.priority, request.entered_by_staff_id,
               request.entered_by_name_snapshot, request.entered_at
        FROM shift_requests AS request
        JOIN shift_month_targets AS target
          ON target.shift_month_target_id = request.shift_month_target_id
        WHERE target.shift_month_id = ?
        ORDER BY target.shift_month_target_id, request.request_date, request.shift_request_id
        """,
        (month_id,),
    )
    for row in rows:
        (
            request_id,
            target_row_id,
            request_date,
            request_type,
            shift_type_id,
            start_time,
            end_time,
            ends_next_day,
            priority,
            entered_by_staff_id,
            entered_by_name,
            entered_at,
        ) = row
        target_id = target_row_targets.get(target_row_id)
        target = snapshot_targets.get(target_id or "")
        if (
            not isinstance(request_id, str)
            or _UUID.fullmatch(request_id) is None
            or target is None
            or not isinstance(request_date, str)
        ):
            raise ValueError("希望の識別子または対象者が不正です。")
        _validate_iso_date(request_date, "希望日")
        request_day = date.fromisoformat(request_date)
        if request_day.year != first.year or request_day.month != first.month:
            raise ValueError("希望日が対象月外です。")
        if (
            target.employment_start_date is not None and request_date < target.employment_start_date
        ) or (target.employment_end_date is not None and request_date > target.employment_end_date):
            raise ValueError("希望日が対象者の在籍期間外です。")
        if (
            not isinstance(entered_by_staff_id, str)
            or _UUID.fullmatch(entered_by_staff_id) is None
            or not isinstance(entered_by_name, str)
            or not entered_by_name.strip()
            or not isinstance(entered_at, str)
        ):
            raise ValueError("希望の入力者または記録時刻が不正です。")
        try:
            timestamp = datetime.fromisoformat(entered_at.replace("Z", "+00:00"))
        except ValueError as error:
            raise ValueError("希望の入力時刻が不正です。") from error
        if timestamp.tzinfo is None or timestamp.utcoffset() != UTC.utcoffset(timestamp):
            raise ValueError("希望の入力時刻は UTC にしてください。")
        if type(ends_next_day) is not int or ends_next_day not in {0, 1}:
            raise ValueError("希望時間帯の終了日が不正です。")
        if not isinstance(request_type, str) or request_type not in {
            "fixed_leave",
            "unavailable",
            "part_available",
            "day_off",
            "shift_type_want",
            "shift_type_avoid",
        }:
            raise ValueError("希望の種類が不正です。")
        if shift_type_id is not None and (
            not isinstance(shift_type_id, str) or shift_type_id not in shift_types
        ):
            raise ValueError("希望の勤務種類が写しにありません。")
        if priority not in {None, "high", "medium", "low"}:
            raise ValueError("希望の優先度が不正です。")
        requires_shift = request_type in {
            "fixed_leave",
            "shift_type_want",
            "shift_type_avoid",
        }
        requires_priority = request_type in {"day_off", "shift_type_want", "shift_type_avoid"}
        requires_time = request_type == "part_available" or (
            request_type == "unavailable" and start_time is not None
        )
        if (shift_type_id is not None) != requires_shift:
            raise ValueError("希望の勤務種類の列が不正です。")
        if (priority is not None) != requires_priority:
            raise ValueError("希望の優先度の列が不正です。")
        if request_type == "fixed_leave" and not shift_types[str(shift_type_id)].fixed_preference:
            raise ValueError("固定希望の勤務種類に固定希望フラグがありません。")
        if (
            request_type == "part_available"
            and target.monthly_conditions.conditions.part_method != "requested_days_only"
        ):
            raise ValueError("勤務可能時間帯が希望日のみ方式以外に登録されています。")
        if requires_time:
            if not isinstance(start_time, str) or not isinstance(end_time, str):
                raise ValueError("希望の開始・終了時刻がありません。")
            start_minute = _request_time_minutes(start_time, "希望開始時刻")
            end_minute = _request_time_minutes(end_time, "希望終了時刻")
            duration = end_minute + (1440 if ends_next_day else 0) - start_minute
            if not 1 <= duration <= 1440:
                raise ValueError("希望時間帯は 1 分以上 24 時間以下にしてください。")
        else:
            start_minute = end_minute = None
            if start_time is not None or end_time is not None or ends_next_day:
                raise ValueError("希望に不要な時間列が設定されています。")
        request_sets.setdefault(str(target_row_id), []).append(
            _CandidateRequest(
                request_date,
                request_type,
                None if shift_type_id is None else str(shift_type_id),
                start_minute,
                end_minute,
                bool(ends_next_day),
                request_type == "unavailable" and start_time is None,
                (request_day - first).days,
            )
        )

    for requests in request_sets.values():
        _validate_candidate_request_combinations(requests)


def _validate_month_assignments(
    connection: sqlite3.Connection,
    month_id: str,
    target_month: str,
    status: str,
    snapshot: MonthSnapshot,
    target_row_targets: dict[str, str],
) -> None:
    snapshot_targets = {item.shift_target_id: item for item in snapshot.targets}
    shift_types = {item.shift_type_id for item in snapshot.shift_types}
    rows = connection.execute(
        """
        SELECT assignment.shift_month_target_id, assignment.assignment_date,
               assignment.shift_type_id, assignment.is_fixed
        FROM shift_assignments AS assignment
        JOIN shift_month_targets AS target
          ON target.shift_month_target_id = assignment.shift_month_target_id
        WHERE target.shift_month_id = ?
        ORDER BY assignment.shift_month_target_id, assignment.assignment_date
        """,
        (month_id,),
    )
    for target_row_id, assignment_date, shift_type_id, is_fixed in rows:
        target = snapshot_targets.get(target_row_targets.get(target_row_id, ""))
        if target is None:
            raise ValueError("割当の対象者が写しにありません。")
        if not isinstance(assignment_date, str):
            raise ValueError("割当日が不正です。")
        _validate_iso_date(assignment_date, "割当日")
        assignment_day = date.fromisoformat(assignment_date)
        first = date.fromisoformat(f"{target_month}-01")
        if assignment_day.year != first.year or assignment_day.month != first.month:
            raise ValueError("割当日が対象月外です。")
        if (
            target.employment_start_date is not None
            and assignment_date < target.employment_start_date
        ) or (
            target.employment_end_date is not None and assignment_date > target.employment_end_date
        ):
            raise ValueError("割当日が対象者の在籍期間外です。")
        if not isinstance(shift_type_id, str) or shift_type_id not in shift_types:
            raise ValueError("割当の勤務種類が写しにありません。")
        if type(is_fixed) is not int or is_fixed not in {0, 1}:
            raise ValueError("割当の固定フラグが不正です。")
        if status == "preparing":
            raise ValueError("準備中の月に割当があります。")


def _request_time_minutes(value: str, label: str) -> int:
    if re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value) is None:
        raise ValueError(f"{label}は HH:MM 形式で指定してください。")
    hour, minute = (int(part) for part in value.split(":"))
    return hour * 60 + minute


def _validate_candidate_request_combinations(
    requests: list[_CandidateRequest],
) -> None:
    for index, request in enumerate(requests):
        for other in requests[:index]:
            same_day = request.request_date == other.request_date
            if same_day and (
                request.request_type == "fixed_leave" or other.request_type == "fixed_leave"
            ):
                raise ValueError("固定希望は同じ日の他の希望と併存できません。")
            if same_day and request.request_type == other.request_type == "day_off":
                raise ValueError("同日の休み希望が重複しています。")
            if same_day and (
                (request.request_type == "day_off" and other.request_type == "shift_type_want")
                or (request.request_type == "shift_type_want" and other.request_type == "day_off")
            ):
                raise ValueError("休み希望と勤務種類の希望が同日に併存しています。")
            if (
                same_day
                and request.request_type in {"shift_type_want", "shift_type_avoid"}
                and other.request_type in {"shift_type_want", "shift_type_avoid"}
                and request.shift_type_id == other.shift_type_id
            ):
                raise ValueError("同じ勤務種類の希望と回避が併存しています。")
            if (
                same_day
                and (
                    request.is_full_day
                    or (other.request_type == "unavailable" and other.is_full_day)
                )
                and request.request_type in {"unavailable", "part_available"}
                and other.request_type in {"unavailable", "part_available"}
            ):
                raise ValueError("終日の勤務不可と同日の時間帯希望が併存しています。")
            if (
                request.request_type not in {"unavailable", "part_available"}
                or request.request_type != other.request_type
            ):
                continue
            if request.start_minute is None or request.end_minute is None:
                left_start = request.day_offset * 1440
                left_end = left_start + 1440
            else:
                left_start = request.day_offset * 1440 + request.start_minute
                left_end = (
                    request.day_offset * 1440
                    + request.end_minute
                    + (1440 if request.ends_next_day else 0)
                )
            if other.start_minute is None or other.end_minute is None:
                right_start = other.day_offset * 1440
                right_end = right_start + 1440
            else:
                right_start = other.day_offset * 1440 + other.start_minute
                right_end = (
                    other.day_offset * 1440
                    + other.end_minute
                    + (1440 if other.ends_next_day else 0)
                )
            if max(left_start, right_start) < min(left_end, right_end):
                raise ValueError("同じ種類の希望時間帯が重複しています。")


def validate_database(path: Path) -> None:
    with closing(connect_readonly(path)) as connection:
        _validate_candidate_base(connection)


def validate_database_version(path: Path, version: int) -> None:
    with closing(connect_readonly(path)) as connection:
        _validate_candidate_base(connection, version)


def validate_against_common(
    candidate_path: Path, common_path: Path, expected_version: int | None = None
) -> None:
    with closing(connect_readonly(candidate_path)) as candidate:
        _validate_candidate_base(candidate, expected_version)
        staff_ids = {
            str(row[0]) for row in candidate.execute("SELECT DISTINCT staff_id FROM shift_targets")
        }
        version = candidate.execute("PRAGMA user_version").fetchone()
        if version is not None and version[0] >= 3:
            staff_ids.update(
                str(row[0])
                for row in candidate.execute("SELECT DISTINCT staff_id FROM shift_month_targets")
            )
            staff_ids.update(
                str(row[0])
                for row in candidate.execute(
                    "SELECT DISTINCT entered_by_staff_id FROM shift_requests"
                )
            )
        if version is not None and version[0] >= 6:
            for table, column in (
                ("shift_month_versions", "confirmed_by_staff_id"),
                ("shift_version_requests", "entered_by_staff_id"),
                ("shift_exports", "exported_by_staff_id"),
            ):
                staff_ids.update(
                    str(row[0])
                    for row in candidate.execute(f"SELECT DISTINCT {column} FROM {table}")
                )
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
