from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest

from building_manager_mini.core.application_contracts import BackupDatabase
from building_manager_mini.core.backup_bundle import COMMON_DATABASE_ID, inspect_bundle_archive
from building_manager_mini.db import migrations
from building_manager_mini.db.backup_bundle import common_backup_database, create_backup_bundle
from building_manager_mini.db.backup_bundle_restore import prepare_restore_bundle
from building_manager_mini.db.recovery import (
    RegisteredDatabase,
    mark_operation_applying,
    prepare_operation,
    recover_pending,
)
from building_manager_mini.paths import AppPaths
from building_manager_mini.startup import (
    StartupDatabaseError,
    migrate_common_database_v1,
    register_backup_databases,
    register_recovery_databases,
    validate_common_migration_rollback,
    validate_recovery_databases,
)


def _create_v1_database(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, autocommit=True)) as conn:
        for statement in migrations._statements(migrations._schema_ddl(1)):
            conn.execute(statement)
        conn.execute(
            "INSERT INTO common_settings (singleton, timezone) VALUES (1, ?)",
            (migrations.DEFAULT_TIMEZONE,),
        )
        conn.execute("PRAGMA user_version = 1")


def _create_example_database(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, autocommit=True)) as conn:
        conn.execute("CREATE TABLE item (value TEXT NOT NULL)")
        conn.execute("INSERT INTO item VALUES ('before')")
        conn.execute("PRAGMA user_version = 1")


def _example_database(path: Path) -> BackupDatabase:
    def read_version(candidate: Path) -> int:
        with closing(sqlite3.connect(f"{candidate.as_uri()}?mode=ro", uri=True)) as conn:
            return int(conn.execute("PRAGMA user_version").fetchone()[0])

    def validate(candidate: Path) -> None:
        with closing(sqlite3.connect(f"{candidate.as_uri()}?mode=ro", uri=True)) as conn:
            if conn.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise ValueError("例示 DB が不正です")
            conn.execute("SELECT value FROM item").fetchall()

    return BackupDatabase(
        path=path,
        read_schema_version=read_version,
        migrate_candidate=lambda _candidate: None,
        validate_candidate=validate,
        validate_against_common=lambda _candidate, _common: None,
    )


def test_creation_never_replaces_existing_database(tmp_path: Path) -> None:
    path = tmp_path / "common.db"
    with closing(migrations.open_database(path)) as conn:
        conn.execute("UPDATE common_settings SET timezone = 'UTC'")
    original = path.read_bytes()

    with pytest.raises(FileExistsError, match="共通 DB は既に存在します"):
        migrations.create_database(path)

    assert path.read_bytes() == original
    assert list(tmp_path.iterdir()) == [path]


def test_creation_does_not_publish_candidate_with_a_sidecar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    open_database = migrations.open_database

    def open_database_with_pending_journal(path: Path) -> sqlite3.Connection:
        conn = open_database(path)
        Path(f"{path}-journal").touch()
        return conn

    monkeypatch.setattr(migrations, "open_database", open_database_with_pending_journal)

    with pytest.raises(migrations.CommonSchemaError, match="関連ファイルが残っています"):
        migrations.create_database(tmp_path / "common.db")

    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    ("sidecar", "expected"), [("-wal", "通常の単独ファイル"), ("-journal", "未処理")]
)
def test_startup_inspection_rejects_unreadable_or_pending_sidecars(
    tmp_path: Path, sidecar: str, expected: str
) -> None:
    path = tmp_path / "common.db"
    migrations.create_database(path)
    original = path.read_bytes()
    extra_path = Path(f"{path}{sidecar}")
    if sidecar == "-wal":
        extra_path.mkdir()
    else:
        extra_path.write_bytes(b"pending rollback")

    with pytest.raises(OSError, match=expected), migrations.inspect_database_readonly(path):
        pytest.fail("安全に読み取れない DB が検査に使われました")

    assert path.read_bytes() == original
    assert set(tmp_path.iterdir()) == {path, extra_path}


