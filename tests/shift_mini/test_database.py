from __future__ import annotations

import hashlib
import sqlite3
import uuid
from contextlib import closing
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from shift_mini.core.common_settings import CommonStaff
from shift_mini.core.confirmation_contracts import (
    VersionDraft,
    VersionReference,
    VersionSupportSlot,
)
from shift_mini.core.confirmation_service import ConfirmationService
from shift_mini.core.constraint_contracts import ConstraintRule
from shift_mini.core.evaluator import EvaluationIssue, EvaluationResult, StaffingPoint
from shift_mini.core.generation_contracts import ConfirmedBoundaryAssignments, GenerationOptions
from shift_mini.core.generation_service import GenerationService
from shift_mini.core.master_contracts import (
    TargetMonthlyConditionOverrides,
    TargetShiftTypePreference,
)
from shift_mini.core.month_contracts import (
    ShiftAssignment,
    ShiftMonth,
    ShiftMonthTarget,
    ShiftRequest,
)
from shift_mini.core.month_service import ShiftMonthService
from shift_mini.core.month_snapshot import (
    parse_month_snapshot,
    snapshot_json,
    snapshot_sha256,
)
from shift_mini.core.problem import build_problem
from shift_mini.core.service import ShiftService
from shift_mini.core.support_contracts import SupportSlot
from shift_mini.core.version_content import (
    assignment_changes,
    canonical_json,
    support_slot_changes,
    version_content_sha256,
)
from shift_mini.db import connection as connection_module
from shift_mini.db import integrity as integrity_module
from shift_mini.db import migrations
from shift_mini.db.boundary_repositories import SQLiteConfirmedAssignmentsReader
from shift_mini.db.confirmation_repositories import SQLiteConfirmationRepository
from shift_mini.db.connection import connect, connect_readonly, transaction
from shift_mini.db.generation_repositories import SQLiteGenerationRepository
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
from shift_mini.db.month_repositories import SQLiteMonthRepository
from shift_mini.db.repositories import SQLiteShiftMasterRepository
from shift_mini.solver.cp_sat import CpSatShiftSolver


class _Common:
    def __init__(self, staff_id: str) -> None:
        self.staff = CommonStaff(staff_id, "担当者", True)

    def list_staff(self, *, include_inactive: bool = False) -> tuple[CommonStaff, ...]:
        return (self.staff,)

    def get_timezone(self) -> str:
        return "Asia/Tokyo"


def _insert_valid_month(connection: sqlite3.Connection, staff_id: str) -> str:
    common = _Common(staff_id)
    masters = SQLiteShiftMasterRepository(connection)
    service = ShiftService(common, masters)
    service.save_settings(replace(service.get_settings(), accounting_method="split"))
    fiscal_year = service.calendar.create_fiscal_year(2027)
    category = next(
        item for item in service.list_employment_categories() if item.condition_type == "regular"
    )
    target_id = service.save_shift_target(
        target_id=None,
        staff_id=staff_id,
        employment_category_id=category.employment_category_id,
        employment_start_date=None,
        employment_end_date=None,
        display_order=0,
        is_active=True,
        attribute_ids=(),
        shift_type_preferences=(),
        monthly_overrides=TargetMonthlyConditionOverrides("regular"),
        availability=(),
    )
    service.calendar.save_calendar_month_value(
        fiscal_year.fiscal_year_id, 4, category.employment_category_id, 8, "160"
    )
    repository = SQLiteMonthRepository(connection)
    return ShiftMonthService(repository, masters, common).create_month("2027-04", (target_id,))


def _confirm_valid_month(connection: sqlite3.Connection, month_id: str, staff_id: str) -> None:
    common = _Common(staff_id)
    masters = SQLiteShiftMasterRepository(connection)
    months = SQLiteMonthRepository(connection)
    month_service = ShiftMonthService(months, masters, common)
    month_service.start_drafting(month_id)
    month_service.fill_default_holiday(month_id)
    connection.execute(
        """
        INSERT INTO support_slots (
            support_slot_id, slot_date, start_time, end_time, staff_count,
            source_name, staff_name, notes, status, created_at, updated_at
        ) VALUES (?, '2027-04-15', '09:00', '12:00', 1, '支援元', '支援担当',
                  '', 'confirmed', '2027-04-01T00:00:00Z', '2027-04-01T00:00:00Z')
        """,
        (str(uuid.uuid4()),),
    )
    target = months.list_targets(month_id)[0]
    snapshot_json_value = connection.execute(
        "SELECT snapshot_json FROM shift_months WHERE shift_month_id = ?", (month_id,)
    ).fetchone()[0]
    shift_type_id = parse_month_snapshot(snapshot_json_value).shift_types[0].shift_type_id
    months.save_assignment(
        ShiftAssignment(
            target.shift_month_target_id,
            "2027-04-01",
            shift_type_id,
            False,
            "2027-04-01T00:00:00Z",
        )
    )
    service = ShiftService(
        common,
        masters,
        months,
        boundary_reader=SQLiteConfirmedAssignmentsReader(connection),
        confirmation_repository=SQLiteConfirmationRepository(connection),
    )
    assert service.confirmations is not None
    preview = service.confirmations.preview(month_id)
    service.confirmations.confirm(
        month_id,
        expected_input_sha256=preview.input_sha256,
        confirmed_by_staff_id=staff_id,
        required_violation_reason=(
            "必須条件違反の承認理由" if preview.required_violation_count else None
        ),
    )


