from __future__ import annotations

import hashlib
import json
import sqlite3
import zipfile
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import NamedTuple

import pytest

from building_manager_mini.core.application_contracts import BackupDatabase
from building_manager_mini.core.backup_bundle import (
    MANIFEST_NAME,
    BackupBundleError,
    BundleManifest,
    inspect_bundle_archive,
)
from building_manager_mini.db.backup_bundle import create_backup_bundle
from building_manager_mini.db.backup_bundle_restore import (
    prepare_restore_bundle,
    revalidate_restore_bundle,
)
from building_manager_mini.db.migrations import create_database, open_database
from building_manager_mini.paths import AppPaths, ensure_dirs
from building_manager_mini.startup import register_backup_databases

NOW = datetime(2026, 12, 1, tzinfo=UTC)


class _Usage(NamedTuple):
    free: int


def _example_database(path: Path, *, fail_common: bool = False) -> BackupDatabase:
    def read_version(candidate: Path) -> int:
        with closing(sqlite3.connect(f"{candidate.as_uri()}?mode=ro", uri=True)) as conn:
            return int(conn.execute("PRAGMA user_version").fetchone()[0])

    def validate(candidate: Path) -> None:
        with closing(sqlite3.connect(f"{candidate.as_uri()}?mode=ro", uri=True)) as conn:
            conn.execute("SELECT value FROM item").fetchall()

    def against_common(_candidate: Path, _common: Path) -> None:
        if fail_common:
            raise ValueError("DB 間参照が不正です")

    return BackupDatabase(path, read_version, lambda _path: None, validate, against_common)


def _create_example(path: Path, value: str = "現行") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, autocommit=True)) as connection:
        connection.execute("CREATE TABLE item (value TEXT NOT NULL)")
        connection.execute("INSERT INTO item VALUES (?)", (value,))
        connection.execute("PRAGMA user_version = 7")


def _environment(tmp_path: Path, *, with_meter: bool = True):
    data_root = tmp_path / "data"
    paths = AppPaths.from_root(data_root)
    ensure_dirs(paths)
    create_database(paths.common_db_path)
    if with_meter:
        _create_example(paths.db_path)
    databases = register_backup_databases(
        paths,
        {"meter-reading": _example_database(paths.db_path)},
    )
    return paths, databases


def _create_bundle(path: Path, databases) -> BundleManifest:
    return create_backup_bundle(
        path,
        databases,
        kind="user",
        app_version="0.3.0",
        now=lambda: NOW,
    )


def _archive_identity(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _prepare(path: Path, databases, data_root: Path, *, dependencies=None, **kwargs):
    return prepare_restore_bundle(
        path,
        databases,
        data_root,
        business_date_dependencies=(
            {"meter-reading": lambda: False} if dependencies is None else dependencies
        ),
        safety_margin_bytes=0,
        safety_margin_ratio=0,
        **kwargs,
    )


def test_prepares_verified_candidates_and_preview_without_changing_current_databases(
    tmp_path: Path,
) -> None:
    paths, databases = _environment(tmp_path)
    source = tmp_path / "backup.zip"
    _create_bundle(source, databases)
    before = {
        database.path: hashlib.sha256(database.path.read_bytes()).hexdigest()
        for database in databases.values()
    }

    prepared = _prepare(source, databases, paths.data_dir)
    workspace = prepared.candidate_paths["common"].parent
    try:
        assert prepared.preview.kind == "user"
        assert prepared.preview.created_at == "2026-12-01 00:00:00"
        assert prepared.preview.app_version == "0.3.0"
        assert prepared.preview.replacement_database_ids == ("common", "meter-reading")
        assert prepared.preview.preserved_database_ids == ()
        assert prepared.preview.will_create_automatic_backup
        assert prepared.preview.archive_sha256 == _archive_identity(source)
        assert [item.database_id for item in prepared.preview.databases] == [
            "common",
            "meter-reading",
        ]
        meter_preview = prepared.preview.databases[1]
        assert meter_preview.will_replace
        assert meter_preview.record_counts == (("item", 1),)
        assert prepared.candidate_paths["meter-reading"].is_file()
        assert inspect_bundle_archive(source).database("meter-reading") is not None
        assert {
            database.path: hashlib.sha256(database.path.read_bytes()).hexdigest()
            for database in databases.values()
        } == before
    finally:
        prepared.close()

    assert not workspace.exists()


def test_common_only_bundle_preserves_meter_database_and_checks_its_timezone(
    tmp_path: Path,
) -> None:
    paths, databases = _environment(tmp_path)
    common_only = {"common": databases["common"]}
    source = tmp_path / "common-only.zip"
    _create_bundle(source, common_only)
    before = hashlib.sha256(paths.db_path.read_bytes()).hexdigest()

    with _prepare(
        source,
        databases,
        paths.data_dir,
        dependencies={"meter-reading": lambda: True},
    ) as prepared:
        assert prepared.preview.replacement_database_ids == ("common",)
        assert prepared.preview.preserved_database_ids == ("meter-reading",)
        assert prepared.preview.databases[1].will_replace is False
        assert prepared.preview.databases[1].record_counts == (("item", 1),)

    assert hashlib.sha256(paths.db_path.read_bytes()).hexdigest() == before

    with closing(open_database(paths.common_db_path)) as connection:
        connection.execute("UPDATE common_settings SET timezone = 'America/New_York'")
    changed_common_digest = hashlib.sha256(paths.common_db_path.read_bytes()).hexdigest()

    with pytest.raises(BackupBundleError, match="業務タイムゾーン"):
        _prepare(
            source,
            databases,
            paths.data_dir,
            dependencies={"meter-reading": lambda: True},
        )
    assert hashlib.sha256(paths.db_path.read_bytes()).hexdigest() == before
    assert hashlib.sha256(paths.common_db_path.read_bytes()).hexdigest() == changed_common_digest


def test_common_only_preview_does_not_change_preserved_wal_database(
    tmp_path: Path,
) -> None:
    paths, databases = _environment(tmp_path)
    common_only = {"common": databases["common"]}
    source = tmp_path / "common-only.zip"
    _create_bundle(source, common_only)
    connection = sqlite3.connect(paths.db_path, autocommit=True)
    connection.execute("PRAGMA journal_mode = WAL")
    connection.execute("PRAGMA wal_autocheckpoint = 0")
    connection.execute("INSERT INTO item VALUES ('committed WAL row')")
    sidecars = (paths.db_path, *(Path(f"{paths.db_path}{suffix}") for suffix in ("-wal", "-shm")))
    before = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in sidecars}

    try:
        with _prepare(source, databases, paths.data_dir) as prepared:
            assert prepared.preview.preserved_database_ids == ("meter-reading",)
        assert {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in sidecars} == before
    finally:
        connection.close()


