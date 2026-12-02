from __future__ import annotations

import os
import sqlite3
import zipfile
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import pytest

from building_manager_mini.core.application_contracts import BackupDatabase
from building_manager_mini.core.backup_bundle import (
    MANIFEST_NAME,
    BackupBundleError,
    inspect_bundle_archive,
)
from building_manager_mini.core.backup_restore_service import BundleRestoreFailure
from building_manager_mini.core.legacy_restore import validate_legacy_restore_startup_state
from building_manager_mini.core.recovery import PendingRecoveryError
from building_manager_mini.db.backup_bundle import create_backup_bundle
from building_manager_mini.db.backup_bundle_recovery import (
    BundleRestoreResult,
    apply_prepared_bundle_restore,
    apply_prepared_legacy_restore,
    create_verified_automatic_backup,
)
from building_manager_mini.db.backup_bundle_restore import prepare_restore_bundle
from building_manager_mini.db.migrations import (
    create_database,
    inspect_database_readonly,
    open_database,
    validate_schema,
)
from building_manager_mini.db.recovery import RegisteredDatabase
from building_manager_mini.paths import AppPaths, ensure_dirs
from building_manager_mini.startup import (
    StartupDatabaseState,
    inspect_startup_databases,
    register_backup_databases,
)
from meter_reading_mini.runtime import should_skip_automatic_bundle_backup
from work_log_mini.db.connection import connect as connect_work_log
from work_log_mini.db.connection import transaction as work_log_transaction
from work_log_mini.db.migrations import create_database as create_work_log_database
from work_log_mini.runtime import (
    work_log_backup_databases,
    work_log_recovery_databases,
)

NOW = datetime(2026, 12, 1, tzinfo=UTC)


def _create_meter_database(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, autocommit=True)) as connection:
        connection.execute("CREATE TABLE item (value TEXT NOT NULL)")
        connection.execute("INSERT INTO item VALUES (?)", (value,))
        connection.execute("PRAGMA user_version = 7")


def _read_meter_database(path: Path) -> str:
    with closing(sqlite3.connect(path)) as connection:
        row = connection.execute("SELECT value FROM item").fetchone()
    assert row is not None
    return str(row[0])


def _validate_meter_database(path: Path) -> None:
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as connection:
        if connection.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("検針 DB の整合性が不正です。")
        connection.execute("SELECT value FROM item").fetchall()
        if connection.execute("PRAGMA user_version").fetchone() != (7,):
            raise ValueError("検針 DB の版が不正です。")


def _meter_backup_database(path: Path) -> BackupDatabase:
    def read_version(candidate: Path) -> int:
        with closing(sqlite3.connect(candidate)) as connection:
            row = connection.execute("PRAGMA user_version").fetchone()
        assert row is not None
        return int(row[0])

    def migrate_candidate(candidate: Path) -> None:
        if read_version(candidate) != 7:
            raise ValueError("未対応版")

    return BackupDatabase(
        path=path,
        read_schema_version=read_version,
        migrate_candidate=migrate_candidate,
        validate_candidate=_validate_meter_database,
        validate_against_common=lambda _candidate, _common: None,
    )


def _copy_database(source: sqlite3.Connection, destination: Path) -> None:
    with closing(sqlite3.connect(destination, autocommit=True)) as target:
        source.backup(target)


def _validate_common(path: Path) -> None:
    with inspect_database_readonly(path) as connection:
        validate_schema(connection)


def _create_source_bundle(path: Path, databases, ids: tuple[str, ...]) -> None:
    create_backup_bundle(
        path,
        {identifier: databases[identifier] for identifier in ids},
        kind="user",
        app_version="0.3.0",
        now=lambda: NOW,
    )


def _environment(tmp_path: Path):
    paths = AppPaths.from_root(tmp_path / "data")
    ensure_dirs(paths)
    create_database(paths.common_db_path)
    _create_meter_database(paths.db_path, "現行の検針")
    backup_databases = register_backup_databases(
        paths, {"meter-reading": _meter_backup_database(paths.db_path)}
    )
    recovery_databases = {
        "common": RegisteredDatabase(paths.common_db_path, _validate_common),
        "meter-reading": RegisteredDatabase(paths.db_path, _validate_meter_database),
    }
    return paths, backup_databases, recovery_databases