def test_startup_inspection_does_not_create_disappeared_database(tmp_path: Path) -> None:
    path = tmp_path / "disappeared.db"
    with pytest.raises(FileNotFoundError), migrations.inspect_database_readonly(path):
        pytest.fail("消失した DB を再作成しました")
    assert not list(tmp_path.iterdir())


def test_startup_inspection_detects_sidecar_change_during_read(tmp_path: Path) -> None:
    path = tmp_path / "common.db"
    migrations.create_database(path)
    original = path.read_bytes()
    journal = Path(f"{path}-journal")
    with (
        pytest.raises(OSError, match="検査中に DB または関連ファイルが変更"),
        migrations.inspect_database_readonly(path) as conn,
    ):
        assert conn.execute("PRAGMA user_version").fetchone() == (2,)
        journal.write_bytes(b"created by another process")

    assert path.read_bytes() == original
    assert set(tmp_path.iterdir()) == {path, journal}


def test_new_database_initializes_and_reopens_without_changing_records(tmp_path: Path) -> None:
    path = tmp_path / "common.db"
    staff_id = str(uuid4())
    source_id = str(uuid4())
    conn = migrations.open_database(path)
    assert conn.execute("PRAGMA journal_mode").fetchone() == ("wal",)
    assert conn.execute("PRAGMA foreign_keys").fetchone() == (1,)
    assert conn.execute("PRAGMA busy_timeout").fetchone() == (5000,)
    assert conn.execute("PRAGMA user_version").fetchone() == (2,)
    assert conn.execute("SELECT timezone FROM common_settings").fetchone() == ("Asia/Tokyo",)
    conn.execute(
        "INSERT INTO staff VALUES (?, ?, ?, ?)", (staff_id, "担当者", 0, "Test@Example.com")
    )
    conn.execute(
        "INSERT INTO staff_legacy_id_map VALUES (?, ?, ?, ?)",
        ("meter-reading", source_id, 42, staff_id),
    )
    conn.close()
    conn = migrations.open_database(path)
    try:
        assert conn.execute("SELECT * FROM staff").fetchall() == [
            (staff_id, "担当者", 0, "Test@Example.com")
        ]
        assert conn.execute("SELECT * FROM staff_legacy_id_map").fetchall() == [
            ("meter-reading", source_id, 42, staff_id)
        ]
    finally:
        conn.close()


def test_readonly_connection_validates_and_rejects_writes(tmp_path: Path) -> None:
    path = tmp_path / "common.db"
    with pytest.raises(FileNotFoundError):
        migrations.open_database_readonly(path)
    migrations.open_database(path).close()
    conn = migrations.open_database_readonly(path)
    try:
        assert conn.execute("PRAGMA query_only").fetchone() == (1,)
        assert conn.execute("PRAGMA foreign_keys").fetchone() == (1,)
        assert conn.execute("SELECT timezone FROM common_settings").fetchone() == ("Asia/Tokyo",)
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            conn.execute("UPDATE common_settings SET timezone = 'UTC'")
    finally:
        conn.close()
    writer = migrations.open_database(path)
    writer.execute("DROP TABLE staff_legacy_id_map")
    writer.close()
    with pytest.raises(migrations.CommonSchemaError, match="一致しません"):
        migrations.open_database_readonly(path)


def test_schema_enforces_staff_identifiers_names_and_references(tmp_path: Path) -> None:
    conn = migrations.open_database(tmp_path / "common.db")
    try:
        staff_id = str(uuid4())
        conn.execute("INSERT INTO staff VALUES (?, '担当者', 1, '')", (staff_id,))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO staff VALUES (?, '担当者', 1, '')", (str(uuid4()),))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO staff VALUES ('invalid', '別人', 1, '')")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO staff VALUES (?, '別人', 2, '')", (str(uuid4()),))
        conn.execute("INSERT INTO staff VALUES (?, '別人', 1, 'same@example.com')", (str(uuid4()),))
        conn.execute(
            "UPDATE staff SET sender_address = 'same@example.com' WHERE staff_id = ?", (staff_id,)
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO staff_legacy_id_map VALUES (?, ?, ?, ?)",
                ("meter-reading", "bad-uuid", 1, staff_id),
            )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO staff_legacy_id_map VALUES (?, ?, ?, ?)",
                ("meter-reading", str(uuid4()), 1, str(uuid4())),
            )
        values = ("meter-reading", str(uuid4()), 1, staff_id)
        conn.execute("INSERT INTO staff_legacy_id_map VALUES (?, ?, ?, ?)", values)
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO staff_legacy_id_map VALUES (?, ?, ?, ?)", values)
    finally:
        conn.close()


