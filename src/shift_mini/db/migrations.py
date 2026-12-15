from __future__ import annotations

import os
import re
import sqlite3
from contextlib import closing
from importlib.resources import files
from pathlib import Path
from tempfile import TemporaryDirectory

from shift_mini.db.bootstrap_seeds import insert_initial_data
from shift_mini.db.connection import connect, connect_readonly, transaction

SCHEMA_VERSION = 7
_SCHEMA_FILES = {
    1: "schema_v1.sql",
    2: "schema_v2.sql",
    3: "schema_v3.sql",
    4: "schema_v4.sql",
    5: "schema_v5.sql",
    6: "schema_v6.sql",
    7: "schema.sql",
}
_QUOTED_TABLE_NAME = re.compile(r'^(CREATE TABLE) "([a-z_]+)"')


class ShiftSchemaError(ValueError):
    pass


def _statements(sql: str) -> list[str]:
    statements: list[str] = []
    pending = ""
    for line in sql.splitlines(keepends=True):
        pending += line
        if sqlite3.complete_statement(pending):
            statements.append(pending.strip())
            pending = ""
    if pending.strip():
        raise ShiftSchemaError("シフト DB のスキーマ定義が不完全です。")
    return statements


def _schema_sql(version: int = SCHEMA_VERSION) -> str:
    schema_file = _SCHEMA_FILES.get(version)
    if schema_file is None:
        raise ShiftSchemaError(f"シフト DB のスキーマ版が未対応です: {version}")
    return files("shift_mini.db").joinpath(schema_file).read_text(encoding="utf-8")


def _schema_objects(connection: sqlite3.Connection) -> list[tuple[str, str, str, str]]:
    def normalized_sql(value: str) -> str:
        return " ".join(_QUOTED_TABLE_NAME.sub(r"\1 \2", value).split())

    return [
        (
            str(row[0]),
            str(row[1]),
            str(row[2]),
            normalized_sql(str(row[3])),
        )
        for row in connection.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_master "
            "WHERE name NOT GLOB 'sqlite_*' ORDER BY type, name"
        )
    ]


def _expected_schema(version: int) -> list[tuple[str, str, str, str]]:
    connection = sqlite3.connect(":memory:", autocommit=True)
    try:
        for statement in _statements(_schema_sql(version)):
            connection.execute(statement)
        return _schema_objects(connection)
    finally:
        connection.close()


SCHEMA_SPECS = {version: _expected_schema(version) for version in _SCHEMA_FILES}
SCHEMA_SPEC = SCHEMA_SPECS[SCHEMA_VERSION]
_TABLE_PATTERN = re.compile(r"CREATE TABLE ([a-z_]+) \(")


def read_schema_version(connection: sqlite3.Connection) -> int:
    row = connection.execute("PRAGMA user_version").fetchone()
    if row is None or type(row[0]) is not int:
        raise ShiftSchemaError(f"シフト DB のスキーマ版を取得できません: {row}")
    return row[0]


def validate_schema_version(connection: sqlite3.Connection, version: int) -> None:
    if version not in SCHEMA_SPECS:
        raise ShiftSchemaError(f"シフト DB のスキーマ版が未対応です: {version}")
    actual_version = read_schema_version(connection)
    if actual_version != version:
        raise ShiftSchemaError(
            f"シフト DB のスキーマ版が一致しません: expected={version}, actual={actual_version}"
        )
    if _schema_objects(connection) != SCHEMA_SPECS[version]:
        raise ShiftSchemaError(f"シフト DB のスキーマが v{version} の定義と一致しません。")
    if connection.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
        raise ShiftSchemaError("シフト DB の整合性検査に失敗しました。")
    if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise ShiftSchemaError("シフト DB の内部参照が不正です。")


def validate_schema(connection: sqlite3.Connection) -> None:
    validate_schema_version(connection, SCHEMA_VERSION)