def _prepare(path: Path, databases, data_root: Path):
    return prepare_restore_bundle(
        path,
        databases,
        data_root,
        business_date_dependencies={"meter-reading": lambda: False},
        safety_margin_bytes=0,
        safety_margin_ratio=0,
    )


def _validate_legacy_state(
    common_exists: bool,
    meter_version: int | None,
    legacy_exists: bool,
    restoring_legacy: bool,
) -> None:
    validate_legacy_restore_startup_state(
        common_database_exists=common_exists,
        meter_database_schema_version=meter_version,
        legacy_database_exists=legacy_exists,
        restoring_legacy_database=restoring_legacy,
    )


def test_automatic_bundle_is_verified_through_restore_candidate_path(tmp_path: Path) -> None:
    paths, databases, _ = _environment(tmp_path)
    snapshots = {
        "common": tmp_path / "common-snapshot.db",
        "meter-reading": tmp_path / "meter-snapshot.db",
    }
    for identifier, snapshot in snapshots.items():
        with (
            closing(sqlite3.connect(databases[identifier].path)) as source,
            closing(sqlite3.connect(snapshot)) as target,
        ):
            source.backup(target)

    destination = create_verified_automatic_backup(
        snapshots,
        databases,
        paths.backup_root,
        paths.data_dir,
        operation_id="a" * 32,
        app_version="0.3.0",
        now=lambda: NOW,
        skip=lambda _snapshots: False,
    )

    assert destination is not None
    assert destination == paths.backup_root / f"automatic-{'a' * 32}.zip"
    manifest = inspect_bundle_archive(destination)
    assert manifest.kind == "automatic"
    assert {item.database_id for item in manifest.databases} == set(snapshots)
    with _prepare(destination, databases, paths.data_dir) as prepared:
        assert prepared.preview.replacement_database_ids == ("common", "meter-reading")
    with zipfile.ZipFile(destination) as archive:
        assert MANIFEST_NAME in archive.namelist()


def test_automatic_bundle_verification_failure_removes_published_zip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths, databases, _ = _environment(tmp_path)
    snapshots = {
        "common": tmp_path / "common-snapshot.db",
        "meter-reading": tmp_path / "meter-snapshot.db",
    }
    for identifier, snapshot in snapshots.items():
        with (
            closing(sqlite3.connect(databases[identifier].path)) as source,
            closing(sqlite3.connect(snapshot)) as target,
        ):
            source.backup(target)

    import building_manager_mini.db.backup_bundle_recovery as recovery_module

    monkeypatch.setattr(
        recovery_module,
        "prepare_restore_bundle",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(BackupBundleError("復元検査失敗")),
    )
    destination = paths.backup_root / f"automatic-{'b' * 32}.zip"
    with pytest.raises(BackupBundleError, match="復元検査失敗"):
        create_verified_automatic_backup(
            snapshots,
            databases,
            paths.backup_root,
            paths.data_dir,
            operation_id="b" * 32,
            app_version="0.3.0",
            now=lambda: NOW,
            skip=lambda _snapshots: False,
        )
    assert not destination.exists()


def test_automatic_bundle_can_be_omitted_by_anomaly_policy(tmp_path: Path) -> None:
    paths, databases, _ = _environment(tmp_path)
    result = create_verified_automatic_backup(
        {"meter-reading": paths.db_path},
        databases,
        paths.backup_root,
        paths.data_dir,
        operation_id="1" * 32,
        app_version="0.3.0",
        now=lambda: NOW,
        skip=lambda _snapshots: True,
    )

    assert result is None
    assert not (paths.backup_root / f"automatic-{'1' * 32}.zip").exists()


