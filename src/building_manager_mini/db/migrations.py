from __future__ import annotations

import os
import shutil
import sqlite3
import stat
from collections.abc import Generator
from contextlib import closing, contextmanager, nullcontext
from importlib.resources import files
from pathlib import Path
from tempfile import TemporaryDirectory
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from building_manager_mini.core.recovery import SQLITE_SIDECARS
from building_manager_mini.core.sender_address import normalize_sender_address
from building_manager_mini.core.settings_contracts import CommonSettingsError

SCHEMA_VERSION = 2
MIN_SUPPORTED_SCHEMA_VERSION = 1
DEFAULT_TIMEZONE = "Asia/Tokyo"


class CommonSchemaError(CommonSettingsError):
    pass


def _schema_ddl(version: int = SCHEMA_VERSION) -> str:
    if version not in {1, SCHEMA_VERSION}:
        raise CommonSchemaError(f"共通 DB のスキーマ版が未対応です: {version}")
    name = "schema.sql" if version == SCHEMA_VERSION else f"schema_v{version}.sql"
    return files("building_manager_mini.db").joinpath(name).read_text(encoding="utf-8")


def _statements(ddl: str) -> list[str]:
    statements: list[str] = []
    pending = ""
    for line in ddl.splitlines(keepends=True):
        pending += line
        if sqlite3.complete_statement(pending):
            statements.append(pending.strip())
            pending = ""
    if pending.strip():
        raise CommonSchemaError("共通 DB のスキーマ定義が不完全です。")
    return statements


def _schema_objects(conn: sqlite3.Connection) -> list[tuple[str, str, str, str]]:
    return [
        (str(kind), str(name), str(table), str(sql))
        for kind, name, table, sql in conn.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_master "
            "WHERE name NOT GLOB 'sqlite_*' ORDER BY type, name"
        )
    ]


def _expected_schema(version: int) -> list[tuple[str, str, str, str]]:
    conn = sqlite3.connect(":memory:", autocommit=True)
    try:
        for statement in _statements(_schema_ddl(version)):
            conn.execute(statement)
        return _schema_objects(conn)
    finally:
        conn.close()


SCHEMA_SPECS = {
    version: _expected_schema(version)
    for version in range(MIN_SUPPORTED_SCHEMA_VERSION, SCHEMA_VERSION + 1)
}


def _migration_steps() -> dict[int, list[str]]:
    source = _statements(_schema_ddl(MIN_SUPPORTED_SCHEMA_VERSION))
    target = _statements(_schema_ddl(SCHEMA_VERSION))
    if target[: len(source)] != source or len(target) == len(source):
        raise CommonSchemaError("共通 DB の v2 スキーマに v1 からの移行差分がありません。")
    return {SCHEMA_VERSION: target[len(source) :]}


MIGRATION_STEPS = _migration_steps()


def validate_schema_version(conn: sqlite3.Connection, expected_version: int) -> None:
    row = conn.execute("PRAGMA user_version").fetchone()
    if row is None or type(row[0]) is not int or row[0] not in SCHEMA_SPECS:
        raise CommonSchemaError(f"共通 DB のスキーマ版が未対応です: {row}")
    actual_version = row[0]
    if actual_version != expected_version:
        raise CommonSchemaError(
            f"共通 DB のスキーマ版が一致しません: 期待={expected_version}、実際={actual_version}"
        )
    if _schema_objects(conn) != SCHEMA_SPECS[actual_version]:
        raise CommonSchemaError("共通 DB のスキーマが版の定義と一致しません。")
    if conn.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
        raise CommonSchemaError("共通 DB の整合性検査に失敗しました。")
    if conn.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise CommonSchemaError("共通 DB の担当者参照が不正です。")
    settings = conn.execute("SELECT timezone FROM common_settings").fetchall()
    if len(settings) != 1:
        raise CommonSchemaError("共通 DB の業務タイムゾーン設定が不正です。")
    try:
        ZoneInfo(settings[0][0])
    except (ValueError, ZoneInfoNotFoundError) as error:
        raise CommonSchemaError("共通 DB の業務タイムゾーン設定が不正です。") from error
    for name, address in conn.execute("SELECT display_name, sender_address FROM staff"):
        if not name.strip() or name.strip() != name:
            raise CommonSchemaError("共通 DB の担当者名が不正です。")
        try:
            if normalize_sender_address(address) != address:
                raise ValueError("差出人アドレスが正規化されていません。")
        except ValueError as error:
            raise CommonSchemaError("共通 DB の差出人アドレスが不正です。") from error
    if actual_version >= 2:
        for (name,) in conn.execute("SELECT display_name FROM clients"):
            if not name.strip() or name.strip() != name:
                raise CommonSchemaError("共通 DB のクライアント名が不正です。")


def validate_supported_schema(conn: sqlite3.Connection) -> int:
    version = conn.execute("PRAGMA user_version").fetchone()
    if version is None or type(version[0]) is not int:
        raise CommonSchemaError(f"共通 DB のスキーマ版が不正です: {version}")
    validate_schema_version(conn, version[0])
    return version[0]


