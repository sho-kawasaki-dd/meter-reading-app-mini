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

SCHEMA_VERSION = 2
_SCHEMA_FILES = {1: "schema_v1.sql", 2: "schema.sql"}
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
    return [
        (
            str(row[0]),
            str(row[1]),
            str(row[2]),
            _QUOTED_TABLE_NAME.sub(r"\1 \2", str(row[3])),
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
                   ) = 'regular' THEN 'inherit'
                   ELSE NULL
               END
        FROM monthly_conditions mc
        """
    )
    connection.execute("DROP TABLE monthly_conditions")
    connection.execute("ALTER TABLE monthly_conditions_v2 RENAME TO monthly_conditions")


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