def test_meter_policy_skips_only_the_two_confirmed_unrestorable_states(
    tmp_path: Path,
) -> None:
    meter_path = tmp_path / "meter.db"
    work_log_path = tmp_path / "work-log.db"
    _create_meter_database(meter_path, "検針")
    meter = _meter_backup_database(meter_path)
    work_log = BackupDatabase(
        path=work_log_path,
        read_schema_version=lambda _path: 1,
        migrate_candidate=lambda _path: None,
        validate_candidate=lambda _path: None,
        validate_against_common=lambda _candidate, _common: None,
    )
    common = BackupDatabase(
        path=tmp_path / "common.db",
        read_schema_version=lambda _path: 1,
        migrate_candidate=lambda _path: None,
        validate_candidate=lambda _path: None,
        validate_against_common=lambda _candidate, _common: None,
    )

    assert should_skip_automatic_bundle_backup(
        {"meter-reading": meter_path}, {"meter-reading": meter}
    )
    assert should_skip_automatic_bundle_backup(
        {"meter-reading": meter_path, "work-log": work_log_path},
        {"meter-reading": meter, "work-log": work_log},
    )
    assert should_skip_automatic_bundle_backup(
        {"work-log": work_log_path},
        {"meter-reading": meter, "work-log": work_log},
    )
    assert not should_skip_automatic_bundle_backup(
        {"common": tmp_path / "common.db", "meter-reading": meter_path},
        {"common": common, "meter-reading": meter},
    )

    with closing(sqlite3.connect(meter_path)) as connection:
        connection.execute("PRAGMA user_version = 6")
        connection.commit()
    assert should_skip_automatic_bundle_backup(
        {"common": tmp_path / "common.db", "meter-reading": meter_path},
        {"common": common, "meter-reading": meter},
    )


def test_bundle_restore_snapshots_all_databases_and_can_be_rolled_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths, databases, recovery_databases = _environment(tmp_path)
    source = tmp_path / "restore.zip"
    _create_source_bundle(source, databases, ("common", "meter-reading"))
    with closing(open_database(paths.common_db_path)) as connection:
        connection.execute(
            "UPDATE common_settings SET timezone = 'America/New_York' WHERE singleton = 1"
        )
    with closing(sqlite3.connect(paths.db_path)) as connection:
        connection.execute("UPDATE item SET value = '操作前の検針'")
        connection.commit()
    prepared = _prepare(source, databases, paths.data_dir)
    before_timezone = _common_timezone(paths.common_db_path)
    before_meter = _read_meter_database(paths.db_path)
    pending = paths.recovery_pending_path
    safety_root = paths.safety_backup_root
    replace = os.replace
    failed = False

    def fail_meter_once(source_path, destination_path) -> None:
        nonlocal failed
        if Path(destination_path) == paths.db_path and not failed:
            failed = True
            raise OSError("検針 DB 置換の失敗")
        replace(source_path, destination_path)

    monkeypatch.setattr(
        "building_manager_mini.db.backup_bundle_recovery.os.replace", fail_meter_once
    )

    def validate_set() -> None:
        _validate_common(paths.common_db_path)
        _validate_meter_database(paths.db_path)

    with pytest.raises(BundleRestoreFailure, match="検針 DB 置換") as failure:
        apply_prepared_bundle_restore(
            prepared,
            databases,
            recovery_databases,
            pending,
            safety_root,
            paths.backup_root,
            paths.data_dir,
            operation_id="c" * 32,
            app_version="0.3.0",
            now=lambda: NOW,
            business_date_dependencies={"meter-reading": lambda: False},
            skip_automatic_backup=lambda _snapshots: False,
            copy_database=_copy_database,
            validate_set=validate_set,
        )

    assert failure.value.state == "rolled_back"
    assert failure.value.backup_path == paths.backup_root / f"automatic-{'c' * 32}.zip"
    assert failed
    assert not pending.exists()
    assert not (safety_root / ("c" * 32)).exists()
    assert _common_timezone(paths.common_db_path) == before_timezone
    assert _read_meter_database(paths.db_path) == before_meter
    automatic_backup = paths.backup_root / f"automatic-{'c' * 32}.zip"
    assert inspect_bundle_archive(automatic_backup).kind == "automatic"


