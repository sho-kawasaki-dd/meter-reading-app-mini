from __future__ import annotations

from contextlib import closing
from pathlib import Path
from uuid import uuid4

import pytest

from building_manager_mini.core.application_contracts import (
    LegacyRestoreDatabase,
    RegisteredDatabase,
)
from building_manager_mini.core.backup_restore_service import BackupRestoreService
from building_manager_mini.core.legacy_restore import LegacyRestoreSource, LegacyStaffRecord
from building_manager_mini.core.settings_contracts import Staff
from building_manager_mini.db.backup_bundle import common_backup_database
from building_manager_mini.db.migrations import open_database, open_database_readonly
from building_manager_mini.db.settings_repository import SQLiteSettingsRepository, transaction
from building_manager_mini.entrypoint import create_backup_restore_service
from building_manager_mini.paths import AppPaths
from building_manager_mini.startup import validate_recovery_databases


def _set_timezone(path: Path, timezone: str) -> None:
    with closing(open_database(path)) as connection, transaction(connection):
        SQLiteSettingsRepository(connection).set_timezone(timezone)


def _service(paths: AppPaths) -> BackupRestoreService:
    backup_databases = {"common": common_backup_database(paths.common_db_path)}
    recovery_databases = {
        "common": RegisteredDatabase(
            paths.common_db_path,
            lambda candidate: _validate_common(candidate),
        )
    }
    return create_backup_restore_service(
        paths,
        backup_databases,
        recovery_databases,
        business_date_dependencies={},
        skip_automatic_backup=lambda _snapshots: False,
        validate_set=lambda: validate_recovery_databases(recovery_databases),
        app_version="0.3.0",
    )


def _validate_common(path: Path) -> None:
    with closing(open_database_readonly(path)):
        pass


def test_common_only_bundle_restore_creates_automatic_backup(tmp_path: Path) -> None:
    source_paths = AppPaths.from_root(tmp_path / "source")
    target_paths = AppPaths.from_root(tmp_path / "target")
    source_paths.data_dir.mkdir()
    target_paths.data_dir.mkdir()
    target_paths.backup_root.mkdir()
    source_paths.common_db_path.parent.mkdir()
    target_paths.common_db_path.parent.mkdir()
    with closing(open_database(source_paths.common_db_path)):
        pass
    with closing(open_database(target_paths.common_db_path)):
        pass
    source = tmp_path / "common-only.zip"

    _set_timezone(source_paths.common_db_path, "America/New_York")
    _service(source_paths).create_user_backup(source)
    _set_timezone(source_paths.common_db_path, "UTC")
    _set_timezone(target_paths.common_db_path, "Asia/Tokyo")

    service = _service(target_paths)
    session = service.prepare_restore(source)
    assert session.preview.replacement_database_ids == ("common",)
    assert service.automatic_backup_destination(session) == (
        target_paths.backup_root / f"automatic-{session.operation_id}.zip"
    )

    result = service.restore(session)

    assert result.automatic_backup_path is not None
    assert result.automatic_backup_path.is_file()
    with closing(open_database_readonly(target_paths.common_db_path)) as connection:
        row = connection.execute(
            "SELECT timezone FROM common_settings WHERE singleton = 1"
        ).fetchone()
    assert row == ("America/New_York",)


def test_legacy_restore_inspection_reads_context_and_excludes_replaced_meter_dependency(
    tmp_path: Path,
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    paths.data_dir.mkdir()
    paths.common_db_path.parent.mkdir()
    with closing(open_database(paths.common_db_path)) as common:
        repository = SQLiteSettingsRepository(common)
        staff_id = str(uuid4())
        series_id = str(uuid4())
        with transaction(common):
            repository.insert_staff(Staff(staff_id, "現在担当", True, ""))
            repository.insert_legacy_staff_mapping("meter-reading", series_id, 1, staff_id)
            repository.set_timezone("UTC")
    paths.db_path.parent.mkdir(parents=True)
    paths.db_path.touch()
    source = tmp_path / "legacy.db"
    source.write_bytes(b"SQLite format 3\x00")
    legacy_source = LegacyRestoreSource(
        source_schema_version=6,
        candidate_path=tmp_path / "candidate.db",
        legacy_staff=(LegacyStaffRecord(1, "旧担当", False, 3),),
        legacy_timezone="Asia/Tokyo",
    )
    legacy_database = LegacyRestoreDatabase(
        read_schema_version=lambda _path: 6,
        prepare_candidate=lambda _source, _candidate: legacy_source,
        migrate_candidate=lambda *_args: None,
        validate_set=lambda *_args: None,
        read_series_id=lambda _path: series_id,
    )
    service = create_backup_restore_service(
        paths,
        {"common": common_backup_database(paths.common_db_path)},
        {},
        business_date_dependencies={
            "meter-reading": lambda: pytest.fail("the replaced DB must be excluded"),
            "other-app": lambda: False,
        },
        skip_automatic_backup=lambda _items: False,
        validate_set=lambda: None,
        app_version="0.3.0",
        legacy_restore_database=legacy_database,
    )

    context = service.inspect_legacy_restore_source(source)

    assert context.meter_database_exists
    assert context.current_series_id == series_id
    assert context.current_timezone == "UTC"
    assert context.business_date_dependencies is False
    assert context.legacy_staff == legacy_source.legacy_staff
    assert context.common_staff == (Staff(staff_id, "現在担当", True, ""),)
    assert dict(context.legacy_staff_id_map) == {1: staff_id}