def _insert_second_version_with_assignment_change(
    connection: sqlite3.Connection, month_id: str
) -> None:
    connection.execute(
        """
        INSERT INTO shift_month_versions (
            shift_month_id, version, confirmed_at, confirmed_by_staff_id,
            confirmed_by_name_snapshot, change_reason, required_violation_reason,
            unconfirmed_support_reason, snapshot_sha256, content_sha256,
            evaluation_json, required_violation_count, warning_count,
            shortage_interval_count, previous_month_id, previous_version,
            next_month_id, next_version
        )
        SELECT shift_month_id, 2, '2027-04-02T00:00:00Z', confirmed_by_staff_id,
               confirmed_by_name_snapshot, '割当の修正', required_violation_reason,
               unconfirmed_support_reason, snapshot_sha256, content_sha256,
               evaluation_json, required_violation_count, warning_count,
               shortage_interval_count, previous_month_id, previous_version,
               next_month_id, next_version
        FROM shift_month_versions
        WHERE shift_month_id = ? AND version = 1
        """,
        (month_id,),
    )
    for table in (
        "shift_version_targets",
        "shift_version_assignments",
        "shift_version_requests",
        "shift_version_support_slots",
    ):
        columns = {
            "shift_version_targets": (
                "shift_month_id, version, shift_month_target_id, shift_target_id, "
                "staff_id, staff_name_snapshot, display_order"
            ),
            "shift_version_assignments": (
                "shift_month_id, version, shift_month_target_id, assignment_date, "
                "shift_type_id, is_fixed"
            ),
            "shift_version_requests": (
                "shift_month_id, version, shift_request_id, shift_month_target_id, "
                "request_date, request_type, shift_type_id, start_time, end_time, "
                "ends_next_day, priority, entered_by_staff_id, entered_by_name_snapshot, "
                "entered_at"
            ),
            "shift_version_support_slots": (
                "shift_month_id, version, support_slot_id, slot_date, start_time, end_time, "
                "staff_count, source_name, staff_name, notes, status, attributes_json"
            ),
        }[table]
        selected = columns.replace("version,", "2,", 1)
        connection.execute(
            f"INSERT INTO {table} ({columns}) "
            f"SELECT {selected} FROM {table} "
            "WHERE shift_month_id = ? AND version = 1",
            (month_id,),
        )

    snapshot_value = connection.execute(
        "SELECT snapshot_json FROM shift_months WHERE shift_month_id = ?", (month_id,)
    ).fetchone()[0]
    shift_type_ids = tuple(
        item.shift_type_id for item in parse_month_snapshot(snapshot_value).shift_types
    )
    assert len(shift_type_ids) > 1
    original = connection.execute(
        "SELECT shift_month_target_id, assignment_date, shift_type_id "
        "FROM shift_version_assignments WHERE shift_month_id = ? AND version = 2",
        (month_id,),
    ).fetchone()
    assert original is not None
    replacement = next(item for item in shift_type_ids if item != original[2])
    connection.execute(
        "UPDATE shift_version_assignments SET shift_type_id = ? "
        "WHERE shift_month_id = ? AND version = 2",
        (replacement, month_id),
    )
    connection.execute(
        "UPDATE shift_assignments SET shift_type_id = ? "
        "WHERE shift_month_target_id = ? AND assignment_date = ?",
        (replacement, original[0], original[1]),
    )
    support_id = connection.execute(
        "SELECT support_slot_id FROM shift_version_support_slots "
        "WHERE shift_month_id = ? AND version = 2",
        (month_id,),
    ).fetchone()[0]
    connection.execute(
        "UPDATE shift_version_support_slots SET notes = '内容を修正' "
        "WHERE shift_month_id = ? AND version = 2 AND support_slot_id = ?",
        (month_id, support_id),
    )
    connection.execute(
        "UPDATE support_slots SET notes = '内容を修正' WHERE support_slot_id = ?",
        (support_id,),
    )
    connection.execute(
        """
        INSERT INTO shift_version_assignment_changes (
            shift_month_id, version, shift_month_target_id, assignment_date,
            before_shift_type_id, after_shift_type_id
        ) VALUES (?, 2, ?, ?, ?, ?)
        """,
        (month_id, original[0], original[1], original[2], replacement),
    )
    before_support = integrity_module._version_support_content_map(connection, month_id, 1)
    after_support = integrity_module._version_support_content_map(connection, month_id, 2)
    connection.execute(
        """
        INSERT INTO shift_version_support_changes (
            shift_month_id, version, support_slot_id, change_type, before_json, after_json
        ) VALUES (?, 2, ?, 'updated', ?, ?)
        """,
        (
            month_id,
            support_id,
            before_support[support_id][1],
            after_support[support_id][1],
        ),
    )
    snapshot_hash = connection.execute(
        "SELECT snapshot_sha256 FROM shift_month_versions WHERE shift_month_id = ? AND version = 2",
        (month_id,),
    ).fetchone()[0]
    content_hash = version_content_sha256(
        snapshot_sha256=snapshot_hash,
        targets=integrity_module._version_targets(connection, month_id, 2),
        assignments=integrity_module._version_assignments(connection, month_id, 2),
        requests=integrity_module._version_requests(connection, month_id, 2),
        support_slots=integrity_module._version_support_slots(connection, month_id, 2),
        previous_reference=None,
        next_reference=None,
    )
    connection.execute(
        "UPDATE shift_month_versions SET content_sha256 = ? "
        "WHERE shift_month_id = ? AND version = 2",
        (content_hash, month_id),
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


class _CommitFailingConnection:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self.connection = connection
        self.fail_commit = True

    @property
    def in_transaction(self) -> bool:
        return self.connection.in_transaction

    def execute(self, statement: str, parameters: tuple[object, ...] = ()) -> sqlite3.Cursor:
        if statement == "COMMIT" and self.fail_commit:
            self.fail_commit = False
            raise RuntimeError("COMMIT failure")
        return self.connection.execute(statement, parameters)

    def executemany(self, statement: str, parameters: object) -> sqlite3.Cursor:
        return self.connection.executemany(statement, parameters)  # type: ignore[arg-type]


def test_open_database_creates_current_schema_and_initial_data(tmp_path: Path) -> None:
    path = tmp_path / "shift" / "shift.db"

    with closing(open_database(path)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)
        assert connection.execute("PRAGMA journal_mode").fetchone() == ("wal",)
        assert connection.execute("PRAGMA foreign_keys").fetchone() == (1,)
        assert connection.execute("SELECT COUNT(*) FROM shift_settings").fetchone() == (1,)
        assert connection.execute("SELECT COUNT(*) FROM employment_categories").fetchone() == (2,)
        assert connection.execute("SELECT COUNT(*) FROM monthly_conditions").fetchone() == (2,)
        assert connection.execute(
            "SELECT COUNT(*) FROM monthly_conditions "
            "WHERE employment_category_id IS NOT NULL "
            "AND monthly_public_work_limit_mode IS NULL"
        ).fetchone() == (2,)
        assert connection.execute("SELECT COUNT(*) FROM day_types").fetchone() == (2,)
        assert connection.execute("SELECT COUNT(*) FROM shift_types").fetchone() == (13,)
        assert connection.execute("SELECT COUNT(*) FROM constraint_rules").fetchone() == (5,)
        assert connection.execute(
            "SELECT rule_type FROM constraint_rules WHERE display_order = 4"
        ).fetchone() == ("sequence_forbidden",)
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


def test_v1_schema_migrates_target_limit_mode_atomically(tmp_path: Path) -> None:
    path = tmp_path / "shift.db"
    with closing(connect(path)) as connection, transaction(connection):
        for statement in migrations._statements(migrations._schema_sql(1)):
            connection.execute(statement)
        migrations.insert_initial_data(connection)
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
            ) VALUES (?, ?, '移行対象者', ?, NULL, NULL, 0, 1)
            """,
            (target_id, str(uuid.uuid4()), category_id),
        )
        connection.execute(
            """
            INSERT INTO monthly_conditions (
                monthly_condition_id, employment_category_id, shift_target_id,
                regular_hours_range_enabled, regular_hours_min, regular_hours_max,
                monthly_public_work_limit
            ) VALUES (?, NULL, ?, 1, '120', '180', 3)
            """,
            (str(uuid.uuid4()), target_id),
        )
        connection.execute("PRAGMA user_version = 1")

    with closing(open_database(path)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)
        assert connection.execute(
            "SELECT staff_name_snapshot FROM shift_targets WHERE shift_target_id = ?",
            (target_id,),
        ).fetchone() == ("移行対象者",)
        assert connection.execute(
            "SELECT regular_hours_min, regular_hours_max, monthly_public_work_limit_mode, "
            "monthly_public_work_limit "
            "FROM monthly_conditions WHERE shift_target_id = ?",
            (target_id,),
        ).fetchone() == ("120", "180", "fixed", 3)
        validate_schema(connection)
    validate_database(path)


def test_v1_schema_migration_rolls_back_partial_rebuild(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = tmp_path / "shift.db"
    with closing(connect(path)) as connection, transaction(connection):
        for statement in migrations._statements(migrations._schema_sql(1)):
            connection.execute(statement)
        connection.execute("PRAGMA user_version = 1")
    migrate = migrations._migrate_v1_to_v2

    def fail_after_rebuild(connection: sqlite3.Connection) -> None:
        migrate(connection)
        raise RuntimeError("migration failure")

    monkeypatch.setattr(migrations, "_migrate_v1_to_v2", fail_after_rebuild)
    with pytest.raises(RuntimeError, match="migration failure"):
        open_database(path)

    with closing(connect(path)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (1,)
        assert (
            connection.execute("PRAGMA table_info(monthly_conditions)").fetchall()[-1][1]
            == "part_weekly_hours_limit"
        )
        assert (
            connection.execute(
                "SELECT name FROM sqlite_master WHERE name = 'monthly_conditions_v2'"
            ).fetchone()
            is None
        )
        validate_schema_version(connection, 1)


@pytest.mark.parametrize("version", [1, 2, 3, 4, 5])
def test_old_schema_migrates_seed_only_and_validates_by_version(
    tmp_path: Path, version: int
) -> None:
    path = tmp_path / "shift.db"
    with closing(connect(path)) as connection, transaction(connection):
        for statement in migrations._statements(migrations._schema_sql(version)):
            connection.execute(statement)
        migrations.insert_initial_data(connection)
        connection.execute(
            "UPDATE constraint_rules SET rule_type = 'sequence' WHERE display_order = 4"
        )
        connection.execute(
            "INSERT INTO constraint_rules VALUES (?, 'sequence', 'all', NULL, "
            "'required', NULL, 1, 5, NULL, NULL)",
            (str(uuid.uuid4()),),
        )
        custom_id = connection.execute(
            "SELECT constraint_rule_id FROM constraint_rules WHERE display_order = 5"
        ).fetchone()[0]
        connection.execute(
            "INSERT INTO constraint_rule_shift_types "
            "SELECT ?, shift_type_id, role FROM constraint_rule_shift_types "
            "WHERE constraint_rule_id = "
            "(SELECT constraint_rule_id FROM constraint_rules WHERE display_order = 4)",
            (custom_id,),
        )
        connection.execute(f"PRAGMA user_version = {version}")
    integrity_module.validate_database_version(path, version)
    validate_against_common(path, tmp_path / "common.db", expected_version=version)
    with pytest.raises(ValueError, match="スキーマ版が一致しません"):
        validate_against_common(path, tmp_path / "common.db", expected_version=SCHEMA_VERSION)
    with closing(open_database(path)) as connection:
        assert connection.execute(
            "SELECT display_order, rule_type FROM constraint_rules WHERE display_order IN (4, 5) "
            "ORDER BY display_order"
        ).fetchall() == [
            (4, "sequence_forbidden" if version < 3 else "sequence"),
            (5, "sequence"),
        ]
        validate_schema_version(connection, SCHEMA_VERSION)
        with pytest.raises(ShiftSchemaError):
            validate_schema_version(connection, version)
    validate_database(path)


@pytest.mark.parametrize(
    ("actual", "claimed"),
    [
        (1, 2),
        (2, 1),
        (2, 3),
        (3, 2),
        (3, 4),
        (4, 3),
        (4, 5),
        (5, 4),
        (5, 6),
        (6, 5),
    ],
)
def test_versioned_schema_rejects_other_versions(actual: int, claimed: int) -> None:
    with closing(sqlite3.connect(":memory:", autocommit=True)) as connection:
        for statement in migrations._statements(migrations._schema_sql(actual)):
            connection.execute(statement)
        connection.execute(f"PRAGMA user_version = {claimed}")
        with pytest.raises(ShiftSchemaError, match="定義と一致しません"):
            validate_schema_version(connection, claimed)


@pytest.mark.parametrize("version", [1, 2])
def test_v3_migration_failure_rolls_back_all_steps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, version: int
) -> None:
    path = tmp_path / "shift.db"
    with closing(connect(path)) as connection, transaction(connection):
        for statement in migrations._statements(migrations._schema_sql(version)):
            connection.execute(statement)
        connection.execute(f"PRAGMA user_version = {version}")
    migrate = migrations._migrate_v2_to_v3

    def fail(connection: sqlite3.Connection) -> None:
        migrate(connection)
        raise RuntimeError("v3 migration failure")

    monkeypatch.setattr(migrations, "_migrate_v2_to_v3", fail)
    with pytest.raises(RuntimeError, match="v3 migration failure"):
        open_database(path)
    with closing(connect(path)) as connection:
        validate_schema_version(connection, version)
        assert (
            connection.execute(
                "SELECT name FROM sqlite_master WHERE name = 'shift_months'"
            ).fetchone()
            is None
        )


def test_v5_migration_failure_rolls_back_all_steps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "shift.db"
    with closing(connect(path)) as connection, transaction(connection):
        for statement in migrations._statements(migrations._schema_sql(5)):
            connection.execute(statement)
        migrations.insert_initial_data(connection)
        connection.execute("PRAGMA user_version = 5")
    migrate = migrations._migrate_v5_to_v6

    def fail(connection: sqlite3.Connection) -> None:
        migrate(connection)
        raise RuntimeError("v6 migration failure")

    monkeypatch.setattr(migrations, "_migrate_v5_to_v6", fail)
    with pytest.raises(RuntimeError, match="v6 migration failure"):
        open_database(path)
    with closing(connect(path)) as connection:
        validate_schema_version(connection, 5)
        assert (
            connection.execute(
                "SELECT name FROM sqlite_master WHERE name = 'shift_month_versions'"
            ).fetchone()
            is None
        )


def test_v6_schema_migrates_paid_leave_units_and_preserves_months(tmp_path: Path) -> None:
    path = tmp_path / "shift.db"
    snapshot_json_value = "{}"
    month_id = str(uuid.uuid4())
    with closing(connect(path)) as connection, transaction(connection):
        for statement in migrations._statements(migrations._schema_sql(6)):
            connection.execute(statement)
        migrations.insert_initial_data(connection)
        connection.execute(
            """
            INSERT INTO shift_months (
                shift_month_id, target_month, status, snapshot_json,
                snapshot_format_version, snapshot_sha256, snapshot_at,
                created_at, updated_at, drafting_started_at, revision_started_at
            ) VALUES (?, '2027-04', 'preparing', ?, 1, ?, '2027-01-01T00:00:00Z',
                      '2027-01-01T00:00:00Z', '2027-01-01T00:00:00Z', NULL, NULL)
            """,
            (
                month_id,
                snapshot_json_value,
                hashlib.sha256(snapshot_json_value.encode()).hexdigest(),
            ),
        )
        connection.execute(
            """
            INSERT INTO shift_month_versions (
                shift_month_id, version, confirmed_at, confirmed_by_staff_id,
                confirmed_by_name_snapshot, change_reason, required_violation_reason,
                unconfirmed_support_reason, snapshot_sha256, content_sha256,
                evaluation_json, required_violation_count, warning_count,
                shortage_interval_count, previous_month_id, previous_version,
                next_month_id, next_version
            ) VALUES (?, 1, '2027-01-01T00:00:00Z', 'staff-id', '確認者',
                      NULL, NULL, NULL, ?, ?, '{}', 0, 0, 0, NULL, NULL, NULL, NULL)
            """,
            (month_id, "a" * 64, "b" * 64),
        )
        connection.execute(
            """
            INSERT INTO shift_exports (
                export_id, shift_month_id, export_kind, version, format,
                content_sha256, file_name, byte_count, file_sha256, page_count,
                exported_by_staff_id, exported_by_name_snapshot, exported_at
            ) VALUES ('export-id', ?, 'confirmed', 1, 'csv', ?, 'schedule.csv',
                      0, ?, NULL, 'staff-id', '確認者', '2027-01-01T00:00:00Z')
            """,
            (month_id, "c" * 64, "d" * 64),
        )
        connection.execute("PRAGMA user_version = 6")

    with closing(open_database(path)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (7,)
        paid_leave_values = dict(
            connection.execute("SELECT name, paid_leave_half_units FROM shift_types").fetchall()
        )
        assert paid_leave_values["有休"] == 2
        assert paid_leave_values["半休・午前"] == 1
        assert paid_leave_values["半休・午後"] == 1
        assert paid_leave_values["特休"] == 0
        assert connection.execute("SELECT target_month FROM shift_months").fetchone() == (
            "2027-04",
        )
        assert connection.execute(
            "SELECT shift_month_id, version FROM shift_month_versions"
        ).fetchall() == [(month_id, 1)]
        assert connection.execute("SELECT export_id FROM shift_exports").fetchall() == [
            ("export-id",)
        ]
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        validate_schema(connection)


def test_v6_migration_failure_rolls_back_all_steps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "shift.db"
    with closing(connect(path)) as connection, transaction(connection):
        for statement in migrations._statements(migrations._schema_sql(6)):
            connection.execute(statement)
        migrations.insert_initial_data(connection)
        connection.execute("PRAGMA user_version = 6")
    migrate = migrations._migrate_v6_to_v7

    def fail(connection: sqlite3.Connection) -> None:
        migrate(connection)
        raise RuntimeError("v7 migration failure")

    monkeypatch.setattr(migrations, "_migrate_v6_to_v7", fail)
    with pytest.raises(RuntimeError, match="v7 migration failure"):
        open_database(path)
    with closing(connect(path)) as connection:
        validate_schema_version(connection, 6)
        assert connection.execute(
            "SELECT COUNT(*) FROM pragma_table_info('shift_types') "
            "WHERE name = 'paid_leave_half_units'"
        ).fetchone() == (0,)


@pytest.mark.parametrize(
    "step",
    [
        "_migrate_v1_to_v2",
        "_migrate_v2_to_v3",
        "_migrate_v3_to_v4",
        "_migrate_v4_to_v5",
        "_migrate_v5_to_v6",
        "_migrate_v6_to_v7",
    ],
)
def test_v1_migration_rolls_back_every_completed_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    path = tmp_path / "shift.db"
    with closing(connect(path)) as connection, transaction(connection):
        for statement in migrations._statements(migrations._schema_sql(1)):
            connection.execute(statement)
        migrations.insert_initial_data(connection)
        connection.execute("PRAGMA user_version = 1")
        original_rules = connection.execute(
            "SELECT * FROM constraint_rules ORDER BY display_order"
        ).fetchall()
    migrate = getattr(migrations, step)

    def fail(connection: sqlite3.Connection) -> None:
        migrate(connection)
        raise RuntimeError("移行途中の失敗")

    monkeypatch.setattr(migrations, step, fail)
    with pytest.raises(RuntimeError, match="移行途中の失敗"):
        open_database(path)
    with closing(connect(path)) as connection:
        assert read_schema_version(connection) == 1
        validate_schema_version(connection, 1)
        assert (
            connection.execute("SELECT * FROM constraint_rules ORDER BY display_order").fetchall()
            == original_rules
        )


def test_month_repository_round_trip_and_cascade(tmp_path: Path) -> None:
    path = tmp_path / "shift.db"
    with closing(open_database(path)) as connection:
        category_id = connection.execute(
            "SELECT employment_category_id FROM employment_categories LIMIT 1"
        ).fetchone()[0]
        target_id, staff_id = str(uuid.uuid4()), str(uuid.uuid4())
        connection.execute(
            "INSERT INTO shift_targets VALUES (?, ?, '氏名', ?, NULL, NULL, 0, 1)",
            (target_id, staff_id, category_id),
        )
        condition_type = connection.execute(
            "SELECT condition_type FROM employment_categories WHERE employment_category_id = ?",
            (category_id,),
        ).fetchone()[0]
        connection.execute(
            "INSERT INTO monthly_conditions "
            "(monthly_condition_id, shift_target_id, monthly_public_work_limit_mode) "
            "VALUES (?, ?, ?)",
            (str(uuid.uuid4()), target_id, "inherit" if condition_type == "regular" else None),
        )
        shift_type_id = connection.execute(
            "SELECT shift_type_id FROM shift_types LIMIT 1"
        ).fetchone()[0]
        month = ShiftMonth(
            str(uuid.uuid4()),
            "2027-01",
            "preparing",
            "{}",
            1,
            "a" * 64,
            "2026-01-01",
            "2026-01-01",
            "2026-01-01",
            None,
        )
        target = ShiftMonthTarget(
            str(uuid.uuid4()),
            month.shift_month_id,
            target_id,
            staff_id,
            "氏名",
            0,
            "",
            "2026-01-01",
        )
        request = ShiftRequest(
            str(uuid.uuid4()),
            target.shift_month_target_id,
            "2027-01-01",
            "day_off",
            None,
            None,
            None,
            False,
            "high",
            staff_id,
            "氏名",
            "2026-01-01",
        )
        assignment = ShiftAssignment(
            target.shift_month_target_id, "2027-01-01", shift_type_id, True, "2026-01-01"
        )
        repository = SQLiteMonthRepository(connection)
        with repository.transaction():
            repository.save_month(month)
            repository.save_target(target)
            repository.save_request(request)
            repository.save_assignment(assignment)
        assert repository.list_months() == (month,)
        assert repository.list_targets(month.shift_month_id) == (target,)
        assert repository.list_requests(target.shift_month_target_id) == (request,)
        assert repository.list_assignments(target.shift_month_target_id) == (assignment,)
        with repository.transaction():
            repository.delete_request(request.shift_request_id)
        with repository.transaction():
            repository.delete_assignment(target.shift_month_target_id, assignment.assignment_date)
        with pytest.raises(ValueError, match="SHA-256"):
            validate_database(path)
        with repository.transaction():
            repository.save_request(request)
            repository.save_assignment(assignment)
            repository.delete_month(month.shift_month_id)
        assert not repository.list_targets(month.shift_month_id)
        assert not repository.list_requests(target.shift_month_target_id)
        assert not repository.list_assignments(target.shift_month_target_id)


def test_candidate_validation_accepts_valid_assignments_and_rejects_invalid_ones(
    tmp_path: Path,
) -> None:
    path = tmp_path / "shift.db"
    staff_id = str(uuid.uuid4())
    with closing(open_database(path)) as connection:
        month_id = _insert_valid_month(connection, staff_id)
        repository = SQLiteMonthRepository(connection)
        common = _Common(staff_id)
        masters = SQLiteShiftMasterRepository(connection)
        service = ShiftMonthService(repository, masters, common)
        assert len(service.list_months()) == 1
        target = service.list_targets(month_id)[0]
        shift_type_id = service.get_snapshot(month_id).shift_types[0].shift_type_id
        assignment = ShiftAssignment(
            target.shift_month_target_id, "2027-04-01", shift_type_id, False, "2027-04-01T00:00:00Z"
        )

        with repository.transaction():
            repository.save_assignment(assignment)
        with pytest.raises(ValueError, match="準備中の月に割当"):
            validate_database(path)

        with repository.transaction():
            repository.delete_assignment(target.shift_month_target_id, assignment.assignment_date)
        service.start_drafting(month_id)
        service.save_assignments(
            month_id,
            ((target.shift_month_target_id, assignment.assignment_date),),
            shift_type_id,
        )
        validate_database(path)

        with pytest.raises(sqlite3.IntegrityError, match="NOT NULL"):
            connection.execute(
                "INSERT INTO shift_assignments VALUES (?, ?, NULL, 1, ?)",
                (target.shift_month_target_id, "2027-04-02", "2027-04-01T00:00:00Z"),
            )

        snapshot_before = service.get_snapshot(month_id)
        target_before = snapshot_before.targets[0]
        snapshot_after = replace(
            snapshot_before,
            targets=(replace(target_before, employment_start_date="2027-04-02"),),
        )
        month_row = next(item for item in service.list_months() if item.shift_month_id == month_id)
        payload = snapshot_json(snapshot_after)
        with repository.transaction():
            repository.save_month(
                replace(
                    month_row,
                    snapshot_json=payload,
                    snapshot_sha256=snapshot_sha256(payload),
                )
            )
        with pytest.raises(ValueError, match="割当日が対象者の在籍期間外"):
            validate_database(path)
        with repository.transaction():
            repository.save_month(month_row)

        snapshot_type_ids = {item.shift_type_id for item in snapshot_before.shift_types}
        unconfigured_type = next(
            item
            for item in masters.list_shift_types()
            if item.shift_type_id not in snapshot_type_ids
        )
        connection.execute(
            "UPDATE shift_assignments SET shift_type_id = ? WHERE shift_month_target_id = ?",
            (unconfigured_type.shift_type_id, target.shift_month_target_id),
        )
        with pytest.raises(ValueError, match="割当の勤務種類が写しにありません"):
            validate_database(path)
        connection.execute(
            "UPDATE shift_assignments SET shift_type_id = ? WHERE shift_month_target_id = ?",
            (shift_type_id, target.shift_month_target_id),
        )

        connection.execute("PRAGMA ignore_check_constraints = ON")
        connection.execute(
            "UPDATE shift_assignments SET is_fixed = 2 WHERE shift_month_target_id = ?",
            (target.shift_month_target_id,),
        )
        connection.execute("PRAGMA ignore_check_constraints = OFF")
        with pytest.raises(ValueError, match="固定フラグ"):
            validate_database(path)
        connection.execute(
            "UPDATE shift_assignments SET is_fixed = 0 WHERE shift_month_target_id = ?",
            (target.shift_month_target_id,),
        )

        connection.execute(
            "UPDATE shift_assignments SET assignment_date = '2027-05-01' "
            "WHERE shift_month_target_id = ?",
            (target.shift_month_target_id,),
        )
        with pytest.raises(ValueError, match="割当日が対象月外"):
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


def test_validate_database_accepts_supported_attribute_rows(tmp_path: Path) -> None:
    path = tmp_path / "shift.db"
    with closing(open_database(path)) as connection:
        connection.execute(
            "INSERT INTO attributes VALUES (?, 'qualification', '資格', 0, 1)",
            (str(uuid.uuid4()),),
        )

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


def test_v3_to_v4_migration_initializes_generation_data_and_auto_assignment(
    tmp_path: Path,
) -> None:
    path = tmp_path / "shift.db"
    with closing(connect(path)) as connection, transaction(connection):
        for statement in migrations._statements(migrations._schema_sql(3)):
            connection.execute(statement)
        migrations.insert_initial_data(connection)
        connection.execute("PRAGMA user_version = 3")

    with closing(open_database(path)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)
        rows = {
            str(name): auto_assignable
            for name, auto_assignable in connection.execute(
                "SELECT name, auto_assignable FROM shift_types"
            )
        }
        assert {name for name, enabled in rows.items() if enabled == 0} == {
            "有休",
            "半休・午前",
            "半休・午後",
            "特休",
            "研修",
            "派遣応援",
        }
        assert rows["公休"] == 1
        assert connection.execute("SELECT COUNT(*) FROM shift_objective_weights").fetchone() == (
            len(migrations._DEFAULT_OBJECTIVE_WEIGHTS),
        )
        assert connection.execute("SELECT COUNT(*) FROM shift_generation_runs").fetchone() == (0,)
        validate_schema_version(connection, SCHEMA_VERSION)


def test_v3_to_v4_migration_failure_rolls_back_schema_and_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "shift.db"
    with closing(connect(path)) as connection, transaction(connection):
        for statement in migrations._statements(migrations._schema_sql(3)):
            connection.execute(statement)
        connection.execute("PRAGMA user_version = 3")
    migrate = migrations._migrate_v3_to_v4

    def fail_after_migration(connection: sqlite3.Connection) -> None:
        migrate(connection)
        raise RuntimeError("v4 migration failure")

    monkeypatch.setattr(migrations, "_migrate_v3_to_v4", fail_after_migration)
    with pytest.raises(RuntimeError, match="v4 migration failure"):
        open_database(path)
    with closing(connect(path)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (3,)
        assert (
            connection.execute("PRAGMA table_info(shift_types)").fetchall()[-1][1]
            != "auto_assignable"
        )
        assert (
            connection.execute(
                "SELECT name FROM sqlite_master WHERE name = 'shift_generation_runs'"
            ).fetchone()
            is None
        )
        validate_schema_version(connection, 3)


def test_v4_to_v5_migration_failure_rolls_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "shift.db"
    with closing(connect(path)) as connection, transaction(connection):
        for statement in migrations._statements(migrations._schema_sql(4)):
            connection.execute(statement)
        migrations.insert_initial_data(connection)
        connection.execute("PRAGMA user_version = 4")
    migrate = migrations._migrate_v4_to_v5

    def fail_after_migration(connection: sqlite3.Connection) -> None:
        migrate(connection)
        raise RuntimeError("v5 migration failure")

    monkeypatch.setattr(migrations, "_migrate_v4_to_v5", fail_after_migration)
    with pytest.raises(RuntimeError, match="v5 migration failure"):
        open_database(path)
    with closing(connect(path)) as connection:
        validate_schema_version(connection, 4)
        assert "snapshot_json" not in {
            row[1] for row in connection.execute("PRAGMA table_info(shift_generation_runs)")
        }


@pytest.mark.parametrize(
    ("statement", "message"),
    [
        ("DELETE FROM shift_settings", "シフト設定"),
        ("DELETE FROM monthly_conditions", "月間条件"),
        ("UPDATE day_types SET is_active = 0 WHERE display_order = 0", "有効な日区分"),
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
        target_id = str(uuid.uuid4())
        connection.execute(
            """
            INSERT INTO shift_targets (
                shift_target_id, staff_id, staff_name_snapshot, employment_category_id,
                employment_start_date, employment_end_date, display_order, is_active
            ) VALUES (?, ?, '担当者', ?, NULL, NULL, 0, 1)
            """,
            (
                target_id,
                absent_staff_id,
                connection.execute(
                    "SELECT employment_category_id FROM employment_categories "
                    "WHERE condition_type = 'regular'"
                ).fetchone()[0],
            ),
        )
        connection.execute(
            "INSERT INTO monthly_conditions "
            "(monthly_condition_id, employment_category_id, shift_target_id, "
            "monthly_public_work_limit_mode) VALUES (?, NULL, ?, 'inherit')",
            (str(uuid.uuid4()), target_id),
        )
    with closing(sqlite3.connect(common_path, autocommit=True)) as common:
        common.execute("CREATE TABLE staff (staff_id TEXT PRIMARY KEY)")
        common.execute("INSERT INTO staff VALUES (?)", (str(uuid.uuid4()),))

    with pytest.raises(ValueError, match="存在しない担当者 UUID"):
        validate_against_common(shift_path, common_path)


def test_validate_against_common_accepts_valid_target_data(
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
        target_id = str(uuid.uuid4())
        connection.execute(
            """
            INSERT INTO shift_targets (
                shift_target_id, staff_id, staff_name_snapshot, employment_category_id,
                employment_start_date, employment_end_date, display_order, is_active
            ) VALUES (?, ?, '担当者', ?, NULL, NULL, 0, 1)
            """,
            (target_id, staff_id, category_id),
        )
        connection.execute(
            "INSERT INTO monthly_conditions "
            "(monthly_condition_id, employment_category_id, shift_target_id, "
            "monthly_public_work_limit_mode) VALUES (?, NULL, ?, 'inherit')",
            (str(uuid.uuid4()), target_id),
        )
    with closing(sqlite3.connect(common_path, autocommit=True)) as common:
        common.execute("CREATE TABLE staff (staff_id TEXT PRIMARY KEY)")
        common.execute("INSERT INTO staff VALUES (?)", (staff_id,))

    validate_against_common(shift_path, common_path)


def test_candidate_validation_accepts_valid_month_and_checks_its_staff(
    tmp_path: Path,
) -> None:
    shift_path = tmp_path / "shift.db"
    common_path = tmp_path / "common.db"
    staff_id = str(uuid.uuid4())
    with closing(open_database(shift_path)) as connection:
        _insert_valid_month(connection, staff_id)
    validate_database(shift_path)

    with closing(sqlite3.connect(common_path, autocommit=True)) as common:
        common.execute("CREATE TABLE staff (staff_id TEXT PRIMARY KEY)")
        common.execute("INSERT INTO staff VALUES (?)", (staff_id,))
    validate_against_common(shift_path, common_path)

    with closing(open_database(shift_path)) as connection:
        connection.execute("UPDATE shift_month_targets SET staff_name_snapshot = '別名'")
    with pytest.raises(ValueError, match="月の対象者と写し"):
        validate_database(shift_path)

    with closing(open_database(shift_path)) as connection:
        connection.execute("UPDATE shift_month_targets SET staff_name_snapshot = '担当者'")
    with closing(sqlite3.connect(common_path, autocommit=True)) as common:
        common.execute("DELETE FROM staff")
        common.execute("INSERT INTO staff VALUES (?)", (str(uuid.uuid4()),))
    with pytest.raises(ValueError, match="存在しない担当者 UUID"):
        validate_against_common(shift_path, common_path)
    with closing(open_database(shift_path)) as connection:
        connection.execute(
            "UPDATE shift_months SET snapshot_json = '{}', snapshot_sha256 = ?",
            (hashlib.sha256(b"{}").hexdigest(),),
        )
    with pytest.raises(ValueError, match="写しの JSON"):
        validate_database(shift_path)


def test_confirmation_creates_valid_version_and_requires_current_preview(
    tmp_path: Path,
) -> None:
    staff_id = str(uuid.uuid4())
    with closing(open_database(tmp_path / "shift.db")) as connection:
        month_id = _insert_valid_month(connection, staff_id)
        common = _Common(staff_id)
        common.staff = CommonStaff(staff_id, "確定時の氏名", True)
        masters = SQLiteShiftMasterRepository(connection)
        months = SQLiteMonthRepository(connection)
        month_service = ShiftMonthService(months, masters, common)
        month_service.start_drafting(month_id)
        month_service.fill_default_holiday(month_id)
        target = months.list_targets(month_id)[0]
        request = ShiftRequest(
            str(uuid.uuid4()),
            target.shift_month_target_id,
            "2027-04-15",
            "day_off",
            None,
            None,
            None,
            False,
            "high",
            staff_id,
            "希望入力者",
            "2027-04-01T00:00:00Z",
        )
        with months.transaction():
            months.save_request(request)
        support_slot_id = str(uuid.uuid4())
        connection.execute(
            """
            INSERT INTO support_slots (
                support_slot_id, slot_date, start_time, end_time, staff_count,
                source_name, staff_name, notes, status, created_at, updated_at
            ) VALUES (?, '2027-04-15', '09:00', '12:00', 1, '派遣元', NULL, '',
                      'unconfirmed', '2027-04-01T00:00:00Z', '2027-04-01T00:00:00Z')
            """,
            (support_slot_id,),
        )
        attribute_id = str(uuid.uuid4())
        attribute_name = "資格"
        connection.execute(
            "INSERT INTO attributes VALUES (?, 'qualification', ?, 0, 1)",
            (attribute_id, attribute_name),
        )
        connection.execute(
            "INSERT INTO support_slot_attributes VALUES (?, ?)",
            (support_slot_id, attribute_id),
        )
        confirmation_repository = SQLiteConfirmationRepository(connection)
        service = ShiftService(
            common,
            masters,
            months,
            boundary_reader=SQLiteConfirmedAssignmentsReader(connection),
            confirmation_repository=confirmation_repository,
        )
        assert service.confirmations is not None
        preview = service.confirmations.preview(month_id)
        assert preview.integrity_issues == ()
        assert preview.unconfirmed_support_count == 1
        with pytest.raises(ValueError, match="入力が変更"):
            service.confirmations.confirm(
                month_id,
                expected_input_sha256="0" * 64,
                confirmed_by_staff_id=staff_id,
            )
        assert confirmation_repository.latest_version(month_id) == 0
        with pytest.raises(ValueError, match="未確定応援"):
            service.confirmations.confirm(
                month_id,
                expected_input_sha256=preview.input_sha256,
                confirmed_by_staff_id=staff_id,
                required_violation_reason=(
                    "必須条件違反の承認理由" if preview.required_violation_count else None
                ),
            )
        with pytest.raises(ValueError, match="有効な担当者"):
            service.confirmations.confirm(
                month_id,
                expected_input_sha256=preview.input_sha256,
                confirmed_by_staff_id=str(uuid.uuid4()),
                unconfirmed_support_reason="理由",
            )
        failing_service = ShiftService(
            common,
            masters,
            months,
            boundary_reader=SQLiteConfirmedAssignmentsReader(connection),
            confirmation_repository=SQLiteConfirmationRepository(
                _CommitFailingConnection(connection)  # type: ignore[arg-type]
            ),
        )
        assert failing_service.confirmations is not None
        failing_preview = failing_service.confirmations.preview(month_id)
        with pytest.raises(RuntimeError, match="COMMIT failure"):
            failing_service.confirmations.confirm(
                month_id,
                expected_input_sha256=failing_preview.input_sha256,
                confirmed_by_staff_id=staff_id,
                required_violation_reason=(
                    "必須条件違反の承認理由" if failing_preview.required_violation_count else None
                ),
                unconfirmed_support_reason="未確定の応援枠を含める理由",
            )
        assert connection.execute(
            "SELECT status FROM shift_months WHERE shift_month_id = ?", (month_id,)
        ).fetchone() == ("drafting",)
        assert confirmation_repository.latest_version(month_id) == 0

        assert (
            service.confirmations.confirm(
                month_id,
                expected_input_sha256=preview.input_sha256,
                confirmed_by_staff_id=staff_id,
                required_violation_reason=(
                    "必須条件違反の承認理由" if preview.required_violation_count else None
                ),
                unconfirmed_support_reason="未確定の応援枠を含める理由",
            )
            == 1
        )
        assert months.list_months()[0].status == "confirmed"
        with pytest.raises(ValueError, match="作成中の月だけ"):
            service.confirmations.preview(month_id)
        with pytest.raises(ValueError, match="作成中の月だけ"):
            service.confirmations.confirm(
                month_id,
                expected_input_sha256=preview.input_sha256,
                confirmed_by_staff_id=staff_id,
            )
        connection.execute(
            "UPDATE shift_months SET status = 'revising', revision_started_at = ? "
            "WHERE shift_month_id = ?",
            ("2027-04-02T00:00:00Z", month_id),
        )
        revising_preview = service.confirmations.preview(month_id)
        assert revising_preview.input_sha256
        with pytest.raises(ValueError, match="作成中の月だけ"):
            service.confirmations.confirm(
                month_id,
                expected_input_sha256=preview.input_sha256,
                confirmed_by_staff_id=staff_id,
            )
        connection.execute(
            "UPDATE shift_months SET status = 'confirmed', revision_started_at = NULL "
            "WHERE shift_month_id = ?",
            (month_id,),
        )
        assert connection.execute(
            "SELECT version FROM shift_month_versions WHERE shift_month_id = ?",
            (month_id,),
        ).fetchone() == (1,)
        assert connection.execute(
            "SELECT staff_name_snapshot FROM shift_version_targets "
            "WHERE shift_month_id = ? AND version = 1",
            (month_id,),
        ).fetchone() == ("確定時の氏名",)
        assert connection.execute(
            "SELECT shift_request_id FROM shift_version_requests "
            "WHERE shift_month_id = ? AND version = 1",
            (month_id,),
        ).fetchone() == (request.shift_request_id,)
        assert connection.execute(
            "SELECT attributes_json FROM shift_version_support_slots "
            "WHERE shift_month_id = ? AND version = 1",
            (month_id,),
        ).fetchone() == (canonical_json(((attribute_id, attribute_name),)),)

        class UpdatedReferences(SQLiteConfirmationRepository):
            def adjacent_references(self, target_month: str):
                del target_month
                return VersionReference("previous-month", 1), None

            def version_references(self, shift_month_id: str, version: int):
                del shift_month_id, version
                return None, None

        class ReferenceReader(SQLiteConfirmedAssignmentsReader):
            def load_reference(self, reference, shift_target_ids):
                del shift_target_ids
                return ConfirmedBoundaryAssignments(reference is not None, False)

        impact_service = ShiftService(
            common,
            masters,
            months,
            boundary_reader=ReferenceReader(connection),
            confirmation_repository=UpdatedReferences(connection),
        )
        impacts = impact_service.boundary_impacts(month_id)
        assert len(impacts) == 1
        assert impacts[0].side == "previous"
        assert impacts[0].recorded_reference is None
        assert impacts[0].latest_reference == VersionReference("previous-month", 1)
        assert not impacts[0].introduced_issues
        assert len(impacts[0].resolved_issues) == 2
        assert all("前月" in item.message for item in impacts[0].resolved_issues)

        class NoImpactReferences(SQLiteConfirmationRepository):
            def adjacent_references(self, target_month: str):
                del target_month
                return VersionReference("previous-month", 2), None

            def version_references(self, shift_month_id: str, version: int):
                del shift_month_id, version
                return VersionReference("previous-month", 1), None

        no_impact_service = ShiftService(
            common,
            masters,
            months,
            boundary_reader=ReferenceReader(connection),
            confirmation_repository=NoImpactReferences(connection),
        )
        no_impacts = no_impact_service.boundary_impacts(month_id)
        assert len(no_impacts) == 1
        assert no_impacts[0].recorded_reference == VersionReference("previous-month", 1)
        assert no_impacts[0].latest_reference == VersionReference("previous-month", 2)
        assert not no_impacts[0].introduced_issues
        assert not no_impacts[0].resolved_issues

        version_inputs = confirmation_repository.version_evaluation_inputs(month_id, 1)
        assert version_inputs.requests == (request,)
        assert version_inputs.support_slots[0].attribute_ids == (attribute_id,)
        connection.execute("SAVEPOINT change_working_copy")
        connection.execute(
            "UPDATE shift_months SET status = 'revising', revision_started_at = ? "
            "WHERE shift_month_id = ?",
            ("2027-04-02T00:00:00Z", month_id),
        )
        connection.execute(
            "DELETE FROM shift_requests WHERE shift_request_id = ?", (request.shift_request_id,)
        )
        connection.execute(
            "DELETE FROM shift_assignments WHERE shift_month_target_id = ?",
            (target.shift_month_target_id,),
        )
        connection.execute(
            "UPDATE support_slots SET status = 'cancelled' WHERE support_slot_id = ?",
            (support_slot_id,),
        )
        assert impact_service.boundary_impacts(month_id) == impacts
        connection.execute("ROLLBACK TO change_working_copy")
        connection.execute("RELEASE change_working_copy")
    validate_database(tmp_path / "shift.db")


def test_revision_confirmation_records_differences_and_rolls_back_failures(
    tmp_path: Path,
) -> None:
    staff_id = str(uuid.uuid4())
    with closing(open_database(tmp_path / "shift.db")) as connection:
        month_id = _insert_valid_month(connection, staff_id)
        _confirm_valid_month(connection, month_id, staff_id)
        common = _Common(staff_id)
        masters = SQLiteShiftMasterRepository(connection)
        months = SQLiteMonthRepository(connection)
        repository = SQLiteConfirmationRepository(connection)
        service = ShiftService(
            common,
            masters,
            months,
            boundary_reader=SQLiteConfirmedAssignmentsReader(connection),
            confirmation_repository=repository,
        )
        assert service.confirmations is not None
        service.confirmations.start_revision(month_id)

        target = months.list_targets(month_id)[0]
        current_assignment = months.list_assignments(target.shift_month_target_id)[0]
        months.save_assignment(replace(current_assignment, is_fixed=True))
        fixed_only_preview = service.confirmations.preview(month_id)
        assert fixed_only_preview.assignment_changes == ()
        assert service.confirmations.revision_discard_counts(month_id) == (1, 0)
        with pytest.raises(ValueError, match="変更がありません"):
            service.confirmations.confirm_revision(
                month_id,
                expected_input_sha256=fixed_only_preview.input_sha256,
                confirmed_by_staff_id=staff_id,
                change_reason="固定状態の変更だけ",
            )

        snapshot = service.months.get_snapshot(month_id)  # type: ignore[union-attr]
        alternate_type = next(
            item.shift_type_id
            for item in snapshot.shift_types
            if item.shift_type_id != current_assignment.shift_type_id
        )
        service.months.save_assignments(  # type: ignore[union-attr]
            month_id,
            ((target.shift_month_target_id, current_assignment.assignment_date),),
            alternate_type,
        )
        support_slot_id = str(
            connection.execute(
                "SELECT support_slot_id FROM support_slots WHERE slot_date = '2027-04-15'"
            ).fetchone()[0]
        )
        service.support_slots.set_status(support_slot_id, "cancelled")
        preview = service.confirmations.preview(month_id)
        assert len(preview.assignment_changes) == 1
        assert len(preview.support_changes) == 1
        assert service.confirmations.revision_discard_counts(month_id) == (1, 1)
        required_reason = "業務上の理由" if preview.required_violation_count else None
        with pytest.raises(ValueError, match="変更理由"):
            service.confirmations.confirm_revision(
                month_id,
                expected_input_sha256=preview.input_sha256,
                confirmed_by_staff_id=staff_id,
                change_reason=" ",
            )

        class FailingRevisionRepository(SQLiteConfirmationRepository):
            def save_revision_changes(
                self,
                shift_month_id: str,
                version: int,
                assignment_changes: tuple[dict[str, object], ...],
                support_changes: tuple[dict[str, object], ...],
            ) -> None:
                super().save_revision_changes(
                    shift_month_id, version, assignment_changes, support_changes
                )
                raise RuntimeError("差分保存後の失敗")

        failing_service = ShiftService(
            common,
            masters,
            months,
            boundary_reader=SQLiteConfirmedAssignmentsReader(connection),
            confirmation_repository=FailingRevisionRepository(connection),
        )
        assert failing_service.confirmations is not None
        with pytest.raises(RuntimeError, match="差分保存後"):
            failing_service.confirmations.confirm_revision(
                month_id,
                expected_input_sha256=preview.input_sha256,
                confirmed_by_staff_id=staff_id,
                change_reason="交代に伴う変更",
                required_violation_reason=required_reason,
            )
        assert repository.latest_version(month_id) == 1
        assert months.list_months()[0].status == "revising"
        assert connection.execute(
            "SELECT COUNT(*) FROM shift_version_assignment_changes WHERE shift_month_id = ?",
            (month_id,),
        ).fetchone() == (0,)

        commit_failing_service = ShiftService(
            common,
            masters,
            months,
            boundary_reader=SQLiteConfirmedAssignmentsReader(connection),
            confirmation_repository=SQLiteConfirmationRepository(
                _CommitFailingConnection(connection)  # type: ignore[arg-type]
            ),
        )
        assert commit_failing_service.confirmations is not None
        with pytest.raises(RuntimeError, match="COMMIT failure"):
            commit_failing_service.confirmations.confirm_revision(
                month_id,
                expected_input_sha256=preview.input_sha256,
                confirmed_by_staff_id=staff_id,
                change_reason="交代に伴う変更",
                required_violation_reason=required_reason,
            )
        assert repository.latest_version(month_id) == 1
        assert months.list_months()[0].status == "revising"

        assert (
            service.confirmations.confirm_revision(
                month_id,
                expected_input_sha256=preview.input_sha256,
                confirmed_by_staff_id=staff_id,
                change_reason="交代に伴う変更",
                required_violation_reason=required_reason,
            )
            == 2
        )
        assert months.list_months()[0].status == "confirmed"
        assert connection.execute(
            "SELECT change_reason FROM shift_month_versions "
            "WHERE shift_month_id = ? AND version = 2",
            (month_id,),
        ).fetchone() == ("交代に伴う変更",)
        assert connection.execute(
            "SELECT before_shift_type_id, after_shift_type_id "
            "FROM shift_version_assignment_changes WHERE shift_month_id = ? AND version = 2",
            (month_id,),
        ).fetchone() == (current_assignment.shift_type_id, alternate_type)
        assert connection.execute(
            "SELECT change_type FROM shift_version_support_changes "
            "WHERE shift_month_id = ? AND version = 2 AND support_slot_id = ?",
            (month_id, support_slot_id),
        ).fetchone() == ("cancelled",)
        history = service.confirmations.version_history(month_id)
        assert [item.version for item in history] == [2, 1]
        assert history[0].assignment_changes[0].staff_name_snapshot
        assert history[0].assignment_changes[0].before_shift_type_id == (
            current_assignment.shift_type_id
        )
        assert history[0].assignment_changes[0].after_shift_type_id == alternate_type
        assert history[0].support_changes[0].change_type == "cancelled"
        assert history[0].previous_reference is None
        assert history[0].evaluation_json
        validate_database(tmp_path / "shift.db")


def test_revision_discard_restores_latest_assignments_and_support_slots(
    tmp_path: Path,
) -> None:
    staff_id = str(uuid.uuid4())
    with closing(open_database(tmp_path / "shift.db")) as connection:
        month_id = _insert_valid_month(connection, staff_id)
        _confirm_valid_month(connection, month_id, staff_id)
        common = _Common(staff_id)
        masters = SQLiteShiftMasterRepository(connection)
        months = SQLiteMonthRepository(connection)
        repository = SQLiteConfirmationRepository(connection)
        service = ShiftService(
            common,
            masters,
            months,
            boundary_reader=SQLiteConfirmedAssignmentsReader(connection),
            confirmation_repository=repository,
        )
        assert service.confirmations is not None
        assert service.months is not None
        original = repository.version_evaluation_inputs(month_id, 1)
        service.confirmations.start_revision(month_id)
        target = months.list_targets(month_id)[0]
        assignment = original.assignments[0]
        alternate_type = next(
            item.shift_type_id
            for item in service.months.get_snapshot(month_id).shift_types
            if item.shift_type_id != assignment.shift_type_id
        )
        service.months.save_assignments(
            month_id,
            ((target.shift_month_target_id, assignment.assignment_date),),
            alternate_type,
        )
        service.months.save_target_notes(month_id, target.shift_month_target_id, "破棄後も残す")
        added_slot = service.support_slots.save(
            support_slot_id=None,
            slot_date="2027-04-20",
            start_time="09:00",
            end_time="10:00",
            staff_count=1,
            source_name="追加応援",
            staff_name=None,
            notes="変更中だけ",
            status="unconfirmed",
            attribute_ids=(),
        )

        class FailingRestoreRepository(SQLiteConfirmationRepository):
            def restore_revision(
                self,
                shift_month_id: str,
                assignments: tuple[ShiftAssignment, ...],
                support_slots: tuple[SupportSlot, ...],
                updated_at: str,
            ) -> None:
                super().restore_revision(shift_month_id, assignments, support_slots, updated_at)
                raise RuntimeError("復元途中の失敗")

        failing_service = ShiftService(
            common,
            masters,
            months,
            boundary_reader=SQLiteConfirmedAssignmentsReader(connection),
            confirmation_repository=FailingRestoreRepository(connection),
        )
        assert failing_service.confirmations is not None
        with pytest.raises(RuntimeError, match="復元途中"):
            failing_service.confirmations.discard_revision(month_id)
        assert months.list_months()[0].status == "revising"
        assert masters.get_support_slot(added_slot) is not None

        commit_failing_service = ShiftService(
            common,
            masters,
            months,
            boundary_reader=SQLiteConfirmedAssignmentsReader(connection),
            confirmation_repository=SQLiteConfirmationRepository(
                _CommitFailingConnection(connection)  # type: ignore[arg-type]
            ),
        )
        assert commit_failing_service.confirmations is not None
        with pytest.raises(RuntimeError, match="COMMIT failure"):
            commit_failing_service.confirmations.discard_revision(month_id)
        assert months.list_months()[0].status == "revising"
        assert masters.get_support_slot(added_slot) is not None

        service.confirmations.discard_revision(month_id)

        assert months.list_months()[0].status == "confirmed"
        assert tuple(
            (item.shift_type_id, item.is_fixed, item.assignment_date)
            for item in months.list_assignments(target.shift_month_target_id)
        ) == tuple(
            (item.shift_type_id, item.is_fixed, item.assignment_date)
            for item in original.assignments
        )
        assert months.list_targets(month_id)[0].notes == "破棄後も残す"
        restored_slots = service.support_slots.list_month("2027-04")
        assert tuple(
            (
                item.support_slot_id,
                item.slot_date,
                item.start_time,
                item.end_time,
                item.staff_count,
                item.source_name,
                item.staff_name,
                item.notes,
                item.status,
                item.attribute_ids,
            )
            for item in restored_slots
        ) == tuple(
            (
                item.support_slot_id,
                item.slot_date,
                item.start_time,
                item.end_time,
                item.staff_count,
                item.source_name,
                item.staff_name,
                item.notes,
                item.status,
                item.attribute_ids,
            )
            for item in original.support_slots
        )
        assert masters.get_support_slot(added_slot) is None
        assert repository.latest_version(month_id) == 1
        validate_database(tmp_path / "shift.db")


def test_revision_support_cancellation_shortage_needs_only_change_reason(
    tmp_path: Path,
) -> None:
    staff_id = str(uuid.uuid4())
    with closing(open_database(tmp_path / "shift.db")) as connection:
        month_id = _insert_valid_month(connection, staff_id)
        common = _Common(staff_id)
        masters = SQLiteShiftMasterRepository(connection)
        months = SQLiteMonthRepository(connection)
        _confirm_valid_month(connection, month_id, staff_id)

        repository = SQLiteConfirmationRepository(connection)
        service = ShiftService(
            common,
            masters,
            months,
            boundary_reader=SQLiteConfirmedAssignmentsReader(connection),
            confirmation_repository=repository,
        )

        def evaluate_without_required(selected_month_id: str):
            problem, result = service._confirmation_evaluation(selected_month_id)
            staffing = tuple(
                item
                for item in result.staffing
                if (item.date, item.interval_index, item.attribute_id) != ("2027-04-15", 18, None)
            ) + (
                StaffingPoint(
                    "2027-04-15",
                    18,
                    None,
                    2,
                    None,
                    0,
                    0,
                    2,
                    0,
                    2,
                    0,
                    1,
                    "cancelled_support",
                ),
            )
            return problem, replace(
                result,
                issues=tuple(issue for issue in result.issues if issue.category != "required")
                + (
                    EvaluationIssue(
                        "preferred",
                        None,
                        None,
                        "2027-04-15",
                        540,
                        570,
                        2,
                        "人",
                        None,
                        "必要人員が不足しています (中止された応援枠があります)。",
                    ),
                ),
                staffing=staffing,
            )

        service.confirmations = ConfirmationService(
            months,
            repository,
            common,
            evaluate_without_required,
        )
        assert service.confirmations is not None
        support_id = str(
            connection.execute(
                "SELECT support_slot_id FROM support_slots WHERE slot_date = '2027-04-15'"
            ).fetchone()[0]
        )
        service.confirmations.start_revision(month_id)
        service.support_slots.set_status(support_id, "cancelled")
        preview = service.confirmations.preview(month_id)
        assert preview.required_violation_count == 0
        assert any(issue.category == "preferred" for issue in preview.evaluation.issues)
        assert any(item.shortage > 0 for item in preview.evaluation.staffing)
        assert (
            service.confirmations.confirm_revision(
                month_id,
                expected_input_sha256=preview.input_sha256,
                confirmed_by_staff_id=staff_id,
                change_reason="受入応援の中止",
            )
            == 2
        )
        assert connection.execute(
            "SELECT required_violation_reason FROM shift_month_versions "
            "WHERE shift_month_id = ? AND version = 2",
            (month_id,),
        ).fetchone() == (None,)


def test_confirmed_boundary_reader_uses_latest_version_not_working_copy(
    tmp_path: Path,
) -> None:
    staff_id = str(uuid.uuid4())
    with closing(open_database(tmp_path / "shift.db")) as connection:
        month_id = _insert_valid_month(connection, staff_id)
        target = connection.execute(
            "SELECT shift_month_target_id, shift_target_id FROM shift_month_targets "
            "WHERE shift_month_id = ?",
            (month_id,),
        ).fetchone()
        shift_month_target_id, shift_target_id = target
        snapshot_json_value = connection.execute(
            "SELECT snapshot_json FROM shift_months WHERE shift_month_id = ?",
            (month_id,),
        ).fetchone()[0]
        snapshot_shift_types = parse_month_snapshot(snapshot_json_value).shift_types
        versioned_type = snapshot_shift_types[0].shift_type_id
        previous_snapshot = parse_month_snapshot(snapshot_json_value)
        previous_snapshot_json = snapshot_json(
            replace(
                previous_snapshot,
                shift_types=(
                    replace(previous_snapshot.shift_types[0], name="旧"),
                    *previous_snapshot.shift_types[1:],
                ),
            )
        )
        previous_snapshot_hash = snapshot_sha256(previous_snapshot_json)
        month_id_for_prev = str(uuid.uuid4())
        initial_boundary = SQLiteConfirmedAssignmentsReader(connection).load(
            "2027-04", (shift_target_id,)
        )
        assert not initial_boundary.previous_month_confirmed
        assert not initial_boundary.previous_assignments
        current_type = str(
            connection.execute(
                "SELECT shift_type_id FROM shift_types WHERE shift_type_id != ? LIMIT 1",
                (versioned_type,),
            ).fetchone()[0]
        )
        connection.execute(
            """
            INSERT INTO shift_months (
                shift_month_id, target_month, status, snapshot_json,
                snapshot_format_version, snapshot_sha256, snapshot_at, created_at,
                updated_at, drafting_started_at, revision_started_at
            ) VALUES (?, '2027-03', 'confirmed', ?, 2, ?, '2026-01-01T00:00:00Z',
                      '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z',
                      '2026-01-01T00:00:00Z', NULL)
            """,
            (month_id_for_prev, previous_snapshot_json, previous_snapshot_hash),
        )
        connection.execute(
            """
            INSERT INTO shift_month_versions (
                shift_month_id, version, confirmed_at, confirmed_by_staff_id,
                confirmed_by_name_snapshot, change_reason, required_violation_reason,
                unconfirmed_support_reason, snapshot_sha256, content_sha256,
                evaluation_json, required_violation_count, warning_count,
                shortage_interval_count, previous_month_id, previous_version,
                next_month_id, next_version
            ) VALUES (?, 1, '2026-01-01T00:00:00Z', ?, '操作者', NULL, NULL, NULL,
                      ?, ?, '{}', 0, 0, 0, NULL, NULL, NULL, NULL)
            """,
            (month_id_for_prev, staff_id, previous_snapshot_hash, "b" * 64),
        )
        connection.execute(
            """
            INSERT INTO shift_version_targets VALUES (?, 1, ?, ?, ?, '版の氏名', 0)
            """,
            (month_id_for_prev, shift_month_target_id, shift_target_id, staff_id),
        )
        connection.execute(
            """
            INSERT INTO shift_version_assignments VALUES (?, 1, ?, '2027-03-31', ?, 0)
            """,
            (month_id_for_prev, shift_month_target_id, versioned_type),
        )
        next_month_id = str(uuid.uuid4())
        next_snapshot_json = snapshot_json(
            replace(
                previous_snapshot,
                target_month="2027-05",
                calendar_days=tuple(
                    replace(previous_snapshot.calendar_days[0], calendar_date=f"2027-05-{day:02}")
                    for day in range(1, 32)
                ),
                monthly_values=tuple(
                    replace(value, month=5) for value in previous_snapshot.monthly_values
                ),
                shift_types=(
                    replace(previous_snapshot.shift_types[0], name="翌月"),
                    *previous_snapshot.shift_types[1:],
                ),
            )
        )
        next_snapshot_hash = snapshot_sha256(next_snapshot_json)
        connection.execute(
            """
            INSERT INTO shift_months
            SELECT ?, '2027-05', 'revising', ?, snapshot_format_version, ?,
                   snapshot_at, created_at, updated_at, drafting_started_at, updated_at
            FROM shift_months WHERE shift_month_id = ?
            """,
            (next_month_id, next_snapshot_json, next_snapshot_hash, month_id_for_prev),
        )
        connection.execute(
            """
            INSERT INTO shift_month_versions
            SELECT ?, version, confirmed_at, confirmed_by_staff_id, confirmed_by_name_snapshot,
                   change_reason, required_violation_reason, unconfirmed_support_reason, ?,
                   content_sha256, evaluation_json, required_violation_count, warning_count,
                   shortage_interval_count, NULL, NULL, NULL, NULL
            FROM shift_month_versions WHERE shift_month_id = ? AND version = 1
            """,
            (next_month_id, next_snapshot_hash, month_id_for_prev),
        )
        connection.execute(
            """
            INSERT INTO shift_version_targets
            SELECT ?, version, shift_month_target_id, shift_target_id, staff_id,
                   staff_name_snapshot, display_order
            FROM shift_version_targets WHERE shift_month_id = ? AND version = 1
            """,
            (next_month_id, month_id_for_prev),
        )
        connection.execute(
            "INSERT INTO shift_version_assignments VALUES (?, 1, ?, '2027-05-01', ?, 0)",
            (next_month_id, shift_month_target_id, versioned_type),
        )
        connection.execute(
            "INSERT INTO shift_assignments VALUES (?, '2027-04-01', ?, 0, '時刻')",
            (shift_month_target_id, current_type),
        )
        boundary = SQLiteConfirmedAssignmentsReader(connection).load("2027-04", (shift_target_id,))
        referenced = SQLiteConfirmedAssignmentsReader(connection).load_reference(
            VersionReference(month_id_for_prev, 1), (shift_target_id,)
        )
        assert boundary.previous_month_confirmed
        assert boundary.next_month_confirmed
        assert len(boundary.previous_assignments) == 1
        assert boundary.previous_assignments[0].shift_type_id == versioned_type
        assert boundary.previous_assignments[0].is_boundary
        assert referenced.previous_assignments == boundary.previous_assignments
        assert versioned_type in {item.shift_type_id for item in boundary.boundary_shift_types}
        reader = SQLiteConfirmedAssignmentsReader(connection)
        assert reader.load("2027-04", ()) == ConfirmedBoundaryAssignments(True, True)
        assert reader.load_reference(None, ()) == ConfirmedBoundaryAssignments(False, False)
        assert reader.load_reference(
            VersionReference(month_id_for_prev, 1), ()
        ) == ConfirmedBoundaryAssignments(True, False)
        with pytest.raises(ValueError, match="確定版参照が見つかりません"):
            reader.load_reference(VersionReference(str(uuid.uuid4()), 1), (shift_target_id,))
        current_month = next(
            item
            for item in SQLiteMonthRepository(connection).list_months()
            if item.shift_month_id == month_id
        )
        problem = build_problem(
            current_month,
            SQLiteMonthRepository(connection).list_targets(month_id),
            (),
            (),
            previous_assignments=boundary.previous_assignments,
            next_assignments=boundary.next_assignments,
            previous_month_confirmed=boundary.previous_month_confirmed,
            next_month_confirmed=boundary.next_month_confirmed,
            boundary_shift_types=boundary.boundary_shift_types,
        )
        current_definition = next(
            item for item in problem.shift_types if item.shift_type_id == versioned_type
        )
        assert current_definition.name == snapshot_shift_types[0].name
        assert problem.assignments[0].boundary_shift_type is not None
        assert problem.assignments[0].boundary_shift_type.name == "旧"
        assert problem.assignments[1].boundary_shift_type is not None
        assert problem.assignments[1].boundary_shift_type.name == "翌月"


@pytest.mark.parametrize(
    ("initially_working", "change_boundary", "late_confirmation"),
    [(False, True, False), (True, True, False), (False, False, False), (False, True, True)],
)
def test_boundary_impacts_compare_persisted_versions(
    tmp_path: Path, initially_working: bool, change_boundary: bool, late_confirmation: bool
) -> None:
    staff_id = str(uuid.uuid4())
    with closing(open_database(tmp_path / "shift.db")) as connection:
        april_id = _insert_valid_month(connection, staff_id)
        common = _Common(staff_id)
        masters = SQLiteShiftMasterRepository(connection)
        months = SQLiteMonthRepository(connection)
        repository = SQLiteConfirmationRepository(connection)
        service = ShiftService(
            common,
            masters,
            months,
            boundary_reader=SQLiteConfirmedAssignmentsReader(connection),
            confirmation_repository=repository,
        )
        assert service.months is not None
        assert service.confirmations is not None
        april_target = months.list_targets(april_id)[0]
        april_snapshot = parse_month_snapshot(months.list_months()[0].snapshot_json)
        holiday = next(item for item in april_snapshot.shift_types if item.is_default_holiday)
        work = replace(
            next(item for item in april_snapshot.shift_types if not item.is_default_holiday),
            counts_consecutive_days=True,
        )
        april_snapshot = replace(
            april_snapshot,
            shift_types=tuple(
                work if item.shift_type_id == work.shift_type_id else item
                for item in april_snapshot.shift_types
            ),
        )
        updated_snapshot = snapshot_json(april_snapshot)
        connection.execute(
            "UPDATE shift_months SET snapshot_json = ?, snapshot_sha256 = ? "
            "WHERE shift_month_id = ?",
            (updated_snapshot, snapshot_sha256(updated_snapshot), april_id),
        )
        connection.execute(
            "UPDATE shift_types SET counts_consecutive_days = 1 WHERE shift_type_id = ?",
            (work.shift_type_id,),
        )
        service.months.start_drafting(april_id)
        service.months.fill_default_holiday(april_id)
        if initially_working:
            service.months.save_assignments(
                april_id, ((april_target.shift_month_target_id, "2027-04-30"),), work.shift_type_id
            )
        if not late_confirmation:
            preview = service.confirmations.preview(april_id)
            service.confirmations.confirm(
                april_id,
                expected_input_sha256=preview.input_sha256,
                confirmed_by_staff_id=staff_id,
                required_violation_reason="理由" if preview.required_violation_count else None,
            )

        rule_id = str(uuid.uuid4())
        service.save_constraint_rule(
            ConstraintRule(
                rule_id, "max_consecutive_days", "all", None, "required", None, True, 0, 1
            ),
            is_new=True,
        )
        fiscal_year = service.calendar.list_fiscal_years()[0]
        category = next(
            item
            for item in service.list_employment_categories()
            if item.condition_type == "regular"
        )
        service.calendar.save_calendar_month_value(
            fiscal_year.fiscal_year_id, 5, category.employment_category_id, 8, "160"
        )
        masters.save_target_shift_types(
            april_target.shift_target_id,
            (
                TargetShiftTypePreference(holiday.shift_type_id, "normal"),
                TargetShiftTypePreference(work.shift_type_id, "normal"),
            ),
        )
        may_id = service.months.create_month("2027-05", (april_target.shift_target_id,))
        may_target = months.list_targets(may_id)[0]
        service.months.start_drafting(may_id)
        service.months.fill_default_holiday(may_id)
        service.months.save_assignments(
            may_id, ((may_target.shift_month_target_id, "2027-05-01"),), work.shift_type_id
        )
        if initially_working and not late_confirmation:
            assert any(item.rule_id == rule_id for item in service.evaluate_month(may_id).issues)
            generation = GenerationService(
                months,
                masters,
                common,
                SQLiteGenerationRepository(connection),
                boundary_reader=SQLiteConfirmedAssignmentsReader(connection),
                logical_cpu_count=1,
            )
            options = GenerationOptions(date(2027, 5, 1), False)
            assert generation.preview(may_id, options.start_date).previous_month_confirmed
            prepared = generation.prepare(may_id, options).prepared
            assert prepared.previous_month_confirmed
            assert any(
                item.is_boundary and item.assignment_date == "2027-04-30"
                for item in prepared.problem.assignments
            )

            class NeverStop:
                def is_stop_requested(self) -> bool:
                    return False

            outcome = CpSatShiftSolver().solve(
                prepared.problem,
                options,
                replace(prepared.parameters, worker_count=1, time_limit_seconds=2),
                lambda _: None,
                NeverStop(),
            )
            assert outcome.status in {"OPTIMAL", "FEASIBLE"}
            assert generation.complete(prepared, outcome).evaluator_mismatch is False
        preview = service.confirmations.preview(may_id)
        service.confirmations.confirm(
            may_id,
            expected_input_sha256=preview.input_sha256,
            confirmed_by_staff_id=staff_id,
            required_violation_reason="理由" if preview.required_violation_count else None,
        )
        assert repository.version_references(may_id, 1)[0] == (
            None if late_confirmation else VersionReference(april_id, 1)
        )
        recorded = connection.execute(
            "SELECT evaluation_json, content_sha256 FROM shift_month_versions "
            "WHERE shift_month_id = ? AND version = 1",
            (may_id,),
        ).fetchone()
        if late_confirmation:
            preview = service.confirmations.preview(april_id)
            service.confirmations.confirm(
                april_id,
                expected_input_sha256=preview.input_sha256,
                confirmed_by_staff_id=staff_id,
                required_violation_reason="理由" if preview.required_violation_count else None,
            )
            service.confirmations.start_revision(april_id)
            service.months.save_assignments(
                april_id,
                ((april_target.shift_month_target_id, "2027-04-30"),),
                work.shift_type_id,
            )
            preview = service.confirmations.preview(april_id)
            service.confirmations.confirm_revision(
                april_id,
                expected_input_sha256=preview.input_sha256,
                confirmed_by_staff_id=staff_id,
                change_reason="前月末の交代を反映",
                required_violation_reason="理由" if preview.required_violation_count else None,
            )
            assert repository.latest_version(april_id) == 2
            assert repository.version_references(april_id, 2)[1] == VersionReference(may_id, 1)
            (impact,) = service.boundary_impacts(may_id)
            assert impact.side == "previous"
            assert impact.recorded_reference is None
            assert impact.latest_reference == VersionReference(april_id, 2)
            assert any(item.rule_id == rule_id for item in impact.introduced_issues)
            assert any("前月" in item.message for item in impact.resolved_issues)
            assert not any(
                "前月の確定シフトがない" in item.message
                for item in service.evaluate_month(may_id).issues
            )
            assert (
                connection.execute(
                    "SELECT evaluation_json, content_sha256 FROM shift_month_versions "
                    "WHERE shift_month_id = ? AND version = 1",
                    (may_id,),
                ).fetchone()
                == recorded
            )
            validate_database(tmp_path / "shift.db")
            return

        connection.execute(
            """
            INSERT INTO shift_month_versions
            SELECT shift_month_id, 2, confirmed_at, confirmed_by_staff_id,
                   confirmed_by_name_snapshot, '変更理由', required_violation_reason,
                   unconfirmed_support_reason, snapshot_sha256, content_sha256,
                   evaluation_json, required_violation_count, warning_count,
                   shortage_interval_count, previous_month_id, previous_version,
                   next_month_id, next_version
            FROM shift_month_versions WHERE shift_month_id = ? AND version = 1
            """,
            (april_id,),
        )
        connection.execute(
            """
            INSERT INTO shift_version_targets
            SELECT shift_month_id, 2, shift_month_target_id, shift_target_id, staff_id,
                   staff_name_snapshot, display_order
            FROM shift_version_targets WHERE shift_month_id = ? AND version = 1
            """,
            (april_id,),
        )
        connection.execute(
            """
            INSERT INTO shift_version_assignments
            SELECT shift_month_id, 2, shift_month_target_id, assignment_date,
                   shift_type_id, is_fixed
            FROM shift_version_assignments WHERE shift_month_id = ? AND version = 1
            """,
            (april_id,),
        )
        changed_date = "2027-04-30" if change_boundary else "2027-04-01"
        old_type = (
            work.shift_type_id if initially_working and change_boundary else holiday.shift_type_id
        )
        new_type = (
            holiday.shift_type_id if initially_working and change_boundary else work.shift_type_id
        )
        connection.execute(
            "UPDATE shift_version_assignments SET shift_type_id = ? "
            "WHERE shift_month_id = ? AND version = 2 AND assignment_date = ?",
            (new_type, april_id, changed_date),
        )
        connection.execute(
            "UPDATE shift_assignments SET shift_type_id = ? "
            "WHERE shift_month_target_id = ? AND assignment_date = ?",
            (new_type, april_target.shift_month_target_id, changed_date),
        )
        connection.execute(
            "INSERT INTO shift_version_assignment_changes VALUES (?, 2, ?, ?, ?, ?)",
            (april_id, april_target.shift_month_target_id, changed_date, old_type, new_type),
        )
        content_hash = version_content_sha256(
            snapshot_sha256=snapshot_sha256(updated_snapshot),
            targets=integrity_module._version_targets(connection, april_id, 2),
            assignments=integrity_module._version_assignments(connection, april_id, 2),
            requests=integrity_module._version_requests(connection, april_id, 2),
            support_slots=integrity_module._version_support_slots(connection, april_id, 2),
            previous_reference=None,
            next_reference=None,
        )
        connection.execute(
            "UPDATE shift_month_versions SET content_sha256 = ? "
            "WHERE shift_month_id = ? AND version = 2",
            (content_hash, april_id),
        )
        reader = SQLiteConfirmedAssignmentsReader(connection)
        connection.execute("SAVEPOINT change_working_copy")
        connection.execute(
            "UPDATE shift_months SET status = 'revising', revision_started_at = ? "
            "WHERE shift_month_id = ?",
            ("2027-04-02T00:00:00Z", april_id),
        )
        connection.execute(
            "UPDATE shift_assignments SET shift_type_id = ? "
            "WHERE shift_month_target_id = ? AND assignment_date = ?",
            (old_type, april_target.shift_month_target_id, changed_date),
        )
        boundary = reader.load("2027-05", (april_target.shift_target_id,))
        assert boundary.previous_month_confirmed
        assert (
            next(
                item.shift_type_id
                for item in boundary.previous_assignments
                if item.assignment_date == changed_date
            )
            == new_type
        )
        connection.execute("ROLLBACK TO change_working_copy")
        connection.execute("RELEASE change_working_copy")
        impacts = service.boundary_impacts(may_id)
        assert len(impacts) == 1
        impact = impacts[0]
        assert (impact.side, impact.recorded_reference, impact.latest_reference) == (
            "previous",
            VersionReference(april_id, 1),
            VersionReference(april_id, 2),
        )
        introduced = [item for item in impact.introduced_issues if item.rule_id == rule_id]
        resolved = [item for item in impact.resolved_issues if item.rule_id == rule_id]
        assert len(introduced) == (1 if change_boundary and not initially_working else 0)
        assert len(resolved) == (1 if change_boundary and initially_working else 0)
        if change_boundary:
            assert (introduced or resolved)[0].date == "2027-05-01"
        else:
            assert not impact.introduced_issues
            assert not impact.resolved_issues
        assert (
            connection.execute(
                "SELECT evaluation_json, content_sha256 FROM shift_month_versions "
                "WHERE shift_month_id = ? AND version = 1",
                (may_id,),
            ).fetchone()
            == recorded
        )
    validate_database(tmp_path / "shift.db")


def test_candidate_validation_checks_confirmed_version_and_export_history(
    tmp_path: Path,
) -> None:
    path = tmp_path / "shift.db"
    staff_id = str(uuid.uuid4())
    with closing(open_database(path)) as connection:
        month_id = _insert_valid_month(connection, staff_id)
        _confirm_valid_month(connection, month_id, staff_id)
        validate_database(path)
        confirmation_repository = SQLiteConfirmationRepository(connection)
        assert confirmation_repository.latest_version(month_id) == 1
        assert confirmation_repository.version_references(month_id, 1) == (None, None)
        assert confirmation_repository.adjacent_references("2027-04") == (None, None)
        with pytest.raises(ValueError, match="確定版が見つかりません"):
            confirmation_repository.version_references(month_id, 2)
        with pytest.raises(ValueError, match="対象月が見つかりません"):
            confirmation_repository.set_month_status(
                str(uuid.uuid4()), "confirmed", "2027-04-02T00:00:00Z"
            )
        original_evaluation, original_hash = connection.execute(
            "SELECT evaluation_json, content_sha256 FROM shift_month_versions "
            "WHERE shift_month_id = ? AND version = 1",
            (month_id,),
        ).fetchone()

        connection.execute(
            "UPDATE shift_month_versions SET evaluation_json = '{}' "
            "WHERE shift_month_id = ? AND version = 1",
            (month_id,),
        )
        with pytest.raises(ValueError, match="確定版の評価結果の形式"):
            validate_database(path)
        connection.execute(
            "UPDATE shift_month_versions SET evaluation_json = ? "
            "WHERE shift_month_id = ? AND version = 1",
            (original_evaluation, month_id),
        )
        connection.execute(
            "UPDATE shift_month_versions SET content_sha256 = ? "
            "WHERE shift_month_id = ? AND version = 1",
            ("0" * 64, month_id),
        )
        with pytest.raises(ValueError, match="内容ハッシュが一致"):
            validate_database(path)
        connection.execute(
            "UPDATE shift_month_versions SET content_sha256 = ? "
            "WHERE shift_month_id = ? AND version = 1",
            (original_hash, month_id),
        )
        required_count = connection.execute(
            "SELECT required_violation_count "
            "FROM shift_month_versions WHERE shift_month_id = ? AND version = 1",
            (month_id,),
        ).fetchone()[0]
        with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
            connection.execute(
                "UPDATE shift_month_versions SET required_violation_reason = ? "
                "WHERE shift_month_id = ? AND version = 1",
                (None if required_count else "不要な理由", month_id),
            )
        connection.execute(
            "UPDATE shift_version_support_slots SET status = 'unconfirmed' "
            "WHERE shift_month_id = ? AND version = 1",
            (month_id,),
        )
        with pytest.raises(ValueError, match="未確定応援の有無と理由"):
            validate_database(path)
        connection.execute(
            "UPDATE shift_version_support_slots SET status = 'confirmed' "
            "WHERE shift_month_id = ? AND version = 1",
            (month_id,),
        )

        connection.execute(
            "UPDATE shift_months SET status = 'drafting' WHERE shift_month_id = ?",
            (month_id,),
        )
        with pytest.raises(ValueError, match="未確定の月に確定版"):
            validate_database(path)
        connection.execute(
            "UPDATE shift_months SET status = 'confirmed' WHERE shift_month_id = ?",
            (month_id,),
        )
        connection.execute("UPDATE support_slots SET notes = '作業中の不一致'")
        with pytest.raises(ValueError, match="作業中.*応援"):
            validate_database(path)
        connection.execute("UPDATE support_slots SET notes = ''")

        assignment = connection.execute(
            "SELECT shift_month_target_id, assignment_date, shift_type_id, is_fixed "
            "FROM shift_assignments "
            "WHERE shift_month_target_id IN "
            "(SELECT shift_month_target_id FROM shift_month_targets WHERE shift_month_id = ?)",
            (month_id,),
        ).fetchone()
        assert assignment is not None
        connection.execute(
            "DELETE FROM shift_assignments WHERE shift_month_target_id = ? AND assignment_date = ?",
            assignment[:2],
        )
        with pytest.raises(ValueError, match="作業中割当"):
            validate_database(path)
        connection.execute(
            "INSERT INTO shift_assignments VALUES (?, ?, ?, ?, '2027-04-01T00:00:00Z')",
            assignment,
        )

        export_id = str(uuid.uuid4())
        connection.execute(
            """
            INSERT INTO shift_exports (
                export_id, shift_month_id, export_kind, version, format,
                content_sha256, file_name, byte_count, file_sha256, page_count,
                exported_by_staff_id, exported_by_name_snapshot, exported_at
            ) VALUES (?, ?, 'confirmed', 1, 'csv', ?, '2027-04.csv', 10, ?, NULL, ?,
                      '担当者', '2027-04-01T00:00:00Z')
            """,
            (export_id, month_id, "a" * 64, "b" * 64, staff_id),
        )
        validate_database(path)
        connection.execute(
            "UPDATE shift_exports SET file_name = '../2027-04.csv' WHERE export_id = ?",
            (export_id,),
        )
        with pytest.raises(ValueError, match="出力履歴の内容が不正"):
            validate_database(path)
        connection.execute(
            "UPDATE shift_exports SET file_name = '2027-04.csv' WHERE export_id = ?",
            (export_id,),
        )
        for column in ("content_sha256", "file_sha256"):
            with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
                connection.execute(
                    f"UPDATE shift_exports SET {column} = ? WHERE export_id = ?",
                    ("g" * 64, export_id),
                )
        with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
            connection.execute(
                "UPDATE shift_exports SET page_count = 1 WHERE export_id = ?", (export_id,)
            )
        connection.execute(
            "UPDATE shift_exports SET exported_at = 'invalid' WHERE export_id = ?", (export_id,)
        )
        with pytest.raises(ValueError, match="出力日時"):
            validate_database(path)
        connection.execute(
            "UPDATE shift_exports SET exported_at = '2027-04-01T00:00:00Z' WHERE export_id = ?",
            (export_id,),
        )

        _insert_second_version_with_assignment_change(connection, month_id)
        connection.execute(
            "UPDATE shift_version_targets SET staff_name_snapshot = '改名後' "
            "WHERE shift_month_id = ? AND version = 2",
            (month_id,),
        )
        snapshot_hash = connection.execute(
            "SELECT snapshot_sha256 FROM shift_month_versions "
            "WHERE shift_month_id = ? AND version = 2",
            (month_id,),
        ).fetchone()[0]
        content_hash = version_content_sha256(
            snapshot_sha256=snapshot_hash,
            targets=integrity_module._version_targets(connection, month_id, 2),
            assignments=integrity_module._version_assignments(connection, month_id, 2),
            requests=integrity_module._version_requests(connection, month_id, 2),
            support_slots=integrity_module._version_support_slots(connection, month_id, 2),
            previous_reference=None,
            next_reference=None,
        )
        connection.execute(
            "UPDATE shift_month_versions SET content_sha256 = ? "
            "WHERE shift_month_id = ? AND version = 2",
            (content_hash, month_id),
        )
        validate_database(path)
        original_support_change = connection.execute(
            "SELECT after_json FROM shift_version_support_changes "
            "WHERE shift_month_id = ? AND version = 2",
            (month_id,),
        ).fetchone()[0]
        connection.execute(
            "UPDATE shift_version_support_changes SET after_json = '{}' "
            "WHERE shift_month_id = ? AND version = 2",
            (month_id,),
        )
        with pytest.raises(ValueError, match="応援枠変更履歴"):
            validate_database(path)
        connection.execute(
            "UPDATE shift_version_support_changes SET after_json = ? "
            "WHERE shift_month_id = ? AND version = 2",
            (original_support_change, month_id),
        )
        connection.execute(
            "UPDATE shift_version_assignment_changes SET before_shift_type_id = ? "
            "WHERE shift_month_id = ? AND version = 2",
            (str(uuid.uuid4()), month_id),
        )
        with pytest.raises(ValueError, match="割当変更履歴"):
            validate_database(path)


@pytest.mark.parametrize("reference", ["confirmation", "request", "export"])
def test_candidate_rejects_missing_version_staff_references(tmp_path: Path, reference: str) -> None:
    path = tmp_path / "shift.db"
    common_path = tmp_path / "common.db"
    staff_id = str(uuid.uuid4())
    missing_staff_id = str(uuid.uuid4())
    with closing(sqlite3.connect(common_path, autocommit=True)) as common:
        common.execute("CREATE TABLE staff (staff_id TEXT PRIMARY KEY)")
        common.execute("INSERT INTO staff VALUES (?)", (staff_id,))
    with closing(open_database(path)) as connection:
        month_id = _insert_valid_month(connection, staff_id)
        _confirm_valid_month(connection, month_id, staff_id)
        validate_against_common(path, common_path)
        if reference == "confirmation":
            connection.execute(
                "UPDATE shift_month_versions SET confirmed_by_staff_id = ? "
                "WHERE shift_month_id = ? AND version = 1",
                (missing_staff_id, month_id),
            )
        elif reference == "request":
            target_id = SQLiteMonthRepository(connection).list_targets(month_id)[0]
            connection.execute(
                """
                INSERT INTO shift_version_requests VALUES (
                    ?, 1, ?, ?, '2027-04-15', 'day_off', NULL, NULL, NULL, 0,
                    'high', ?, '希望入力者', '2027-04-01T00:00:00Z'
                )
                """,
                (month_id, str(uuid.uuid4()), target_id.shift_month_target_id, missing_staff_id),
            )
            snapshot_hash = connection.execute(
                "SELECT snapshot_sha256 FROM shift_month_versions "
                "WHERE shift_month_id = ? AND version = 1",
                (month_id,),
            ).fetchone()[0]
            content_hash = version_content_sha256(
                snapshot_sha256=snapshot_hash,
                targets=integrity_module._version_targets(connection, month_id, 1),
                assignments=integrity_module._version_assignments(connection, month_id, 1),
                requests=integrity_module._version_requests(connection, month_id, 1),
                support_slots=integrity_module._version_support_slots(connection, month_id, 1),
                previous_reference=None,
                next_reference=None,
            )
            connection.execute(
                "UPDATE shift_month_versions SET content_sha256 = ? "
                "WHERE shift_month_id = ? AND version = 1",
                (content_hash, month_id),
            )
        else:
            connection.execute(
                """
                INSERT INTO shift_exports VALUES (
                    ?, ?, 'confirmed', 1, 'csv', ?, 'shift.csv', 10, ?, NULL, ?,
                    '出力者', '2027-04-01T00:00:00Z'
                )
                """,
                (str(uuid.uuid4()), month_id, "a" * 64, "b" * 64, missing_staff_id),
            )
        validate_database(path)
        with pytest.raises(ValueError, match="存在しない担当者 UUID"):
            validate_against_common(path, common_path)


@pytest.mark.parametrize("missing_version", [True, False])
def test_candidate_rejects_confirmed_month_without_contiguous_versions(
    tmp_path: Path, missing_version: bool
) -> None:
    path = tmp_path / "shift.db"
    staff_id = str(uuid.uuid4())
    with closing(open_database(path)) as connection:
        month_id = _insert_valid_month(connection, staff_id)
        if missing_version:
            connection.execute(
                "UPDATE shift_months SET status = 'confirmed', drafting_started_at = ? "
                "WHERE shift_month_id = ?",
                ("2027-04-01T00:00:00Z", month_id),
            )
        else:
            _confirm_valid_month(connection, month_id, staff_id)
            connection.execute("PRAGMA foreign_keys = OFF")
            for table in (
                "shift_version_targets",
                "shift_version_assignments",
                "shift_version_requests",
                "shift_version_support_slots",
            ):
                connection.execute(
                    f"UPDATE {table} SET version = 2 WHERE shift_month_id = ?", (month_id,)
                )
            connection.execute(
                "UPDATE shift_month_versions SET version = 2, change_reason = '変更理由' "
                "WHERE shift_month_id = ?",
                (month_id,),
            )
            connection.execute("PRAGMA foreign_keys = ON")
            assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        with pytest.raises(ValueError, match="番号が 1 から連続"):
            validate_database(path)


def test_version_content_validation_rejects_invalid_assignment_and_request_copies(
    tmp_path: Path,
) -> None:
    staff_id = str(uuid.uuid4())
    with closing(open_database(tmp_path / "shift.db")) as connection:
        month_id = _insert_valid_month(connection, staff_id)
        _confirm_valid_month(connection, month_id, staff_id)
        target_month, snapshot_json_value = connection.execute(
            "SELECT target_month, snapshot_json FROM shift_months WHERE shift_month_id = ?",
            (month_id,),
        ).fetchone()
        snapshot = parse_month_snapshot(snapshot_json_value)
        targets = integrity_module._version_targets(connection, month_id, 1)
        assignments = integrity_module._version_assignments(connection, month_id, 1)
        target_id = targets[0].shift_month_target_id
        requests: tuple[ShiftRequest, ...] = ()
        support_slots: tuple[VersionSupportSlot, ...] = ()

        def validate_content(
            *,
            assigned: tuple[ShiftAssignment, ...] = assignments,
            request_rows: tuple[ShiftRequest, ...] = requests,
            support_rows: tuple[VersionSupportSlot, ...] = support_slots,
        ) -> None:
            integrity_module._validate_version_content(
                connection,
                month_id,
                1,
                target_month,
                snapshot,
                targets,
                assigned,
                request_rows,
                support_rows,
            )

        with pytest.raises(ValueError, match="未割当"):
            validate_content(assigned=())
        with pytest.raises(ValueError, match="割当が写し"):
            validate_content(
                assigned=(replace(assignments[0], assignment_date="2027-05-01"),) + assignments[1:]
            )
        with pytest.raises(ValueError, match="割当が写し"):
            validate_content(
                assigned=(replace(assignments[0], shift_type_id=str(uuid.uuid4())),)
                + assignments[1:]
            )

        valid_request = ShiftRequest(
            str(uuid.uuid4()),
            target_id,
            "2027-04-02",
            "day_off",
            None,
            None,
            None,
            False,
            "high",
            staff_id,
            "担当者",
            "2027-04-01T00:00:00Z",
        )
        validate_content(request_rows=(valid_request,))
        with pytest.raises(ValueError, match="希望列が希望種類"):
            validate_content(request_rows=(replace(valid_request, request_type="shift_type_want"),))
        with pytest.raises(ValueError, match="希望写しが不正"):
            validate_content(request_rows=(replace(valid_request, request_date="2027-05-01"),))
        with pytest.raises(ValueError, match="希望入力日時"):
            validate_content(request_rows=(replace(valid_request, entered_at="invalid"),))
        with pytest.raises(ValueError, match="不要な時間列"):
            validate_content(
                request_rows=(replace(valid_request, start_time="09:00", end_time="12:00"),)
            )
        with pytest.raises(ValueError, match="希望種類が不正"):
            validate_content(request_rows=(replace(valid_request, request_type="invalid"),))
        invalid_time = replace(
            valid_request,
            request_type="unavailable",
            priority=None,
            start_time="99:00",
            end_time="12:00",
        )
        with pytest.raises(ValueError, match="希望開始時刻"):
            validate_content(request_rows=(invalid_time,))
        duplicate_request = replace(valid_request, shift_request_id=str(uuid.uuid4()))
        with pytest.raises(ValueError, match="休み希望"):
            validate_content(request_rows=(valid_request, duplicate_request))
        absent_slot = VersionSupportSlot(
            SupportSlot(
                str(uuid.uuid4()),
                "2027-04-15",
                "09:00",
                "12:00",
                1,
                "支援元",
                None,
                "",
                "confirmed",
                (),
                "2027-04-01T00:00:00Z",
                "2027-04-01T00:00:00Z",
            ),
            (),
        )
        with pytest.raises(ValueError, match="応援枠が存在しません"):
            validate_content(support_rows=(absent_slot,))
        with pytest.raises(ValueError, match="応援枠写しが不正"):
            validate_content(
                support_rows=(
                    replace(
                        absent_slot,
                        attributes=(
                            ("duplicate", "属性"),
                            ("duplicate", "重複"),
                        ),
                    ),
                )
            )
        with pytest.raises(ValueError, match="参照先が存在しません"):
            integrity_module._validate_adjacent_reference(
                connection,
                month_id,
                VersionReference(str(uuid.uuid4()), 1),
                previous=True,
            )
        with pytest.raises(ValueError, match="前月 / 翌月"):
            integrity_module._validate_adjacent_reference(
                connection,
                month_id,
                VersionReference(month_id, 1),
                previous=True,
            )


def test_version_content_is_order_independent_and_ignores_fixed_only_changes() -> None:
    content = {
        "snapshot_sha256": "a" * 64,
        "targets": ({"id": "b"}, {"id": "a"}),
        "assignments": ({"date": "2027-01-02"}, {"date": "2027-01-01"}),
        "requests": ({"value": Decimal("1.250")},),
        "support_slots": (),
        "previous_reference": ("previous-month", 2),
        "next_reference": None,
    }
    reversed_content = {
        **content,
        "targets": tuple(reversed(content["targets"])),
        "assignments": tuple(reversed(content["assignments"])),
    }
    assert canonical_json({"amount": Decimal("1.250")}) == '{"amount":"1.250"}'
    assert version_content_sha256(**content) == version_content_sha256(**reversed_content)
    original = ShiftAssignment("target", "2027-01-01", "shift-a", False, "before")
    fixed_only = replace(original, is_fixed=True, updated_at="after")
    assert assignment_changes((original,), (fixed_only,)) == ()
    support_slot = SupportSlot(
        "support",
        "2027-01-01",
        "09:00",
        "12:00",
        1,
        "派遣元",
        None,
        "",
        "confirmed",
        (),
        "before",
        "before",
    )
    versioned_support = VersionSupportSlot(support_slot, (("attribute", "資格"),))
    assert support_slot_changes((), (versioned_support,))[0]["change_type"] == "added"
    cancelled = VersionSupportSlot(
        replace(support_slot, status="cancelled"), (("attribute", "資格"),)
    )
    assert support_slot_changes((versioned_support,), (cancelled,))[0]["change_type"] == "cancelled"
    assert (
        support_slot_changes(
            (versioned_support,),
            (
                VersionSupportSlot(
                    replace(support_slot, staff_count=2), versioned_support.attributes
                ),
            ),
        )[0]["change_type"]
        == "updated"
    )
    timestamp_only = VersionSupportSlot(
        replace(support_slot, updated_at="after"), versioned_support.attributes
    )
    assert support_slot_changes((versioned_support,), (timestamp_only,)) == ()
    assert (
        support_slot_changes(
            (versioned_support,),
            (VersionSupportSlot(support_slot, (("attribute", "新資格名"),)),),
        )[0]["change_type"]
        == "updated"
    )


def test_confirmation_requires_reason_for_required_violations(tmp_path: Path) -> None:
    staff_id = str(uuid.uuid4())
    path = tmp_path / "shift.db"
    with closing(open_database(path)) as connection:
        month_id = _insert_valid_month(connection, staff_id)
        common = _Common(staff_id)
        masters = SQLiteShiftMasterRepository(connection)
        months = SQLiteMonthRepository(connection)
        month_service = ShiftMonthService(months, masters, common)
        month_service.start_drafting(month_id)
        month_service.fill_default_holiday(month_id)
        evaluation = EvaluationResult(
            (EvaluationIssue("required", None, None, None, None, None, 1, "件", None, "必須違反"),),
            (),
            (),
            (),
        )
        service = ConfirmationService(
            months,
            SQLiteConfirmationRepository(connection),
            common,
            lambda shift_month_id: (
                ShiftService(common, masters, months)._problem_month(shift_month_id),
                evaluation,
            ),
        )
        preview = service.preview(month_id)
        assert preview.required_violation_count == 1
        with pytest.raises(ValueError, match="必須条件違反の理由"):
            service.confirm(
                month_id,
                expected_input_sha256=preview.input_sha256,
                confirmed_by_staff_id=staff_id,
            )
        assert (
            service.confirm(
                month_id,
                expected_input_sha256=preview.input_sha256,
                confirmed_by_staff_id=staff_id,
                required_violation_reason="理由付きで承認する",
            )
            == 1
        )
    validate_database(path)


def test_confirmation_rejects_integrity_errors_and_rolls_back_partial_save(tmp_path: Path) -> None:
    staff_id = str(uuid.uuid4())
    with closing(open_database(tmp_path / "shift.db")) as connection:
        month_id = _insert_valid_month(connection, staff_id)
        common = _Common(staff_id)
        masters = SQLiteShiftMasterRepository(connection)
        months = SQLiteMonthRepository(connection)

        class FailingRepository(SQLiteConfirmationRepository):
            def save_version(self, version: VersionDraft) -> None:
                super().save_version(version)
                raise RuntimeError("版の登録途中で失敗")

        service = ShiftService(
            common, masters, months, confirmation_repository=FailingRepository(connection)
        )
        assert service.confirmations is not None
        assert service.months is not None
        with pytest.raises(ValueError, match="作成中の月だけ"):
            service.confirmations.preview(month_id)
        service.months.start_drafting(month_id)
        preview = service.confirmations.preview(month_id)
        assert preview.integrity_issues
        with pytest.raises(ValueError, match="データ整合性"):
            service.confirmations.confirm(
                month_id,
                expected_input_sha256=preview.input_sha256,
                confirmed_by_staff_id=staff_id,
            )

        service.months.fill_default_holiday(month_id)
        preview = service.confirmations.preview(month_id)
        common.staff = replace(common.staff, is_active=False)
        with pytest.raises(ValueError, match="有効な担当者"):
            service.confirmations.confirm(
                month_id,
                expected_input_sha256=preview.input_sha256,
                confirmed_by_staff_id=staff_id,
            )
        common.staff = replace(common.staff, is_active=True)
        with pytest.raises(RuntimeError, match="版の登録途中で失敗"):
            service.confirmations.confirm(
                month_id,
                expected_input_sha256=preview.input_sha256,
                confirmed_by_staff_id=staff_id,
                required_violation_reason="理由" if preview.required_violation_count else None,
            )
        for table in (
            "shift_month_versions",
            "shift_version_targets",
            "shift_version_assignments",
            "shift_version_requests",
            "shift_version_support_slots",
        ):
            assert connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone() == (0,)
        assert months.list_months()[0].status == "drafting"


def test_confirmation_rejects_changed_evaluation_inputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    staff_id = str(uuid.uuid4())
    with closing(open_database(tmp_path / "shift.db")) as connection:
        month_id = _insert_valid_month(connection, staff_id)
        common = _Common(staff_id)
        masters = SQLiteShiftMasterRepository(connection)
        months = SQLiteMonthRepository(connection)
        month_service = ShiftMonthService(months, masters, common)
        month_service.start_drafting(month_id)
        month_service.fill_default_holiday(month_id)
        service = ShiftService(
            common,
            masters,
            months,
            confirmation_repository=SQLiteConfirmationRepository(connection),
        )
        assert service.confirmations is not None
        preview = service.confirmations.preview(month_id)
        monkeypatch.setattr(common, "get_timezone", lambda: "UTC")
        with pytest.raises(ValueError, match="入力が変更"):
            service.confirmations.confirm(
                month_id,
                expected_input_sha256=preview.input_sha256,
                confirmed_by_staff_id=staff_id,
            )
        assert connection.execute("SELECT COUNT(*) FROM shift_month_versions").fetchone() == (0,)
        assert months.list_months()[0].status == "drafting"


def test_confirmation_rejects_target_deactivation_after_preview(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    staff_id = str(uuid.uuid4())
    operator_id = str(uuid.uuid4())
    with closing(open_database(tmp_path / "shift.db")) as connection:
        month_id = _insert_valid_month(connection, staff_id)
        common = _Common(staff_id)
        operator = CommonStaff(operator_id, "操作者", True)
        monkeypatch.setattr(
            common, "list_staff", lambda *, include_inactive=False: (common.staff, operator)
        )
        masters = SQLiteShiftMasterRepository(connection)
        months = SQLiteMonthRepository(connection)
        month_service = ShiftMonthService(months, masters, common)
        month_service.start_drafting(month_id)
        month_service.fill_default_holiday(month_id)
        service = ShiftService(
            common,
            masters,
            months,
            confirmation_repository=SQLiteConfirmationRepository(connection),
        )
        assert service.confirmations is not None
        preview = service.confirmations.preview(month_id)
        common.staff = replace(common.staff, is_active=False)
        with pytest.raises(ValueError, match="入力が変更"):
            service.confirmations.confirm(
                month_id,
                expected_input_sha256=preview.input_sha256,
                confirmed_by_staff_id=operator_id,
            )
        assert connection.execute("SELECT COUNT(*) FROM shift_month_versions").fetchone() == (0,)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({18: "regular"}, "正社員型"),
        ({3: "1"}, "使用設定と一緒"),
        ({2: 0, 3: "1"}, "無効な"),
        ({2: 2}, "設定が不正"),
        ({2: 1, 3: "bad", 4: "2"}, "通常の十進数"),
        ({2: 1, 3: "3", 4: "2"}, "下限"),
        ({8: 1, 9: "bad", 10: "2"}, "整数"),
        ({6: "8"}, "使用設定と一緒"),
        ({5: 1}, "目標がありません"),
        ({5: 0, 6: "8"}, "無効な"),
        ({5: 2}, "設定が不正"),
        ({12: 1}, "使用設定と一緒"),
        ({11: 1}, "固定公休数"),
        ({11: 0, 12: 1}, "無効な"),
        ({11: 2}, "設定が不正"),
        ({13: "invalid"}, "参照方法"),
        ({14: "invalid"}, "参照方法"),
        ({13: "fixed", 11: 0}, "矛盾"),
        ({14: "fixed", 5: 0}, "矛盾"),
        ({15: "invalid"}, "強制力"),
        ({16: 2}, "自動割当"),
        ({21: "invalid"}, "上書き方法"),
        ({21: "fixed"}, "月間公出上限"),
        ({17: 1}, "数値"),
        ({21: "fixed", 17: "-1"}, "0 以上"),
    ],
)
def test_candidate_target_monthly_conditions_reject_invalid_regular_values(
    changes: dict[int, object], message: str
) -> None:
    row: list[object] = [
        str(uuid.uuid4()),
        "regular",
        None,
        None,
        None,
        None,
        None,
        None,
        None,
        None,
        None,
        None,
        None,
        None,
        None,
        None,
        None,
        None,
        None,
        None,
        None,
        "inherit",
    ]
    for index, value in changes.items():
        row[index] = value
    with pytest.raises(ValueError, match=message):
        integrity_module._validate_candidate_target_monthly_conditions(tuple(row))


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({1: 1, 2: "3", 3: "2"}, "下限"),
        ({1: 0, 2: "1"}, "無効な"),
        ({4: 1}, "目標がありません"),
        ({4: 0, 5: "1"}, "無効な"),
        ({7: 1, 8: "3", 9: "2"}, "下限"),
        ({10: 1}, "固定公休数"),
        ({10: 0, 11: 1}, "無効な"),
        ({12: "fixed", 10: 0}, "矛盾"),
        ({13: "fixed", 4: 0}, "矛盾"),
    ],
)
def test_candidate_regular_conditions_reject_invalid_rows(
    changes: dict[int, object], message: str
) -> None:
    row: list[object] = [
        str(uuid.uuid4()),
        0,
        None,
        None,
        0,
        None,
        None,
        0,
        None,
        None,
        0,
        None,
        "calendar",
        "calendar",
        "preferred",
        0,
        None,
    ]
    for index, value in changes.items():
        row[index] = value
    with pytest.raises(ValueError, match=message):
        integrity_module._validate_candidate_regular_conditions(tuple(row))


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({2: "1"}, "正社員型"),
        ({21: "inherit"}, "正社員型"),
        ({18: "bad"}, "勤務方式"),
        ({19: "1.01"}, "分単位"),
        ({20: "-1"}, "0 以上"),
    ],
)
def test_candidate_part_monthly_conditions_reject_invalid_rows(
    changes: dict[int, object], message: str
) -> None:
    row: list[object] = [
        str(uuid.uuid4()),
        "part",
        *([None] * 19),
        None,
    ]
    for index, value in changes.items():
        row[index] = value
    with pytest.raises(ValueError, match=message):
        integrity_module._validate_candidate_target_monthly_conditions(tuple(row))


@pytest.mark.parametrize(
    ("statement", "parameters", "message"),
    [
        ("UPDATE shift_targets SET shift_target_id = 'bad'", (), "対象者の UUID"),
        ("UPDATE shift_targets SET staff_id = 'bad'", (), "担当者 UUID"),
        ("UPDATE shift_targets SET staff_name_snapshot = ' '", (), "氏名の写し"),
        (
            "UPDATE shift_targets SET employment_start_date = '2027-02-30'",
            (),
            "在籍開始日",
        ),
        (
            "UPDATE shift_targets SET employment_start_date = '2027-02-02', "
            "employment_end_date = '2027-02-01'",
            (),
            "在籍期間",
        ),
        ("UPDATE shift_targets SET employment_category_id = 'missing'", (), "存在しない雇用区分"),
        ("UPDATE shift_targets SET display_order = -1", (), "表示順"),
        ("UPDATE shift_targets SET is_active = 2", (), "表示順または状態"),
    ],
)
def test_candidate_target_values_reject_invalid_target_rows(
    tmp_path: Path, statement: str, parameters: tuple[object, ...], message: str
) -> None:
    path = tmp_path / "shift.db"
    with closing(open_database(path)) as connection:
        category_id = connection.execute(
            "SELECT employment_category_id FROM employment_categories "
            "WHERE condition_type = 'regular'"
        ).fetchone()[0]
        target_id = str(uuid.uuid4())
        connection.execute("PRAGMA ignore_check_constraints = ON")
        connection.execute(
            """
            INSERT INTO shift_targets (
                shift_target_id, staff_id, staff_name_snapshot, employment_category_id,
                employment_start_date, employment_end_date, display_order, is_active
            ) VALUES (?, ?, '担当者', ?, NULL, NULL, 0, 1)
            """,
            (target_id, str(uuid.uuid4()), category_id),
        )
        connection.execute(
            "INSERT INTO monthly_conditions "
            "(monthly_condition_id, employment_category_id, shift_target_id, "
            "monthly_public_work_limit_mode) VALUES (?, NULL, ?, 'inherit')",
            (str(uuid.uuid4()), target_id),
        )
        connection.execute("PRAGMA foreign_keys = OFF")
        connection.execute(statement, parameters)
        with pytest.raises(ValueError, match=message):
            integrity_module._validate_target_values(connection)


def test_candidate_target_values_validate_attribute_and_shift_type_links(tmp_path: Path) -> None:
    path = tmp_path / "shift.db"
    with closing(open_database(path)) as connection:
        category_id = connection.execute(
            "SELECT employment_category_id FROM employment_categories "
            "WHERE condition_type = 'regular'"
        ).fetchone()[0]
        target_id = str(uuid.uuid4())
        connection.execute("PRAGMA ignore_check_constraints = ON")
        connection.execute("PRAGMA foreign_keys = OFF")
        connection.execute(
            """
            INSERT INTO shift_targets (
                shift_target_id, staff_id, staff_name_snapshot, employment_category_id,
                employment_start_date, employment_end_date, display_order, is_active
            ) VALUES (?, ?, '担当者', ?, NULL, NULL, 0, 1)
            """,
            (target_id, str(uuid.uuid4()), category_id),
        )
        connection.execute(
            "INSERT INTO monthly_conditions "
            "(monthly_condition_id, employment_category_id, shift_target_id, "
            "monthly_public_work_limit_mode) VALUES (?, NULL, ?, 'inherit')",
            (str(uuid.uuid4()), target_id),
        )
        attribute_id = str(uuid.uuid4())
        connection.execute(
            "INSERT INTO attributes VALUES (?, 'qualification', '資格テスト', 0, 1)",
            (attribute_id,),
        )
        connection.execute(
            "INSERT INTO shift_target_attributes VALUES ('bad-target', ?)", (attribute_id,)
        )
        with pytest.raises(ValueError, match="存在しない対象者"):
            integrity_module._validate_target_values(connection)

        connection.execute("DELETE FROM shift_target_attributes")
        connection.execute(
            "INSERT INTO attributes VALUES ('bad', 'qualification', '不正 UUID', 0, 1)"
        )
        connection.execute("INSERT INTO shift_target_attributes VALUES (?, 'bad')", (target_id,))
        with pytest.raises(ValueError, match="対象者属性の UUID"):
            integrity_module._validate_target_values(connection)

        connection.execute("DELETE FROM shift_target_attributes")
        connection.execute(
            "INSERT INTO shift_target_shift_types VALUES (?, 'bad', 'unexpected')",
            (target_id,),
        )
        with pytest.raises(ValueError, match="勤務種類設定が不正"):
            integrity_module._validate_target_values(connection)


def test_validate_schema_rejects_wrong_version_and_modified_schema(tmp_path: Path) -> None:
    path = tmp_path / "shift.db"
    with closing(open_database(path)) as connection:
        connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
        with pytest.raises(ShiftSchemaError, match="一致しません"):
            validate_schema_version(connection, 4)
        connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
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
        connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
        with pytest.raises(ShiftSchemaError, match="未対応"):
            migrations.initialize_schema(connection)


def test_open_database_readonly_closes_connection_when_schema_is_invalid(
    tmp_path: Path,
) -> None:
    path = tmp_path / "shift.db"
    with closing(open_database(path)) as connection:
        connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")

    with pytest.raises(ShiftSchemaError, match="一致しません"):
        open_database_readonly(path)


def test_candidate_validation_checks_request_dates_combinations_and_inputter(
    tmp_path: Path,
) -> None:
    shift_path = tmp_path / "shift.db"
    common_path = tmp_path / "common.db"
    staff_id = str(uuid.uuid4())
    with closing(open_database(shift_path)) as connection:
        month_id = _insert_valid_month(connection, staff_id)
        target = SQLiteMonthRepository(connection).list_targets(month_id)[0]
        repository = SQLiteMonthRepository(connection)
        request = ShiftRequest(
            str(uuid.uuid4()),
            target.shift_month_target_id,
            "2027-04-04",
            "unavailable",
            None,
            None,
            None,
            False,
            None,
            staff_id,
            "入力担当者",
            "2026-01-01T00:00:00Z",
        )
        with repository.transaction():
            repository.save_request(request)
    validate_database(shift_path)

    with closing(sqlite3.connect(common_path, autocommit=True)) as common:
        common.execute("CREATE TABLE staff (staff_id TEXT PRIMARY KEY)")
        common.execute("INSERT INTO staff VALUES (?)", (staff_id,))
    validate_against_common(shift_path, common_path)

    with closing(open_database(shift_path)) as connection:
        duplicate = replace(
            request, shift_request_id=str(uuid.uuid4()), request_type="day_off", priority="high"
        )
        original = replace(
            request,
            request_type="day_off",
            priority="high",
        )
        repository = SQLiteMonthRepository(connection)
        with repository.transaction():
            repository.delete_request(request.shift_request_id)
            repository.save_request(original)
            repository.save_request(duplicate)
    with pytest.raises(ValueError, match="同日の休み希望"):
        validate_database(shift_path)

    with closing(open_database(shift_path)) as connection:
        connection.execute("DELETE FROM shift_requests")
        connection.execute(
            "INSERT INTO shift_requests VALUES (?, ?, '2027-05-01', 'day_off', NULL, "
            "NULL, NULL, 0, 'high', ?, '入力担当者', '2026-01-01T00:00:00Z')",
            (str(uuid.uuid4()), target.shift_month_target_id, staff_id),
        )
    with pytest.raises(ValueError, match="対象月外"):
        validate_database(shift_path)

    with closing(open_database(shift_path)) as connection:
        connection.execute(
            "UPDATE shift_requests SET request_date = '2027-04-04', entered_by_staff_id = ?",
            (str(uuid.uuid4()),),
        )
    with pytest.raises(ValueError, match="存在しない担当者 UUID"):
        validate_against_common(shift_path, common_path)


@pytest.mark.parametrize(
    ("statement", "message"),
    [
        ("UPDATE shift_month_targets SET staff_name_snapshot = ' '", "月の対象者"),
        ("UPDATE shift_months SET shift_month_id = 'invalid'", "月の UUID"),
        ("UPDATE shift_months SET target_month = 'invalid'", "対象月の形式"),
        ("UPDATE shift_months SET target_month = '0000-01'", "実在する年月"),
        ("UPDATE shift_months SET target_month = '2027-05'", "正規化された写し"),
        ("UPDATE shift_months SET status = 'invalid'", "月の状態"),
        ("UPDATE shift_months SET snapshot_sha256 = 'a'", "SHA-256"),
    ],
)
def test_candidate_validation_rejects_corrupt_month_fields(
    tmp_path: Path, statement: str, message: str
) -> None:
    with closing(open_database(tmp_path / "shift.db")) as connection:
        _insert_valid_month(connection, str(uuid.uuid4()))
        connection.execute("PRAGMA ignore_check_constraints = ON")
        connection.execute("PRAGMA foreign_keys = OFF")
        connection.execute(statement)
        with pytest.raises(ValueError, match=message):
            integrity_module._validate_months(connection)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"shift_request_id": "invalid"}, "識別子"),
        ({"request_date": "2027-04-31"}, "希望日"),
        ({"request_date": "2027-05-01"}, "対象月外"),
        ({"entered_by_staff_id": "invalid"}, "入力者"),
        ({"entered_by_name_snapshot": " "}, "入力者"),
        ({"entered_at": "invalid"}, "入力時刻"),
        ({"entered_at": "2027-04-01T00:00:00"}, "UTC"),
        ({"entered_at": "2027-04-01T00:00:00+09:00"}, "UTC"),
        ({"ends_next_day": 2}, "終了日"),
        ({"request_type": "invalid"}, "種類"),
        ({"shift_type_id": "invalid"}, "写しにありません"),
        ({"priority": "invalid"}, "優先度"),
        ({"priority": None}, "優先度の列"),
        ({"request_type": "fixed_leave", "priority": None}, "勤務種類の列"),
        ({"request_type": "part_available", "priority": None}, "希望日のみ方式"),
        ({"start_time": "09:00"}, "不要な時間列"),
        (
            {"request_type": "unavailable", "priority": None, "start_time": "09:00"},
            "開始・終了時刻",
        ),
        (
            {
                "request_type": "unavailable",
                "priority": None,
                "start_time": "25:00",
                "end_time": "10:00",
            },
            "HH:MM",
        ),
        (
            {
                "request_type": "unavailable",
                "priority": None,
                "start_time": "10:00",
                "end_time": "09:00",
            },
            "1 分以上 24 時間以下",
        ),
    ],
)
def test_candidate_validation_rejects_corrupt_request_fields(
    tmp_path: Path, changes: dict[str, object], message: str
) -> None:
    with closing(open_database(tmp_path / "shift.db")) as connection:
        staff_id = str(uuid.uuid4())
        month_id = _insert_valid_month(connection, staff_id)
        repository = SQLiteMonthRepository(connection)
        target = repository.list_targets(month_id)[0]
        request = ShiftRequest(
            str(uuid.uuid4()),
            target.shift_month_target_id,
            "2027-04-04",
            "day_off",
            None,
            None,
            None,
            False,
            "high",
            staff_id,
            "入力担当者",
            "2026-01-01T00:00:00Z",
        )
        connection.execute("PRAGMA ignore_check_constraints = ON")
        connection.execute("PRAGMA foreign_keys = OFF")
        repository.save_request(replace(request, **changes))
        with pytest.raises(ValueError, match=message):
            integrity_module._validate_months(connection)


@pytest.mark.parametrize(
    ("first", "second", "message"),
    [
        (("fixed_leave", None, None, False), ("day_off", None, None, False), "固定希望"),
        (("day_off", None, None, False), ("shift_type_want", None, None, False), "休み希望"),
        (
            ("shift_type_want", None, None, False),
            ("shift_type_avoid", None, None, False),
            "希望と回避",
        ),
        (("unavailable", None, None, False), ("unavailable", "09:00", "10:00", False), "終日"),
        (
            ("unavailable", "22:00", "02:00", True),
            ("unavailable", "01:00", "03:00", False),
            "時間帯が重複",
        ),
    ],
)
def test_candidate_validation_rejects_conflicting_requests(
    tmp_path: Path,
    first: tuple[str, str | None, str | None, bool],
    second: tuple[str, str | None, str | None, bool],
    message: str,
) -> None:
    path = tmp_path / "shift.db"
    with closing(open_database(path)) as connection:
        staff_id = str(uuid.uuid4())
        connection.execute("UPDATE shift_types SET fixed_preference = 1 WHERE name = '公休'")
        month_id = _insert_valid_month(connection, staff_id)
        repository = SQLiteMonthRepository(connection)
        target = repository.list_targets(month_id)[0]
        shift_type_id = connection.execute(
            "SELECT shift_type_id FROM shift_types WHERE name = '公休'"
        ).fetchone()
        assert shift_type_id is not None
        for index, (kind, start, end, next_day) in enumerate((first, second)):
            repository.save_request(
                ShiftRequest(
                    str(uuid.uuid4()),
                    target.shift_month_target_id,
                    "2027-04-05" if next_day is False and index == 1 and first[3] else "2027-04-04",
                    kind,
                    shift_type_id[0]
                    if kind in {"fixed_leave", "shift_type_want", "shift_type_avoid"}
                    else None,
                    start,
                    end,
                    next_day,
                    "high" if kind in {"day_off", "shift_type_want", "shift_type_avoid"} else None,
                    staff_id,
                    "入力担当者",
                    "2026-01-01T00:00:00Z",
                )
            )
    with pytest.raises(ValueError, match=message):
        validate_database(path)