def test_bundle_restore_rolls_back_after_final_set_validation_failure(tmp_path: Path) -> None:
    paths, databases, recovery_databases = _environment(tmp_path)
    source = tmp_path / "restore.zip"
    _create_source_bundle(source, databases, ("common", "meter-reading"))
    with closing(open_database(paths.common_db_path)) as connection:
        connection.execute(
            "UPDATE common_settings SET timezone = 'America/New_York' WHERE singleton = 1"
        )
    with closing(sqlite3.connect(paths.db_path)) as connection:
        connection.execute("UPDATE item SET value = '操作前の検針'")
        connection.commit()
    before_timezone = _common_timezone(paths.common_db_path)
    before_meter = _read_meter_database(paths.db_path)
    calls = 0

    def validate_set() -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise ValueError("DB 間の最終検査に失敗しました")
        _validate_common(paths.common_db_path)
        _validate_meter_database(paths.db_path)

    with pytest.raises(BundleRestoreFailure, match="完了検査") as failure:
        apply_prepared_bundle_restore(
            _prepare(source, databases, paths.data_dir),
            databases,
            recovery_databases,
            paths.recovery_pending_path,
            paths.safety_backup_root,
            paths.backup_root,
            paths.data_dir,
            operation_id="9" * 32,
            app_version="0.3.0",
            now=lambda: NOW,
            business_date_dependencies={"meter-reading": lambda: False},
            skip_automatic_backup=lambda _snapshots: False,
            copy_database=_copy_database,
            validate_set=validate_set,
        )

    assert failure.value.state == "rolled_back"
    assert failure.value.backup_path == paths.backup_root / f"automatic-{'9' * 32}.zip"
    assert calls == 2
    assert not paths.recovery_pending_path.exists()
    assert not (paths.safety_backup_root / ("9" * 32)).exists()
    assert _common_timezone(paths.common_db_path) == before_timezone
    assert _read_meter_database(paths.db_path) == before_meter


def test_bundle_restore_reports_pending_when_rollback_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    paths, databases, recovery_databases = _environment(tmp_path)
    source = tmp_path / "restore.zip"
    _create_source_bundle(source, databases, ("common", "meter-reading"))
    prepared = _prepare(source, databases, paths.data_dir)

    import building_manager_mini.db.backup_bundle_recovery as recovery_module

    monkeypatch.setattr(
        recovery_module,
        "recover_pending",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(PendingRecoveryError("復旧失敗")),
    )
    replace = os.replace

    def fail_meter_replace(source_path, destination_path) -> None:
        if Path(destination_path) == paths.db_path:
            raise OSError("検針 DB 置換の失敗")
        replace(source_path, destination_path)

    monkeypatch.setattr(recovery_module.os, "replace", fail_meter_replace)
    with pytest.raises(BundleRestoreFailure, match="復旧処理にも失敗") as failure:
        apply_prepared_bundle_restore(
            prepared,
            databases,
            recovery_databases,
            paths.recovery_pending_path,
            paths.safety_backup_root,
            paths.backup_root,
            paths.data_dir,
            operation_id="8" * 32,
            app_version="0.3.0",
            now=lambda: NOW,
            business_date_dependencies={"meter-reading": lambda: False},
            skip_automatic_backup=lambda _snapshots: False,
            copy_database=_copy_database,
            validate_set=lambda: None,
        )

    assert failure.value.state == "recovery_pending"
    backup_path = failure.value.backup_path
    assert backup_path == paths.safety_backup_root / ("8" * 32)
    assert backup_path is not None
    assert paths.recovery_pending_path.is_file()
    assert backup_path.joinpath("common.db").is_file()