def initialize_schema(connection: sqlite3.Connection) -> None:
    if connection.in_transaction:
        raise ShiftSchemaError("シフト DB の初期化はトランザクション外で行ってください。")
    version = read_schema_version(connection)
    if version == SCHEMA_VERSION:
        validate_schema(connection)
        return
    if version != 0 and version not in SCHEMA_SPECS:
        raise ShiftSchemaError(f"シフト DB のスキーマ版が未対応です: {version}")
    with transaction(connection):
        current_version = read_schema_version(connection)
        if current_version == 0:
            if _schema_objects(connection):
                raise ShiftSchemaError("版が未設定のシフト DB に既存スキーマがあります。")
            for statement in _statements(_schema_sql()):
                connection.execute(statement)
            insert_initial_data(connection)
            connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        else:
            while current_version < SCHEMA_VERSION:
                validate_schema_version(connection, current_version)
                if current_version == 1:
                    _migrate_v1_to_v2(connection)
                elif current_version == 2:
                    _migrate_v2_to_v3(connection)
                elif current_version == 3:
                    _migrate_v3_to_v4(connection)
                elif current_version == 4:
                    _migrate_v4_to_v5(connection)
                elif current_version == 5:
                    _migrate_v5_to_v6(connection)
                elif current_version == 6:
                    _migrate_v6_to_v7(connection)
                else:
                    raise ShiftSchemaError(f"シフト DB のスキーマ版が未対応です: {current_version}")
                current_version += 1
                connection.execute(f"PRAGMA user_version = {current_version}")
                validate_schema_version(connection, current_version)
        validate_schema(connection)


def _migrate_v1_to_v2(connection: sqlite3.Connection) -> None:
    create_statement = next(
        statement
        for statement in _statements(_schema_sql(2))
        if statement.startswith("CREATE TABLE monthly_conditions (")
    )
    connection.execute(
        create_statement.replace(
            "CREATE TABLE monthly_conditions (",
            "CREATE TABLE monthly_conditions_v2 (",
            1,
        )
    )
    connection.execute(
        """
        INSERT INTO monthly_conditions_v2
        SELECT mc.*,
               CASE
                   WHEN mc.shift_target_id IS NULL THEN NULL
                   WHEN (
                       SELECT ec.condition_type
                       FROM shift_targets st
                       JOIN employment_categories ec USING (employment_category_id)
                       WHERE st.shift_target_id = mc.shift_target_id
                   ) = 'regular' THEN
                       CASE WHEN mc.monthly_public_work_limit IS NULL
                            THEN 'inherit' ELSE 'fixed' END
                   ELSE NULL
               END
        FROM monthly_conditions mc
        """
    )
    connection.execute("DROP TABLE monthly_conditions")
    connection.execute("ALTER TABLE monthly_conditions_v2 RENAME TO monthly_conditions")


def _migrate_v2_to_v3(connection: sqlite3.Connection) -> None:
    new_tables = {"shift_months", "shift_month_targets", "shift_requests", "shift_assignments"}
    for statement in _statements(_schema_sql(3)):
        match = _TABLE_PATTERN.match(statement)
        if match is not None and match.group(1) in new_tables:
            connection.execute(statement)
    connection.execute(
        """
        UPDATE constraint_rules SET rule_type = 'sequence_forbidden'
        WHERE rule_type = 'sequence' AND target_scope = 'all' AND target_id IS NULL
          AND strength = 'required' AND priority IS NULL AND is_active = 1
          AND display_order = 4 AND argument_integer IS NULL AND argument_decimal IS NULL
          AND NOT EXISTS (
              SELECT 1 FROM constraint_rule_attributes a
              WHERE a.constraint_rule_id = constraint_rules.constraint_rule_id
          )
          AND (SELECT COUNT(*) FROM constraint_rule_shift_types r
               WHERE r.constraint_rule_id = constraint_rules.constraint_rule_id) = 2
          AND EXISTS (
              SELECT 1 FROM constraint_rule_shift_types r JOIN shift_types s USING (shift_type_id)
              WHERE r.constraint_rule_id = constraint_rules.constraint_rule_id
                AND r.role = 'previous' AND s.name = '夜勤'
          )
          AND EXISTS (
              SELECT 1 FROM constraint_rule_shift_types r JOIN shift_types s USING (shift_type_id)
              WHERE r.constraint_rule_id = constraint_rules.constraint_rule_id
                AND r.role = 'following' AND s.name = '日勤'
          )
        """
    )


