from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from importlib.resources import files
from pathlib import Path
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest

from building_manager_mini.core.settings_contracts import Staff
from building_manager_mini.db.migrations import open_database_readonly as open_common_readonly
from building_manager_mini.db.settings_repository import SQLiteSettingsRepository
from meter_reading_mini.core.errors import (
    MigrationError,
    SchemaTooNewError,
    UnmigratedDatabaseError,
    UnsupportedSchemaError,
)
from meter_reading_mini.db import migrations
from meter_reading_mini.db.backup import check_sqlite_integrity, copy_database
from meter_reading_mini.db.connection import connect_memory, connect_readonly
from meter_reading_mini.db.integrity import (
    check_business_integrity,
    list_business_integrity_warnings,
)
from meter_reading_mini.db.migrations import (
    SCHEMA_SPECS,
    SCHEMA_VERSION,
    MigrationStep,
    check_migration_path,
    create_schema,
    inspect_schema,
    normalize_sql,
    open_database,
)
from meter_reading_mini.initial_migration import prepare_initial_migration_candidates
from meter_reading_mini.public_api import create_reader


def _schema_sql() -> str:
    return files("meter_reading_mini.db").joinpath("schema.sql").read_text(encoding="utf-8")


def _schema_v1_sql() -> str:
    return files("meter_reading_mini.db").joinpath("schema_v1.sql").read_text(encoding="utf-8")


def _schema_v3_sql() -> str:
    return files("meter_reading_mini.db").joinpath("schema_v3.sql").read_text(encoding="utf-8")


def _schema_v4_sql() -> str:
    return files("meter_reading_mini.db").joinpath("schema_v4.sql").read_text(encoding="utf-8")


def _schema_v5_sql() -> str:
    return files("meter_reading_mini.db").joinpath("schema_v5.sql").read_text(encoding="utf-8")


def _schema_v6_sql() -> str:
    return files("meter_reading_mini.db").joinpath("schema_v6.sql").read_text(encoding="utf-8")


def _create_database(
    path: Path, *, schema_sql: str | None = None, version: int = SCHEMA_VERSION
) -> None:
    conn = sqlite3.connect(path, autocommit=True)
    try:
        conn.executescript(_schema_sql() if schema_sql is None else schema_sql)
        conn.execute(f"PRAGMA user_version = {version}")
    finally:
        conn.close()


def _create_schema_version(path: Path, version: int) -> None:
    conn = sqlite3.connect(path, autocommit=True)
    try:
        spec = SCHEMA_SPECS[version]
        for table in spec.tables:
            conn.execute(table.sql)
        for index in spec.indexes:
            conn.execute(index.sql)
        for trigger in spec.triggers:
            conn.execute(trigger.sql)
        conn.execute(f"PRAGMA user_version = {version}")
    finally:
        conn.close()


def test_new_database_is_created_and_persists_schema(tmp_path: Path) -> None:
    path = tmp_path / "meter_reading.db"
    conn = open_database(path, tmp_path / "backups", backup_timestamp=lambda: "20261020_120000")
    try:
        assert conn.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)
        assert conn.execute("PRAGMA journal_mode").fetchone() == ("wal",)
        assert inspect_schema(conn, SCHEMA_VERSION) == []
        assert (
            conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'staff'"
            ).fetchone()
            is None
        )
        series_id = conn.execute("SELECT source_series_id FROM meter_app_metadata").fetchone()[0]
        assert str(UUID(series_id)) == series_id
        reader = create_reader(
            path, ZoneInfo("Asia/Tokyo"), lambda: datetime(2026, 12, 5, tzinfo=UTC)
        )
        assert reader.describe().source_series_id == series_id
    finally:
        conn.close()

    reopened = open_database(path, tmp_path / "backups", backup_timestamp=lambda: "unused")
    try:
        assert reopened.execute("SELECT source_series_id FROM meter_app_metadata").fetchone() == (
            series_id,
        )
    finally:
        reopened.close()


def test_new_database_series_failure_removes_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "meter_reading.db"
    monkeypatch.setattr(migrations, "uuid4", lambda: "invalid")

    with pytest.raises(MigrationError, match="系統 UUID"):
        open_database(path, tmp_path / "backups", backup_timestamp=lambda: "unused")

    assert not path.exists()


def test_reading_route_schema_rejects_null_primary_keys() -> None:
    conn = connect_memory()
    try:
        create_schema(conn)
        assert conn.execute("PRAGMA foreign_keys").fetchone() == (1,)
        with pytest.raises(sqlite3.IntegrityError, match="NOT NULL"):
            conn.execute(
                "INSERT INTO reading_route_locations (location_id, sort_order) VALUES (NULL, 0)"
            )
        with pytest.raises(sqlite3.IntegrityError, match="NOT NULL"):
            conn.execute(
                "INSERT INTO reading_route_definitions "
                "(measurement_definition_id, sort_order) VALUES (NULL, 0)"
            )
    finally:
        conn.close()


def test_create_schema_rolls_back_partial_ddl() -> None:
    conn = connect_memory()
    try:
        with pytest.raises(sqlite3.OperationalError):
            create_schema(conn, "CREATE TABLE partial (id INTEGER); INVALID DDL;")
        assert (
            conn.execute("SELECT name FROM sqlite_master WHERE name = 'partial'").fetchone() is None
        )
        assert conn.execute("PRAGMA user_version").fetchone() == (0,)
        assert not conn.in_transaction
    finally:
        conn.close()


def test_new_database_failure_removes_database_and_sidecars(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "failed.db"

    def fail_create(
        conn: sqlite3.Connection,
        *,
        version: int,
        specs: dict[int, migrations.SchemaSpec],
        source_series_id: str | None,
    ) -> None:
        create_schema(
            conn,
            "CREATE TABLE partial (id INTEGER); INVALID DDL;",
            version=version,
            specs=specs,
            source_series_id=source_series_id,
        )

    monkeypatch.setattr(migrations, "create_schema", fail_create)
    with pytest.raises(sqlite3.OperationalError):
        open_database(path, tmp_path / "backups", backup_timestamp=lambda: "unused")
    assert not path.exists()
    assert not Path(f"{path}-wal").exists()
    assert not Path(f"{path}-shm").exists()


def test_existing_version_zero_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "empty.db"
    path.touch()
    with pytest.raises(UnsupportedSchemaError, match="版 0"):
        open_database(path, tmp_path / "backups", backup_timestamp=lambda: "unused")
    assert path.exists()


@pytest.mark.parametrize("version", range(1, 7))
def test_open_database_refuses_unmigrated_versions_without_writing(
    tmp_path: Path, version: int
) -> None:
    path = tmp_path / f"v{version}.db"
    backup_dir = tmp_path / "backups"
    _create_schema_version(path, version)
    original = path.read_bytes()

    with pytest.raises(UnmigratedDatabaseError, match="共通設定への移行が必要"):
        open_database(path, backup_dir, backup_timestamp=lambda: "unused")

    assert path.read_bytes() == original
    assert not backup_dir.exists()
    assert not Path(f"{path}-wal").exists()
    assert not Path(f"{path}-shm").exists()


def test_newer_schema_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "newer.db"
    _create_database(path, version=SCHEMA_VERSION + 1)
    with pytest.raises(SchemaTooNewError):
        open_database(path, tmp_path / "backups", backup_timestamp=lambda: "unused")


@pytest.mark.parametrize(
    ("schema_version", "min_supported"),
    [(True, 1), (1, True), (0, 1), (1, 0), (1, 2)],
)
def test_invalid_version_configuration_is_rejected(
    tmp_path: Path, schema_version: int, min_supported: int
) -> None:
    with pytest.raises(ValueError):
        open_database(
            tmp_path / "meter_reading.db",
            tmp_path / "backups",
            backup_timestamp=lambda: "unused",
            schema_version=schema_version,
            min_supported=min_supported,
        )


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("  meter_serial TEXT,\n", ""),
        (
            "name TEXT NOT NULL UNIQUE,",
            "name TEXT NOT NULL,",
        ),
        (
            "meter_id TEXT REFERENCES physical_meters(meter_id),",
            "meter_id TEXT,",
        ),
        (
            "CREATE INDEX idx_physical_meters_location ON physical_meters(location_id);\n",
            "",
        ),
    ],
    ids=[
        "missing-column",
        "missing-unique",
        "missing-fk",
        "missing-index",
    ],
)
def test_inspect_schema_rejects_schema_changes(old: str, new: str) -> None:
    modified_sql = _schema_v6_sql().replace(old, new, 1)
    assert modified_sql != _schema_v6_sql()
    conn = connect_memory()
    try:
        conn.executescript(modified_sql)
        reasons = inspect_schema(conn, 6)
        assert reasons
    finally:
        conn.close()


