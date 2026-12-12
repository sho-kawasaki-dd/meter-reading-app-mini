from __future__ import annotations

import sqlite3
import uuid
from contextlib import closing
from pathlib import Path

import pytest

from shift_mini.db import connection as connection_module
from shift_mini.db import migrations
from shift_mini.db.connection import connect, connect_readonly, transaction
from shift_mini.db.integrity import validate_against_common, validate_database
from shift_mini.db.migrations import (
    SCHEMA_VERSION,
    ShiftSchemaError,
    create_database,
    open_database,
    open_database_readonly,
    read_schema_version,
    validate_schema,
    validate_schema_version,
)


class _Result:
    def __init__(self, row: tuple[object, ...] | None) -> None:
        self._row = row

    def fetchone(self) -> tuple[object, ...] | None:
        return self._row

    def fetchall(self) -> list[tuple[object, ...]]:
        return [] if self._row is None else [self._row]


class _ConnectionProxy:
    def __init__(
        self,
        *,
        responses: dict[str, tuple[object, ...] | None] | None = None,
        failures: set[str] | None = None,
    ) -> None:
        self.connection = sqlite3.connect(":memory:", autocommit=True)
        self.responses = responses or {}
        self.failures = failures or set()
        self.closed = False

    @property
    def in_transaction(self) -> bool:
        return self.connection.in_transaction

    def execute(self, statement: str) -> sqlite3.Cursor | _Result:
        if statement in self.failures:
            raise RuntimeError(f"failed: {statement}")
        if statement in self.responses:
            return _Result(self.responses[statement])
        return self.connection.execute(statement)

    def close(self) -> None:
        self.closed = True
        self.connection.close()


def test_open_database_creates_v1_schema_and_initial_data(tmp_path: Path) -> None:
    path = tmp_path / "shift" / "shift.db"

    with closing(open_database(path)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)
        assert connection.execute("PRAGMA journal_mode").fetchone() == ("wal",)
        assert connection.execute("PRAGMA foreign_keys").fetchone() == (1,)
        assert connection.execute("SELECT COUNT(*) FROM shift_settings").fetchone() == (1,)
        assert connection.execute("SELECT COUNT(*) FROM employment_categories").fetchone() == (2,)
        assert connection.execute("SELECT COUNT(*) FROM monthly_conditions").fetchone() == (2,)
        assert connection.execute("SELECT COUNT(*) FROM day_types").fetchone() == (2,)
        assert connection.execute("SELECT COUNT(*) FROM shift_types").fetchone() == (13,)
        assert connection.execute("SELECT COUNT(*) FROM constraint_rules").fetchone() == (5,)
        assert connection.execute(
            "SELECT COUNT(*) FROM constraint_rule_shift_types"
        ).fetchone() == (5,)
        assert connection.execute("SELECT COUNT(*) FROM labor_law_warning_rules").fetchone() == (3,)
        assert connection.execute(
            "SELECT accounting_method, week_start_day, conversion_unit, "
            "solver_time_limit_seconds, solver_worker_limit "
            "FROM shift_settings WHERE singleton = 1"
        ).fetchone() == (None, 6, "0.5", 10, 4)
        assert connection.execute(
            "SELECT name FROM shift_types WHERE is_default_holiday = 1 AND is_active = 1"
        ).fetchone() == ("公休",)
        validate_schema(connection)

    validate_database(path)