def test_schema_enforces_client_identifiers_names_and_uniqueness(tmp_path: Path) -> None:
    conn = migrations.open_database(tmp_path / "common.db")
    try:
        client_id = str(uuid4())
        conn.execute(
            "INSERT INTO clients VALUES (?, 'クライアント', 0, 0)",
            (client_id,),
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO clients VALUES (?, 'クライアント', 1, 1)",
                (str(uuid4()),),
            )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO clients VALUES ('invalid', '別名', 1, 1)")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO clients VALUES (?, ' クライアント ', 1, 1)", (str(uuid4()),))
    finally:
        conn.close()


@pytest.mark.parametrize("version", [3, 100])
def test_unsupported_version_is_rejected_without_changing_schema(
    tmp_path: Path, version: int
) -> None:
    path = tmp_path / "common.db"
    conn = sqlite3.connect(path, autocommit=True)
    conn.execute(f"PRAGMA user_version = {version}")
    conn.close()
    with pytest.raises(migrations.CommonSchemaError, match="未対応"):
        migrations.open_database(path)
    conn = sqlite3.connect(path, autocommit=True)
    try:
        assert conn.execute("PRAGMA user_version").fetchone() == (version,)
        assert conn.execute("SELECT name FROM sqlite_master").fetchall() == []
    finally:
        conn.close()


def test_unversioned_nonempty_database_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "common.db"
    conn = sqlite3.connect(path, autocommit=True)
    conn.execute("CREATE TABLE unrelated (id INTEGER)")
    conn.close()
    with pytest.raises(migrations.CommonSchemaError, match="既存のスキーマ"):
        migrations.open_database(path)
    conn = sqlite3.connect(path, autocommit=True)
    try:
        assert conn.execute("PRAGMA user_version").fetchone() == (0,)
        assert conn.execute("SELECT name FROM sqlite_master").fetchall() == [("unrelated",)]
    finally:
        conn.close()


def test_schema_mismatch_and_broken_foreign_keys_are_rejected(tmp_path: Path) -> None:
    path = tmp_path / "common.db"
    conn = migrations.open_database(path)
    conn.execute("CREATE TABLE unexpected (id INTEGER)")
    with pytest.raises(migrations.CommonSchemaError, match="一致しません"):
        migrations.validate_schema(conn)
    conn.execute("DROP TABLE unexpected")
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute(
        "INSERT INTO staff_legacy_id_map VALUES (?, ?, ?, ?)",
        ("meter-reading", str(uuid4()), 1, str(uuid4())),
    )
    with pytest.raises(migrations.CommonSchemaError, match="担当者参照"):
        migrations.validate_schema(conn)
    conn.close()


def test_missing_settings_and_failed_check_are_rejected(tmp_path: Path) -> None:
    conn = migrations.open_database(tmp_path / "common.db")
    try:
        conn.execute("DELETE FROM common_settings")
        with pytest.raises(migrations.CommonSchemaError, match="タイムゾーン"):
            migrations.validate_schema(conn)
        conn.execute("INSERT INTO common_settings VALUES (1, 'Asia/Tokyo')")
        conn.execute("PRAGMA ignore_check_constraints = ON")
        conn.execute("INSERT INTO staff VALUES (?, '担当者', 3, '')", (str(uuid4()),))
        conn.execute("PRAGMA ignore_check_constraints = OFF")
        with pytest.raises(migrations.CommonSchemaError, match="整合性検査"):
            migrations.validate_schema(conn)
    finally:
        conn.close()