def test_normalize_sql_preserves_literals_and_quoted_identifiers() -> None:
    original = "CREATE TABLE \"MiXeD\" (value TEXT DEFAULT 'A  -- /* ''x'' */'); -- comment\n"
    formatted = (
        " create\n table \"MiXeD\"( value text default 'A  -- /* ''x'' */' ) ; /* comment */"
    )
    assert normalize_sql(original) == normalize_sql(formatted)
    assert normalize_sql(original) != normalize_sql(original.replace("'A  --", "'a  --"))
    assert normalize_sql(original) == normalize_sql(original.replace('"MiXeD"', '"mixed"'))


def test_check_migration_path_requires_every_intermediate_version() -> None:
    check_migration_path(1, 3, {2: "SELECT 1;", 3: "SELECT 2;"})
    with pytest.raises(UnsupportedSchemaError, match="経路"):
        check_migration_path(1, 3, {3: "SELECT 2;"})


def test_migrates_one_version_and_creates_timestamped_backup(tmp_path: Path) -> None:
    path = tmp_path / "meter_reading.db"
    _create_database(path, schema_sql=_schema_v1_sql(), version=1)
    migration_sql = "ALTER TABLE meter_app_settings ADD COLUMN note TEXT;"
    spec_v2 = migrations._schema_spec_from_ddl(_schema_v1_sql() + "\n" + migration_sql)

    conn = open_database(
        path,
        tmp_path / "backups",
        backup_timestamp=lambda: "20261020_120000",
        schema_version=2,
        min_supported=1,
        migrations={2: MigrationStep(migration_sql)},
        specs={**SCHEMA_SPECS, 2: spec_v2},
    )
    try:
        assert conn.execute("PRAGMA user_version").fetchone() == (2,)
        assert (tmp_path / "backups" / "pre-migrate_v1_20261020_120000.db").is_file()
    finally:
        conn.close()


def test_v8_to_v9_rebuild_preserves_reading_and_frozen_schema(tmp_path: Path) -> None:
    from meter_reading_mini.runtime import migrate_meter_application_database

    path = tmp_path / "v8.db"
    _create_schema_version(path, 8)
    with closing(migrations.connect(path)) as conn:
        conn.execute(
            "INSERT INTO physical_meters VALUES ('m', 'l', '場所', '計器', 'water', NULL, 1)"
        )
        conn.execute(
            "INSERT INTO measurement_definitions VALUES "
            "('d', 'l', 'm', '測定', 'water', 'm3', 'decimal_string', '1', 2, NULL, "
            "NULL, 'delta', 'daily_1x', 'operational', '2026-01-01', 1)"
        )
        conn.execute(
            "INSERT INTO planned_readings "
            "(planned_reading_id, measurement_definition_id, meter_id, location_id, "
            "business_date, release_date, reading_session, scheduled_at, task_state) "
            "VALUES ('p', 'd', 'm', 'l', '2026-01-01', '2026-01-01', '08:00', "
            "'2025-12-31 23:00:00', 'completed')"
        )
        conn.execute(
            "INSERT INTO reading_transactions VALUES "
            "('p', 'measured', '2025-12-31 23:00:00', '2025-12-31 23:00:00', "
            "'12', '10', '2', NULL, 'device', '担当者', 'signature', NULL, 'manual', 3)"
        )
        before = conn.execute("SELECT * FROM reading_transactions").fetchone()
        assert inspect_schema(conn, 8) == []
    migrate_meter_application_database(path)
    with closing(migrations.connect(path)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)
        assert inspect_schema(conn, SCHEMA_VERSION) == []
        assert conn.execute("SELECT * FROM reading_transactions").fetchone() == (*before, None)
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_v9_rebuild_failure_rolls_back_schema_and_data(tmp_path: Path) -> None:
    path = tmp_path / "v8.db"
    _create_schema_version(path, 8)
    with closing(migrations.connect(path)) as conn:

        def fail_after_rebuild(connection: sqlite3.Connection) -> None:
            migrations._migrate_definition_links(connection)
            raise RuntimeError("移行中断")

        with pytest.raises(RuntimeError, match="移行中断"):
            migrations.migrate_schema(
                conn, 8, 9, {9: MigrationStep(fail_after_rebuild, rebuilds_tables=True)}
            )
        assert conn.execute("PRAGMA user_version").fetchone() == (8,)
        assert inspect_schema(conn, 8) == []
        assert conn.execute("PRAGMA foreign_keys").fetchone() == (1,)


def test_migration_precheck_failure_aborts_before_backup(tmp_path: Path) -> None:
    path = tmp_path / "meter_reading.db"
    _create_database(path, schema_sql=_schema_v1_sql(), version=1)
    migration_sql = "ALTER TABLE meter_app_settings ADD COLUMN note TEXT;"
    spec_v2 = migrations._schema_spec_from_ddl(_schema_v1_sql() + "\n" + migration_sql)

    with pytest.raises(MigrationError, match="データベースは変更されていません"):
        open_database(
            path,
            tmp_path / "backups",
            backup_timestamp=lambda: "unused",
            schema_version=2,
            min_supported=1,
            migrations={
                2: MigrationStep(
                    migration_sql,
                    precheck=lambda _conn: ["設定値が不正です"],
                )
            },
            specs={**SCHEMA_SPECS, 2: spec_v2},
        )
    assert list((tmp_path / "backups").glob("pre-migrate_*.db")) == []


