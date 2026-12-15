from __future__ import annotations

import sqlite3
import uuid


def _id() -> str:
    return str(uuid.uuid4())


def insert_initial_data(connection: sqlite3.Connection) -> None:
    shift_type_columns = {
        str(row[1]) for row in connection.execute("PRAGMA table_info(shift_types)")
    }
    has_auto_assignable = "auto_assignable" in shift_type_columns
    has_paid_leave_half_units = "paid_leave_half_units" in shift_type_columns
    has_objective_weights = connection.execute(
        "SELECT EXISTS(SELECT 1 FROM sqlite_master "
        "WHERE type = 'table' AND name = 'shift_objective_weights')"
    ).fetchone() == (1,)

    connection.execute(
        """
        INSERT INTO shift_settings
        VALUES (1, 4, 6, NULL, 'weekly_one', NULL, '0.5', 10, 4, 3, 2, 1)
        """
    )

    categories = {
        "regular": _id(),
        "part": _id(),
    }
    connection.executemany(
        "INSERT INTO employment_categories VALUES (?, ?, ?, ?, 1)",
        [
            (categories["regular"], "正社員", "regular", 0),
            (categories["part"], "パートタイマー", "part", 1),
        ],
    )
    connection.executemany(
        """
        INSERT INTO monthly_conditions (
            monthly_condition_id, employment_category_id, shift_target_id,
            days_off_source, hours_target_source, condition_strength,
            public_work_auto_assignment, monthly_public_work_limit, part_method
        ) VALUES (?, ?, NULL, 'calendar', 'calendar', 'preferred', 0, NULL, ?)
        """,
        [
            (_id(), categories["regular"], None),
            (_id(), categories["part"], "regular"),
        ],
    )

    day_types = {"平日": _id(), "休日": _id()}
    connection.executemany(
        "INSERT INTO day_types VALUES (?, ?, ?, 1)",
        [(day_types["平日"], "平日", 0), (day_types["休日"], "休日", 1)],
    )

    type_specs = [
        ("日勤", "日", "work", 1, None, "1", 1, 0, 0, 0, 0, 0, 1, 1, 0),
        ("宿直", "宿", "work", 1, None, "1", 1, 0, 0, 0, 0, 0, 1, 1, 0),
        ("明休", "明", "after_night", 0, "0", "1", 0, 0, 0, 0, 0, 0, 0, 1, 0),
        ("明残", "残", "after_night", 1, None, "1", 1, 0, 0, 0, 0, 0, 1, 1, 0),
        ("夜勤", "夜", "work", 1, None, "1", 1, 0, 0, 0, 0, 0, 1, 1, 0),
        ("公休", "休", "day_off", 0, "0", "0", 0, 1, 1, 0, 1, 0, 0, 0, 0),
        ("公出", "出", "work", 1, None, "1", 1, 0, 1, 1, 0, 0, 1, 1, 0),
        ("有休", "有", "leave", 0, None, "1", 0, 1, 0, 0, 0, 1, 0, 0, 2),
        ("半休・午前", "前", "leave", 1, None, "1", 1, 0, 0, 0, 0, 1, 1, 0, 1),
        ("半休・午後", "後", "leave", 1, None, "1", 1, 0, 0, 0, 0, 1, 1, 0, 1),
        ("特休", "特", "leave", 0, None, "1", 0, 1, 0, 0, 0, 1, 0, 0, 0),
        ("研修", "研", "work", 1, None, "1", 1, 0, 0, 0, 0, 0, 0, 1, 0),
        ("派遣応援", "派", "work", 1, None, "1", 1, 0, 0, 0, 0, 0, 0, 1, 0),
    ]
    shift_type_ids: dict[str, str] = {}
    shift_type_rows: list[tuple[object, ...]] = []
    for order, spec in enumerate(type_specs):
        (
            name,
            abbreviation,
            category,
            has_hours,
            credited_hours,
            conversion_value,
            counts_consecutive,
            legal_holiday,
            day_off,
            public_work,
            default_holiday,
            fixed_preference,
            staffing,
            daily_report,
            paid_leave_half_units,
        ) = spec
        shift_type_id = _id()
        shift_type_ids[name] = shift_type_id
        shift_type_rows.append(
            (
                shift_type_id,
                name,
                abbreviation,
                category,
                has_hours,
                None,
                None,
                0,
                credited_hours,
                "0",
                conversion_value,
                counts_consecutive,
                legal_holiday,
                day_off,
                public_work,
                default_holiday,
                fixed_preference,
                staffing,
                daily_report,
                "#FFFFFF",
                order,
                1,
                int(not (fixed_preference or (category == "work" and not staffing))),
                paid_leave_half_units,
            )
        )
    seeded_shift_types = [
        row if has_paid_leave_half_units else row[:-1] if has_auto_assignable else row[:-2]
        for row in shift_type_rows
    ]
    connection.executemany(
        "INSERT INTO shift_types VALUES ("
        + ",".join("?" for _ in range(len(seeded_shift_types[0])))
        + ")",
        seeded_shift_types,
    )

    rules = {
        "hours_balance": _id(),
        "preference_balance": _id(),
        "preference": _id(),
        "overnight_followup": _id(),
        "night_to_day": _id(),
    }
    connection.executemany(
        """
        INSERT INTO constraint_rules (
            constraint_rule_id, rule_type, target_scope, target_id, strength,
            priority, is_active, display_order, argument_integer, argument_decimal
        ) VALUES (?, ?, ?, ?, ?, ?, 1, ?, NULL, NULL)
        """,
        [
            (
                rules["hours_balance"],
                "work_hours_balance",
                "employment_category",
                categories["regular"],
                "preferred",
                2,
                0,
            ),
            (
                rules["preference_balance"],
                "preference_fulfillment_balance",
                "employment_category",
                categories["regular"],
                "preferred",
                2,
                1,
            ),
            (rules["preference"], "preference", "all", None, "preferred", 1, 2),
            (rules["overnight_followup"], "sequence", "all", None, "required", None, 3),
            (rules["night_to_day"], "sequence_forbidden", "all", None, "required", None, 4),
        ],
    )
    connection.executemany(
        "INSERT INTO constraint_rule_shift_types VALUES (?, ?, ?)",
        [
            (rules["overnight_followup"], shift_type_ids["宿直"], "previous"),
            (rules["overnight_followup"], shift_type_ids["明休"], "following"),
            (rules["overnight_followup"], shift_type_ids["明残"], "following"),
            (rules["night_to_day"], shift_type_ids["夜勤"], "previous"),
            (rules["night_to_day"], shift_type_ids["日勤"], "following"),
        ],
    )
    connection.executemany(
        "INSERT INTO labor_law_warning_rules VALUES (?, 1, ?)",
        [
            ("variable_working_hours_total", "40"),
            ("weekly_legal_holiday", None),
            ("part_weekly_hours", "40"),
        ],
    )
    if has_objective_weights:
        connection.executemany(
            "INSERT INTO shift_objective_weights VALUES (?, ?)",
            (
                ("staffing_shortage", 500_000_000_000_000),
                ("changed_cells", 500_000_000_000),
                ("public_work", 500_000_000),
                ("monthly_condition_deviation", 20_000),
                ("soft_rule_violation", 20_000),
                ("day_off_preference_high", 10_000),
                ("work_hour_balance_range", 20),
                ("day_off_preference_medium", 300),
                ("day_off_preference_low", 300),
                ("shift_type_want_high", 300),
                ("shift_type_want_medium", 300),
                ("shift_type_want_low", 300),
                ("shift_type_avoid_high", 300),
                ("shift_type_avoid_medium", 300),
                ("shift_type_avoid_low", 300),
                ("shift_avoidance", 4),
                ("staffing_excess", 1),
            ),
        )