def test_successful_bundle_restore_returns_automatic_backup_location(tmp_path: Path) -> None:
    paths, databases, recovery_databases = _environment(tmp_path)
    source = tmp_path / "restore.zip"
    _create_source_bundle(source, databases, ("common", "meter-reading"))
    prepared = _prepare(source, databases, paths.data_dir)

    def validate_set() -> None:
        _validate_common(paths.common_db_path)
        _validate_meter_database(paths.db_path)

    result = apply_prepared_bundle_restore(
        prepared,
        databases,
        recovery_databases,
        paths.recovery_pending_path,
        paths.safety_backup_root,
        paths.backup_root,
        paths.data_dir,
        operation_id="2" * 32,
        app_version="0.3.0",
        now=lambda: NOW,
        business_date_dependencies={"meter-reading": lambda: False},
        skip_automatic_backup=lambda _snapshots: False,
        copy_database=_copy_database,
        validate_set=validate_set,
    )

    expected_backup = paths.backup_root / f"automatic-{'2' * 32}.zip"
    assert result.automatic_backup_path == expected_backup
    assert result.retained_safety_path is None
    assert expected_backup.is_file()
    assert not (paths.safety_backup_root / ("2" * 32)).exists()
    assert not paths.recovery_pending_path.exists()


def test_legacy_meter_only_restore_keeps_common_db_and_creates_automatic_bundle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths, databases, recovery_databases = _environment(tmp_path)
    candidate = tmp_path / "legacy-meter.db"
    _create_meter_database(candidate, "旧単体の検針")
    before_timezone = _common_timezone(paths.common_db_path)
    target_ids = ("meter-reading",)
    captured_records = []
    import building_manager_mini.db.backup_bundle_recovery as recovery_module

    original_prepare = recovery_module.prepare_operation

    def capture_record(*args, **kwargs):
        record = original_prepare(*args, **kwargs)
        captured_records.append(record)
        return record

    monkeypatch.setattr(recovery_module, "prepare_operation", capture_record)

    def validate_set() -> None:
        _validate_common(paths.common_db_path)
        _validate_meter_database(paths.db_path)

    result = apply_prepared_legacy_restore(
        tmp_path / "legacy-source.db",
        None,
        target_ids,
        {"meter-reading": candidate},
        lambda: (target_ids, {"meter-reading": candidate}),
        databases,
        recovery_databases,
        paths.recovery_pending_path,
        paths.safety_backup_root,
        paths.backup_root,
        paths.data_dir,
        operation_id="3" * 32,
        app_version="0.3.0",
        now=lambda: NOW,
        skip_automatic_backup=lambda _snapshots: False,
        copy_database=_copy_database,
        validate_startup_state=_validate_legacy_state,
        validate_set=validate_set,
        series_choice="separate",
        added_staff_count=1,
    )

    expected_backup = paths.backup_root / f"automatic-{'3' * 32}.zip"
    assert result.automatic_backup_path == expected_backup
    assert result.retained_safety_path is None
    assert result.series_choice == "separate"
    assert result.added_staff_count == 1
    assert len(captured_records) == 1
    assert captured_records[0].operation_kind == "restore_legacy"
    assert {target.database_id for target in captured_records[0].targets if target.modified} == {
        "meter-reading"
    }
    assert (
        next(
            target.modified
            for target in captured_records[0].targets
            if target.database_id == "common"
        )
        is False
    )
    assert _read_meter_database(paths.db_path) == "旧単体の検針"
    assert _common_timezone(paths.common_db_path) == before_timezone
    manifest = inspect_bundle_archive(expected_backup)
    assert manifest.kind == "automatic"
    assert {item.database_id for item in manifest.databases} == {
        "common",
        "meter-reading",
    }