def _insert_v1_assignment_history(conn: sqlite3.Connection) -> None:
    conn.executemany(
        "INSERT INTO physical_meters "
        "(meter_id, location_id, location_name, meter_name, category) VALUES (?, ?, ?, ?, ?)",
        [
            ("old-meter", "location", "試験場所", "旧メーター", "water"),
            ("new-meter", "location", "試験場所", "新メーター", "water"),
        ],
    )
    conn.execute(
        "INSERT INTO measurement_definitions "
        "(measurement_definition_id, location_id, meter_id, display_name, category, unit, "
        "value_schema, multiplier, decimal_places, rollover_value, calculation_method, "
        "reading_cycle, purpose, generation_start_date) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "definition",
            "location",
            "new-meter",
            "試験対象",
            "water",
            "m3",
            "decimal_string",
            "10",
            2,
            "1000",
            "delta",
            "daily_1x",
            "operational",
            "2026-02-01",
        ),
    )
    conn.executemany(
        "INSERT INTO meter_assignments "
        "(measurement_definition_id, meter_id, effective_from, effective_to) VALUES (?, ?, ?, ?)",
        [
            ("definition", "old-meter", "2026-02-01 00:00:00", "2026-02-04 04:00:00"),
            ("definition", "new-meter", "2026-02-04 04:00:00", None),
        ],
    )
    conn.execute(
        "INSERT INTO planned_readings "
        "(planned_reading_id, measurement_definition_id, meter_id, location_id, business_date, "
        "release_date, reading_session, scheduled_at, task_state) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "old-reading",
            "definition",
            "old-meter",
            "location",
            "2026-02-04",
            "2026-02-04",
            "08:00",
            "2026-02-04 03:00:00",
            "completed",
        ),
    )
    conn.execute(
        "INSERT INTO reading_transactions "
        "(planned_reading_id, result_status, recorded_at, client_updated_at, raw_reading, "
        "last_reading, usage_delta, updated_by, signature, result_source) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "old-reading",
            "measured",
            "2026-02-04 03:00:00",
            "2026-02-04 03:00:00",
            "100",
            "80",
            "200",
            "担当者",
            "署名",
            "manual",
        ),
    )
    conn.execute(
        "INSERT INTO replacement_events "
        "(replacement_event_id, location_id, old_meter_id, new_meter_id, replaced_at, "
        "old_final_reading, new_initial_reading, client_updated_at, updated_by) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "event",
            "location",
            "old-meter",
            "new-meter",
            "2026-02-04 04:00:00",
            "120",
            "5",
            "2026-02-04 04:00:00",
            "担当者",
        ),
    )
    conn.execute(
        "INSERT INTO replacement_boundaries "
        "(replacement_event_id, measurement_definition_id, location_id, business_date, "
        "old_meter_id, new_meter_id, replaced_at, previous_measured_reading, "
        "previous_measured_planned_reading_id, old_final_reading, old_meter_usage_delta, "
        "new_initial_reading, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "event",
            "definition",
            "location",
            "2026-02-04",
            "old-meter",
            "new-meter",
            "2026-02-04 04:00:00",
            "100",
            "old-reading",
            "120",
            "200",
            "5",
            "2026-02-04 04:00:00",
            "2026-02-04 04:00:00",
        ),
    )


def _create_v6_database_with_correction(path: Path) -> sqlite3.Connection:
    _create_database(path, schema_sql=_schema_v1_sql(), version=1)
    conn = migrations.connect(path)
    _insert_v1_assignment_history(conn)
    migrations.migrate_schema(conn, 1, 6)
    conn.executemany(
        "INSERT INTO staff (id, name) VALUES (?, ?)",
        [(1, "訂正担当"), (2, "未参照担当")],
    )
    conn.execute(
        "INSERT INTO assignment_calculation_corrections "
        "(correction_id, measurement_definition_id, meter_id, assignment_effective_from, "
        "old_multiplier, old_rollover_value, new_multiplier, new_rollover_value, "
        "staff_id, staff_name, corrected_at, reason) "
        "VALUES ('correction', 'definition', 'old-meter', '2026-02-01 00:00:00', "
        "'10', '1000', '11', '1000', 1, '記録時担当名', "
        "'2026-02-04 04:00:00', '確認')"
    )
    conn.execute(
        "INSERT INTO meter_app_settings "
        "(setting_key, setting_value, updated_at) "
        "VALUES ('app.timezone.v1', 'America/Los_Angeles', '2026-02-04 03:00:00')"
    )
    return conn


@pytest.mark.parametrize("old_version", range(1, 7))
def test_initial_migration_builds_unpublished_candidates_for_every_legacy_version(
    tmp_path: Path, old_version: int
) -> None:
    source = tmp_path / "source.db"
    _create_schema_version(source, 1)
    with closing(migrations.connect(source)) as conn:
        _insert_v1_assignment_history(conn)
        migrations.migrate_schema(conn, 1, old_version)
        conn.executemany(
            "INSERT INTO staff (id, name, is_active) VALUES (?, ?, ?)",
            [(1, " \t訂正担当 ", 1), (12, "無効担当", 0), (43, "未参照担当", 1)],
        )
        if old_version >= 2:
            conn.execute(
                "INSERT INTO assignment_calculation_corrections "
                "VALUES ('correction', 'definition', 'old-meter', '2026-02-01 00:00:00', "
                "'10', '1000', '11', '1000', 1, '記録時担当名', "
                "'2026-02-04 04:00:00', '確認')"
            )
            conn.execute(
                "INSERT INTO meter_app_settings VALUES "
                "('app.timezone.v1', 'America/Los_Angeles', '2026-02-04 03:00:00')"
            )
        business_rows = {
            query: conn.execute(query).fetchall()
            for query in (
                "SELECT * FROM physical_meters ORDER BY meter_id",
                "SELECT * FROM measurement_definitions",
                "SELECT * FROM planned_readings",
                "SELECT * FROM reading_transactions",
                "SELECT replacement_event_id, measurement_definition_id, location_id, "
                "business_date, old_meter_id, new_meter_id, replaced_at, "
                "previous_measured_reading, previous_measured_planned_reading_id, "
                "old_final_reading, old_meter_usage_delta, "
                "new_initial_reading, created_at, updated_at FROM replacement_boundaries",
                # v3 で廃止された交換ヘッダーの重複値は交換境界の行で照合する。
                "SELECT replacement_event_id, location_id, old_meter_id, new_meter_id, "
                "replaced_at, client_updated_at, updated_by FROM replacement_events",
            )
        }
    original = source.read_bytes()

    with (
        prepare_initial_migration_candidates(source, tmp_path) as candidate,
        closing(open_common_readonly(candidate.common_path)) as common,
        closing(connect_readonly(candidate.meter_path, immutable=True)) as meter,
    ):
        assert set(tmp_path.iterdir()) == {source, candidate.common_path.parent}
        assert common.execute("PRAGMA user_version").fetchone() == (2,)
        assert meter.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)
        assert inspect_schema(meter, SCHEMA_VERSION) == []
        assert check_business_integrity(meter) == []
        assert source.read_bytes() == original
        series_id = candidate.source_series_id
        mapping = candidate.staff_id_map
        repo = SQLiteSettingsRepository(common)
        assert str(UUID(series_id)) == series_id
        assert set(mapping) == {1, 12, 43}
        assert len({UUID(value) for value in mapping.values()}) == 3
        assert repo.list_legacy_staff_id_map("meter-reading", series_id) == mapping
        assert repo.has_staff_migration("meter-reading")
        assert repo.get_staff(mapping[1]) == Staff(mapping[1], "訂正担当", True, "")
        assert repo.get_staff(mapping[12]) == Staff(mapping[12], "無効担当", False, "")
        assert repo.get_staff(mapping[43]) == Staff(mapping[43], "未参照担当", True, "")
        assert repo.get_timezone() == ("Asia/Tokyo" if old_version == 1 else "America/Los_Angeles")
        assert meter.execute("SELECT source_series_id FROM meter_app_metadata").fetchall() == [
            (series_id,)
        ]
        assert meter.execute(
            "SELECT staff_id, staff_name, reason FROM assignment_calculation_corrections"
        ).fetchall() == ([(mapping[1], "記録時担当名", "確認")] if old_version >= 2 else [])
        assert (
            meter.execute(
                "SELECT setting_value FROM meter_app_settings WHERE setting_key = 'app.timezone.v1'"
            ).fetchall()
            == []
        )
        for query, rows in business_rows.items():
            expected = (
                [(*row, None) for row in rows]
                if query == "SELECT * FROM reading_transactions"
                else rows
            )
            assert meter.execute(query).fetchall() == expected
    assert set(tmp_path.iterdir()) == {source}
    assert source.read_bytes() == original