def test_common_only_bundle_reports_absent_meter_database_as_not_replaced(
    tmp_path: Path,
) -> None:
    paths, databases = _environment(tmp_path, with_meter=False)
    source = tmp_path / "common-only.zip"
    _create_bundle(source, {"common": databases["common"]})

    with _prepare(source, databases, paths.data_dir) as prepared:
        meter_preview = prepared.preview.databases[1]
        assert prepared.preview.will_create_automatic_backup
        assert meter_preview.database_id == "meter-reading"
        assert not meter_preview.will_replace
        assert meter_preview.source_schema_version == 0
        assert meter_preview.record_counts == ()


def test_orphan_sidecar_is_rejected_before_candidate_creation(tmp_path: Path) -> None:
    paths, databases = _environment(tmp_path, with_meter=False)
    source = tmp_path / "common-only.zip"
    _create_bundle(source, {"common": databases["common"]})
    sidecar = Path(f"{paths.db_path}-wal")
    sidecar.write_bytes(b"orphan")

    with pytest.raises(BackupBundleError, match="関連ファイル"):
        _prepare(source, databases, paths.data_dir)

    assert not list(paths.data_dir.glob(".restore-bundle-*"))


def test_missing_dependency_checker_is_not_assumed_to_mean_no_dependencies(
    tmp_path: Path,
) -> None:
    paths, databases = _environment(tmp_path)
    source = tmp_path / "common-only.zip"
    _create_bundle(source, {"common": databases["common"]})

    with pytest.raises(BackupBundleError, match="業務日依存を判定できません"):
        _prepare(source, databases, paths.data_dir, dependencies={})

    assert not list(paths.data_dir.glob(".restore-bundle-*"))


def test_business_data_without_current_common_timezone_is_rejected(tmp_path: Path) -> None:
    paths, databases = _environment(tmp_path)
    source = tmp_path / "common-only.zip"
    _create_bundle(source, {"common": databases["common"]})
    paths.common_db_path.unlink()
    for suffix in ("-wal", "-shm", "-journal"):
        Path(f"{paths.common_db_path}{suffix}").unlink(missing_ok=True)

    with pytest.raises(BackupBundleError, match="現行の共通 DB がなく"):
        _prepare(
            source,
            databases,
            paths.data_dir,
            dependencies={"meter-reading": lambda: True},
        )

    assert not list(paths.data_dir.glob(".restore-bundle-*"))


def test_missing_current_common_database_is_reported_as_no_automatic_zip(
    tmp_path: Path,
) -> None:
    paths, databases = _environment(tmp_path)
    source = tmp_path / "backup.zip"
    _create_bundle(source, databases)
    paths.common_db_path.unlink()
    for suffix in ("-wal", "-shm", "-journal"):
        Path(f"{paths.common_db_path}{suffix}").unlink(missing_ok=True)

    with _prepare(source, databases, paths.data_dir) as prepared:
        assert not prepared.preview.will_create_automatic_backup