def test_legacy_restore_validates_preserved_work_log_against_candidate_common(
    tmp_path: Path,
) -> None:
    paths, backup_databases, recovery_databases = _environment(tmp_path)
    work_log_path = paths.work_log_db_path
    create_work_log_database(work_log_path)
    client_id = "00000000-0000-4000-8000-000000000001"
    with closing(open_database(paths.common_db_path)) as common:
        common.execute("INSERT INTO clients VALUES (?, ?, ?, ?)", (client_id, "建物", 0, 1))
    with closing(connect_work_log(work_log_path)) as work_log, work_log_transaction(work_log):
        work_log.execute(
            "INSERT INTO client_template_fields "
            "(field_id, client_id, label, input_type, display_order) "
            "VALUES ('field', ?, '欄', 'text', 0)",
            (client_id,),
        )
    backup_databases["work-log"] = work_log_backup_databases(paths.data_dir)["work-log"]
    recovery_databases.update(work_log_recovery_databases(paths.data_dir))

    candidate_common = tmp_path / "legacy-common.db"
    with closing(sqlite3.connect(paths.common_db_path, autocommit=True)) as common:
        _copy_database(common, candidate_common)
    with closing(sqlite3.connect(candidate_common, autocommit=True)) as common:
        common.execute("DELETE FROM clients WHERE client_id = ?", (client_id,))
        common.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        common.execute("PRAGMA journal_mode = DELETE")
    candidate_meter = tmp_path / "legacy-meter.db"
    _create_meter_database(candidate_meter, "旧単体の検針")
    target_ids = ("common", "meter-reading")
    before_work_log = work_log_path.read_bytes()

    with pytest.raises(BundleRestoreFailure) as failure:
        apply_prepared_legacy_restore(
            tmp_path / "legacy-source.db",
            None,
            target_ids,
            {"common": candidate_common, "meter-reading": candidate_meter},
            lambda: (
                target_ids,
                {"common": candidate_common, "meter-reading": candidate_meter},
            ),
            backup_databases,
            recovery_databases,
            paths.recovery_pending_path,
            paths.safety_backup_root,
            paths.backup_root,
            paths.data_dir,
            operation_id="8" * 32,
            app_version="0.3.0",
            now=lambda: NOW,
            skip_automatic_backup=lambda _snapshots: False,
            copy_database=_copy_database,
            validate_startup_state=_validate_legacy_state,
            validate_set=lambda: None,
            series_choice="separate",
            added_staff_count=1,
        )

    assert failure.value.state == "unchanged"
    assert "存在しないクライアント" in str(failure.value)
    assert work_log_path.read_bytes() == before_work_log
    assert not paths.recovery_pending_path.exists()


def test_legacy_meter_only_restore_rolls_back_after_final_validation_failure(
    tmp_path: Path,
) -> None:
    paths, databases, recovery_databases = _environment(tmp_path)
    candidate = tmp_path / "legacy-meter.db"
    _create_meter_database(candidate, "旧単体の検針")
    before_meter = _read_meter_database(paths.db_path)
    target_ids = ("meter-reading",)
    validation_calls = 0

    def validate_set() -> None:
        nonlocal validation_calls
        validation_calls += 1
        if validation_calls == 1:
            raise ValueError("最終検査に失敗しました")
        _validate_common(paths.common_db_path)
        _validate_meter_database(paths.db_path)

    with pytest.raises(BundleRestoreFailure, match="完了検査") as failure:
        apply_prepared_legacy_restore(
            tmp_path / "legacy-source.db",
            None,
            target_ids,
            {"meter-reading": candidate},
            lambda: (target_ids, {"meter-reading": candidate}),
            databases,
            recovery_databases,
            paths.recovery_pending_path,
            paths.safety_backup_root,
            paths.backup_root,
            paths.data_dir,
            operation_id="5" * 32,
            app_version="0.3.0",
            now=lambda: NOW,
            skip_automatic_backup=lambda _snapshots: False,
            copy_database=_copy_database,
            validate_startup_state=_validate_legacy_state,
            validate_set=validate_set,
            series_choice="same",
            added_staff_count=0,
        )

    assert failure.value.state == "rolled_back"
    assert failure.value.backup_path == paths.backup_root / f"automatic-{'5' * 32}.zip"
    assert validation_calls == 2
    assert not paths.recovery_pending_path.exists()
    assert _read_meter_database(paths.db_path) == before_meter