def test_initial_migration_reads_committed_wal_without_changing_original_files(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source.db"
    _create_schema_version(source, 6)
    backup = tmp_path / "old-backup.db"
    backup.write_bytes(b"old backup")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    with closing(migrations.connect(source)) as writer:
        writer.execute("PRAGMA wal_autocheckpoint = 0")
        writer.execute("INSERT INTO staff (id, name, is_active) VALUES (19, '旧担当', 0)")
        before = {item: item.read_bytes() for item in tmp_path.iterdir() if item.is_file()}
        assert before[Path(f"{source}-wal")]
        with (
            prepare_initial_migration_candidates(source, workspace) as candidate,
            closing(open_common_readonly(candidate.common_path)) as common,
        ):
            assert SQLiteSettingsRepository(common).get_staff(candidate.staff_id_map[19]) == Staff(
                candidate.staff_id_map[19], "旧担当", False, ""
            )
        assert {item: item.read_bytes() for item in tmp_path.iterdir() if item.is_file()} == before
        assert list(workspace.iterdir()) == []


@pytest.mark.parametrize(
    ("sql", "error_type", "message"),
    [
        ("PRAGMA user_version = 0", UnsupportedSchemaError, "サポート"),
        ("PRAGMA user_version = 7", SchemaTooNewError, "より新しい"),
        ("CREATE TABLE extra (id INTEGER)", UnsupportedSchemaError, "スキーマが不正"),
        ("INSERT INTO staff (id, name) VALUES (1, char(9))", MigrationError, "氏名が空"),
        (
            "INSERT INTO staff (id, name) VALUES (1, '同名'), (2, ' 同名 ')",
            MigrationError,
            "旧担当者 ID 1 と 2.*重複",
        ),
        (
            "INSERT INTO meter_app_settings VALUES ('app.timezone.v1', 'Invalid/Zone', '旧設定')",
            MigrationError,
            "タイムゾーンが不正",
        ),
        (
            "INSERT INTO meter_app_settings VALUES ('app.timezone.v1', '', '旧設定')",
            MigrationError,
            "タイムゾーンが不正",
        ),
    ],
)
def test_invalid_legacy_source_leaves_no_candidates(
    tmp_path: Path, sql: str, error_type: type[Exception], message: str
) -> None:
    source = tmp_path / "source.db"
    _create_schema_version(source, 6)
    with closing(sqlite3.connect(source, autocommit=True)) as conn:
        conn.execute(sql)
    original = source.read_bytes()
    with (
        pytest.raises(error_type, match=message),
        prepare_initial_migration_candidates(source, tmp_path),
    ):
        pytest.fail("不正な原本から候補が作成されました。")
    assert set(tmp_path.iterdir()) == {source}
    assert source.read_bytes() == original


@pytest.mark.parametrize(
    ("sql", "message"),
    [
        ("UPDATE assignment_calculation_corrections SET staff_id = 999", "外部キー制約に違反"),
        ("UPDATE reading_transactions SET raw_reading = 'not-decimal'", "業務整合性が不正"),
    ],
)
def test_initial_migration_rejects_inconsistent_data_without_publishing(
    tmp_path: Path, sql: str, message: str
) -> None:
    source = tmp_path / "source.db"
    with closing(_create_v6_database_with_correction(source)) as conn:
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute(sql)
    original = source.read_bytes()
    with (
        pytest.raises(MigrationError, match=message),
        prepare_initial_migration_candidates(source, tmp_path),
    ):
        pytest.fail("整合性のない原本から候補が作成されました。")
    assert set(tmp_path.iterdir()) == {source}
    assert source.read_bytes() == original


@pytest.mark.parametrize(
    ("target", "sql", "message"),
    [
        (
            "meter",
            "UPDATE assignment_calculation_corrections SET "
            "staff_id = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'",
            "訂正記録の担当者 ID",
        ),
        (
            "meter",
            "UPDATE meter_app_metadata "
            "SET source_series_id = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'",
            "移行元系統 UUID",
        ),
        ("common", "DELETE FROM staff_legacy_id_map WHERE legacy_staff_id = 2", "担当者対応表"),
        ("common", "UPDATE common_settings SET timezone = 'UTC'", "業務タイムゾーン"),
    ],
)
def test_initial_migration_pair_validation_rejects_mismatched_data(
    tmp_path: Path, target: str, sql: str, message: str
) -> None:
    source = tmp_path / "source.db"
    _create_v6_database_with_correction(source).close()
    original = source.read_bytes()
    with (
        pytest.raises(MigrationError, match=message),
        prepare_initial_migration_candidates(source, tmp_path) as candidate,
    ):
        modified = candidate.common_path if target == "common" else candidate.meter_path
        with closing(sqlite3.connect(modified, autocommit=True)) as conn:
            conn.execute(sql)
        candidate.validate_set(candidate.common_path, candidate.meter_path)
    assert set(tmp_path.iterdir()) == {source}
    assert source.read_bytes() == original


def test_v6_to_v7_migration_preserves_business_data_and_uses_supplied_uuids(
    tmp_path: Path,
) -> None:
    path = tmp_path / "v6-to-v7.db"
    conn = _create_v6_database_with_correction(path)
    series_id = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    staff_id = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
    unused_staff_id = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
    try:
        reading_before = conn.execute("SELECT * FROM reading_transactions").fetchall()
        corrections_before = conn.execute(
            "SELECT correction_id, measurement_definition_id, meter_id, "
            "assignment_effective_from, old_multiplier, old_rollover_value, "
            "new_multiplier, new_rollover_value, staff_name, corrected_at, reason "
            "FROM assignment_calculation_corrections"
        ).fetchall()

        migrations.migrate_v6_to_v7(
            conn,
            source_series_id=series_id,
            staff_id_map={1: staff_id, 2: unused_staff_id},
        )

        assert conn.execute("PRAGMA user_version").fetchone() == (7,)
        assert inspect_schema(conn, 7) == []
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert conn.execute("SELECT * FROM reading_transactions").fetchall() == reading_before
        assert conn.execute(
            "SELECT correction_id, measurement_definition_id, meter_id, "
            "assignment_effective_from, old_multiplier, old_rollover_value, "
            "new_multiplier, new_rollover_value, staff_id, staff_name, corrected_at, reason "
            "FROM assignment_calculation_corrections"
        ).fetchone() == (*corrections_before[0][:8], staff_id, *corrections_before[0][8:])
        assert conn.execute(
            "SELECT source_series_id FROM meter_app_metadata WHERE singleton = 1"
        ).fetchone() == (series_id,)
        assert (
            conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'staff'"
            ).fetchone()
            is None
        )
        assert (
            conn.execute(
                "SELECT 1 FROM meter_app_settings WHERE setting_key = 'app.timezone.v1'"
            ).fetchone()
            is None
        )
        assert conn.execute(
            "SELECT COUNT(DISTINCT staff_id) FROM assignment_calculation_corrections"
        ).fetchone() == (1,)
        with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
            conn.execute("UPDATE assignment_calculation_corrections SET staff_id = 'not-a-uuid'")
        with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
            conn.execute("UPDATE meter_app_metadata SET source_series_id = 'not-a-uuid'")
    finally:
        conn.close()

    with closing(connect_memory()) as new_database:
        create_schema(new_database)
        assert inspect_schema(new_database, SCHEMA_VERSION) == []
        assert migrations._read_schema_spec(new_database) == SCHEMA_SPECS[SCHEMA_VERSION]