def _migrate_v3_to_v4(connection: sqlite3.Connection) -> None:
    connection.execute(
        """
        ALTER TABLE shift_types
        ADD COLUMN auto_assignable INTEGER NOT NULL DEFAULT 1
            CHECK (auto_assignable IN (0, 1))
        """
    )
    connection.execute(
        """
        UPDATE shift_types SET auto_assignable = CASE
            WHEN fixed_preference = 1 OR (category = 'work' AND counts_for_staffing = 0)
            THEN 0 ELSE 1 END
        """
    )

    shift_months_sql = next(
        statement
        for statement in _statements(_schema_sql(4))
        if statement.startswith("CREATE TABLE shift_months (")
    )
    connection.execute(
        shift_months_sql.replace(
            "CREATE TABLE shift_months (",
            "CREATE TABLE shift_months_v4 (",
            1,
        )
    )
    connection.execute(
        """
        INSERT INTO shift_months_v4
        SELECT shift_month_id, target_month, status, snapshot_json,
               snapshot_format_version, snapshot_sha256, snapshot_at, created_at,
               updated_at, drafting_started_at
        FROM shift_months
        """
    )
    connection.execute("PRAGMA defer_foreign_keys = ON")
    connection.execute("DROP TABLE shift_months")
    connection.execute("ALTER TABLE shift_months_v4 RENAME TO shift_months")

    statements = _statements(_schema_sql(4))
    for statement in statements:
        match = _TABLE_PATTERN.match(statement)
        if (
            match is not None
            and match.group(1) in {"shift_objective_weights", "shift_generation_runs"}
        ) or statement.startswith("CREATE INDEX shift_generation_runs_by_month"):
            connection.execute(statement)
    connection.executemany(
        "INSERT INTO shift_objective_weights VALUES (?, ?)",
        _DEFAULT_OBJECTIVE_WEIGHTS,
    )


def _migrate_v4_to_v5(connection: sqlite3.Connection) -> None:
    connection.execute("ALTER TABLE shift_generation_runs ADD COLUMN snapshot_json TEXT")
    connection.execute(
        """
        UPDATE shift_generation_runs
        SET snapshot_json = (
            SELECT snapshot_json FROM shift_months
            WHERE shift_month_id = shift_generation_runs.shift_month_id
              AND snapshot_sha256 = shift_generation_runs.snapshot_sha256
        )
        """
    )


def _migrate_v5_to_v6(connection: sqlite3.Connection) -> None:
    connection.execute(
        "CREATE TEMP TABLE _shift_v6_month_targets AS SELECT * FROM shift_month_targets"
    )
    connection.execute(
        "CREATE TEMP TABLE _shift_v6_generation_runs AS SELECT * FROM shift_generation_runs"
    )
    shift_months_sql = next(
        statement
        for statement in _statements(_schema_sql(6))
        if statement.startswith("CREATE TABLE shift_months (")
    )
    connection.execute(
        shift_months_sql.replace(
            "CREATE TABLE shift_months (",
            "CREATE TABLE shift_months_v6 (",
            1,
        )
    )
    connection.execute(
        """
        INSERT INTO shift_months_v6 (
            shift_month_id, target_month, status, snapshot_json,
            snapshot_format_version, snapshot_sha256, snapshot_at, created_at,
            updated_at, drafting_started_at, revision_started_at
        )
        SELECT shift_month_id, target_month, status, snapshot_json,
               snapshot_format_version, snapshot_sha256, snapshot_at, created_at,
               updated_at, drafting_started_at, NULL
        FROM shift_months
        """
    )
    connection.execute("PRAGMA defer_foreign_keys = ON")
    connection.execute("DROP TABLE shift_months")
    connection.execute("ALTER TABLE shift_months_v6 RENAME TO shift_months")
    connection.execute("INSERT INTO shift_month_targets SELECT * FROM _shift_v6_month_targets")
    connection.execute("INSERT INTO shift_generation_runs SELECT * FROM _shift_v6_generation_runs")
    connection.execute("DROP TABLE _shift_v6_month_targets")
    connection.execute("DROP TABLE _shift_v6_generation_runs")

    new_tables = {
        "shift_month_versions",
        "shift_version_targets",
        "shift_version_assignments",
        "shift_version_requests",
        "shift_version_assignment_changes",
        "shift_version_support_slots",
        "shift_version_support_changes",
        "shift_exports",
    }
    for statement in _statements(_schema_sql(6)):
        match = _TABLE_PATTERN.match(statement)
        if (
            match is not None
            and match.group(1) in new_tables
            or statement.startswith(
                ("CREATE INDEX shift_month_versions_by_date", "CREATE INDEX shift_exports_by_month")
            )
        ):
            connection.execute(statement)