def test_initialization_rejects_an_existing_transaction(tmp_path: Path) -> None:
    conn = sqlite3.connect(tmp_path / "common.db", autocommit=True)
    try:
        conn.execute("BEGIN")
        with pytest.raises(migrations.CommonSchemaError, match="トランザクション外"):
            migrations.initialize_schema(conn)
        conn.execute("ROLLBACK")
    finally:
        conn.close()


@pytest.mark.parametrize("timezone", ["Invalid/Zone", "../bad"])
def test_invalid_timezone_is_rejected(tmp_path: Path, timezone: str) -> None:
    conn = migrations.open_database(tmp_path / "common.db")
    try:
        conn.execute("UPDATE common_settings SET timezone = ?", (timezone,))
        with pytest.raises(migrations.CommonSchemaError, match="タイムゾーン"):
            migrations.validate_schema(conn)
    finally:
        conn.close()


@pytest.mark.parametrize("address", ["not-an-address", " valid@example.com "])
def test_invalid_stored_sender_address_is_rejected(tmp_path: Path, address: str) -> None:
    conn = migrations.open_database(tmp_path / "common.db")
    try:
        conn.execute("INSERT INTO staff VALUES (?, '担当者', 1, ?)", (str(uuid4()), address))
        with pytest.raises(migrations.CommonSchemaError, match="差出人"):
            migrations.validate_schema(conn)
    finally:
        conn.close()


def test_invalid_stored_name_is_rejected(tmp_path: Path) -> None:
    conn = migrations.open_database(tmp_path / "common.db")
    try:
        conn.execute("INSERT INTO staff VALUES (?, ?, 1, '')", (str(uuid4()), " 担当者 "))
        with pytest.raises(migrations.CommonSchemaError, match="担当者名"):
            migrations.validate_schema(conn)
    finally:
        conn.close()


def test_initialization_rolls_back_if_validation_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn = sqlite3.connect(tmp_path / "common.db", autocommit=True)

    def fail(_conn: sqlite3.Connection) -> None:
        raise migrations.CommonSchemaError("検査失敗")

    monkeypatch.setattr(migrations, "validate_schema", fail)
    with pytest.raises(migrations.CommonSchemaError, match="検査失敗"):
        migrations.initialize_schema(conn)
    assert conn.execute("PRAGMA user_version").fetchone() == (0,)
    assert conn.execute("SELECT name FROM sqlite_master").fetchall() == []
    conn.close()


def test_v1_migration_preserves_data_and_matches_new_v2_schema(tmp_path: Path) -> None:
    migrated_path = tmp_path / "migrated.db"
    new_path = tmp_path / "new.db"
    _create_v1_database(migrated_path)
    with closing(sqlite3.connect(migrated_path, autocommit=True)) as conn:
        staff_id = str(uuid4())
        conn.execute("INSERT INTO staff VALUES (?, '担当者', 1, '')", (staff_id,))
        conn.execute(
            "INSERT INTO staff_legacy_id_map VALUES (?, ?, ?, ?)",
            ("meter-reading", str(uuid4()), 12, staff_id),
        )
        conn.execute("UPDATE common_settings SET timezone = 'UTC'")

    conn = sqlite3.connect(migrated_path, autocommit=True)
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        migrations.migrate_schema(conn)
        assert conn.execute("PRAGMA user_version").fetchone() == (2,)
        assert conn.execute("SELECT timezone FROM common_settings").fetchone() == ("UTC",)
        assert conn.execute("SELECT display_name FROM staff").fetchone() == ("担当者",)
        assert conn.execute("SELECT legacy_staff_id FROM staff_legacy_id_map").fetchone() == (12,)
        assert conn.execute("SELECT count(*) FROM clients").fetchone() == (0,)
        migrated_schema = migrations._schema_objects(conn)
    finally:
        conn.close()

    with closing(migrations.open_database(new_path)) as new_database:
        assert new_database.execute("PRAGMA user_version").fetchone() == (2,)
        assert migrations._schema_objects(new_database) == migrated_schema


