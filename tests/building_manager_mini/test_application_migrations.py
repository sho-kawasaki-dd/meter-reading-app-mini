from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from building_manager_mini.core.application_contracts import (
    ApplicationDatabaseMigration,
    BackupDatabase,
    RegisteredDatabase,
)
from building_manager_mini.core.backup_bundle import inspect_bundle_archive
from building_manager_mini.db import migrations as common_migrations
from building_manager_mini.db.migrations import create_database as create_common_database
from building_manager_mini.db.recovery import RecoveryRecord, pending_operation_kind
from building_manager_mini.paths import AppPaths
from building_manager_mini.startup import (
    StartupDatabaseError,
    StartupDatabaseState,
    inspect_startup_databases,
    migrate_common_database_v1,
    migrate_registered_application_database,
    register_backup_databases,
    register_recovery_databases,
    validate_application_migration_rollback,
    validate_common_migration_rollback,
    validate_registered_database_state,
)


def _create_common_v1(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, autocommit=True)) as connection:
        for statement in common_migrations._statements(common_migrations._schema_ddl(1)):
            connection.execute(statement)
        connection.execute(
            "INSERT INTO common_settings (singleton, timezone) VALUES (1, 'Asia/Tokyo')"
        )
        connection.execute("PRAGMA user_version = 1")


def _create_work_log(path: Path, version: int = 1) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, autocommit=True)) as connection:
        connection.execute(
            "CREATE TABLE journal_entries (id INTEGER PRIMARY KEY, business_date TEXT NOT NULL)"
        )
        if version == 2:
            connection.execute(
                "ALTER TABLE journal_entries ADD COLUMN source TEXT NOT NULL DEFAULT ''"
            )
        connection.execute("INSERT INTO journal_entries (business_date) VALUES ('2026-12-01')")
        connection.execute(f"PRAGMA user_version = {version}")


def _read_work_log_version(path: Path) -> int:
    with closing(
        sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, autocommit=True)
    ) as connection:
        row = connection.execute("PRAGMA user_version").fetchone()
    assert row is not None
    return int(row[0])


def _validate_work_log_version(path: Path, version: int) -> None:
    with closing(
        sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, autocommit=True)
    ) as connection:
        if connection.execute("PRAGMA user_version").fetchone() != (version,):
            raise ValueError(f"業務日誌 DB の版が不正です: {version}")
        if connection.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise ValueError("業務日誌 DB の整合性が不正です。")
        columns = {str(row[1]) for row in connection.execute("PRAGMA table_info(journal_entries)")}
        expected = {"id", "business_date"}
        if version == 2:
            expected.add("source")
        if columns != expected:
            raise ValueError("業務日誌 DB のスキーマが版の定義と一致しません。")


def _migrate_work_log(path: Path) -> None:
    with closing(sqlite3.connect(path, autocommit=True)) as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            if connection.execute("PRAGMA user_version").fetchone() != (1,):
                raise ValueError("業務日誌 DB の移行元版が一致しません。")
            connection.execute(
                "ALTER TABLE journal_entries ADD COLUMN source TEXT NOT NULL DEFAULT ''"
            )
            connection.execute("PRAGMA user_version = 2")
            connection.execute("COMMIT")
        except BaseException:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise


def _validate_work_log_common(path: Path, common_path: Path, version: int) -> None:
    _validate_work_log_version(path, version)
    with closing(
        sqlite3.connect(f"{common_path.resolve().as_uri()}?mode=ro", uri=True, autocommit=True)
    ) as connection:
        common_version = connection.execute("PRAGMA user_version").fetchone()
    if common_version not in {(1,), (2,)}:
        raise ValueError("共通 DB の版が未対応です。")


def _migration() -> ApplicationDatabaseMigration:
    return ApplicationDatabaseMigration(
        current_version=2,
        supported_legacy_versions=frozenset({1}),
        read_schema_version=_read_work_log_version,
        validate_schema_version=_validate_work_log_version,
        validate_against_common=_validate_work_log_common,
        migrate=_migrate_work_log,
    )


