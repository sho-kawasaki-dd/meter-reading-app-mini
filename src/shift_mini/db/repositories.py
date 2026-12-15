from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Generator
from contextlib import contextmanager

from shift_mini.core.calendar_contracts import (
    CalendarDay,
    CalendarMonthValue,
    CalendarWeekdayRule,
    DayType,
    FiscalYear,
    StaffingAttributeRequirement,
    StaffingDateOverride,
    StaffingRequirement,
)
from shift_mini.core.constraint_contracts import ConstraintRule, LaborLawWarningRule
from shift_mini.core.errors import ShiftConflictError
from shift_mini.core.master_contracts import (
    Attribute,
    EmploymentCategory,
    MonthlyConditions,
    ShiftSettings,
    ShiftTarget,
    ShiftType,
    ShiftTypeBreak,
    TargetAvailability,
    TargetMonthlyConditionOverrides,
    TargetShiftTypePreference,
)
from shift_mini.core.support_contracts import SupportSlot
from shift_mini.db.connection import transaction


class SQLiteShiftMasterRepository:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    @contextmanager
    def transaction(self) -> Generator[None]:
        try:
            with transaction(self._connection):
                yield
        except sqlite3.IntegrityError as error:
            raise ShiftConflictError(
                "重複する名称または参照制約があるため保存できません。"
            ) from error

    def get_settings(self) -> ShiftSettings:
        row = self._connection.execute(
            """
            SELECT fiscal_year_start_month, week_start_day, accounting_method,
                   legal_holiday_mode, four_week_start_date, conversion_unit,
                   solver_time_limit_seconds, solver_worker_limit,
                   preference_weight_high, preference_weight_medium, preference_weight_low
            FROM shift_settings WHERE singleton = 1
            """
        ).fetchone()
        if row is None:
            raise RuntimeError("シフト設定が見つかりません。")
        return ShiftSettings(
            fiscal_year_start_month=int(row[0]),
            week_start_day=int(row[1]),
            accounting_method=row[2],
            legal_holiday_mode=str(row[3]),
            four_week_start_date=row[4],
            conversion_unit=str(row[5]),
            solver_time_limit_seconds=int(row[6]),
            solver_worker_limit=int(row[7]),
            preference_weight_high=int(row[8]),
            preference_weight_medium=int(row[9]),
            preference_weight_low=int(row[10]),
        )

    def save_settings(self, settings: ShiftSettings) -> None:
        self._connection.execute(
            """
            UPDATE shift_settings
            SET fiscal_year_start_month = ?, week_start_day = ?, accounting_method = ?,
                legal_holiday_mode = ?, four_week_start_date = ?, conversion_unit = ?,
                preference_weight_high = ?, preference_weight_medium = ?,
                preference_weight_low = ?
            WHERE singleton = 1
            """,
            (
                settings.fiscal_year_start_month,
                settings.week_start_day,
                settings.accounting_method,
                settings.legal_holiday_mode,
                settings.four_week_start_date,
                settings.conversion_unit,
                settings.preference_weight_high,
                settings.preference_weight_medium,
                settings.preference_weight_low,
            ),
        )

    def has_fiscal_years(self) -> bool:
        return self._connection.execute("SELECT EXISTS(SELECT 1 FROM fiscal_years)").fetchone() == (
            1,
        )

    def has_months(self) -> bool:
        return self._connection.execute("SELECT EXISTS(SELECT 1 FROM shift_months)").fetchone() == (
            1,
        )

    def shift_conversion_values(self) -> tuple[str, ...]:
        return tuple(
            str(row[0])
            for row in self._connection.execute("SELECT conversion_value FROM shift_types")
        )

    def list_employment_categories(self) -> tuple[EmploymentCategory, ...]:
        rows = self._connection.execute(
            """
            SELECT employment_category_id, name, condition_type, display_order, is_active
            FROM employment_categories ORDER BY display_order, name
            """
        )
        return tuple(
            EmploymentCategory(str(row[0]), str(row[1]), str(row[2]), int(row[3]), bool(row[4]))
            for row in rows
        )

    def employment_category_type_in_use(self, category_id: str) -> bool:
        return self._connection.execute(
            """
            SELECT EXISTS(
                SELECT 1 FROM shift_targets WHERE employment_category_id = ?
                UNION ALL
                SELECT 1 FROM calendar_monthly_values WHERE employment_category_id = ?
                UNION ALL
                SELECT 1 FROM constraint_rules
                WHERE target_scope = 'employment_category' AND target_id = ?
            )
            """,
            (category_id, category_id, category_id),
        ).fetchone() == (1,)

    def save_employment_category(self, category: EmploymentCategory) -> None:
        self._connection.execute(
            """
            UPDATE employment_categories
            SET name = ?, condition_type = ?, display_order = ?, is_active = ?
            WHERE employment_category_id = ?
            """,
            (
                category.name,
                category.condition_type,
                category.display_order,
                int(category.is_active),
                category.employment_category_id,
            ),
        )

    def create_employment_category(self, category: EmploymentCategory) -> None:
        self._connection.execute(
            """
            INSERT INTO employment_categories
            (employment_category_id, name, condition_type, display_order, is_active)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                category.employment_category_id,
                category.name,
                category.condition_type,
                category.display_order,
                int(category.is_active),
            ),
        )
        condition_id = str(uuid.uuid4())
        if category.condition_type == "regular":
            self._connection.execute(
                """
                INSERT INTO monthly_conditions (
                    monthly_condition_id, employment_category_id, shift_target_id,
                    days_off_source, hours_target_source, condition_strength,
                    public_work_auto_assignment
                ) VALUES (?, ?, NULL, 'calendar', 'calendar', 'preferred', 0)
                """,
                (condition_id, category.employment_category_id),
            )
        else:
            self._connection.execute(
                """
                INSERT INTO monthly_conditions (
                    monthly_condition_id, employment_category_id, shift_target_id,
                    days_off_source, hours_target_source, condition_strength,
                    public_work_auto_assignment, part_method
                ) VALUES (?, ?, NULL, 'calendar', 'calendar', 'preferred', 0, 'regular')
                """,
                (condition_id, category.employment_category_id),
            )

    def get_monthly_conditions(self, category_id: str) -> MonthlyConditions:
        row = self._connection.execute(
            """
            SELECT ec.condition_type, mc.regular_hours_range_enabled, mc.regular_hours_min,
                   mc.regular_hours_max, mc.regular_hours_target_enabled,
                   mc.regular_hours_target, mc.regular_hours_tolerance,
                   mc.regular_days_range_enabled, mc.regular_days_min, mc.regular_days_max,
                   mc.fixed_days_off_enabled, mc.fixed_days_off, mc.days_off_source,
                   mc.hours_target_source, mc.condition_strength,
                   mc.public_work_auto_assignment, mc.monthly_public_work_limit,
                   mc.part_method, mc.part_monthly_hours_limit, mc.part_weekly_hours_limit
            FROM employment_categories ec
            JOIN monthly_conditions mc USING (employment_category_id)
            WHERE ec.employment_category_id = ?
            """,
            (category_id,),
        ).fetchone()
        if row is None:
            raise ValueError("雇用区分または月間条件が見つかりません。")
        return MonthlyConditions(
            condition_type=str(row[0]),
            regular_hours_range_enabled=None if row[1] is None else bool(row[1]),
            regular_hours_min=row[2],
            regular_hours_max=row[3],
            regular_hours_target_enabled=None if row[4] is None else bool(row[4]),
            regular_hours_target=row[5],
            regular_hours_tolerance=row[6],
            regular_days_range_enabled=None if row[7] is None else bool(row[7]),
            regular_days_min=None if row[8] is None else int(row[8]),
            regular_days_max=None if row[9] is None else int(row[9]),
            fixed_days_off_enabled=None if row[10] is None else bool(row[10]),
            fixed_days_off=None if row[11] is None else int(row[11]),
            days_off_source=str(row[12]),
            hours_target_source=str(row[13]),
            condition_strength=str(row[14]),
            public_work_auto_assignment=None if row[15] is None else bool(row[15]),
            monthly_public_work_limit=row[16],
            part_method=row[17],
            part_monthly_hours_limit=row[18],
            part_weekly_hours_limit=row[19],
        )

    def save_monthly_conditions(self, category_id: str, values: MonthlyConditions) -> None:
        self._connection.execute(
            """
            UPDATE monthly_conditions SET
                regular_hours_range_enabled = ?, regular_hours_min = ?, regular_hours_max = ?,
                regular_hours_target_enabled = ?, regular_hours_target = ?,
                regular_hours_tolerance = ?, regular_days_range_enabled = ?,
                regular_days_min = ?, regular_days_max = ?, fixed_days_off_enabled = ?,
                fixed_days_off = ?, days_off_source = ?, hours_target_source = ?,
                condition_strength = ?, public_work_auto_assignment = ?,
                monthly_public_work_limit = ?, part_method = ?,
                part_monthly_hours_limit = ?, part_weekly_hours_limit = ?
            WHERE employment_category_id = ?
            """,
            (
                _optional_bool(values.regular_hours_range_enabled),
                values.regular_hours_min,
                values.regular_hours_max,
                _optional_bool(values.regular_hours_target_enabled),
                values.regular_hours_target,
                values.regular_hours_tolerance,
                _optional_bool(values.regular_days_range_enabled),
                values.regular_days_min,
                values.regular_days_max,
                _optional_bool(values.fixed_days_off_enabled),
                values.fixed_days_off,
                values.days_off_source,
                values.hours_target_source,
                values.condition_strength,
                _optional_bool(values.public_work_auto_assignment),
                values.monthly_public_work_limit,
                values.part_method,
                values.part_monthly_hours_limit,
                values.part_weekly_hours_limit,
                category_id,
            ),
        )

    def list_attributes(self, attribute_type: str) -> tuple[Attribute, ...]:
        rows = self._connection.execute(
            """
            SELECT attribute_id, attribute_type, name, display_order, is_active
            FROM attributes WHERE attribute_type = ? ORDER BY display_order, name
            """,
            (attribute_type,),
        )
        return tuple(
            Attribute(str(row[0]), str(row[1]), str(row[2]), int(row[3]), bool(row[4]))
            for row in rows
        )

    def save_attribute(self, attribute: Attribute) -> None:
        self._connection.execute(
            """
            UPDATE attributes SET name = ?, display_order = ?, is_active = ?
            WHERE attribute_id = ? AND attribute_type = ?
            """,
            (
                attribute.name,
                attribute.display_order,
                int(attribute.is_active),
                attribute.attribute_id,
                attribute.attribute_type,
            ),
        )

    def create_attribute(self, attribute: Attribute) -> None:
        self._connection.execute(
            """
            INSERT INTO attributes
            (attribute_id, attribute_type, name, display_order, is_active)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                attribute.attribute_id,
                attribute.attribute_type,
                attribute.name,
                attribute.display_order,
                int(attribute.is_active),
            ),
        )

    def list_shift_targets(self) -> tuple[ShiftTarget, ...]:
        rows = self._connection.execute(
            """
            SELECT shift_target_id, staff_id, staff_name_snapshot, employment_category_id,
                   employment_start_date, employment_end_date, display_order, is_active
            FROM shift_targets ORDER BY display_order, staff_name_snapshot
            """
        )
        return tuple(
            ShiftTarget(
                str(row[0]),
                str(row[1]),
                str(row[2]),
                str(row[3]),
                None if row[4] is None else str(row[4]),
                None if row[5] is None else str(row[5]),
                int(row[6]),
                bool(row[7]),
            )
            for row in rows
        )

    def save_shift_target(self, target: ShiftTarget, *, is_new: bool) -> None:
        values = (
            target.staff_id,
            target.staff_name_snapshot,
            target.employment_category_id,
            target.employment_start_date,
            target.employment_end_date,
            target.display_order,
            int(target.is_active),
        )
        if is_new:
            self._connection.execute(
                """
                INSERT INTO shift_targets (
                    shift_target_id, staff_id, staff_name_snapshot, employment_category_id,
                    employment_start_date, employment_end_date, display_order, is_active
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (target.shift_target_id, *values),
            )
            self._connection.execute(
                """
                INSERT INTO monthly_conditions (
                    monthly_condition_id, employment_category_id, shift_target_id,
                    days_off_source, hours_target_source, condition_strength,
                    public_work_auto_assignment, monthly_public_work_limit_mode
                ) VALUES (?, NULL, ?, NULL, NULL, NULL, NULL, 'inherit')
                """,
                (str(uuid.uuid4()), target.shift_target_id),
            )
        else:
            self._connection.execute(
                """
                UPDATE shift_targets SET staff_name_snapshot = ?, employment_category_id = ?,
                    employment_start_date = ?, employment_end_date = ?, display_order = ?,
                    is_active = ?
                WHERE shift_target_id = ?
                """,
                (*values[1:], target.shift_target_id),
            )

    def set_shift_target_active(
        self, target_id: str, is_active: bool, staff_name_snapshot: str
    ) -> None:
        self._connection.execute(
            """
            UPDATE shift_targets SET is_active = ?, staff_name_snapshot = ?
            WHERE shift_target_id = ?
            """,
            (int(is_active), staff_name_snapshot, target_id),
        )

    def list_target_attributes(self, target_id: str) -> tuple[str, ...]:
        return tuple(
            str(row[0])
            for row in self._connection.execute(
                "SELECT attribute_id FROM shift_target_attributes WHERE shift_target_id = ?",
                (target_id,),
            )
        )

    def save_target_attributes(self, target_id: str, attribute_ids: tuple[str, ...]) -> None:
        self._connection.execute(
            "DELETE FROM shift_target_attributes WHERE shift_target_id = ?", (target_id,)
        )
        self._connection.executemany(
            "INSERT INTO shift_target_attributes (shift_target_id, attribute_id) VALUES (?, ?)",
            [(target_id, attribute_id) for attribute_id in attribute_ids],
        )

    def list_target_shift_types(self, target_id: str) -> tuple[TargetShiftTypePreference, ...]:
        return tuple(
            TargetShiftTypePreference(str(row[0]), str(row[1]))
            for row in self._connection.execute(
                """
                SELECT shift_type_id, preference FROM shift_target_shift_types
                WHERE shift_target_id = ? ORDER BY shift_type_id
                """,
                (target_id,),
            )
        )

    def save_target_shift_types(
        self,
        target_id: str,
        preferences: tuple[TargetShiftTypePreference, ...],
    ) -> None:
        self._connection.execute(
            "DELETE FROM shift_target_shift_types WHERE shift_target_id = ?", (target_id,)
        )
        self._connection.executemany(
            """
            INSERT INTO shift_target_shift_types (shift_target_id, shift_type_id, preference)
            VALUES (?, ?, ?)
            """,
            [(target_id, item.shift_type_id, item.preference) for item in preferences],
        )

    def list_target_availability(self, target_id: str) -> tuple[TargetAvailability, ...]:
        return tuple(
            TargetAvailability(
                str(row[0]),
                int(row[1]),
                str(row[2]),
                str(row[3]),
                bool(row[4]),
                int(row[5]),
            )
            for row in self._connection.execute(
                """
                SELECT availability_id, weekday, start_time, end_time, ends_next_day,
                       display_order
                FROM shift_target_availability
                WHERE shift_target_id = ? ORDER BY weekday, display_order, start_time
                """,
                (target_id,),
            )
        )

    def save_target_availability(
        self, target_id: str, availability: tuple[TargetAvailability, ...]
    ) -> None:
        self._connection.execute(
            "DELETE FROM shift_target_availability WHERE shift_target_id = ?", (target_id,)
        )
        self._connection.executemany(
            """
            INSERT INTO shift_target_availability (
                availability_id, shift_target_id, weekday, start_time, end_time,
                ends_next_day, display_order
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    item.availability_id,
                    target_id,
                    item.weekday,
                    item.start_time,
                    item.end_time,
                    int(item.ends_next_day),
                    item.display_order,
                )
                for item in availability
            ],
        )

    def get_target_monthly_overrides(self, target_id: str) -> TargetMonthlyConditionOverrides:
        row = self._connection.execute(
            """
            SELECT ec.condition_type, mc.regular_hours_range_enabled, mc.regular_hours_min,
                   mc.regular_hours_max, mc.regular_hours_target_enabled,
                   mc.regular_hours_target, mc.regular_hours_tolerance,
                   mc.regular_days_range_enabled, mc.regular_days_min, mc.regular_days_max,
                   mc.fixed_days_off_enabled, mc.fixed_days_off, mc.days_off_source,
                   mc.hours_target_source, mc.condition_strength,
                   mc.public_work_auto_assignment, mc.monthly_public_work_limit,
                   mc.part_method, mc.part_monthly_hours_limit, mc.part_weekly_hours_limit,
                   mc.monthly_public_work_limit_mode
            FROM shift_targets st
            JOIN employment_categories ec USING (employment_category_id)
            JOIN monthly_conditions mc USING (shift_target_id)
            WHERE st.shift_target_id = ?
            """,
            (target_id,),
        ).fetchone()
        if row is None:
            raise ValueError("対象者または月間条件の上書きが見つかりません。")
        return TargetMonthlyConditionOverrides(
            condition_type=str(row[0]),
            regular_hours_range_enabled=None if row[1] is None else bool(row[1]),
            regular_hours_min=row[2],
            regular_hours_max=row[3],
            regular_hours_target_enabled=None if row[4] is None else bool(row[4]),
            regular_hours_target=row[5],
            regular_hours_tolerance=row[6],
            regular_days_range_enabled=None if row[7] is None else bool(row[7]),
            regular_days_min=None if row[8] is None else int(row[8]),
            regular_days_max=None if row[9] is None else int(row[9]),
            fixed_days_off_enabled=None if row[10] is None else bool(row[10]),
            fixed_days_off=None if row[11] is None else int(row[11]),
            days_off_source=None if row[12] is None else str(row[12]),
            hours_target_source=None if row[13] is None else str(row[13]),
            condition_strength=None if row[14] is None else str(row[14]),
            public_work_auto_assignment=None if row[15] is None else bool(row[15]),
            monthly_public_work_limit=None if row[16] is None else int(row[16]),
            monthly_public_work_limit_mode=None if row[20] is None else str(row[20]),
            part_method=None if row[17] is None else str(row[17]),
            part_monthly_hours_limit=None if row[18] is None else str(row[18]),
            part_weekly_hours_limit=None if row[19] is None else str(row[19]),
        )

    def save_target_monthly_overrides(
        self, target_id: str, values: TargetMonthlyConditionOverrides
    ) -> None:
        self._connection.execute(
            """
            UPDATE monthly_conditions SET
                regular_hours_range_enabled = ?, regular_hours_min = ?, regular_hours_max = ?,
                regular_hours_target_enabled = ?, regular_hours_target = ?,
                regular_hours_tolerance = ?, regular_days_range_enabled = ?,
                regular_days_min = ?, regular_days_max = ?, fixed_days_off_enabled = ?,
                fixed_days_off = ?, days_off_source = ?, hours_target_source = ?,
                condition_strength = ?, public_work_auto_assignment = ?,
                monthly_public_work_limit = ?, part_method = ?,
                part_monthly_hours_limit = ?, part_weekly_hours_limit = ?,
                monthly_public_work_limit_mode = ?
            WHERE shift_target_id = ?
            """,
            (
                _optional_bool(values.regular_hours_range_enabled),
                values.regular_hours_min,
                values.regular_hours_max,
                _optional_bool(values.regular_hours_target_enabled),
                values.regular_hours_target,
                values.regular_hours_tolerance,
                _optional_bool(values.regular_days_range_enabled),
                None if values.regular_days_min is None else str(values.regular_days_min),
                None if values.regular_days_max is None else str(values.regular_days_max),
                _optional_bool(values.fixed_days_off_enabled),
                None if values.fixed_days_off is None else str(values.fixed_days_off),
                values.days_off_source,
                values.hours_target_source,
                values.condition_strength,
                _optional_bool(values.public_work_auto_assignment),
                values.monthly_public_work_limit,
                values.part_method,
                values.part_monthly_hours_limit,
                values.part_weekly_hours_limit,
                values.monthly_public_work_limit_mode,
                target_id,
            ),
        )

    def list_shift_types(self) -> tuple[ShiftType, ...]:
        rows = self._connection.execute(
            """
            SELECT shift_type_id, name, abbreviation, category, has_working_hours,
                   start_time, end_time, ends_next_day, credited_hours_start,
                   credited_hours_next_day, conversion_value, counts_consecutive_days,
                   counts_as_legal_holiday, counts_as_day_off, counts_as_public_work,
                   is_default_holiday, fixed_preference, counts_for_staffing,
                   show_in_daily_report, display_color, display_order, is_active,
                   auto_assignable, paid_leave_half_units
            FROM shift_types ORDER BY display_order, name
            """
        )
        return tuple(self._shift_type(row) for row in rows)

    def save_shift_type(self, shift_type: ShiftType) -> None:
        self._write_shift_type(shift_type, update=True)

    def create_shift_type(self, shift_type: ShiftType) -> None:
        self._write_shift_type(shift_type, update=False)

    def clear_other_default_holiday_shift_types(self, shift_type_id: str) -> None:
        self._connection.execute(
            """
            UPDATE shift_types SET is_default_holiday = 0
            WHERE is_default_holiday = 1 AND shift_type_id != ?
            """,
            (shift_type_id,),
        )

    def _write_shift_type(self, shift_type: ShiftType, *, update: bool) -> None:
        values = (
            shift_type.name,
            shift_type.abbreviation,
            shift_type.category,
            int(shift_type.has_working_hours),
            shift_type.start_time,
            shift_type.end_time,
            int(shift_type.ends_next_day),
            shift_type.credited_hours_start,
            shift_type.credited_hours_next_day,
            shift_type.conversion_value,
            int(shift_type.counts_consecutive_days),
            int(shift_type.counts_as_legal_holiday),
            int(shift_type.counts_as_day_off),
            int(shift_type.counts_as_public_work),
            int(shift_type.is_default_holiday),
            int(shift_type.fixed_preference),
            int(shift_type.counts_for_staffing),
            int(shift_type.show_in_daily_report),
            shift_type.display_color,
            shift_type.display_order,
            int(shift_type.is_active),
            int(shift_type.auto_assignable),
            shift_type.paid_leave_half_units,
        )
        if update:
            self._connection.execute(
                """
                UPDATE shift_types SET
                    name = ?, abbreviation = ?, category = ?, has_working_hours = ?,
                    start_time = ?, end_time = ?, ends_next_day = ?,
                    credited_hours_start = ?, credited_hours_next_day = ?,
                    conversion_value = ?, counts_consecutive_days = ?,
                    counts_as_legal_holiday = ?, counts_as_day_off = ?,
                    counts_as_public_work = ?, is_default_holiday = ?,
                    fixed_preference = ?, counts_for_staffing = ?,
                    show_in_daily_report = ?, display_color = ?, display_order = ?,
                    is_active = ?, auto_assignable = ?, paid_leave_half_units = ?
                WHERE shift_type_id = ?
                """,
                (*values, shift_type.shift_type_id),
            )
        else:
            self._connection.execute(
                """
                INSERT INTO shift_types (
                    shift_type_id, name, abbreviation, category, has_working_hours,
                    start_time, end_time, ends_next_day, credited_hours_start,
                    credited_hours_next_day, conversion_value, counts_consecutive_days,
                    counts_as_legal_holiday, counts_as_day_off, counts_as_public_work,
                    is_default_holiday, fixed_preference, counts_for_staffing,
                    show_in_daily_report, display_color, display_order, is_active,
                    auto_assignable, paid_leave_half_units
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (shift_type.shift_type_id, *values),
            )
        self._connection.execute(
            "DELETE FROM shift_type_breaks WHERE shift_type_id = ?",
            (shift_type.shift_type_id,),
        )
        self._connection.executemany(
            """
            INSERT INTO shift_type_breaks (
                shift_type_break_id, shift_type_id, break_type, start_time,
                start_next_day, end_time, end_next_day, counts_for_staffing, display_order
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    item.shift_type_break_id or str(uuid.uuid4()),
                    shift_type.shift_type_id,
                    item.break_type,
                    item.start_time,
                    int(item.start_next_day),
                    item.end_time,
                    int(item.end_next_day),
                    int(item.counts_for_staffing),
                    item.display_order,
                )
                for item in shift_type.breaks
            ],
        )

    def _shift_type(self, row: tuple[object, ...]) -> ShiftType:
        identifier = str(row[0])
        breaks = tuple(
            ShiftTypeBreak(
                shift_type_break_id=str(item[0]),
                break_type=str(item[1]),
                start_time=str(item[2]),
                start_next_day=bool(item[3]),
                end_time=str(item[4]),
                end_next_day=bool(item[5]),
                counts_for_staffing=bool(item[6]),
                display_order=int(str(item[7])),
            )
            for item in self._connection.execute(
                """
                SELECT shift_type_break_id, break_type, start_time, start_next_day,
                       end_time, end_next_day, counts_for_staffing, display_order
                FROM shift_type_breaks WHERE shift_type_id = ?
                ORDER BY display_order, start_time
                """,
                (identifier,),
            )
        )
        return ShiftType(
            shift_type_id=identifier,
            name=str(row[1]),
            abbreviation=str(row[2]),
            category=str(row[3]),
            has_working_hours=bool(row[4]),
            start_time=None if row[5] is None else str(row[5]),
            end_time=None if row[6] is None else str(row[6]),
            ends_next_day=bool(row[7]),
            credited_hours_start=None if row[8] is None else str(row[8]),
            credited_hours_next_day=str(row[9]),
            conversion_value=str(row[10]),
            counts_consecutive_days=bool(row[11]),
            counts_as_legal_holiday=bool(row[12]),
            counts_as_day_off=bool(row[13]),
            counts_as_public_work=bool(row[14]),
            is_default_holiday=bool(row[15]),
            fixed_preference=bool(row[16]),
            counts_for_staffing=bool(row[17]),
            show_in_daily_report=bool(row[18]),
            display_color=str(row[19]),
            display_order=int(str(row[20])),
            is_active=bool(row[21]),
            breaks=breaks,
            auto_assignable=bool(row[22]),
            paid_leave_half_units=int(str(row[23])),
        )

    def list_day_types(self) -> tuple[DayType, ...]:
        return tuple(
            DayType(str(row[0]), str(row[1]), int(row[2]), bool(row[3]))
            for row in self._connection.execute(
                "SELECT day_type_id, name, display_order, is_active "
                "FROM day_types ORDER BY display_order, name"
            )
        )

    def save_day_type(self, day_type: DayType, *, is_new: bool) -> None:
        if is_new:
            self._connection.execute(
                """
                INSERT INTO day_types (day_type_id, name, display_order, is_active)
                VALUES (?, ?, ?, ?)
                """,
                (
                    day_type.day_type_id,
                    day_type.name,
                    day_type.display_order,
                    int(day_type.is_active),
                ),
            )
        else:
            cursor = self._connection.execute(
                """
                UPDATE day_types SET name = ?, display_order = ?, is_active = ?
                WHERE day_type_id = ?
                """,
                (
                    day_type.name,
                    day_type.display_order,
                    int(day_type.is_active),
                    day_type.day_type_id,
                ),
            )
            if cursor.rowcount != 1:
                raise ValueError("日区分が見つかりません。")

    def list_fiscal_years(self) -> tuple[FiscalYear, ...]:
        return tuple(
            FiscalYear(str(row[0]), int(row[1]), str(row[2]), str(row[3]), str(row[4]))
            for row in self._connection.execute(
                """
                SELECT fiscal_year_id, identification_year, start_date, end_date, created_at
                FROM fiscal_years ORDER BY start_date
                """
            )
        )

    def get_fiscal_year(self, fiscal_year_id: str) -> FiscalYear | None:
        row = self._connection.execute(
            """
            SELECT fiscal_year_id, identification_year, start_date, end_date, created_at
            FROM fiscal_years WHERE fiscal_year_id = ?
            """,
            (fiscal_year_id,),
        ).fetchone()
        if row is None:
            return None
        return FiscalYear(str(row[0]), int(row[1]), str(row[2]), str(row[3]), str(row[4]))

    def create_fiscal_year(
        self,
        fiscal_year: FiscalYear,
        rules: tuple[CalendarWeekdayRule, ...],
        days: tuple[CalendarDay, ...],
    ) -> None:
        self._connection.execute(
            """
            INSERT INTO fiscal_years (
                fiscal_year_id, identification_year, start_date, end_date, created_at
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (
                fiscal_year.fiscal_year_id,
                fiscal_year.identification_year,
                fiscal_year.start_date,
                fiscal_year.end_date,
                fiscal_year.created_at,
            ),
        )
        self._connection.executemany(
            """
            INSERT INTO calendar_weekday_rules (fiscal_year_id, rule_type, weekday, day_type_id)
            VALUES (?, ?, ?, ?)
            """,
            [
                (fiscal_year.fiscal_year_id, rule.rule_type, rule.weekday, rule.day_type_id)
                for rule in rules
            ],
        )
        self._connection.executemany(
            """
            INSERT INTO calendar_days (
                calendar_day_id, fiscal_year_id, calendar_date, day_type_id,
                is_holiday, holiday_name, is_day_type_overridden
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    day.calendar_day_id,
                    day.fiscal_year_id,
                    day.calendar_date,
                    day.day_type_id,
                    int(day.is_holiday),
                    day.holiday_name,
                    int(day.is_day_type_overridden),
                )
                for day in days
            ],
        )

    def list_calendar_rules(self, fiscal_year_id: str) -> tuple[CalendarWeekdayRule, ...]:
        return tuple(
            CalendarWeekdayRule(str(row[0]), int(row[1]), str(row[2]))
            for row in self._connection.execute(
                """
                SELECT rule_type, weekday, day_type_id FROM calendar_weekday_rules
                WHERE fiscal_year_id = ? ORDER BY rule_type, weekday
                """,
                (fiscal_year_id,),
            )
        )

    def save_calendar_rules(
        self, fiscal_year_id: str, rules: tuple[CalendarWeekdayRule, ...]
    ) -> None:
        self._connection.execute(
            "DELETE FROM calendar_weekday_rules WHERE fiscal_year_id = ?",
            (fiscal_year_id,),
        )
        self._connection.executemany(
            """
            INSERT INTO calendar_weekday_rules (fiscal_year_id, rule_type, weekday, day_type_id)
            VALUES (?, ?, ?, ?)
            """,
            [(fiscal_year_id, rule.rule_type, rule.weekday, rule.day_type_id) for rule in rules],
        )

    def list_calendar_days(self, fiscal_year_id: str) -> tuple[CalendarDay, ...]:
        return tuple(
            CalendarDay(
                str(row[0]),
                str(row[1]),
                str(row[2]),
                str(row[3]),
                bool(row[4]),
                None if row[5] is None else str(row[5]),
                bool(row[6]),
            )
            for row in self._connection.execute(
                """
                SELECT calendar_day_id, fiscal_year_id, calendar_date, day_type_id,
                       is_holiday, holiday_name, is_day_type_overridden
                FROM calendar_days WHERE fiscal_year_id = ? ORDER BY calendar_date
                """,
                (fiscal_year_id,),
            )
        )

    def save_calendar_day(self, calendar_day: CalendarDay) -> None:
        cursor = self._connection.execute(
            """
            UPDATE calendar_days SET day_type_id = ?, is_holiday = ?, holiday_name = ?,
                                     is_day_type_overridden = ?
            WHERE calendar_day_id = ?
            """,
            (
                calendar_day.day_type_id,
                int(calendar_day.is_holiday),
                calendar_day.holiday_name,
                int(calendar_day.is_day_type_overridden),
                calendar_day.calendar_day_id,
            ),
        )
        if cursor.rowcount != 1:
            raise ValueError("カレンダーの日付が見つかりません。")

    def list_calendar_month_values(self, fiscal_year_id: str) -> tuple[CalendarMonthValue, ...]:
        return tuple(
            CalendarMonthValue(int(row[0]), str(row[1]), int(row[2]), str(row[3]))
            for row in self._connection.execute(
                """
                SELECT month, employment_category_id, prescribed_days_off, prescribed_work_hours
                FROM calendar_monthly_values WHERE fiscal_year_id = ?
                ORDER BY month, employment_category_id
                """,
                (fiscal_year_id,),
            )
        )

    def save_calendar_month_value(
        self,
        fiscal_year_id: str,
        value: CalendarMonthValue | None,
        *,
        month: int,
        employment_category_id: str,
    ) -> None:
        if value is None:
            self._connection.execute(
                """
                DELETE FROM calendar_monthly_values
                WHERE fiscal_year_id = ? AND month = ? AND employment_category_id = ?
                """,
                (fiscal_year_id, month, employment_category_id),
            )
            return
        self._connection.execute(
            """
            INSERT INTO calendar_monthly_values (
                fiscal_year_id, month, employment_category_id,
                prescribed_days_off, prescribed_work_hours
            ) VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(fiscal_year_id, month, employment_category_id) DO UPDATE SET
                prescribed_days_off = excluded.prescribed_days_off,
                prescribed_work_hours = excluded.prescribed_work_hours
            """,
            (
                fiscal_year_id,
                value.month,
                value.employment_category_id,
                value.prescribed_days_off,
                value.prescribed_work_hours,
            ),
        )

    def replace_calendar_month_values(
        self, fiscal_year_id: str, values: tuple[CalendarMonthValue, ...]
    ) -> None:
        self._connection.execute(
            "DELETE FROM calendar_monthly_values WHERE fiscal_year_id = ?",
            (fiscal_year_id,),
        )
        self._connection.executemany(
            """
            INSERT INTO calendar_monthly_values (
                fiscal_year_id, month, employment_category_id,
                prescribed_days_off, prescribed_work_hours
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (
                (
                    fiscal_year_id,
                    item.month,
                    item.employment_category_id,
                    item.prescribed_days_off,
                    item.prescribed_work_hours,
                )
                for item in values
            ),
        )

    def list_staffing_requirements(self, day_type_id: str) -> tuple[StaffingRequirement, ...]:
        return tuple(
            StaffingRequirement(int(row[0]), int(row[1]), None if row[2] is None else int(row[2]))
            for row in self._connection.execute(
                """
                SELECT interval_index, minimum_staff, maximum_staff
                FROM staffing_requirements WHERE day_type_id = ? ORDER BY interval_index
                """,
                (day_type_id,),
            )
        )

    def save_staffing_requirements(
        self, day_type_id: str, requirements: tuple[StaffingRequirement, ...]
    ) -> None:
        self._connection.execute(
            "DELETE FROM staffing_requirements WHERE day_type_id = ?",
            (day_type_id,),
        )
        self._connection.executemany(
            """
            INSERT INTO staffing_requirements (
                day_type_id, interval_index, minimum_staff, maximum_staff
            ) VALUES (?, ?, ?, ?)
            """,
            [
                (
                    day_type_id,
                    item.interval_index,
                    item.minimum_staff,
                    item.maximum_staff,
                )
                for item in requirements
            ],
        )

    def list_staffing_attribute_requirements(
        self, day_type_id: str, attribute_id: str
    ) -> tuple[StaffingAttributeRequirement, ...]:
        return tuple(
            StaffingAttributeRequirement(str(row[1]), int(row[0]), int(row[2]))
            for row in self._connection.execute(
                """
                SELECT interval_index, attribute_id, minimum_staff
                FROM staffing_attribute_requirements
                WHERE day_type_id = ? AND attribute_id = ? ORDER BY interval_index
                """,
                (day_type_id, attribute_id),
            )
        )

    def save_staffing_attribute_requirements(
        self,
        day_type_id: str,
        attribute_id: str,
        requirements: tuple[StaffingAttributeRequirement, ...],
    ) -> None:
        self._connection.execute(
            """
            DELETE FROM staffing_attribute_requirements
            WHERE day_type_id = ? AND attribute_id = ?
            """,
            (day_type_id, attribute_id),
        )
        self._connection.executemany(
            """
            INSERT INTO staffing_attribute_requirements (
                day_type_id, attribute_id, interval_index, minimum_staff
            ) VALUES (?, ?, ?, ?)
            """,
            [
                (day_type_id, attribute_id, item.interval_index, item.minimum_staff)
                for item in requirements
            ],
        )

    def list_staffing_date_overrides(self, fiscal_year_id: str) -> tuple[StaffingDateOverride, ...]:
        output: list[StaffingDateOverride] = []
        rows = self._connection.execute(
            """
            SELECT sdo.calendar_day_id, sdo.requirements_json
            FROM staffing_date_overrides sdo
            JOIN calendar_days cd USING (calendar_day_id)
            WHERE cd.fiscal_year_id = ? ORDER BY cd.calendar_date
            """,
            (fiscal_year_id,),
        )
        for calendar_day_id, requirements_json in rows:
            raw_requirements = json.loads(requirements_json)
            requirements = tuple(
                StaffingRequirement(index, int(item[0]), None if item[1] is None else int(item[1]))
                for index, item in enumerate(raw_requirements)
            )
            attribute_requirements: list[StaffingAttributeRequirement] = []
            for attribute_id, values_json in self._connection.execute(
                """
                SELECT attribute_id, requirements_json
                FROM staffing_date_attribute_overrides WHERE calendar_day_id = ?
                ORDER BY attribute_id
                """,
                (calendar_day_id,),
            ):
                for index, minimum in enumerate(json.loads(values_json)):
                    attribute_requirements.append(
                        StaffingAttributeRequirement(str(attribute_id), index, int(minimum))
                    )
            output.append(
                StaffingDateOverride(
                    str(calendar_day_id),
                    requirements,
                    tuple(attribute_requirements),
                )
            )
        return tuple(output)

    def save_staffing_date_override(
        self,
        calendar_day_id: str,
        requirements: tuple[StaffingRequirement, ...],
        attribute_requirements: tuple[StaffingAttributeRequirement, ...],
    ) -> None:
        serialized = json.dumps(
            [[item.minimum_staff, item.maximum_staff] for item in requirements],
            separators=(",", ":"),
        )
        self._connection.execute(
            """
            INSERT INTO staffing_date_overrides (calendar_day_id, requirements_json)
            VALUES (?, ?)
            ON CONFLICT(calendar_day_id) DO UPDATE SET
                requirements_json = excluded.requirements_json
            """,
            (calendar_day_id, serialized),
        )
        self._connection.execute(
            "DELETE FROM staffing_date_attribute_overrides WHERE calendar_day_id = ?",
            (calendar_day_id,),
        )
        grouped: dict[str, list[int | None]] = {}
        for item in attribute_requirements:
            values = grouped.setdefault(item.attribute_id, [None] * 48)
            values[item.interval_index] = item.minimum_staff
        self._connection.executemany(
            """
            INSERT INTO staffing_date_attribute_overrides (
                calendar_day_id, attribute_id, requirements_json
            ) VALUES (?, ?, ?)
            """,
            [
                (calendar_day_id, attribute_id, json.dumps(values, separators=(",", ":")))
                for attribute_id, values in sorted(grouped.items())
            ],
        )

    def delete_staffing_date_override(self, calendar_day_id: str) -> None:
        self._connection.execute(
            "DELETE FROM staffing_date_overrides WHERE calendar_day_id = ?",
            (calendar_day_id,),
        )

    def list_support_slots(self, start_date: str, end_date: str) -> tuple[SupportSlot, ...]:
        identifiers = tuple(
            str(row[0])
            for row in self._connection.execute(
                """
                SELECT support_slot_id FROM support_slots
                WHERE slot_date >= ? AND slot_date < ?
                ORDER BY slot_date, start_time, source_name, support_slot_id
                """,
                (start_date, end_date),
            )
        )
        return tuple(
            slot
            for identifier in identifiers
            if (slot := self.get_support_slot(identifier)) is not None
        )

    def get_support_slot(self, support_slot_id: str) -> SupportSlot | None:
        row = self._connection.execute(
            """
            SELECT support_slot_id, slot_date, start_time, end_time, staff_count,
                   source_name, staff_name, notes, status, created_at, updated_at
            FROM support_slots WHERE support_slot_id = ?
            """,
            (support_slot_id,),
        ).fetchone()
        if row is None:
            return None
        attributes = tuple(
            str(attribute_id)
            for (attribute_id,) in self._connection.execute(
                """
                SELECT attribute_id FROM support_slot_attributes
                WHERE support_slot_id = ? ORDER BY attribute_id
                """,
                (support_slot_id,),
            )
        )
        return SupportSlot(
            str(row[0]),
            str(row[1]),
            str(row[2]),
            str(row[3]),
            int(row[4]),
            str(row[5]),
            None if row[6] is None else str(row[6]),
            str(row[7]),
            str(row[8]),
            attributes,
            str(row[9]),
            str(row[10]),
        )

    def save_support_slot(self, slot: SupportSlot, *, is_new: bool) -> None:
        if is_new:
            self._connection.execute(
                """
                INSERT INTO support_slots (
                    support_slot_id, slot_date, start_time, end_time, staff_count,
                    source_name, staff_name, notes, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    slot.support_slot_id,
                    slot.slot_date,
                    slot.start_time,
                    slot.end_time,
                    slot.staff_count,
                    slot.source_name,
                    slot.staff_name,
                    slot.notes,
                    slot.status,
                    slot.created_at,
                    slot.updated_at,
                ),
            )
        else:
            self._connection.execute(
                """
                UPDATE support_slots
                SET slot_date = ?, start_time = ?, end_time = ?, staff_count = ?,
                    source_name = ?, staff_name = ?, notes = ?, status = ?, updated_at = ?
                WHERE support_slot_id = ?
                """,
                (
                    slot.slot_date,
                    slot.start_time,
                    slot.end_time,
                    slot.staff_count,
                    slot.source_name,
                    slot.staff_name,
                    slot.notes,
                    slot.status,
                    slot.updated_at,
                    slot.support_slot_id,
                ),
            )
        self._connection.execute(
            "DELETE FROM support_slot_attributes WHERE support_slot_id = ?",
            (slot.support_slot_id,),
        )
        self._connection.executemany(
            """
            INSERT INTO support_slot_attributes (support_slot_id, attribute_id)
            VALUES (?, ?)
            """,
            ((slot.support_slot_id, attribute_id) for attribute_id in slot.attribute_ids),
        )

    def delete_support_slot(self, support_slot_id: str) -> None:
        self._connection.execute(
            "DELETE FROM support_slot_attributes WHERE support_slot_id = ?",
            (support_slot_id,),
        )
        self._connection.execute(
            "DELETE FROM support_slots WHERE support_slot_id = ?",
            (support_slot_id,),
        )

    def list_constraint_rules(self) -> tuple[ConstraintRule, ...]:
        rules: list[ConstraintRule] = []
        for row in self._connection.execute(
            """
            SELECT constraint_rule_id, rule_type, target_scope, target_id, strength,
                   priority, is_active, display_order, argument_integer
            FROM constraint_rules ORDER BY display_order, constraint_rule_id
            """
        ):
            identifier = str(row[0])
            shift_refs = tuple(
                (str(role), str(shift_type_id))
                for role, shift_type_id in self._connection.execute(
                    """
                    SELECT role, shift_type_id FROM constraint_rule_shift_types
                    WHERE constraint_rule_id = ? ORDER BY role, shift_type_id
                    """,
                    (identifier,),
                )
            )
            attribute_refs = tuple(
                (str(role), str(attribute_id))
                for role, attribute_id in self._connection.execute(
                    """
                    SELECT role, attribute_id FROM constraint_rule_attributes
                    WHERE constraint_rule_id = ? ORDER BY role, attribute_id
                    """,
                    (identifier,),
                )
            )
            rules.append(
                ConstraintRule(
                    identifier,
                    str(row[1]),
                    str(row[2]),
                    None if row[3] is None else str(row[3]),
                    str(row[4]),
                    None if row[5] is None else int(row[5]),
                    bool(row[6]),
                    int(row[7]),
                    None if row[8] is None else int(row[8]),
                    shift_refs,
                    attribute_refs,
                )
            )
        return tuple(rules)

    def save_constraint_rule(self, rule: ConstraintRule, *, is_new: bool) -> None:
        values = (
            rule.rule_type,
            rule.target_scope,
            rule.target_id,
            rule.strength,
            rule.priority,
            int(rule.is_active),
            rule.display_order,
            rule.argument_integer,
        )
        if is_new:
            self._connection.execute(
                """
                INSERT INTO constraint_rules (
                    constraint_rule_id, rule_type, target_scope, target_id, strength,
                    priority, is_active, display_order, argument_integer, argument_decimal
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
                """,
                (rule.constraint_rule_id, *values),
            )
        else:
            self._connection.execute(
                """
                UPDATE constraint_rules
                SET rule_type = ?, target_scope = ?, target_id = ?, strength = ?,
                    priority = ?, is_active = ?, display_order = ?, argument_integer = ?,
                    argument_decimal = NULL
                WHERE constraint_rule_id = ?
                """,
                (*values, rule.constraint_rule_id),
            )
        self._connection.execute(
            "DELETE FROM constraint_rule_shift_types WHERE constraint_rule_id = ?",
            (rule.constraint_rule_id,),
        )
        self._connection.execute(
            "DELETE FROM constraint_rule_attributes WHERE constraint_rule_id = ?",
            (rule.constraint_rule_id,),
        )
        self._connection.executemany(
            """
            INSERT INTO constraint_rule_shift_types
            (constraint_rule_id, shift_type_id, role) VALUES (?, ?, ?)
            """,
            (
                (rule.constraint_rule_id, shift_type_id, role)
                for role, shift_type_id in rule.shift_type_refs
            ),
        )
        self._connection.executemany(
            """
            INSERT INTO constraint_rule_attributes
            (constraint_rule_id, attribute_id, role) VALUES (?, ?, ?)
            """,
            (
                (rule.constraint_rule_id, attribute_id, role)
                for role, attribute_id in rule.attribute_refs
            ),
        )

    def list_labor_law_warning_rules(self) -> tuple[LaborLawWarningRule, ...]:
        return tuple(
            LaborLawWarningRule(
                str(row[0]),
                bool(row[1]),
                None if row[2] is None else str(row[2]),
            )
            for row in self._connection.execute(
                """
                SELECT rule_type, is_active, threshold_decimal
                FROM labor_law_warning_rules ORDER BY rule_type
                """
            )
        )

    def save_labor_law_warning_rules(self, rules: tuple[LaborLawWarningRule, ...]) -> None:
        self._connection.executemany(
            """
            UPDATE labor_law_warning_rules
            SET is_active = ?, threshold_decimal = ?
            WHERE rule_type = ?
            """,
            ((int(rule.is_active), rule.threshold_decimal, rule.rule_type) for rule in rules),
        )


def _optional_bool(value: bool | None) -> int | None:
    return None if value is None else int(value)