@pytest.mark.parametrize(
    "staff_id_map",
    [
        {},
        {
            1: "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
            2: "cccccccc-cccc-4ccc-8ccc-cccccccccccc",
            3: "dddddddd-dddd-4ddd-8ddd-dddddddddddd",
        },
        {1: "not-a-uuid", 2: "cccccccc-cccc-4ccc-8ccc-cccccccccccc"},
        {
            1: "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
            2: "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
        },
    ],
)
def test_v6_to_v7_rejects_invalid_staff_mapping_without_changes(
    tmp_path: Path, staff_id_map: dict[int, str]
) -> None:
    conn = _create_v6_database_with_correction(tmp_path / "invalid-map.db")
    try:
        before = conn.execute("SELECT * FROM assignment_calculation_corrections").fetchall()
        with pytest.raises(MigrationError):
            migrations.migrate_v6_to_v7(
                conn,
                source_series_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
                staff_id_map=staff_id_map,
            )
        assert conn.execute("PRAGMA user_version").fetchone() == (6,)
        assert inspect_schema(conn, 6) == []
        assert conn.execute("SELECT * FROM assignment_calculation_corrections").fetchall() == before
        assert (
            conn.execute(
                "SELECT name FROM sqlite_master WHERE name = 'meter_app_metadata'"
            ).fetchone()
            is None
        )
    finally:
        conn.close()


def test_v6_to_v7_schema_check_failure_rolls_back_all_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn = _create_v6_database_with_correction(tmp_path / "rollback-v7.db")
    original_inspect_schema = migrations.inspect_schema

    def fail_v7(connection, version, specs=SCHEMA_SPECS):
        if version == 7:
            return ["検査失敗"]
        return original_inspect_schema(connection, version, specs)

    monkeypatch.setattr(migrations, "inspect_schema", fail_v7)
    try:
        before = conn.execute("SELECT * FROM assignment_calculation_corrections").fetchall()
        with pytest.raises(UnsupportedSchemaError, match="検査失敗"):
            migrations.migrate_v6_to_v7(
                conn,
                source_series_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
                staff_id_map={
                    1: "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
                    2: "cccccccc-cccc-4ccc-8ccc-cccccccccccc",
                },
            )
        assert conn.execute("PRAGMA user_version").fetchone() == (6,)
        assert conn.execute("PRAGMA foreign_keys").fetchone() == (1,)
        assert inspect_schema(conn, 6) == []
        assert conn.execute("SELECT * FROM assignment_calculation_corrections").fetchall() == before
        assert conn.execute("SELECT * FROM staff").fetchall() == [
            (1, "訂正担当", 1),
            (2, "未参照担当", 1),
        ]
        assert conn.execute(
            "SELECT setting_value FROM meter_app_settings WHERE setting_key = 'app.timezone.v1'"
        ).fetchone() == ("America/Los_Angeles",)
        assert not conn.in_transaction
    finally:
        conn.close()


def test_v1_migration_initializes_assignment_conditions_without_recalculating(
    tmp_path: Path,
) -> None:
    path = tmp_path / "v1.db"
    _create_database(path, schema_sql=_schema_v1_sql(), version=1)
    with closing(sqlite3.connect(path, autocommit=True)) as original:
        _insert_v1_assignment_history(original)
        old_reading = original.execute("SELECT * FROM reading_transactions").fetchone()

    conn = open_database(
        path, tmp_path / "backups", backup_timestamp=lambda: "test", schema_version=6
    )
    try:
        assert conn.execute("PRAGMA user_version").fetchone() == (6,)
        assert inspect_schema(conn, 6) == []
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert conn.execute(
            "SELECT meter_id, multiplier, rollover_value FROM meter_assignments ORDER BY meter_id"
        ).fetchall() == [("new-meter", "10", "1000"), ("old-meter", "10", "1000")]
        assert conn.execute(
            "SELECT old_assignment_effective_from, new_assignment_effective_from, "
            "old_meter_usage_delta FROM replacement_boundaries"
        ).fetchone() == ("2026-02-01 00:00:00", "2026-02-04 04:00:00", "200")
        assert conn.execute(
            "SELECT old_final_reading, new_initial_reading FROM replacement_events"
        ).fetchone() == (None, None)
        assert conn.execute("SELECT * FROM reading_transactions").fetchone() == old_reading
        assert conn.execute(
            "SELECT COUNT(*) FROM assignment_calculation_corrections"
        ).fetchone() == (0,)
        migrations.migrate_v6_to_v7(
            conn,
            source_series_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
            staff_id_map={},
        )
        assert check_business_integrity(conn) == []
        assert (tmp_path / "backups" / "pre-migrate_v1_test.db").is_file()
    finally:
        conn.close()


def test_v1_migration_flags_historical_values_conflicting_with_copied_terms(
    tmp_path: Path,
) -> None:
    path = tmp_path / "v1-review.db"
    _create_database(path, schema_sql=_schema_v1_sql(), version=1)
    with closing(sqlite3.connect(path, autocommit=True)) as original:
        _insert_v1_assignment_history(original)
        original.execute(
            "UPDATE measurement_definitions SET rollover_value = '50', decimal_places = 0"
        )

    conn = open_database(
        path, tmp_path / "backups", backup_timestamp=lambda: "review", schema_version=6
    )
    try:
        flags = conn.execute(
            "SELECT measurement_definition_id, meter_id, reason FROM assignment_review_flags"
        ).fetchall()
        assert len(flags) == 1
        assert flags[0][1:] == (
            "old-meter",
            "過去実測値が現在のロールオーバー値以上です、"
            "交換境界の前回値が現在のロールオーバー値以上です、"
            "交換境界の旧最終値が現在のロールオーバー値以上です",
        )
        migrations.migrate_v6_to_v7(
            conn,
            source_series_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
            staff_id_map={},
        )
        assert check_business_integrity(conn) == []
        assert len(list_business_integrity_warnings(conn)) == 1
    finally:
        conn.close()