def _backup_database(path: Path) -> BackupDatabase:
    def migrate_candidate(candidate: Path) -> None:
        version = _read_work_log_version(candidate)
        if version == 1:
            _migrate_work_log(candidate)
        elif version != 2:
            raise ValueError(f"未対応の業務日誌 DB です: {version}")

    return BackupDatabase(
        path=path,
        read_schema_version=_read_work_log_version,
        migrate_candidate=migrate_candidate,
        validate_candidate=lambda candidate: _validate_work_log_version(
            candidate, _read_work_log_version(candidate)
        ),
        validate_against_common=lambda candidate, common: _validate_work_log_common(
            candidate, common, _read_work_log_version(candidate)
        ),
    )


def _registries(paths: AppPaths):
    migration = _migration()
    recovery_databases = register_recovery_databases(
        paths,
        {
            "work-log": RegisteredDatabase(
                paths.work_log_db_path,
                lambda candidate: _validate_work_log_version(candidate, 2),
            )
        },
        {"work-log": migration},
    )
    backup_databases = register_backup_databases(
        paths, {"work-log": _backup_database(paths.work_log_db_path)}
    )
    return migration, recovery_databases, backup_databases


def _validate_set(paths: AppPaths, recovery_databases, backup_databases, migration) -> None:
    validate_registered_database_state(
        paths,
        (),
        recovery_databases,
        backup_databases,
        {"work-log": migration},
    )