def test_legacy_restore_refuses_unapproved_migration_state_without_changes(
    tmp_path: Path,
) -> None:
    paths, databases, recovery_databases = _environment(tmp_path)
    candidate = tmp_path / "legacy-meter.db"
    _create_meter_database(candidate, "旧単体の検針")
    with closing(sqlite3.connect(paths.db_path, autocommit=True)) as connection:
        connection.execute("PRAGMA user_version = 6")
    before_meter = _read_meter_database(paths.db_path)
    target_ids = ("meter-reading",)

    with pytest.raises(BundleRestoreFailure) as failure:
        apply_prepared_legacy_restore(
            tmp_path / "legacy-source.db",
            None,
            target_ids,
            {"meter-reading": candidate},
            lambda: (target_ids, {"meter-reading": candidate}),
            databases,
            recovery_databases,
            paths.recovery_pending_path,
            paths.safety_backup_root,
            paths.backup_root,
            paths.data_dir,
            operation_id="6" * 32,
            app_version="0.3.0",
            now=lambda: NOW,
            skip_automatic_backup=lambda _snapshots: False,
            copy_database=_copy_database,
            validate_startup_state=_validate_legacy_state,
            validate_set=lambda: pytest.fail("異常状態では置換後検査に進みません"),
            series_choice="separate",
            added_staff_count=1,
        )

    assert failure.value.state == "unchanged"
    assert "現行版ではない" in str(failure.value)
    assert not paths.recovery_pending_path.exists()
    assert _read_meter_database(paths.db_path) == before_meter


def test_legacy_restore_allows_only_selected_old_source_for_missing_meter_anomaly(
    tmp_path: Path,
) -> None:
    paths, databases, recovery_databases = _environment(tmp_path)
    paths.db_path.unlink()
    legacy_source = tmp_path / "old-data" / "meter_reading.db"
    candidate = tmp_path / "legacy-meter-candidate.db"
    _create_meter_database(legacy_source, "旧保存先の検針")
    _create_meter_database(candidate, "旧保存先の検針")
    target_ids = ("meter-reading",)

    def validate_set() -> None:
        _validate_common(paths.common_db_path)
        _validate_meter_database(paths.db_path)

    result = apply_prepared_legacy_restore(
        legacy_source,
        legacy_source,
        target_ids,
        {"meter-reading": candidate},
        lambda: (target_ids, {"meter-reading": candidate}),
        databases,
        recovery_databases,
        paths.recovery_pending_path,
        paths.safety_backup_root,
        paths.backup_root,
        paths.data_dir,
        operation_id="7" * 32,
        app_version="0.3.0",
        now=lambda: NOW,
        skip_automatic_backup=lambda _snapshots: False,
        copy_database=_copy_database,
        validate_startup_state=_validate_legacy_state,
        validate_set=validate_set,
        series_choice="separate",
        added_staff_count=1,
    )

    assert result.automatic_backup_path is not None
    assert result.automatic_backup_path == paths.backup_root / f"automatic-{'7' * 32}.zip"
    assert _read_meter_database(paths.db_path) == "旧保存先の検針"
    assert legacy_source.is_file()
    manifest = inspect_bundle_archive(result.automatic_backup_path)
    assert {item.database_id for item in manifest.databases} == {"common"}