def test_v1_migration_rolls_back_schema_and_version_on_validation_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "common-v1.db"
    _create_v1_database(path)
    conn = sqlite3.connect(path, autocommit=True)
    before_schema = migrations._schema_objects(conn)
    validate = migrations.validate_schema_version

    def fail_v2(connection: sqlite3.Connection, version: int) -> None:
        if version == 2:
            raise migrations.CommonSchemaError("v2 検査失敗")
        validate(connection, version)

    monkeypatch.setattr(migrations, "validate_schema_version", fail_v2)
    try:
        with pytest.raises(migrations.CommonSchemaError, match="v2 検査失敗"):
            migrations.migrate_schema(conn)
        assert conn.execute("PRAGMA user_version").fetchone() == (1,)
        assert migrations._schema_objects(conn) == before_schema
    finally:
        conn.close()


def test_v1_inspection_does_not_run_v2_schema_queries(tmp_path: Path) -> None:
    path = tmp_path / "common-v1.db"
    _create_v1_database(path)
    with closing(sqlite3.connect(path, autocommit=True)) as conn:
        migrations.validate_schema_version(conn, 1)
        with pytest.raises(migrations.CommonSchemaError, match="版が一致しません"):
            migrations.validate_schema_version(conn, 2)
        assert (
            conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'clients'"
            ).fetchone()
            is None
        )


def test_v1_backup_is_unchanged_and_restore_migrates_only_its_candidate(tmp_path: Path) -> None:
    path = tmp_path / "common-v1.db"
    _create_v1_database(path)
    before = path.read_bytes()
    common = common_backup_database(path)
    archive_path = tmp_path / "v1-backup.zip"
    manifest = create_backup_bundle(
        archive_path,
        {COMMON_DATABASE_ID: common},
        kind="automatic",
        app_version="0.3.0",
        now=lambda: datetime(2026, 12, 1, tzinfo=UTC),
    )
    assert manifest.database(COMMON_DATABASE_ID).schema_version == 1  # type: ignore[union-attr]
    assert path.read_bytes() == before

    with prepare_restore_bundle(
        archive_path,
        {COMMON_DATABASE_ID: common},
        tmp_path,
        business_date_dependencies={},
        safety_margin_bytes=0,
        safety_margin_ratio=0,
    ) as prepared:
        assert prepared.preview.databases[0].source_schema_version == 1
        assert prepared.preview.databases[0].candidate_schema_version == 2
        with closing(sqlite3.connect(prepared.candidate_paths[COMMON_DATABASE_ID])) as candidate:
            assert candidate.execute("PRAGMA user_version").fetchone() == (2,)
            assert candidate.execute("SELECT count(*) FROM clients").fetchone() == (0,)

    assert path.read_bytes() == before


def test_recovery_validator_accepts_v1_but_set_validation_requires_v2(tmp_path: Path) -> None:
    paths = AppPaths.from_root(tmp_path)
    paths.common_db_path.parent.mkdir(parents=True)
    _create_v1_database(paths.common_db_path)
    recovery_databases = register_recovery_databases(paths, {})

    recovery_databases[COMMON_DATABASE_ID].validate(paths.common_db_path)
    with pytest.raises(migrations.CommonSchemaError, match="版が一致しません"):
        validate_recovery_databases(recovery_databases)