def test_application_database_migration_preserves_pre_migration_bundle(
    tmp_path: Path,
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    create_common_database(paths.common_db_path)
    _create_work_log(paths.work_log_db_path)
    migration, recovery_databases, backup_databases = _registries(paths)

    assert (
        validate_registered_database_state(
            paths, (), recovery_databases, backup_databases, {"work-log": migration}
        )
        == StartupDatabaseState.APPLICATION_MIGRATION_REQUIRED
    )
    assert migrate_registered_application_database(
        paths,
        "work-log",
        migration,
        recovery_databases,
        backup_databases,
        app_version="0.3.0",
        validate_set=lambda: _validate_set(paths, recovery_databases, backup_databases, migration),
        validate_rollback_set=lambda: validate_application_migration_rollback(
            paths, recovery_databases, backup_databases, {"work-log": migration}
        ),
    )

    assert _read_work_log_version(paths.work_log_db_path) == 2
    assert (
        validate_registered_database_state(
            paths, (), recovery_databases, backup_databases, {"work-log": migration}
        )
        == StartupDatabaseState.READY
    )
    assert not paths.recovery_pending_path.exists()
    automatic_bundles = list(paths.backup_root.glob("automatic-*.zip"))
    assert len(automatic_bundles) == 1
    manifest = inspect_bundle_archive(automatic_bundles[0])
    assert {item.database_id: item.schema_version for item in manifest.databases} == {
        "common": 2,
        "work-log": 1,
    }


def test_common_database_migrates_before_registered_application_database(
    tmp_path: Path,
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    _create_common_v1(paths.common_db_path)
    _create_work_log(paths.work_log_db_path)
    migration, recovery_databases, backup_databases = _registries(paths)
    migrations = {"work-log": migration}

    assert (
        inspect_startup_databases(
            paths,
            None,
            meter_requires_migration=lambda _path: False,
            application_databases=recovery_databases,
            application_migrations=migrations,
        )
        == StartupDatabaseState.COMMON_MIGRATION_REQUIRED
    )
    assert migrate_common_database_v1(
        paths,
        recovery_databases,
        backup_databases,
        app_version="0.3.0",
        validate_set=lambda: _validate_set(paths, recovery_databases, backup_databases, migration),
        validate_rollback_set=lambda: validate_common_migration_rollback(
            paths, recovery_databases, backup_databases, migrations
        ),
        application_migrations=migrations,
    )
    assert (
        validate_registered_database_state(
            paths, (), recovery_databases, backup_databases, migrations
        )
        == StartupDatabaseState.APPLICATION_MIGRATION_REQUIRED
    )
    assert _read_work_log_version(paths.work_log_db_path) == 1
    assert (
        inspect_startup_databases(
            paths,
            None,
            meter_requires_migration=lambda _path: False,
            application_databases=recovery_databases,
            application_migrations=migrations,
        )
        == StartupDatabaseState.APPLICATION_MIGRATION_REQUIRED
    )

    migrate_registered_application_database(
        paths,
        "work-log",
        migration,
        recovery_databases,
        backup_databases,
        app_version="0.3.0",
        validate_set=lambda: _validate_set(paths, recovery_databases, backup_databases, migration),
        validate_rollback_set=lambda: validate_application_migration_rollback(
            paths, recovery_databases, backup_databases, migrations
        ),
    )
    assert _read_work_log_version(paths.work_log_db_path) == 2
    assert (
        validate_registered_database_state(
            paths, (), recovery_databases, backup_databases, migrations
        )
        == StartupDatabaseState.READY
    )


def test_unsupported_application_database_version_is_unchanged(tmp_path: Path) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    create_common_database(paths.common_db_path)
    _create_work_log(paths.work_log_db_path, version=3)
    original = paths.work_log_db_path.read_bytes()
    migration, recovery_databases, backup_databases = _registries(paths)

    with pytest.raises(StartupDatabaseError, match="未対応"):
        validate_registered_database_state(
            paths, (), recovery_databases, backup_databases, {"work-log": migration}
        )
    with pytest.raises(StartupDatabaseError, match="未対応"):
        migrate_registered_application_database(
            paths,
            "work-log",
            migration,
            recovery_databases,
            backup_databases,
            app_version="0.3.0",
            validate_set=lambda: None,
            validate_rollback_set=lambda: None,
        )

    assert paths.work_log_db_path.read_bytes() == original
    assert not paths.recovery_pending_path.exists()


_APPLICATION_MIGRATION_CHILD = r"""
import os
import sqlite3
from contextlib import closing
from pathlib import Path

from building_manager_mini.core.application_contracts import (
    ApplicationDatabaseMigration, BackupDatabase, RegisteredDatabase
)
from building_manager_mini.db import backup_bundle, migrations
from building_manager_mini.paths import AppPaths
from building_manager_mini.startup import (
    migrate_registered_application_database, recover_pending_at_startup,
    register_backup_databases, register_recovery_databases,
    validate_application_migration_rollback, validate_registered_database_state,
)

paths = AppPaths.from_root(Path(os.environ["BM_DATA_DIR"]))
kill_point = os.environ.get("BM_KILL_POINT", "")
database_path = paths.work_log_db_path

def read_version(path):
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as conn:
        return int(conn.execute("PRAGMA user_version").fetchone()[0])

def validate_version(path, version):
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as conn:
        if conn.execute("PRAGMA user_version").fetchone() != (version,):
            raise ValueError("bad schema version")
        conn.execute("SELECT business_date FROM journal_entries").fetchall()
        columns = {row[1] for row in conn.execute("PRAGMA table_info(journal_entries)")}
        expected = {"id", "business_date"} | ({"source"} if version == 2 else set())
        if columns != expected:
            raise ValueError("bad columns")

def validate_common(path, common, version):
    validate_version(path, version)
    with closing(sqlite3.connect(f"{common.resolve().as_uri()}?mode=ro", uri=True)) as conn:
        if conn.execute("PRAGMA user_version").fetchone() != (2,):
            raise ValueError("common schema is not current")

def migrate(path):
    with closing(sqlite3.connect(path, autocommit=True)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("ALTER TABLE journal_entries ADD COLUMN source TEXT NOT NULL DEFAULT ''")
        conn.execute("PRAGMA user_version = 2")
        conn.execute("COMMIT")
    if kill_point == "after_commit" and path.resolve() == database_path.resolve():
        os._exit(77)

def migrate_candidate(path):
    if read_version(path) == 1:
        migrate(path)

def validate_candidate(path):
    validate_version(path, read_version(path))

migration = ApplicationDatabaseMigration(
    current_version=2, supported_legacy_versions=frozenset({1}),
    read_schema_version=read_version, validate_schema_version=validate_version,
    validate_against_common=validate_common, migrate=migrate,
)
app_backup = BackupDatabase(
    path=database_path, read_schema_version=read_version,
    migrate_candidate=migrate_candidate, validate_candidate=validate_candidate,
    validate_against_common=lambda path, common: validate_common(path, common, read_version(path)),
)
recovery = register_recovery_databases(
    paths, {"work-log": RegisteredDatabase(database_path, lambda path: validate_version(path, 2))},
    {"work-log": migration},
)
backups = register_backup_databases(paths, {"work-log": app_backup})

def validate_set():
    validate_registered_database_state(paths, (), recovery, backups, {"work-log": migration})

def validate_rollback():
    validate_application_migration_rollback(paths, recovery, backups, {"work-log": migration})

if not kill_point:
    recover_pending_at_startup(
        paths, recovery, validate_application_migration=validate_rollback
    )

if kill_point == "before_backup_finalize":
    original_replace = backup_bundle.os.replace
    def replace_before_finalize(source, destination):
        destination = Path(destination)
        if destination.parent == paths.backup_root and destination.name.startswith("automatic-"):
            os._exit(77)
        return original_replace(source, destination)
    backup_bundle.os.replace = replace_before_finalize

if kill_point == "after_pending":
    from building_manager_mini import startup
    original_mark = startup.mark_operation_applying
    def mark_then_kill(*args, **kwargs):
        result = original_mark(*args, **kwargs)
        os._exit(77)
    startup.mark_operation_applying = mark_then_kill

migrate_registered_application_database(
    paths, "work-log", migration, recovery, backups, app_version="0.3.0",
    validate_set=validate_set, validate_rollback_set=validate_rollback,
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
def test_interrupted_application_migration_recovers_and_retries(
    tmp_path: Path,
    kill_point: str,
    pending_exists: bool,
    version_before_restart: int,
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    create_common_database(paths.common_db_path)
    _create_work_log(paths.work_log_db_path)
    environment = os.environ.copy()
    source_root = Path(__file__).resolve().parents[2] / "src"
    environment["PYTHONPATH"] = os.pathsep.join(
        (str(source_root), environment.get("PYTHONPATH", ""))
    )
    environment["BM_DATA_DIR"] = str(paths.data_dir)
    environment["BM_KILL_POINT"] = kill_point

    interrupted = subprocess.run(
        [sys.executable, "-c", _APPLICATION_MIGRATION_CHILD],
        capture_output=True,
        text=True,
        env=environment,
        check=False,
    )
    assert interrupted.returncode == 77, interrupted.stderr
    assert paths.recovery_pending_path.exists() is pending_exists
    assert _read_work_log_version(paths.work_log_db_path) == version_before_restart
    if pending_exists:
        assert pending_operation_kind(paths.recovery_pending_path) == "application_migration"
        record = RecoveryRecord.model_validate_json(
            paths.recovery_pending_path.read_text(encoding="utf-8")
        )
        assert record.format_version == 1
        assert {target.database_id: target.modified for target in record.targets} == {
            "common": False,
            "work-log": True,
        }

    environment["BM_KILL_POINT"] = ""
    restarted = subprocess.run(
        [sys.executable, "-c", _APPLICATION_MIGRATION_CHILD],
        capture_output=True,
        text=True,
        env=environment,
        check=False,
    )
    assert restarted.returncode == 0, restarted.stderr
    assert not paths.recovery_pending_path.exists()
    assert _read_work_log_version(paths.work_log_db_path) == 2


@pytest.mark.parametrize(
    "externally_migrated_versions",
    [
        frozenset({2}),
        frozenset({3}),
        frozenset({0}),
        frozenset({-1}),
        frozenset({1.0}),
        {1},
    ],
)
def test_externally_migrated_versions_must_be_distinct_older_versions(
    externally_migrated_versions: object,
) -> None:
    with pytest.raises(ValueError, match="独自移行対象版"):
        ApplicationDatabaseMigration(
            current_version=3,
            supported_legacy_versions=frozenset({2}),
            read_schema_version=_read_work_log_version,
            validate_schema_version=_validate_work_log_version,
            validate_against_common=_validate_work_log_common,
            migrate=_migrate_work_log,
            externally_migrated_versions=externally_migrated_versions,  # type: ignore[arg-type]
        )


def test_application_migration_defaults_to_no_externally_migrated_versions() -> None:
    assert _migration().externally_migrated_versions == frozenset()


def _external_registries(paths: AppPaths):
    migration = ApplicationDatabaseMigration(
        current_version=3,
        supported_legacy_versions=frozenset({2}),
        externally_migrated_versions=frozenset({1}),
        read_schema_version=_read_work_log_version,
        validate_schema_version=_validate_work_log_version,
        validate_against_common=_validate_work_log_common,
        migrate=_migrate_work_log,
    )

    def validate(candidate: Path) -> None:
        _validate_work_log_version(candidate, _read_work_log_version(candidate))

    recovery_databases = register_recovery_databases(
        paths,
        {"work-log": RegisteredDatabase(paths.work_log_db_path, validate)},
        {"work-log": migration},
    )
    backup_databases = register_backup_databases(
        paths, {"work-log": _backup_database(paths.work_log_db_path)}
    )
    return migration, recovery_databases, backup_databases


def test_externally_migrated_version_is_left_to_the_application(tmp_path: Path) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    create_common_database(paths.common_db_path)
    _create_work_log(paths.work_log_db_path, version=1)
    original = paths.work_log_db_path.read_bytes()
    migration, recovery_databases, backup_databases = _external_registries(paths)
    migrations = {"work-log": migration}

    assert (
        inspect_startup_databases(
            paths,
            None,
            meter_requires_migration=lambda _path: False,
            application_databases=recovery_databases,
            application_migrations=migrations,
        )
        == StartupDatabaseState.COMMON_ONLY
    )
    assert (
        validate_registered_database_state(
            paths, (), recovery_databases, backup_databases, migrations
        )
        == StartupDatabaseState.READY
    )
    assert not migrate_registered_application_database(
        paths,
        "work-log",
        migration,
        recovery_databases,
        backup_databases,
        app_version="0.3.0",
        validate_set=lambda: pytest.fail("外部移行対象版は汎用移行しません"),
        validate_rollback_set=lambda: pytest.fail("外部移行対象版は汎用移行しません"),
    )
    validate_application_migration_rollback(paths, recovery_databases, backup_databases, migrations)

    assert paths.work_log_db_path.read_bytes() == original
    assert not paths.recovery_pending_path.exists()
    assert not list(paths.backup_root.glob("automatic-*.zip"))


def test_externally_migrated_version_passes_common_rollback_validation(tmp_path: Path) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    _create_common_v1(paths.common_db_path)
    _create_work_log(paths.work_log_db_path, version=1)
    migration, recovery_databases, backup_databases = _external_registries(paths)

    validate_common_migration_rollback(
        paths, recovery_databases, backup_databases, {"work-log": migration}
    )
    # 独自移行対象の版は、契約を登録しない場合と同じく共通 DB v1 とは共存できない
    with pytest.raises(StartupDatabaseError, match="同時に復元できない"):
        validate_registered_database_state(
            paths, (), recovery_databases, backup_databases, {"work-log": migration}
        )


def test_externally_migrated_version_is_not_a_generic_legacy_version(tmp_path: Path) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    create_common_database(paths.common_db_path)
    _create_work_log(paths.work_log_db_path, version=1)
    migration, recovery_databases, backup_databases = _external_registries(paths)

    # 独自移行対象に宣言しない場合は、従来どおり未対応版として拒否する。
    plain = ApplicationDatabaseMigration(
        current_version=3,
        supported_legacy_versions=frozenset({2}),
        read_schema_version=_read_work_log_version,
        validate_schema_version=_validate_work_log_version,
        validate_against_common=_validate_work_log_common,
        migrate=_migrate_work_log,
    )
    with pytest.raises(StartupDatabaseError, match="未対応"):
        inspect_startup_databases(
            paths,
            None,
            meter_requires_migration=lambda _path: False,
            application_databases=recovery_databases,
            application_migrations={"work-log": plain},
        )
    assert migration.externally_migrated_versions == frozenset({1})
