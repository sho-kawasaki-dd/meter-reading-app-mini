from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from work_log_mini.db import connection as work_log_connection
from work_log_mini.db.connection import connect, connect_readonly, transaction
from work_log_mini.db.migrations import create_database


def test_database_connections_close_when_configuration_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    class Cursor:
        def fetchone(self) -> None:
            return None

    class StubConnection:
        closed = False

        def execute(self, statement: str) -> Cursor:
            if statement == "PRAGMA journal_mode = WAL":
                return Cursor()
            return Cursor()

        def close(self) -> None:
            self.closed = True

    writable = StubConnection()
    monkeypatch.setattr(
        work_log_connection,
        "sqlite3",
        SimpleNamespace(connect=lambda *_args, **_kwargs: writable),
    )
    with pytest.raises(RuntimeError, match="WAL"):
        connect(tmp_path / "work_log.db")
    assert writable.closed

    readonly = StubConnection()

    def fail_query_only(statement: str) -> Cursor:
        if statement == "PRAGMA query_only = ON":
            raise sqlite3.OperationalError("configuration failed")
        return Cursor()

    readonly.execute = fail_query_only  # type: ignore[method-assign]
    monkeypatch.setattr(
        work_log_connection,
        "sqlite3",
        SimpleNamespace(connect=lambda *_args, **_kwargs: readonly),
    )
    with pytest.raises(sqlite3.OperationalError, match="configuration failed"):
        connect_readonly(tmp_path / "work_log.db")
    assert readonly.closed


def test_database_connections_configure_foreign_keys_wal_busy_timeout_and_query_only(
    tmp_path: Path,
) -> None:
    path = tmp_path / "work_log.db"
    create_database(path)
    with closing(connect(path)) as writable:
        assert writable.execute("PRAGMA foreign_keys").fetchone() == (1,)
        assert writable.execute("PRAGMA journal_mode").fetchone() == ("wal",)
        assert writable.execute("PRAGMA busy_timeout").fetchone() == (5000,)
    with closing(connect_readonly(path)) as readonly:
        assert readonly.execute("PRAGMA foreign_keys").fetchone() == (1,)
        assert readonly.execute("PRAGMA query_only").fetchone() == (1,)
        with pytest.raises(sqlite3.OperationalError):
            readonly.execute("INSERT INTO work_log_settings(singleton) VALUES (1)")


def test_transaction_commits_rolls_back_and_rejects_nesting(tmp_path: Path) -> None:
    path = tmp_path / "work_log.db"
    create_database(path)
    with closing(connect(path)) as connection:
        with transaction(connection):
            connection.execute("UPDATE work_log_settings SET max_photo_count = 12")
        assert connection.execute("SELECT max_photo_count FROM work_log_settings").fetchone() == (
            12,
        )
        with (
            pytest.raises(RuntimeError, match="ネスト"),
            transaction(connection),
            transaction(connection),
        ):
            pass
        with pytest.raises(ValueError), transaction(connection):
            connection.execute("UPDATE work_log_settings SET max_photo_count = 13")
            raise ValueError("rollback")
        assert connection.execute("SELECT max_photo_count FROM work_log_settings").fetchone() == (
            12,
        )


def test_commit_failure_rolls_back_deferred_foreign_key_violation(tmp_path: Path) -> None:
    path = tmp_path / "work_log.db"
    create_database(path)
    with closing(connect(path)) as connection:
        connection.execute("CREATE TEMP TABLE parents (id INTEGER PRIMARY KEY)")
        connection.execute(
            "CREATE TEMP TABLE children (parent_id INTEGER REFERENCES parents(id) "
            "DEFERRABLE INITIALLY DEFERRED)"
        )
        with (
            pytest.raises(sqlite3.IntegrityError),
            transaction(connection),
        ):
            connection.execute("INSERT INTO children VALUES (1)")
        assert not connection.in_transaction


def test_transaction_reports_rollback_failures() -> None:
    class StubConnection:
        in_transaction = False

        def execute(self, statement: str) -> None:
            if statement == "BEGIN IMMEDIATE":
                self.in_transaction = True
            elif statement in {"COMMIT", "ROLLBACK"}:
                raise RuntimeError(f"{statement} failed")

    with (
        pytest.raises(BaseExceptionGroup) as body_failure,
        transaction(StubConnection()),  # type: ignore[arg-type]
    ):
        raise ValueError("operation failed")
    assert len(body_failure.value.exceptions) == 2
    assert isinstance(body_failure.value.exceptions[0], ValueError)

    with (
        pytest.raises(BaseExceptionGroup) as commit_failure,
        transaction(StubConnection()),  # type: ignore[arg-type]
    ):
        pass
    assert len(commit_failure.value.exceptions) == 2
    assert isinstance(commit_failure.value.exceptions[0], RuntimeError)