def test_recovery_restores_v1_without_current_schema_validation(tmp_path: Path) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    paths.common_db_path.parent.mkdir(parents=True)
    _create_v1_database(paths.common_db_path)
    recovery_databases = register_recovery_databases(paths, {})
    pending_path = paths.recovery_pending_path
    safety_root = paths.safety_backup_root

    def copy_database(source: sqlite3.Connection, destination: Path) -> None:
        with closing(sqlite3.connect(destination, autocommit=True)) as output:
            source.backup(output)

    prepare_operation(
        pending_path,
        safety_root,
        recovery_databases,
        ("common",),
        operation_id="a" * 32,
        operation_kind="restore_bundle",
        copy_database=copy_database,
        create_and_verify_backup=lambda _snapshots: None,
    )
    mark_operation_applying(pending_path, safety_root, recovery_databases)
    with closing(sqlite3.connect(paths.common_db_path, autocommit=True)) as conn:
        migrations.migrate_schema(conn)

    assert recover_pending(
        pending_path,
        safety_root,
        recovery_databases,
        validate_set=lambda: recovery_databases["common"].validate(paths.common_db_path),
    )
    with closing(sqlite3.connect(paths.common_db_path)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone() == (1,)
        assert (
            conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'clients'"
            ).fetchone()
            is None
        )
    assert not pending_path.exists()