def test_legacy_restore_rolls_back_both_databases_after_partial_replacement(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    paths, databases, recovery_databases = _environment(tmp_path)
    common_candidate = tmp_path / "legacy-common.db"
    meter_candidate = tmp_path / "legacy-meter.db"
    with closing(sqlite3.connect(paths.common_db_path)) as source:
        _copy_database(source, common_candidate)
    with closing(open_database(common_candidate)) as connection:
        connection.execute(
            "UPDATE common_settings SET timezone = 'America/New_York' WHERE singleton = 1"
        )
    _create_meter_database(meter_candidate, "旧単体の検針")
    before_timezone = _common_timezone(paths.common_db_path)
    before_meter = _read_meter_database(paths.db_path)
    target_ids = ("common", "meter-reading")
    candidates = {"common": common_candidate, "meter-reading": meter_candidate}
    original_replace = os.replace
    failed = False

    def fail_meter_once(source_path, destination_path) -> None:
        nonlocal failed
        if Path(destination_path) == paths.db_path and not failed:
            failed = True
            raise OSError("検針 DB の置換に失敗しました")
        original_replace(source_path, destination_path)

    monkeypatch.setattr(
        "building_manager_mini.db.backup_bundle_recovery.os.replace", fail_meter_once
    )

    def validate_set() -> None:
        _validate_common(paths.common_db_path)
        _validate_meter_database(paths.db_path)

    with pytest.raises(BundleRestoreFailure, match="検針 DB の置換") as failure:
        apply_prepared_legacy_restore(
            tmp_path / "legacy-source.db",
            None,
            target_ids,
            candidates,
            lambda: (target_ids, candidates),
            databases,
            recovery_databases,
            paths.recovery_pending_path,
            paths.safety_backup_root,
            paths.backup_root,
            paths.data_dir,
            operation_id="4" * 32,
            app_version="0.3.0",
            now=lambda: NOW,
            skip_automatic_backup=lambda _snapshots: False,
            copy_database=_copy_database,
            validate_startup_state=_validate_legacy_state,
            validate_set=validate_set,
            series_choice="separate",
            added_staff_count=1,
        )

    automatic_backup = paths.backup_root / f"automatic-{'4' * 32}.zip"
    assert failure.value.state == "rolled_back"
    assert failure.value.backup_path == automatic_backup
    assert failed
    assert not paths.recovery_pending_path.exists()
    assert not (paths.safety_backup_root / ("4" * 32)).exists()
    assert _common_timezone(paths.common_db_path) == before_timezone
    assert _read_meter_database(paths.db_path) == before_meter
    assert inspect_bundle_archive(automatic_backup).kind == "automatic"


def test_meter_only_restore_retains_safety_snapshot_and_returns_notice(
    tmp_path: Path,
) -> None:
    paths, databases, recovery_databases = _environment(tmp_path)
    paths.common_db_path.unlink()
    source_paths = AppPaths.from_root(tmp_path / "source")
    ensure_dirs(source_paths)
    create_database(source_paths.common_db_path)
    _create_meter_database(source_paths.db_path, "復元候補")
    source_databases = register_backup_databases(
        source_paths, {"meter-reading": _meter_backup_database(source_paths.db_path)}
    )
    source = tmp_path / "restore.zip"
    _create_source_bundle(source, source_databases, ("common", "meter-reading"))
    prepared = _prepare(source, databases, paths.data_dir)

    def validate_set() -> None:
        _validate_common(paths.common_db_path)
        _validate_meter_database(paths.db_path)

    result = apply_prepared_bundle_restore(
        prepared,
        databases,
        recovery_databases,
        paths.recovery_pending_path,
        paths.safety_backup_root,
        paths.backup_root,
        paths.data_dir,
        operation_id="f" * 32,
        app_version="0.3.0",
        now=lambda: NOW,
        business_date_dependencies={"meter-reading": lambda: False},
        skip_automatic_backup=lambda snapshots: should_skip_automatic_bundle_backup(
            snapshots, databases
        ),
        copy_database=_copy_database,
        validate_set=validate_set,
    )

    assert isinstance(result, BundleRestoreResult)
    assert result.automatic_backup_path is None
    expected_safety = paths.safety_backup_root / ("f" * 32)
    assert result.retained_safety_path == expected_safety
    assert expected_safety.joinpath("meter-reading.db").exists()
    assert not paths.recovery_pending_path.exists()
    assert _read_meter_database(paths.db_path) == "復元候補"
    assert (
        inspect_startup_databases(
            paths,
            None,
            meter_requires_migration=lambda _path: False,
        )
        == StartupDatabaseState.READY
    )


def _common_timezone(path: Path) -> str:
    with inspect_database_readonly(path) as connection:
        row = connection.execute(
            "SELECT timezone FROM common_settings WHERE singleton = 1"
        ).fetchone()
    assert row is not None
    return str(row[0])