def test_manifest_schema_version_must_match_extracted_database(tmp_path: Path) -> None:
    paths, databases = _environment(tmp_path)
    source = tmp_path / "backup.zip"
    _create_bundle(source, databases)
    with zipfile.ZipFile(source) as archive:
        entries = [(name, archive.read(name)) for name in archive.namelist()]
    manifest = json.loads(dict(entries)[MANIFEST_NAME])
    meter = next(item for item in manifest["databases"] if item["database_id"] == "meter-reading")
    meter["schema_version"] = 6
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr(MANIFEST_NAME, json.dumps(manifest))
        for name, data in entries:
            if name != MANIFEST_NAME:
                archive.writestr(name, data)

    with pytest.raises(BackupBundleError, match="スキーマ版が一致しません"):
        _prepare(source, databases, paths.data_dir)

    assert not list(paths.data_dir.glob(".restore-bundle-*"))


def test_revalidation_discards_preview_when_preserved_database_changes(
    tmp_path: Path,
) -> None:
    paths, databases = _environment(tmp_path)
    source = tmp_path / "common-only.zip"
    _create_bundle(source, {"common": databases["common"]})
    prepared = _prepare(source, databases, paths.data_dir)
    workspace = prepared.candidate_paths["common"].parent
    with closing(sqlite3.connect(paths.db_path, autocommit=True)) as connection:
        connection.execute("INSERT INTO item VALUES ('追加後のデータ')")

    with pytest.raises(BackupBundleError, match="プレビュー時と異なります"):
        revalidate_restore_bundle(
            prepared,
            databases,
            business_date_dependencies={"meter-reading": lambda: False},
        )

    assert not workspace.exists()


def test_rejects_bundle_with_an_unregistered_database(tmp_path: Path) -> None:
    paths, databases = _environment(tmp_path)
    unknown_path = tmp_path / "unknown.db"
    _create_example(unknown_path)
    source = tmp_path / "unknown.zip"
    _create_bundle(
        source,
        {
            "common": databases["common"],
            "unknown": _example_database(unknown_path),
        },
    )

    with pytest.raises(BackupBundleError, match="未登録"):
        _prepare(source, databases, paths.data_dir)
    assert not list(paths.data_dir.glob(".restore-bundle-*"))


def test_insufficient_space_is_rejected_before_temporary_files_are_created(
    tmp_path: Path,
) -> None:
    paths, databases = _environment(tmp_path)
    source = tmp_path / "backup.zip"
    _create_bundle(source, databases)
    before = {path: path.read_bytes() for path in (paths.common_db_path, paths.db_path)}

    with pytest.raises(BackupBundleError, match="空き容量"):
        _prepare(
            source,
            databases,
            paths.data_dir,
            disk_usage=lambda _path: _Usage(0),
        )

    assert {path: path.read_bytes() for path in before} == before
    assert not list(paths.data_dir.glob(".restore-bundle-*"))


def test_rejects_db_that_fails_cross_database_validation_and_cleans_candidates(
    tmp_path: Path,
) -> None:
    paths, databases = _environment(tmp_path)
    source = tmp_path / "backup.zip"
    _create_bundle(source, databases)
    failing = register_backup_databases(
        paths,
        {"meter-reading": _example_database(paths.db_path, fail_common=True)},
    )
    before = {path: path.read_bytes() for path in (paths.common_db_path, paths.db_path)}

    with pytest.raises(BackupBundleError, match="DB 間参照"):
        _prepare(source, failing, paths.data_dir)

    assert {path: path.read_bytes() for path in before} == before
    assert not list(paths.data_dir.glob(".restore-bundle-*"))


def test_revalidation_rejects_changed_archive_and_removes_old_candidate(
    tmp_path: Path,
) -> None:
    paths, databases = _environment(tmp_path)
    source = tmp_path / "backup.zip"
    _create_bundle(source, databases)
    prepared = _prepare(source, databases, paths.data_dir)
    workspace = prepared.candidate_paths["common"].parent
    source.write_bytes(source.read_bytes() + b"changed")

    with pytest.raises(BackupBundleError, match="変更"):
        revalidate_restore_bundle(
            prepared,
            databases,
            business_date_dependencies={"meter-reading": lambda: False},
            disk_usage=lambda _path: _Usage(10**12),
        )

    assert not workspace.exists()


def test_rejects_payload_hash_mismatch_without_leaving_temporary_files(
    tmp_path: Path,
) -> None:
    paths, databases = _environment(tmp_path)
    source = tmp_path / "backup.zip"
    _create_bundle(source, databases)
    with zipfile.ZipFile(source) as archive:
        entries = [(name, archive.read(name)) for name in archive.namelist()]
    manifest = json.loads(dict(entries)[MANIFEST_NAME])
    meter = next(item for item in manifest["databases"] if item["database_id"] == "meter-reading")
    meter["sha256"] = "0" * 64
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr(MANIFEST_NAME, json.dumps(manifest))
        for name, data in entries:
            if name != MANIFEST_NAME:
                archive.writestr(name, data)

    with pytest.raises(BackupBundleError, match="SHA-256"):
        _prepare(source, databases, paths.data_dir)

    assert not list(paths.data_dir.glob(".restore-bundle-*"))