def test_database_creation_and_readonly_connection(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "shift.db"
    create_database(path)
    with (
        closing(connect_readonly(path)) as connection,
        pytest.raises(sqlite3.OperationalError, match="readonly"),
    ):
        connection.execute("DELETE FROM shift_types")

    with pytest.raises(FileExistsError, match="既に存在"):
        create_database(path)


def test_schema_initialization_rolls_back_tables_and_seeds_on_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = tmp_path / "shift.db"

    def fail_seed(_connection: sqlite3.Connection) -> None:
        raise RuntimeError("seed failure")

    monkeypatch.setattr(migrations, "insert_initial_data", fail_seed)
    with pytest.raises(RuntimeError, match="seed failure"):
        open_database(path)

    with closing(sqlite3.connect(path)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (0,)
        assert (
            connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
            == []
        )


def test_initialization_rejects_unversioned_database_with_existing_objects(
    tmp_path: Path,
) -> None:
    path = tmp_path / "shift.db"
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("CREATE TABLE unrelated (id INTEGER)")

    with pytest.raises(ShiftSchemaError, match="既存スキーマ"):
        open_database(path)

    with closing(sqlite3.connect(path)) as connection:
        assert connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'unrelated'"
        ).fetchone() == ("unrelated",)


def test_transaction_rolls_back_and_rejects_nesting(tmp_path: Path) -> None:
    path = tmp_path / "transaction.db"
    with closing(connect(path)) as connection:
        with pytest.raises(ValueError, match="failure"), transaction(connection):
            connection.execute("CREATE TABLE test_items (item INTEGER)")
            raise ValueError("failure")
        assert (
            connection.execute(
                "SELECT name FROM sqlite_master WHERE name = 'test_items'"
            ).fetchone()
            is None
        )

        with transaction(connection), pytest.raises(RuntimeError, match="ネスト"):
            transaction(connection).__enter__()


def test_connect_closes_connection_when_wal_cannot_be_enabled(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    proxy = _ConnectionProxy(responses={"PRAGMA journal_mode = WAL": ("delete",)})
    monkeypatch.setattr(connection_module.sqlite3, "connect", lambda *_args, **_kwargs: proxy)

    with pytest.raises(RuntimeError, match="WAL"):
        connect(tmp_path / "ignored.db")

    assert proxy.closed


def test_connect_readonly_closes_connection_when_setup_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    proxy = _ConnectionProxy(failures={"PRAGMA query_only = ON"})
    monkeypatch.setattr(connection_module.sqlite3, "connect", lambda *_args, **_kwargs: proxy)

    with pytest.raises(RuntimeError, match="query_only"):
        connect_readonly(tmp_path / "ignored.db")

    assert proxy.closed


def test_transaction_reports_rollback_failure() -> None:
    proxy = _ConnectionProxy(failures={"ROLLBACK"})

    with (
        pytest.raises(BaseExceptionGroup, match="ロールバック"),
        transaction(
            proxy  # type: ignore[arg-type]
        ),
    ):
        raise ValueError("original")

    proxy.close()


def test_transaction_rolls_back_after_commit_failure() -> None:
    proxy = _ConnectionProxy(failures={"COMMIT"})

    with pytest.raises(RuntimeError, match="COMMIT"), transaction(proxy):  # type: ignore[arg-type]
        proxy.execute("CREATE TABLE test_items (item INTEGER)")

    assert not proxy.in_transaction
    assert (
        proxy.connection.execute(
            "SELECT name FROM sqlite_master WHERE name = 'test_items'"
        ).fetchone()
        is None
    )
    proxy.close()


def test_transaction_reports_commit_and_rollback_failure() -> None:
    proxy = _ConnectionProxy(failures={"COMMIT", "ROLLBACK"})

    with pytest.raises(BaseExceptionGroup, match="確定とロールバック"), transaction(proxy):  # type: ignore[arg-type]
        pass

    proxy.close()


def test_validate_database_rejects_rows_in_not_yet_supported_tables(tmp_path: Path) -> None:
    path = tmp_path / "shift.db"
    with closing(open_database(path)) as connection:
        connection.execute(
            "INSERT INTO attributes VALUES (?, 'qualification', '資格', 0, 1)",
            (str(uuid.uuid4()),),
        )

    with pytest.raises(ValueError, match="未対応の表"):
        validate_database(path)


def test_schema_limits_each_shift_target_to_one_position(tmp_path: Path) -> None:
    path = tmp_path / "shift.db"
    with closing(open_database(path)) as connection:
        category_id = connection.execute(
            "SELECT employment_category_id FROM employment_categories "
            "WHERE condition_type = 'regular'"
        ).fetchone()[0]
        target_id = str(uuid.uuid4())
        connection.execute(
            """
            INSERT INTO shift_targets (
                shift_target_id, staff_id, staff_name_snapshot, employment_category_id,
                employment_start_date, employment_end_date, display_order, is_active
            ) VALUES (?, ?, '担当者', ?, NULL, NULL, 0, 1)
            """,
            (target_id, str(uuid.uuid4()), category_id),
        )
        position_ids = [str(uuid.uuid4()), str(uuid.uuid4())]
        connection.executemany(
            "INSERT INTO attributes VALUES (?, 'position', ?, ?, 1)",
            [(position_ids[0], "役職 A", 0), (position_ids[1], "役職 B", 1)],
        )
        connection.execute(
            "INSERT INTO shift_target_attributes VALUES (?, ?)",
            (target_id, position_ids[0]),
        )
        with pytest.raises(sqlite3.IntegrityError, match="only one position"):
            connection.execute(
                "INSERT INTO shift_target_attributes VALUES (?, ?)",
                (target_id, position_ids[1]),
            )


def test_validate_database_checks_seeded_table_invariants(tmp_path: Path) -> None:
    path = tmp_path / "shift.db"
    with closing(open_database(path)) as connection:
        connection.execute("DELETE FROM shift_types WHERE name = '研修'")

    with pytest.raises(ValueError, match="初期勤務種類"):
        validate_database(path)


@pytest.mark.parametrize(
    ("statement", "message"),
    [
        ("DELETE FROM shift_settings", "シフト設定"),
        ("UPDATE employment_categories SET is_active = 0 WHERE display_order = 0", "初期雇用区分"),
        ("DELETE FROM monthly_conditions", "月間条件"),
        ("UPDATE day_types SET is_active = 0 WHERE display_order = 0", "初期日区分"),
        ("UPDATE shift_types SET is_default_holiday = 0 WHERE name = '公休'", "既定の休日種別"),
        ("DELETE FROM constraint_rules WHERE rule_type = 'preference'", "初期制約ルール"),
        (
            "DELETE FROM labor_law_warning_rules WHERE rule_type = 'part_weekly_hours'",
            "初期労働基準法警告",
        ),
    ],
)
def test_validate_database_checks_each_seed_collection(
    tmp_path: Path, statement: str, message: str
) -> None:
    path = tmp_path / "shift.db"
    with closing(open_database(path)) as connection:
        connection.execute(statement)

    with pytest.raises(ValueError, match=message):
        validate_database(path)


def test_validate_database_rejects_noncanonical_seed_uuid(tmp_path: Path) -> None:
    path = tmp_path / "shift.db"
    with closing(open_database(path)) as connection:
        connection.execute(
            "UPDATE shift_types SET shift_type_id = ? WHERE name = '研修'",
            ("NOT-A-UUID",),
        )

    with pytest.raises(ValueError, match="UUID"):
        validate_database(path)


def test_validate_database_rejects_invalid_constraint_type_references(
    tmp_path: Path,
) -> None:
    path = tmp_path / "shift.db"
    with closing(open_database(path)) as connection:
        connection.execute(
            """
            UPDATE constraint_rule_shift_types
            SET role = 'unexpected'
            WHERE role = 'previous' AND shift_type_id = (
                SELECT shift_type_id FROM shift_types WHERE name = '宿直'
            )
            """
        )

    with pytest.raises(ValueError, match="勤務種類参照"):
        validate_database(path)


def test_validate_against_common_rejects_missing_staff_reference(tmp_path: Path) -> None:
    shift_path = tmp_path / "shift.db"
    common_path = tmp_path / "common.db"
    absent_staff_id = str(uuid.uuid4())
    with closing(open_database(shift_path)) as connection:
        connection.execute(
            """
            INSERT INTO shift_targets (
                shift_target_id, staff_id, staff_name_snapshot, employment_category_id,
                employment_start_date, employment_end_date, display_order, is_active
            ) VALUES (?, ?, '担当者', ?, NULL, NULL, 0, 1)
            """,
            (
                str(uuid.uuid4()),
                absent_staff_id,
                connection.execute(
                    "SELECT employment_category_id FROM employment_categories "
                    "WHERE condition_type = 'regular'"
                ).fetchone()[0],
            ),
        )
    with closing(sqlite3.connect(common_path, autocommit=True)) as common:
        common.execute("CREATE TABLE staff (staff_id TEXT PRIMARY KEY)")
        common.execute("INSERT INTO staff VALUES (?)", (str(uuid.uuid4()),))

    with pytest.raises(ValueError, match="存在しない担当者 UUID"):
        validate_against_common(shift_path, common_path)


def test_validate_against_common_rejects_valid_but_unimplemented_target_data(
    tmp_path: Path,
) -> None:
    shift_path = tmp_path / "shift.db"
    common_path = tmp_path / "common.db"
    staff_id = str(uuid.uuid4())
    with closing(open_database(shift_path)) as connection:
        category_id = connection.execute(
            "SELECT employment_category_id FROM employment_categories "
            "WHERE condition_type = 'regular'"
        ).fetchone()[0]
        connection.execute(
            """
            INSERT INTO shift_targets (
                shift_target_id, staff_id, staff_name_snapshot, employment_category_id,
                employment_start_date, employment_end_date, display_order, is_active
            ) VALUES (?, ?, '担当者', ?, NULL, NULL, 0, 1)
            """,
            (str(uuid.uuid4()), staff_id, category_id),
        )
    with closing(sqlite3.connect(common_path, autocommit=True)) as common:
        common.execute("CREATE TABLE staff (staff_id TEXT PRIMARY KEY)")
        common.execute("INSERT INTO staff VALUES (?)", (staff_id,))

    with pytest.raises(ValueError, match="未対応の表"):
        validate_against_common(shift_path, common_path)


def test_validate_schema_rejects_wrong_version_and_modified_schema(tmp_path: Path) -> None:
    path = tmp_path / "shift.db"
    with closing(open_database(path)) as connection:
        connection.execute("PRAGMA user_version = 2")
        with pytest.raises(ShiftSchemaError, match="未対応"):
            validate_schema_version(connection, 2)
        connection.execute("PRAGMA user_version = 1")
        connection.execute("DROP INDEX one_active_default_holiday_shift_type")
        with pytest.raises(ShiftSchemaError, match="一致しません"):
            validate_schema(connection)


def test_schema_helpers_reject_incomplete_sql_and_invalid_versions() -> None:
    with pytest.raises(ShiftSchemaError, match="不完全"):
        migrations._statements("CREATE TABLE unfinished (id INTEGER")
    proxy = _ConnectionProxy(responses={"PRAGMA user_version": None})
    with pytest.raises(ShiftSchemaError, match="取得できません"):
        read_schema_version(proxy)  # type: ignore[arg-type]
    proxy.close()


@pytest.mark.parametrize(
    ("statement", "response", "message"),
    [
        ("PRAGMA quick_check", [("corrupt",)], "整合性検査"),
        ("PRAGMA foreign_key_check", [("shift_types", 1, "other_table", 0)], "内部参照"),
    ],
)
def test_validate_schema_rejects_integrity_failures(
    tmp_path: Path,
    statement: str,
    response: list[tuple[object, ...]],
    message: str,
) -> None:
    path = tmp_path / "shift.db"
    with closing(open_database(path)) as connection:
        proxy = _ConnectionProxy(responses={statement: response[0]})
        proxy.connection.close()
        proxy.connection = connection
        with pytest.raises(ShiftSchemaError, match=message):
            validate_schema(proxy)  # type: ignore[arg-type]


def test_initialize_schema_rejects_nested_and_unsupported_database(
    tmp_path: Path,
) -> None:
    path = tmp_path / "shift.db"
    with (
        closing(connect(path)) as connection,
        transaction(connection),
        pytest.raises(ShiftSchemaError, match="トランザクション外"),
    ):
        migrations.initialize_schema(connection)
    with closing(connect(path)) as connection:
        connection.execute("PRAGMA user_version = 2")
        with pytest.raises(ShiftSchemaError, match="一致しません"):
            migrations.initialize_schema(connection)


def test_open_database_readonly_closes_connection_when_schema_is_invalid(
    tmp_path: Path,
) -> None:
    path = tmp_path / "shift.db"
    with closing(open_database(path)) as connection:
        connection.execute("PRAGMA user_version = 2")

    with pytest.raises(ShiftSchemaError, match="一致しません"):
        open_database_readonly(path)
