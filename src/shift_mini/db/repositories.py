from __future__ import annotations

import sqlite3
import uuid
from collections.abc import Generator
from contextlib import contextmanager

from shift_mini.core.errors import ShiftConflictError
from shift_mini.core.master_contracts import (
    Attribute,
    EmploymentCategory,
    MonthlyConditions,
    ShiftSettings,
)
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
                legal_holiday_mode = ?, four_week_start_date = ?, conversion_unit = ?
            WHERE singleton = 1
            """,
            (
                settings.fiscal_year_start_month,
                settings.week_start_day,
                settings.accounting_method,
                settings.legal_holiday_mode,
                settings.four_week_start_date,
                settings.conversion_unit,
            ),
        )

    def has_fiscal_years(self) -> bool:
        return self._connection.execute("SELECT EXISTS(SELECT 1 FROM fiscal_years)").fetchone() == (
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


def _optional_bool(value: bool | None) -> int | None:
    return None if value is None else int(value)