def _migrate_v6_to_v7(connection: sqlite3.Connection) -> None:
    connection.execute(
        """
        ALTER TABLE shift_types
        ADD COLUMN paid_leave_half_units INTEGER NOT NULL DEFAULT 0
            CHECK (paid_leave_half_units IN (0, 1, 2))
        """
    )
    connection.execute(
        """
        UPDATE shift_types
        SET paid_leave_half_units = CASE name
            WHEN '有休' THEN 2
            WHEN '半休・午前' THEN 1
            WHEN '半休・午後' THEN 1
            ELSE 0
        END
        """
    )
    connection.execute("PRAGMA defer_foreign_keys = ON")
    preserved_tables = (
        "shift_month_targets",
        "shift_requests",
        "shift_assignments",
        "shift_generation_runs",
        "shift_month_versions",
        "shift_version_targets",
        "shift_version_assignments",
        "shift_version_requests",
        "shift_version_assignment_changes",
        "shift_version_support_slots",
        "shift_version_support_changes",
        "shift_exports",
    )
    for table in preserved_tables:
        connection.execute(f"CREATE TEMP TABLE _shift_v7_{table} AS SELECT * FROM {table}")
    connection.execute(
        """
        UPDATE shift_month_versions
        SET previous_month_id = NULL, previous_version = NULL,
            next_month_id = NULL, next_version = NULL
        """
    )
    connection.execute("DELETE FROM shift_month_versions")
    connection.execute("DELETE FROM shift_month_targets")
    connection.execute("DELETE FROM shift_generation_runs")
    connection.execute("DELETE FROM shift_exports")
    connection.execute("CREATE TEMP TABLE _shift_v7_months AS SELECT * FROM shift_months")
    shift_months_sql = next(
        statement
        for statement in _statements(_schema_sql(7))
        if statement.startswith("CREATE TABLE shift_months (")
    )
    connection.execute(
        shift_months_sql.replace(
            "CREATE TABLE shift_months (",
            "CREATE TABLE shift_months_v7 (",
            1,
        )
    )
    connection.execute("INSERT INTO shift_months_v7 SELECT * FROM _shift_v7_months")
    connection.execute("DROP TABLE shift_months")
    connection.execute("ALTER TABLE shift_months_v7 RENAME TO shift_months")
    for table in preserved_tables:
        connection.execute(f"INSERT INTO {table} SELECT * FROM _shift_v7_{table}")
        connection.execute(f"DROP TABLE _shift_v7_{table}")
    connection.execute("DROP TABLE _shift_v7_months")


_DEFAULT_OBJECTIVE_WEIGHTS = (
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
)


def open_database(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = connect(path)
    try:
        initialize_schema(connection)
        return connection
    except BaseException:
        connection.close()
        raise


def create_database(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".shift-db-", dir=path.parent) as directory:
        candidate = Path(directory) / path.name
        with closing(connect(candidate)) as connection:
            initialize_schema(connection)
            validate_schema(connection)
        if path.exists():
            raise FileExistsError(f"シフト DB は既に存在します: {path}")
        if os.name == "nt":
            os.rename(candidate, path)
        else:
            os.replace(candidate, path)


def open_database_readonly(path: Path) -> sqlite3.Connection:
    connection = connect_readonly(path)
    try:
        validate_schema(connection)
        return connection
    except BaseException:
        connection.close()
        raise