def test_common_v1_migration_preserves_all_databases_in_verified_automatic_bundle(
    tmp_path: Path,
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    _create_v1_database(paths.common_db_path)
    example_path = paths.data_dir / "example" / "example.db"
    _create_example_database(example_path)
    example_backup = _example_database(example_path)
    recovery_databases = register_recovery_databases(
        paths,
        {"example": RegisteredDatabase(example_path, example_backup.validate_candidate)},
    )
    backup_databases = register_backup_databases(paths, {"example": example_backup})

    assert migrate_common_database_v1(
        paths,
        recovery_databases,
        backup_databases,
        app_version="0.3.0",
        validate_set=lambda: validate_recovery_databases(recovery_databases),
        validate_rollback_set=lambda: validate_common_migration_rollback(
            paths, recovery_databases, backup_databases
        ),
    )

    with closing(sqlite3.connect(paths.common_db_path)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone() == (2,)
    assert _example_database(example_path).read_schema_version(example_path) == 1
    bundles = list(paths.backup_root.glob("automatic-*.zip"))
    assert len(bundles) == 1
    manifest = inspect_bundle_archive(bundles[0])
    assert {item.database_id for item in manifest.databases} == {"common", "example"}
    assert manifest.database("common").schema_version == 1  # type: ignore[union-attr]
    assert manifest.database("example").schema_version == 1  # type: ignore[union-attr]
    assert not paths.recovery_pending_path.exists()


def test_common_v1_migration_stops_before_change_if_registered_database_is_unreadable(
    tmp_path: Path,
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    _create_v1_database(paths.common_db_path)
    common_before = paths.common_db_path.read_bytes()
    example_path = paths.data_dir / "example" / "example.db"
    example_path.parent.mkdir(parents=True)
    example_path.write_bytes(b"not a database")
    example_backup = _example_database(example_path)
    recovery_databases = register_recovery_databases(
        paths,
        {"example": RegisteredDatabase(example_path, example_backup.validate_candidate)},
    )
    backup_databases = register_backup_databases(paths, {"example": example_backup})

    with pytest.raises(StartupDatabaseError, match="移行前の DB 状態へ戻しました"):
        migrate_common_database_v1(
            paths,
            recovery_databases,
            backup_databases,
            app_version="0.3.0",
            validate_set=lambda: validate_recovery_databases(recovery_databases),
            validate_rollback_set=lambda: validate_common_migration_rollback(
                paths, recovery_databases, backup_databases
            ),
        )

    assert paths.common_db_path.read_bytes() == common_before
    assert example_path.read_bytes() == b"not a database"
    assert not paths.recovery_pending_path.exists()


_COMMON_MIGRATION_CHILD = r"""
import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from building_manager_mini.core.application_contracts import BackupDatabase
from building_manager_mini import startup
from building_manager_mini.db import backup_bundle, backup_bundle_recovery
from building_manager_mini.paths import AppPaths
from building_manager_mini.startup import (
    migrate_common_database_v1,
    recover_pending_at_startup,
    register_backup_databases,
    register_recovery_databases,
    validate_common_migration_rollback,
    validate_recovery_databases,
)
from building_manager_mini.db.recovery import RegisteredDatabase

paths = AppPaths.from_root(Path(os.environ["BM_DATA_DIR"]))
kill_point = os.environ.get("BM_KILL_POINT", "")
example_path = paths.data_dir / "example" / "example.db"

def validate_example(path):
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as conn:
        if conn.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise ValueError("例示 DB が不正です")
        conn.execute("SELECT value FROM item").fetchall()

def read_version(path):
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as conn:
        return int(conn.execute("PRAGMA user_version").fetchone()[0])

example_backup = BackupDatabase(
    path=example_path,
    read_schema_version=read_version,
    migrate_candidate=lambda _path: None,
    validate_candidate=validate_example,
    validate_against_common=lambda _candidate, _common: None,
)
recovery_databases = register_recovery_databases(
    paths, {"example": RegisteredDatabase(example_path, validate_example)}
)
backup_databases = register_backup_databases(paths, {"example": example_backup})

def validate_set():
    validate_recovery_databases(recovery_databases)

def validate_rollback():
    validate_common_migration_rollback(paths, recovery_databases, backup_databases)

if not kill_point:
    recover_pending_at_startup(
        paths,
        recovery_databases,
        validate_common_migration=validate_rollback,
    )

if kill_point == "before_backup_finalize":
    original_replace = backup_bundle.os.replace
    def replace_before_backup_finalize(source, destination):
        destination = Path(destination)
        if destination.parent == paths.backup_root and destination.name.startswith("automatic-"):
            os._exit(77)
        return original_replace(source, destination)
    backup_bundle.os.replace = replace_before_backup_finalize

if kill_point == "after_pending":
    original_mark = startup.mark_operation_applying
    def mark_then_kill(*args, **kwargs):
        result = original_mark(*args, **kwargs)
        os._exit(77)
    startup.mark_operation_applying = mark_then_kill

if kill_point == "after_commit":
    original_migrate = startup.migrate_schema
    def migrate_then_kill(connection):
        original_migrate(connection)
        os._exit(77)
    startup.migrate_schema = migrate_then_kill

migrate_common_database_v1(
    paths,
    recovery_databases,
    backup_databases,
    app_version="0.3.0",
    validate_set=validate_set,
    validate_rollback_set=validate_rollback,
)
"""


@pytest.mark.parametrize(
    ("kill_point", "pending_exists", "version_before_restart"),
    [
        ("before_backup_finalize", False, 1),
        ("after_pending", True, 1),
        ("after_commit", True, 2),
    ],
)
def test_interrupted_common_migration_recovers_and_retries(
    tmp_path: Path,
    kill_point: str,
    pending_exists: bool,
    version_before_restart: int,
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    _create_v1_database(paths.common_db_path)
    example_path = paths.data_dir / "example" / "example.db"
    _create_example_database(example_path)
    environment = os.environ.copy()
    source_root = Path(__file__).resolve().parents[2] / "src"
    environment["PYTHONPATH"] = os.pathsep.join(
        (str(source_root), environment.get("PYTHONPATH", ""))
    )
    environment["BM_DATA_DIR"] = str(paths.data_dir)
    environment["BM_KILL_POINT"] = kill_point

    interrupted = subprocess.run(
        [sys.executable, "-c", _COMMON_MIGRATION_CHILD],
        capture_output=True,
        text=True,
        env=environment,
        check=False,
    )
    assert interrupted.returncode == 77, interrupted.stderr
    assert paths.recovery_pending_path.exists() is pending_exists
    with closing(sqlite3.connect(paths.common_db_path)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone() == (version_before_restart,)

    environment["BM_KILL_POINT"] = ""
    restarted = subprocess.run(
        [sys.executable, "-c", _COMMON_MIGRATION_CHILD],
        capture_output=True,
        text=True,
        env=environment,
        check=False,
    )
    assert restarted.returncode == 0, restarted.stderr
    assert not paths.recovery_pending_path.exists()
    with closing(sqlite3.connect(paths.common_db_path)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone() == (2,)
    assert _example_database(example_path).read_schema_version(example_path) == 1