def test_v1_migration_keeps_historical_precision_without_review_flag(
    tmp_path: Path,
) -> None:
    path = tmp_path / "v1-precision.db"
    _create_database(path, schema_sql=_schema_v1_sql(), version=1)
    with closing(sqlite3.connect(path, autocommit=True)) as original:
        _insert_v1_assignment_history(original)
        original.execute(
            "UPDATE measurement_definitions SET decimal_places = 0, rollover_value = '1000'"
        )
        original.execute(
            "UPDATE reading_transactions SET raw_reading = '100.25', usage_delta = '202.5'"
        )
        original.execute("UPDATE replacement_boundaries SET previous_measured_reading = '100.25'")
        original.execute("UPDATE replacement_boundaries SET old_meter_usage_delta = '197.5'")

    conn = open_database(
        path, tmp_path / "backups", backup_timestamp=lambda: "precision", schema_version=6
    )
    try:
        assert conn.execute("SELECT raw_reading FROM reading_transactions").fetchone() == (
            "100.25",
        )
        assert conn.execute(
            "SELECT previous_measured_reading FROM replacement_boundaries"
        ).fetchone() == ("100.25",)
        assert conn.execute("SELECT COUNT(*) FROM assignment_review_flags").fetchone() == (0,)
        migrations.migrate_v6_to_v7(
            conn,
            source_series_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
            staff_id_map={},
        )
        assert check_business_integrity(conn) == []
    finally:
        conn.close()