def validate_schema(conn: sqlite3.Connection) -> None:
    validate_schema_version(conn, SCHEMA_VERSION)


def migrate_schema(conn: sqlite3.Connection) -> None:
    if conn.in_transaction:
        raise CommonSchemaError("共通 DB の移行はトランザクション外で開始してください。")
    row = conn.execute("PRAGMA user_version").fetchone()
    if row is None or type(row[0]) is not int:
        raise CommonSchemaError(f"共通 DB のスキーマ版が不正です: {row}")
    current_version = row[0]
    if current_version == SCHEMA_VERSION:
        validate_schema(conn)
        return
    if current_version != 1:
        raise CommonSchemaError(f"共通 DB のスキーマ版が未対応です: {current_version}")

    validate_schema_version(conn, current_version)
    conn.execute("BEGIN IMMEDIATE")
    try:
        if conn.execute("PRAGMA user_version").fetchone() != (current_version,):
            raise CommonSchemaError("共通 DB のスキーマ版が移行中に変更されました。")
        for target_version in range(current_version + 1, SCHEMA_VERSION + 1):
            for statement in MIGRATION_STEPS[target_version]:
                conn.execute(statement)
            conn.execute(f"PRAGMA user_version = {target_version}")
            validate_schema_version(conn, target_version)
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


def initialize_schema(conn: sqlite3.Connection) -> None:
    if conn.in_transaction:
        raise CommonSchemaError("共通 DB の初期化はトランザクション外で行ってください。")
    version = conn.execute("PRAGMA user_version").fetchone()
    if version is None:
        raise CommonSchemaError("共通 DB のスキーマ版を取得できません。")
    if version[0] != 0:
        validate_schema(conn)
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        if conn.execute("PRAGMA user_version").fetchone() != (0,) or _schema_objects(conn):
            raise CommonSchemaError("版が未設定の共通 DB に既存のスキーマがあります。")
        for statement in _statements(_schema_ddl(SCHEMA_VERSION)):
            conn.execute(statement)
        conn.execute(
            "INSERT INTO common_settings (singleton, timezone) VALUES (1, ?)",
            (DEFAULT_TIMEZONE,),
        )
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        validate_schema(conn)
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


def open_database(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path, autocommit=True)
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
        initialize_schema(conn)
        mode = conn.execute("PRAGMA journal_mode = WAL").fetchone()
        if mode is None or str(mode[0]).lower() != "wal":
            raise CommonSchemaError("共通 DB で WAL モードを有効化できません。")
        return conn
    except BaseException:
        conn.close()
        raise


def create_database(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".common-db-", dir=path.parent) as directory:
        candidate = Path(directory) / path.name
        with closing(open_database(candidate)):
            pass
        for suffix in SQLITE_SIDECARS:
            if _file_signature(Path(f"{candidate}{suffix}")) is not None:
                raise CommonSchemaError("新規共通 DB に関連ファイルが残っています。")
        if _file_signature(path) is not None:
            raise FileExistsError(f"共通 DB は既に存在します: {path}")
        os.replace(candidate, path)


def _file_signature(path: Path) -> tuple[int, int, int, int] | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise OSError(f"DB または関連ファイルが通常の単独ファイルではありません: {path}")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


@contextmanager
def inspect_database_readonly(
    path: Path, *, workspace_parent: Path | None = None
) -> Generator[sqlite3.Connection]:
    """起動判定で元 DB の WAL・共有メモリを変更せずに確定済みデータを読む。"""
    wal_path = Path(f"{path}-wal")
    journal_path = Path(f"{path}-journal")
    sources = (path, wal_path, journal_path)
    before = tuple(_file_signature(source) for source in sources)
    main, wal, journal = before
    if main is None:
        raise FileNotFoundError(path)
    if journal is not None and journal[2] != 0:
        raise OSError(f"未処理のロールバックジャーナルがあるため検査できません: {journal_path}")

    workspace = (
        TemporaryDirectory(prefix="building-manager-db-check-", dir=workspace_parent)
        if wal and wal[2]
        else nullcontext()
    )
    with workspace as directory:
        if directory is None:
            uri = f"{path.as_uri()}?mode=ro&immutable=1"
        else:
            # WAL を直接開くと元の -shm が変更・作成される。
            snapshot = Path(directory) / path.name
            shutil.copyfile(path, snapshot)
            shutil.copyfile(wal_path, Path(f"{snapshot}-wal"))
            uri = f"{snapshot.as_uri()}?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, autocommit=True)) as conn:
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA query_only = ON")
            yield conn
        if tuple(_file_signature(source) for source in sources) != before:
            raise OSError(f"検査中に DB または関連ファイルが変更されました: {path}")


def open_database_readonly(path: Path) -> sqlite3.Connection:
    path.stat()
    conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, autocommit=True)
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute("PRAGMA query_only = ON")
        validate_schema(conn)
        return conn
    except BaseException:
        conn.close()
        raise
