from __future__ import annotations

import os
import sqlite3
from contextlib import closing
from importlib.resources import files
from pathlib import Path
from tempfile import TemporaryDirectory

SCHEMA_VERSION = 1


class WorkLogSchemaError(ValueError):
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
        raise WorkLogSchemaError("業務日誌 DB のスキーマ定義が不完全です。")
    return statements


def _schema_sql() -> str:
    return files("work_log_mini.db").joinpath("schema.sql").read_text(encoding="utf-8")


def _schema_objects(connection: sqlite3.Connection) -> list[tuple[str, str, str, str]]:
    return [
        (str(row[0]), str(row[1]), str(row[2]), str(row[3]))
        for row in connection.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_master "
            "WHERE name NOT GLOB 'sqlite_*' ORDER BY type, name"
        )
    ]


def _expected_schema() -> list[tuple[str, str, str, str]]:
    connection = sqlite3.connect(":memory:", autocommit=True)
    try:
        for statement in _statements(_schema_sql()):
            connection.execute(statement)
        return _schema_objects(connection)
    finally:
        connection.close()


SCHEMA_SPEC = _expected_schema()


def validate_schema(connection: sqlite3.Connection) -> None:
    version = connection.execute("PRAGMA user_version").fetchone()
    if version != (SCHEMA_VERSION,):
        raise WorkLogSchemaError(f"業務日誌 DB のスキーマ版が未対応です: {version}")
    if _schema_objects(connection) != SCHEMA_SPEC:
        raise WorkLogSchemaError("業務日誌 DB のスキーマが版の定義と一致しません。")
    if connection.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
        raise WorkLogSchemaError("業務日誌 DB の整合性検査に失敗しました。")
    if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise WorkLogSchemaError("業務日誌 DB の内部参照が不正です。")


def initialize_schema(connection: sqlite3.Connection) -> None:
    if connection.in_transaction:
        raise WorkLogSchemaError("業務日誌 DB の初期化はトランザクション外で行ってください。")
    version = connection.execute("PRAGMA user_version").fetchone()
    if version is None:
        raise WorkLogSchemaError("業務日誌 DB のスキーマ版を取得できません。")
    if version[0] != 0:
        validate_schema(connection)
        return
    connection.execute("BEGIN IMMEDIATE")
    try:
        if connection.execute("PRAGMA user_version").fetchone() != (0,) or _schema_objects(
            connection
        ):
            raise WorkLogSchemaError("版が未設定の業務日誌 DB に既存スキーマがあります。")
        for statement in _statements(_schema_sql()):
            connection.execute(statement)
        connection.execute("INSERT INTO work_log_settings (singleton) VALUES (1)")
        validate_schema(connection)
        connection.execute("COMMIT")
    except BaseException:
        if connection.in_transaction:
            connection.execute("ROLLBACK")
        raise


def open_database(path: Path) -> sqlite3.Connection:
    from work_log_mini.db.connection import connect

    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        create_database(path)
    connection = connect(path)
    try:
        initialize_schema(connection)
        return connection
    except BaseException:
        connection.close()
        raise


def create_database(path: Path) -> None:
    from work_log_mini.db.connection import connect

    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".work-log-db-", dir=path.parent) as directory:
        candidate = Path(directory) / path.name
        with closing(connect(candidate)) as connection:
            initialize_schema(connection)
            validate_schema(connection)
        if path.exists():
            raise FileExistsError(f"業務日誌 DB は既に存在します: {path}")
        if os.name == "nt":
            os.rename(candidate, path)
        else:
            os.replace(candidate, path)


def validate_schema_file(path: Path) -> None:
    if not path.is_file():
        raise FileNotFoundError(path)
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as connection:
        connection.execute("PRAGMA query_only = ON")
        validate_schema(connection)