def test_v1_migration_rejects_unresolvable_boundary_without_modifying_database(
    tmp_path: Path,
) -> None:
    path = tmp_path / "invalid-v1.db"
    _create_database(path, schema_sql=_schema_v1_sql(), version=1)
    with closing(sqlite3.connect(path, autocommit=True)) as conn:
        _insert_v1_assignment_history(conn)
        conn.execute("DELETE FROM meter_assignments WHERE meter_id = 'old-meter'")

    with pytest.raises(MigrationError, match="一意に対応付けられません"):
        open_database(path, tmp_path / "backups", backup_timestamp=lambda: "test", schema_version=6)
    with closing(sqlite3.connect(path, autocommit=True)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone() == (1,)
        assert inspect_schema(conn, 1) == []
        assert conn.execute(
            "SELECT old_meter_usage_delta FROM replacement_boundaries"
        ).fetchone() == ("200",)
    assert not (tmp_path / "backups").exists()


def test_v1_migration_rolls_back_table_rebuild_and_version_on_schema_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "rollback-v1.db"
    _create_database(path, schema_sql=_schema_v1_sql(), version=1)
    conn = migrations.connect(path)
    try:
        _insert_v1_assignment_history(conn)
        inspect = migrations.inspect_schema

        def fail_v2_schema_check(connection, version, specs=SCHEMA_SPECS):
            return ["検査失敗"] if version == 2 else inspect(connection, version, specs)

        monkeypatch.setattr(migrations, "inspect_schema", fail_v2_schema_check)
        with pytest.raises(UnsupportedSchemaError, match="検査失敗"):
            migrations.migrate_schema(conn, 1, 2)
        assert conn.execute("PRAGMA user_version").fetchone() == (1,)
        assert conn.execute("PRAGMA foreign_keys").fetchone() == (1,)
        assert inspect(conn, 1) == []
        assert conn.execute("SELECT COUNT(*) FROM meter_assignments").fetchone() == (2,)
        assert conn.execute("SELECT usage_delta FROM reading_transactions").fetchone() == ("200",)
        assert not conn.in_transaction
    finally:
        conn.close()


@pytest.mark.parametrize(
    ("column", "value"),
    [
        ("multiplier", "NaN"),
        ("multiplier", "1e2"),
        ("multiplier", "0"),
        ("multiplier", "-1"),
        ("rollover_value", "Infinity"),
        ("rollover_value", "0"),
    ],
)
def test_v1_migration_rejects_invalid_calculation_terms(
    tmp_path: Path, column: str, value: str
) -> None:
    path = tmp_path / "invalid-terms.db"
    _create_database(path, schema_sql=_schema_v1_sql(), version=1)
    with closing(sqlite3.connect(path, autocommit=True)) as conn:
        _insert_v1_assignment_history(conn)
        conn.execute(f"UPDATE measurement_definitions SET {column} = ?", (value,))
    with pytest.raises(MigrationError, match="不正"):
        open_database(path, tmp_path / "backups", backup_timestamp=lambda: "test", schema_version=6)
    with closing(sqlite3.connect(path, autocommit=True)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone() == (1,)
        assert inspect_schema(conn, 1) == []
        assert conn.execute("SELECT usage_delta FROM reading_transactions").fetchone() == ("200",)
    assert not (tmp_path / "backups").exists()


def test_v1_migration_rejects_overlapping_assignment_periods(tmp_path: Path) -> None:
    path = tmp_path / "overlap.db"
    _create_database(path, schema_sql=_schema_v1_sql(), version=1)
    with closing(sqlite3.connect(path, autocommit=True)) as conn:
        _insert_v1_assignment_history(conn)
        conn.execute(
            "INSERT INTO meter_assignments VALUES "
            "('definition', 'new-meter', '2026-02-02 00:00:00', '2026-02-04 03:00:00')"
        )
    with pytest.raises(MigrationError, match="割当期間が重複"):
        open_database(path, tmp_path / "backups", backup_timestamp=lambda: "test", schema_version=6)
    with closing(sqlite3.connect(path, autocommit=True)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone() == (1,)
        assert inspect_schema(conn, 1) == []


def test_v1_migration_commit_failure_rolls_back_schema_and_data(tmp_path: Path) -> None:
    class CommitFailingConnection(sqlite3.Connection):
        fail_commit = False

        def execute(self, sql, parameters=()):
            if self.fail_commit and sql.strip().upper() == "COMMIT":
                raise sqlite3.OperationalError("simulated commit failure")
            return super().execute(sql, parameters)

    conn = sqlite3.connect(
        tmp_path / "commit-failure.db", autocommit=True, factory=CommitFailingConnection
    )
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.executescript(_schema_v1_sql())
        conn.execute("PRAGMA user_version = 1")
        _insert_v1_assignment_history(conn)
        before = conn.execute("SELECT * FROM reading_transactions").fetchall()
        conn.fail_commit = True
        with pytest.raises(sqlite3.OperationalError, match="simulated commit failure"):
            migrations.migrate_schema(conn, 1, 2)
        assert conn.execute("PRAGMA user_version").fetchone() == (1,)
        assert conn.execute("PRAGMA foreign_keys").fetchone() == (1,)
        assert inspect_schema(conn, 1) == []
        assert conn.execute("SELECT * FROM reading_transactions").fetchall() == before
        assert not conn.in_transaction
    finally:
        conn.close()


def test_v1_restore_candidate_is_copied_migrated_and_checked_without_altering_source(
    tmp_path: Path,
) -> None:
    source_path = tmp_path / "source-v1.db"
    _create_database(source_path, schema_sql=_schema_v1_sql(), version=1)
    with closing(sqlite3.connect(source_path, autocommit=True)) as original:
        _insert_v1_assignment_history(original)
    readonly = connect_readonly(source_path)
    temporary_path = tmp_path / "temporary-copy.db"
    try:
        assert readonly.execute("PRAGMA user_version").fetchone() == (1,)
        assert inspect_schema(readonly, 1) == []
        assert check_sqlite_integrity(readonly) == []
        copy_database(readonly, temporary_path)
    finally:
        readonly.close()
    temporary = open_database(
        temporary_path,
        tmp_path / "migration-backups",
        backup_timestamp=lambda: "test",
        schema_version=6,
    )
    try:
        migrations.migrate_v6_to_v7(
            temporary,
            source_series_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
            staff_id_map={},
        )
        assert check_business_integrity(temporary) == []
        assert temporary.execute("SELECT usage_delta FROM reading_transactions").fetchone() == (
            "200",
        )
    finally:
        temporary.close()
    source = connect_readonly(source_path)
    try:
        assert source.execute("PRAGMA user_version").fetchone() == (1,)
        assert inspect_schema(source, 1) == []
    finally:
        source.close()


@pytest.mark.parametrize("old_version", [1, 2, 3, 4, 5])
def test_v1_to_v5_files_migrate_to_v6_without_changing_existing_readings(
    tmp_path: Path, old_version: int
) -> None:
    path = tmp_path / f"v{old_version}.db"
    _create_database(path, schema_sql=_schema_v1_sql(), version=1)
    original = migrations.connect(path)
    try:
        _insert_v1_assignment_history(original)
        if old_version > 1:
            migrations.migrate_schema(original, 1, old_version)
        assert inspect_schema(original, old_version) == []
        before = original.execute("SELECT * FROM reading_transactions").fetchall()
        boundary_before = original.execute(
            "SELECT old_meter_id, new_meter_id, previous_measured_reading, old_final_reading, "
            "old_meter_usage_delta, new_initial_reading FROM replacement_boundaries"
        ).fetchall()
        if old_version > 1:
            assignments_before = original.execute("SELECT * FROM meter_assignments").fetchall()
        else:
            assignments_before = []
        if old_version >= 2:
            original.execute("INSERT INTO staff (id, name) VALUES (1, '試験担当')")
            original.execute(
                "INSERT INTO assignment_calculation_corrections "
                "(correction_id, measurement_definition_id, meter_id, assignment_effective_from, "
                "old_multiplier, old_rollover_value, new_multiplier, new_rollover_value, "
                "staff_id, staff_name, corrected_at, reason) "
                "VALUES ('correction', 'definition', 'old-meter', '2026-02-01 00:00:00', "
                "'10', '1000', '10', '1000', 1, '試験担当', '2026-02-04 04:00:00', '確認')"
            )
        if old_version >= 3:
            original.execute(
                "INSERT INTO assignment_review_flags VALUES "
                "('definition', 'old-meter', '2026-02-01 00:00:00', '確認待ち', "
                "'2026-02-04 04:00:00')"
            )
    finally:
        original.close()

    conn = open_database(
        path, tmp_path / "backups", backup_timestamp=lambda: "v6", schema_version=6
    )
    try:
        assert conn.execute("PRAGMA user_version").fetchone() == (6,)
        assert inspect_schema(conn, 6) == []
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert conn.execute("SELECT * FROM reading_transactions").fetchall() == before
        assert (
            conn.execute(
                "SELECT old_meter_id, new_meter_id, previous_measured_reading, old_final_reading, "
                "old_meter_usage_delta, new_initial_reading FROM replacement_boundaries"
            ).fetchall()
            == boundary_before
        )
        assignments_after = conn.execute("SELECT * FROM meter_assignments").fetchall()
        assert len(assignments_after) == 2
        assert all(row[-1] is None for row in assignments_after)
        if old_version > 1:
            assert (
                assignments_after == assignments_before
                if old_version == 5
                else [row[:-1] for row in assignments_after] == assignments_before
            )
        if old_version >= 3:
            assert conn.execute("SELECT reason FROM assignment_review_flags").fetchall() == [
                ("確認待ち",)
            ]
        if old_version >= 2:
            assert conn.execute(
                "SELECT correction_id, reason FROM assignment_calculation_corrections"
            ).fetchall() == [("correction", "確認")]
        assert conn.execute("SELECT COUNT(*) FROM aggregation_formulas").fetchone() == (0,)
        assert conn.execute("SELECT COUNT(*) FROM reading_route_locations").fetchone() == (0,)
        assert conn.execute("SELECT COUNT(*) FROM reading_route_categories").fetchone() == (0,)
        assert conn.execute("SELECT COUNT(*) FROM reading_route_definitions").fetchone() == (0,)
        staff_id_map = {1: "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"} if old_version >= 2 else {}
        migrations.migrate_v6_to_v7(
            conn,
            source_series_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
            staff_id_map=staff_id_map,
        )
        if old_version >= 2:
            assert conn.execute(
                "SELECT staff_id, staff_name FROM assignment_calculation_corrections"
            ).fetchall() == [("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb", "試験担当")]
        assert check_business_integrity(conn) == []
    finally:
        conn.close()
    backup = connect_readonly(tmp_path / "backups" / f"pre-migrate_v{old_version}_v6.db")
    try:
        assert backup.execute("PRAGMA user_version").fetchone() == (old_version,)
        assert inspect_schema(backup, old_version) == []
        assert backup.execute("SELECT * FROM reading_transactions").fetchall() == before
    finally:
        backup.close()


def test_older_schema_specs_remain_frozen_after_v6() -> None:
    v2_tables = {table.name for table in SCHEMA_SPECS[2].tables}
    v3_tables = {table.name for table in SCHEMA_SPECS[3].tables}
    v4_tables = {table.name for table in SCHEMA_SPECS[4].tables}
    assert v3_tables - v2_tables == {"assignment_review_flags"}
    assert v4_tables - v3_tables == {
        "aggregation_formulas",
        "aggregation_formula_versions",
        "aggregation_formula_terms",
    }
    with closing(connect_memory()) as conn:
        conn.executescript(_schema_v3_sql())
        assert inspect_schema(conn, 3) == []
    with closing(connect_memory()) as conn:
        conn.executescript(_schema_v4_sql())
        assert inspect_schema(conn, 4) == []
        assert inspect_schema(conn, 5)
    with closing(connect_memory()) as conn:
        conn.executescript(_schema_v5_sql())
        assert inspect_schema(conn, 5) == []
        assert inspect_schema(conn, 6)
    with closing(connect_memory()) as conn:
        conn.executescript(_schema_v6_sql())
        assert inspect_schema(conn, 6) == []
        assert inspect_schema(conn, 7)


def test_v8_schema_spec_rejects_v9_schema() -> None:
    v8 = files("meter_reading_mini.db").joinpath("schema_v8.sql").read_text(encoding="utf-8")
    with closing(connect_memory()) as conn:
        conn.executescript(v8)
        assert inspect_schema(conn, 8) == []
        assert inspect_schema(conn, 9)
    with closing(connect_memory()) as conn:
        conn.executescript(_schema_sql())
        assert inspect_schema(conn, 9) == []
        assert inspect_schema(conn, 8)


@pytest.mark.parametrize("version", [4, 5])
def test_rejects_database_whose_assignment_schema_differs_from_version(
    tmp_path: Path, version: int
) -> None:
    path = tmp_path / f"invalid-v{version}.db"
    if version == 4:
        schema = _schema_v4_sql().replace(
            "  rollover_value TEXT CHECK (rollover_value IS NULL OR length(rollover_value) > 0),",
            "  rollover_value TEXT CHECK (rollover_value IS NULL OR length(rollover_value) > 0),\n"
            "  initial_reading TEXT,",
            1,
        )
    else:
        schema = _schema_v6_sql().replace(
            "  initial_reading TEXT CHECK "
            "(initial_reading IS NULL OR length(initial_reading) > 0),",
            "  initial_reading TEXT,",
            1,
        )
    _create_database(path, schema_sql=schema, version=version)
    with pytest.raises(UnsupportedSchemaError, match="meter_assignments"):
        open_database(path, tmp_path / "backups", backup_timestamp=lambda: "test")
    assert not (tmp_path / "backups").exists()


def test_v5_initial_reading_check_rejects_empty_string(tmp_path: Path) -> None:
    path = tmp_path / "v5.db"
    _create_database(path, schema_sql=_schema_v1_sql(), version=1)
    with closing(migrations.connect(path)) as conn:
        _insert_v1_assignment_history(conn)
        migrations.migrate_schema(conn, 1, 5)
        with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
            conn.execute("UPDATE meter_assignments SET initial_reading = ''")
        conn.execute(
            "UPDATE meter_assignments SET initial_reading = '0' WHERE meter_id = 'old-meter'"
        )
        assert conn.execute(
            "SELECT initial_reading FROM meter_assignments WHERE meter_id = 'old-meter'"
        ).fetchone() == ("0",)


def test_v5_to_v6_migration_failure_keeps_v5_schema_and_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "rollback-v5.db"
    _create_database(path, schema_sql=_schema_v5_sql(), version=5)
    conn = migrations.connect(path)
    try:
        inspect = migrations.inspect_schema

        def fail_v6_schema_check(connection, version, specs=SCHEMA_SPECS):
            return ["検査失敗"] if version == 6 else inspect(connection, version, specs)

        monkeypatch.setattr(migrations, "inspect_schema", fail_v6_schema_check)
        with pytest.raises(UnsupportedSchemaError, match="検査失敗"):
            migrations.migrate_schema(conn, 5, 6)
        assert conn.execute("PRAGMA user_version").fetchone() == (5,)
        assert inspect(conn, 5) == []
        assert (
            conn.execute(
                "SELECT name FROM sqlite_master WHERE name LIKE 'reading_route_%'"
            ).fetchall()
            == []
        )
        assert not conn.in_transaction
    finally:
        conn.close()


@pytest.mark.parametrize("failure", ["partial", "inspection", "foreign-key", "commit"])
def test_v5_migration_failures_roll_back_rebuild_and_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    class CommitFailingConnection(sqlite3.Connection):
        fail_commit = False
        fail_rename = False

        def execute(self, sql, parameters=()):
            if (
                self.fail_rename
                and sql == "ALTER TABLE meter_assignments_v5 RENAME TO meter_assignments"
            ):
                raise sqlite3.OperationalError("simulated rename failure")
            if self.fail_commit and sql.strip().upper() == "COMMIT":
                raise sqlite3.OperationalError("simulated commit failure")
            return super().execute(sql, parameters)

    conn = sqlite3.connect(
        tmp_path / "v5-rollback.db", autocommit=True, factory=CommitFailingConnection
    )
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.executescript(_schema_v1_sql())
        conn.execute("PRAGMA user_version = 1")
        _insert_v1_assignment_history(conn)
        migrations.migrate_schema(conn, 1, 4)
        if failure == "foreign-key":
            conn.execute("PRAGMA foreign_keys = OFF")
            conn.execute("DELETE FROM physical_meters WHERE meter_id = 'old-meter'")
            conn.execute("PRAGMA foreign_keys = ON")
        assignments_before = conn.execute("SELECT * FROM meter_assignments").fetchall()
        boundaries_before = conn.execute("SELECT * FROM replacement_boundaries").fetchall()
        readings_before = conn.execute("SELECT * FROM reading_transactions").fetchall()
        original_inspect = migrations.inspect_schema
        if failure == "partial":
            conn.fail_rename = True
        elif failure == "inspection":

            def failed_inspect(connection, version, specs=SCHEMA_SPECS):
                return (
                    ["検査失敗"] if version == 5 else original_inspect(connection, version, specs)
                )

            monkeypatch.setattr(migrations, "inspect_schema", failed_inspect)
        elif failure == "commit":
            conn.fail_commit = True

        expected_error = (
            sqlite3.OperationalError if failure in {"partial", "commit"} else UnsupportedSchemaError
        )
        with pytest.raises(expected_error):
            migrations.migrate_schema(conn, 4, 5)
        assert conn.execute("PRAGMA user_version").fetchone() == (4,)
        assert conn.execute("PRAGMA foreign_keys").fetchone() == (1,)
        assert original_inspect(conn, 4) == []
        assert conn.execute("SELECT * FROM meter_assignments").fetchall() == assignments_before
        assert conn.execute("SELECT * FROM replacement_boundaries").fetchall() == boundaries_before
        assert conn.execute("SELECT * FROM reading_transactions").fetchall() == readings_before
        assert not conn.in_transaction
    finally:
        conn.close()


@pytest.mark.parametrize("failure", ["partial", "inspection"])
def test_v4_migration_failure_rolls_back_tables_and_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    path = tmp_path / "v3-rollback.db"
    _create_database(path, schema_sql=_schema_v3_sql(), version=3)
    conn = migrations.connect(path)
    try:
        conn.execute("INSERT INTO staff (id, name) VALUES (1, '試験担当')")
        original_inspect = migrations.inspect_schema
        selected_migrations = migrations.MIGRATIONS
        if failure == "partial":

            def partial_migration(connection: sqlite3.Connection) -> None:
                ddl = next(
                    table.sql
                    for table in SCHEMA_SPECS[4].tables
                    if table.name == "aggregation_formulas"
                )
                connection.execute(ddl)
                raise RuntimeError("移行途中の失敗")

            selected_migrations = {4: MigrationStep(partial_migration)}
        else:

            def failed_inspect(connection, version, specs=SCHEMA_SPECS):
                return (
                    ["検査失敗"] if version == 4 else original_inspect(connection, version, specs)
                )

            monkeypatch.setattr(migrations, "inspect_schema", failed_inspect)

        with pytest.raises((RuntimeError, UnsupportedSchemaError)):
            migrations.migrate_schema(conn, 3, 4, selected_migrations)
        assert conn.execute("PRAGMA user_version").fetchone() == (3,)
        assert original_inspect(conn, 3) == []
        assert conn.execute("SELECT id, name FROM staff").fetchall() == [(1, "試験担当")]
        assert not conn.in_transaction
    finally:
        conn.close()


def test_v4_migration_and_new_schema_commit_failures_roll_back(tmp_path: Path) -> None:
    class CommitFailingConnection(sqlite3.Connection):
        fail_commit = False

        def execute(self, sql, parameters=()):
            if self.fail_commit and sql.strip().upper() == "COMMIT":
                raise sqlite3.OperationalError("simulated commit failure")
            return super().execute(sql, parameters)

    conn = sqlite3.connect(
        tmp_path / "v4-commit.db", autocommit=True, factory=CommitFailingConnection
    )
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.executescript(_schema_v3_sql())
        conn.execute("PRAGMA user_version = 3")
        conn.execute("INSERT INTO staff (id, name) VALUES (1, '試験担当')")
        conn.fail_commit = True
        with pytest.raises(sqlite3.OperationalError, match="commit failure"):
            migrations.migrate_schema(conn, 3, 4)
        assert conn.execute("PRAGMA user_version").fetchone() == (3,)
        assert inspect_schema(conn, 3) == []
        assert conn.execute("SELECT name FROM staff").fetchone() == ("試験担当",)
        assert not conn.in_transaction
    finally:
        conn.close()

    new_conn = sqlite3.connect(":memory:", autocommit=True, factory=CommitFailingConnection)
    try:
        new_conn.fail_commit = True
        with pytest.raises(sqlite3.OperationalError, match="commit failure"):
            create_schema(new_conn)
        assert new_conn.execute("PRAGMA user_version").fetchone() == (0,)
        assert new_conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type = 'table'"
        ).fetchone() == (0,)
        assert not new_conn.in_transaction
    finally:
        new_conn.close()
