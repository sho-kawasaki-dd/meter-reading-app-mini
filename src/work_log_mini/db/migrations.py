from __future__ import annotations

import os
import re
import sqlite3
from contextlib import closing
from importlib.resources import files
from pathlib import Path
from tempfile import TemporaryDirectory

SCHEMA_VERSION = 4
SUPPORTED_LEGACY_VERSIONS = frozenset({1, 2, 3})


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


def _schema_sql(version: int = SCHEMA_VERSION) -> str:
    if version == 1:
        filename = "schema_v1.sql"
    elif version == 2:
        filename = "schema_v2.sql"
    elif version == 3:
        filename = "schema_v3.sql"
    elif version == SCHEMA_VERSION:
        filename = "schema.sql"
    else:
        raise WorkLogSchemaError(f"業務日誌 DB のスキーマ版が未対応です: {version}")
    return files("work_log_mini.db").joinpath(filename).read_text(encoding="utf-8")


def _schema_objects(connection: sqlite3.Connection) -> list[tuple[str, str, str, str]]:
    return [
        (str(row[0]), str(row[1]), str(row[2]), str(row[3]))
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


SCHEMA_SPECS = {version: _expected_schema(version) for version in (1, 2, 3, SCHEMA_VERSION)}
SCHEMA_SPEC = SCHEMA_SPECS[SCHEMA_VERSION]


def read_schema_version(connection: sqlite3.Connection) -> int:
    row = connection.execute("PRAGMA user_version").fetchone()
    if row is None or type(row[0]) is not int:
        raise WorkLogSchemaError(f"業務日誌 DB のスキーマ版を取得できません: {row}")
    return row[0]


def validate_schema_version(connection: sqlite3.Connection, version: int) -> None:
    if version not in SCHEMA_SPECS:
        raise WorkLogSchemaError(f"業務日誌 DB のスキーマ版が未対応です: {version}")
    actual_version = read_schema_version(connection)
    if actual_version != version:
        raise WorkLogSchemaError(
            f"業務日誌 DB のスキーマ版が一致しません: expected={version}, actual={actual_version}"
        )
    if _schema_objects(connection) != SCHEMA_SPECS[version]:
        raise WorkLogSchemaError(f"業務日誌 DB のスキーマが v{version} の定義と一致しません。")
    if connection.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
        raise WorkLogSchemaError("業務日誌 DB の整合性検査に失敗しました。")
    if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise WorkLogSchemaError("業務日誌 DB の内部参照が不正です。")


def validate_schema(connection: sqlite3.Connection) -> None:
    version = read_schema_version(connection)
    if version != SCHEMA_VERSION:
        raise WorkLogSchemaError(f"業務日誌 DB のスキーマ版が未対応です: {version}")
    validate_schema_version(connection, version)


def _create_table_statement(table_name: str, version: int = SCHEMA_VERSION) -> str:
    for statement in _statements(_schema_sql(version)):
        match = re.match(r"CREATE TABLE ([a-z_]+) \(", statement)
        if match is not None and match.group(1) == table_name:
            return statement
    raise WorkLogSchemaError(f"業務日誌 DB の表定義がありません: {table_name}")


def _create_missing_objects(connection: sqlite3.Connection, version: int) -> None:
    existing_objects = {item[1] for item in SCHEMA_SPECS[version - 1]}
    for statement in _statements(_schema_sql(version)):
        match = re.match(r"CREATE (?:UNIQUE )?(?:TABLE|INDEX) ([a-z_]+)", statement)
        if match is not None and match.group(1) not in existing_objects:
            connection.execute(statement)


def _migrate_v1_to_v2(connection: sqlite3.Connection) -> None:
    connection.execute("ALTER TABLE journal_revisions RENAME TO journal_revisions_v1")
    connection.execute(_create_table_statement("journal_revisions", 2))
    columns = (
        "journal_id, revision, saved_at, saved_by_staff_id, saved_by_name, "
        "content_hash, content_hash_version, reason"
    )
    connection.execute(
        f"INSERT INTO journal_revisions ({columns}) SELECT {columns} FROM journal_revisions_v1"
    )
    connection.execute("DROP TABLE journal_revisions_v1")
    _create_missing_objects(connection, 2)


def _migrate_v2_to_v3(connection: sqlite3.Connection) -> None:
    connection.execute("ALTER TABLE journal_revisions RENAME TO journal_revisions_v2")
    connection.execute(_create_table_statement("journal_revisions", 3))
    columns = (
        "journal_id, revision, saved_at, saved_by_staff_id, saved_by_name, "
        "content_hash, content_hash_version, reason"
    )
    connection.execute(
        f"INSERT INTO journal_revisions ({columns}) SELECT {columns} FROM journal_revisions_v2"
    )
    connection.execute("DROP TABLE journal_revisions_v2")
    _create_missing_objects(connection, 3)
    connection.execute("INSERT INTO weather_settings (singleton) VALUES (1)")


def _migrate_v3_to_v4(connection: sqlite3.Connection) -> None:
    _create_missing_objects(connection, 4)


def migrate_database(path: Path) -> None:
    from work_log_mini.db.connection import connect

    with closing(connect(path)) as connection:
        if connection.in_transaction:
            raise WorkLogSchemaError("業務日誌 DB の移行をトランザクション内で開始できません。")
        version = read_schema_version(connection)
        if version == SCHEMA_VERSION:
            validate_schema(connection)
            return
        if version not in SUPPORTED_LEGACY_VERSIONS:
            raise WorkLogSchemaError(f"業務日誌 DB のスキーマ版が未対応です: {version}")
        validate_schema_version(connection, version)

        connection.execute("BEGIN IMMEDIATE")
        try:
            if read_schema_version(connection) != version:
                raise WorkLogSchemaError("業務日誌 DB の版が移行中に変更されました。")
            validate_schema_version(connection, version)
            if version == 1:
                _migrate_v1_to_v2(connection)
                connection.execute("PRAGMA user_version = 2")
                validate_schema_version(connection, 2)
                version = 2
            if version == 2:
                _migrate_v2_to_v3(connection)
                connection.execute("PRAGMA user_version = 3")
                validate_schema_version(connection, 3)
                version = 3
            if version == 3:
                _migrate_v3_to_v4(connection)
            connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            validate_schema(connection)
            connection.execute("COMMIT")
        except BaseException:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise


def initialize_schema(connection: sqlite3.Connection) -> None:
    if connection.in_transaction:
        raise WorkLogSchemaError("業務日誌 DB の初期化はトランザクション外で行ってください。")
    version = read_schema_version(connection)
    if version != 0:
        validate_schema(connection)
        return
    connection.execute("BEGIN IMMEDIATE")
    try:
        if read_schema_version(connection) != 0 or _schema_objects(connection):
            raise WorkLogSchemaError("版が未設定の業務日誌 DB に既存スキーマがあります。")
        for statement in _statements(_schema_sql()):
            connection.execute(statement)
        connection.execute("INSERT INTO work_log_settings (singleton) VALUES (1)")
        connection.execute("INSERT INTO weather_settings (singleton) VALUES (1)")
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


def validate_schema_file(path: Path, version: int = SCHEMA_VERSION) -> None:
    if not path.is_file():
        raise FileNotFoundError(path)
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as connection:
        connection.execute("PRAGMA query_only = ON")
        validate_schema_version(connection, version)
