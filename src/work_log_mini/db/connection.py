from __future__ import annotations

import sqlite3
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path


def connect(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(path, autocommit=True)
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        mode = connection.execute("PRAGMA journal_mode = WAL").fetchone()
        if mode is None or str(mode[0]).lower() != "wal":
            raise RuntimeError("業務日誌 DB で WAL モードを有効化できません。")
        return connection
    except BaseException:
        connection.close()
        raise


def connect_readonly(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, autocommit=True)
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        connection.execute("PRAGMA query_only = ON")
        return connection
    except BaseException:
        connection.close()
        raise


@contextmanager
def transaction(connection: sqlite3.Connection) -> Generator[sqlite3.Connection]:
    if connection.in_transaction:
        raise RuntimeError("トランザクションをネストできません。")
    connection.execute("BEGIN IMMEDIATE")
    try:
        yield connection
    except BaseException as original_error:
        if connection.in_transaction:
            try:
                connection.execute("ROLLBACK")
            except BaseException as rollback_error:
                raise BaseExceptionGroup(
                    "業務日誌 DB のロールバックに失敗しました。",
                    [original_error, rollback_error],
                ) from original_error
        raise
    else:
        try:
            connection.execute("COMMIT")
        except BaseException as commit_error:
            if connection.in_transaction:
                try:
                    connection.execute("ROLLBACK")
                except BaseException as rollback_error:
                    raise BaseExceptionGroup(
                        "業務日誌 DB の確定とロールバックに失敗しました。",
                        [commit_error, rollback_error],
                    ) from commit_error
            raise
