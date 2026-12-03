from __future__ import annotations

import hashlib
import io
import json
import random
import sqlite3
import warnings
import zipfile
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from building_manager_mini.core.application_contracts import (
    BackupDatabase,
    validate_backup_databases,
)
from building_manager_mini.core.backup_bundle import (
    MANIFEST_NAME,
    BackupBundleError,
    BundleDatabase,
    BundleManifest,
    bundle_archive_path,
    classify_restore_source,
    format_manifest_datetime,
    inspect_bundle_archive,
    parse_manifest,
    serialize_manifest,
)
from building_manager_mini.db import backup_bundle
from building_manager_mini.db.backup_bundle import common_backup_database, create_backup_bundle
from building_manager_mini.db.migrations import SCHEMA_VERSION, create_database, open_database
from building_manager_mini.paths import AppPaths
from building_manager_mini.startup import register_backup_databases
from work_log_mini.db.connection import connect as connect_work_log
from work_log_mini.db.connection import transaction as work_log_transaction
from work_log_mini.db.migrations import create_database as create_work_log_database
from work_log_mini.runtime import work_log_backup_databases

NOW = datetime(2026, 12, 1, 0, 30, 15, tzinfo=timezone(timedelta(hours=9)))
STAFF_ID = "11111111-1111-4111-8111-111111111111"


def _example_database(path: Path, *, fail: str | None = None) -> BackupDatabase:
    def read_version(candidate: Path) -> int:
        with closing(sqlite3.connect(f"{candidate.as_uri()}?mode=ro", uri=True)) as conn:
            return int(conn.execute("PRAGMA user_version").fetchone()[0])

    def validate(candidate: Path) -> None:
        if fail == "validate":
            raise ValueError("版別検査に失敗")
        with closing(sqlite3.connect(f"{candidate.as_uri()}?mode=ro", uri=True)) as conn:
            conn.execute("SELECT value FROM item").fetchall()

    def against_common(candidate: Path, common: Path) -> None:
        del candidate, common
        if fail == "common":
            raise ValueError("担当者参照が不正")

    return BackupDatabase(path, read_version, lambda _path: None, validate, against_common)


def _create_example(path: Path, value: str = "検針") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, autocommit=True)) as conn:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("CREATE TABLE item (value TEXT NOT NULL)")
        conn.execute("INSERT INTO item VALUES (?)", (value,))
        conn.execute("PRAGMA user_version = 7")


def _setup(tmp_path: Path, *, with_app: bool = True, fail: str | None = None):
    paths = AppPaths.from_root(tmp_path / "data")
    create_database(paths.common_db_path)
    app_path = paths.data_dir / "example" / "example.db"
    if with_app:
        _create_example(app_path)
    example = _example_database(app_path, fail=fail)
    databases = register_backup_databases(paths, {"example": example})
    output = tmp_path / "out"
    output.mkdir()
    return paths, databases, output


def _create(databases, destination: Path, **overrides):
    options = {"kind": "user", "app_version": "0.3.0", "now": lambda: NOW}
    return create_backup_bundle(destination, databases, **(options | overrides))


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _manifest_dict() -> dict[str, object]:
    return {
        "format": "building-manager-mini-backup",
        "format_version": 1,
        "kind": "user",
        "created_at": "2026-11-30 15:30:15",
        "app_version": "0.3.0",
        "databases": [
            {
                "database_id": "common",
                "archive_path": "common.db",
                "schema_version": 1,
                "sha256": "a" * 64,
                "size": 4096,
            }
        ],
    }


def _write_zip(path: Path, entries: list[tuple[str, bytes]]) -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with zipfile.ZipFile(path, "w") as archive:
            for name, data in entries:
                archive.writestr(name, data)


def _good_entries(data: bytes = b"data") -> list[tuple[str, bytes]]:
    manifest = _manifest_dict()
    database = manifest["databases"][0]  # type: ignore[index]
    database["size"] = len(data)
    database["sha256"] = hashlib.sha256(data).hexdigest()
    return [(MANIFEST_NAME, json.dumps(manifest).encode()), ("common.db", data)]


def test_manifest_round_trips_with_fixed_archive_paths() -> None:
    manifest = parse_manifest(json.dumps(_manifest_dict()).encode())

    assert parse_manifest(serialize_manifest(manifest)) == manifest
    assert manifest.database("common") == manifest.databases[0]
    assert manifest.database("example") is None
    assert bundle_archive_path("meter-reading") == "meter-reading.db"


def test_classifies_restore_sources_from_extension_and_file_header(tmp_path: Path) -> None:
    database = tmp_path / "old.db"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE item (value TEXT)")
    archive = tmp_path / "backup.zip"
    with zipfile.ZipFile(archive, "w") as output:
        output.writestr("payload", "backup")

    assert classify_restore_source(database) == "legacy_database"
    assert classify_restore_source(archive) == "bundle"


@pytest.mark.parametrize(
    ("name", "contents", "message"),
    [
        ("wrong.zip", b"SQLite format 3\x00", "内容は SQLite DB"),
        ("wrong.db", b"PK\x03\x04", "内容は ZIP"),
        ("broken.db", b"not a database", "SQLite ヘッダーがありません"),
        ("backup.txt", b"PK\x03\x04", "ZIP または旧検針 DB"),
    ],
)
def test_restore_source_rejects_extension_and_header_mismatches(
    tmp_path: Path, name: str, contents: bytes, message: str
) -> None:
    source = tmp_path / name
    source.write_bytes(contents)

    with pytest.raises(BackupBundleError, match=message):
        classify_restore_source(source)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda m: m.update(extra=1),
        lambda m: m.update(format="other"),
        lambda m: m.update(format_version=2),
        lambda m: m.update(kind="manual"),
        lambda m: m.update(created_at="2026-12-01T00:00:00Z"),
        lambda m: m.update(created_at="2026-13-01 00:00:00"),
        lambda m: m.update(app_version=" 0.3.0"),
        lambda m: m.update(app_version=""),
        lambda m: m.update(databases=[]),
        lambda m: m["databases"][0].update(database_id="Common"),  # type: ignore[index]
        lambda m: m["databases"][0].update(archive_path="x/common.db"),  # type: ignore[index]
        lambda m: m["databases"][0].update(archive_path="../common.db"),  # type: ignore[index]
        lambda m: m["databases"][0].update(sha256="A" * 64),  # type: ignore[index]
        lambda m: m["databases"][0].update(size=0),  # type: ignore[index]
        lambda m: m["databases"][0].update(schema_version="1"),  # type: ignore[index]
        lambda m: m["databases"][0].update(extra=1),  # type: ignore[index]
        lambda m: m["databases"].append(dict(m["databases"][0])),  # type: ignore[index]
        lambda m: m["databases"][0].update(  # type: ignore[index]
            database_id="example", archive_path="example.db"
        ),
    ],
)
def test_manifest_rejects_invalid_content(mutate) -> None:
    manifest = _manifest_dict()
    mutate(manifest)

    with pytest.raises(BackupBundleError):
        parse_manifest(json.dumps(manifest).encode())


def test_manifest_rejects_duplicate_keys_binary_and_oversized_input() -> None:
    text = json.dumps(_manifest_dict())
    duplicate = text.replace('"kind": "user"', '"kind": "user", "kind": "user"')

    for data in (duplicate.encode(), b"\xff\xfe", b"[]", b" " * (1024 * 1024 + 1)):
        with pytest.raises(BackupBundleError):
            parse_manifest(data)


def test_manifest_datetime_is_utc_and_requires_timezone() -> None:
    assert format_manifest_datetime(NOW) == "2026-11-30 15:30:15"
    with pytest.raises(BackupBundleError, match="タイムゾーン"):
        format_manifest_datetime(datetime(2026, 12, 1))


def test_backup_database_contract_is_validated() -> None:
    database = _example_database(Path("example.db"))
    with pytest.raises(TypeError, match="呼び出し可能"):
        replace(database, validate_candidate=None)  # type: ignore[arg-type]

    validate_backup_databases({"example": database})
    for databases, error in (
        ({"Example": database}, ValueError),
        ({"common": database}, ValueError),
        ({"example": object()}, TypeError),
        ({"first": database, "second": database}, ValueError),
    ):
        with pytest.raises(error):
            validate_backup_databases(databases)  # type: ignore[arg-type]


def test_registration_puts_common_first_and_reserves_its_name(tmp_path: Path) -> None:
    paths = AppPaths.from_root(tmp_path)
    example = _example_database(tmp_path / "example.db")

    databases = register_backup_databases(paths, {"example": example})

    assert list(databases) == ["common", "example"]
    assert databases["common"].path == paths.common_db_path
    with pytest.raises(ValueError, match="common"):
        register_backup_databases(paths, {"common": example})


def test_creates_zip_with_both_databases_and_matching_manifest(tmp_path: Path) -> None:
    paths, databases, output = _setup(tmp_path)
    destination = output / "backup.zip"

    manifest = _create(databases, destination, kind="automatic")

    assert [item.database_id for item in manifest.databases] == ["common", "example"]
    assert (manifest.kind, manifest.created_at, manifest.app_version) == (
        "automatic",
        "2026-11-30 15:30:15",
        "0.3.0",
    )
    assert inspect_bundle_archive(destination) == manifest
    with zipfile.ZipFile(destination) as archive:
        assert sorted(archive.namelist()) == ["common.db", "example.db", MANIFEST_NAME]
        assert parse_manifest(archive.read(MANIFEST_NAME)) == manifest
        for item in manifest.databases:
            data = archive.read(item.archive_path)
            assert (len(data), hashlib.sha256(data).hexdigest()) == (item.size, item.sha256)
    assert manifest.database("common").schema_version == SCHEMA_VERSION  # type: ignore[union-attr]
    assert manifest.database("example").schema_version == 7  # type: ignore[union-attr]
    assert list(output.iterdir()) == [destination]


def test_creates_common_only_zip_when_application_database_is_not_created(tmp_path: Path) -> None:
    _paths, databases, output = _setup(tmp_path, with_app=False)

    manifest = _create(databases, output / "common-only.zip")

    assert [item.database_id for item in manifest.databases] == ["common"]
    assert inspect_bundle_archive(output / "common-only.zip") == manifest


def test_insufficient_backup_space_is_rejected_before_temporary_files_are_created(
    tmp_path: Path,
) -> None:
    _paths, databases, output = _setup(tmp_path)
    destination = output / "backup.zip"

    with pytest.raises(BackupBundleError, match="空き容量"):
        _create(
            databases,
            destination,
            disk_usage=lambda _path: SimpleNamespace(free=0),
        )

    assert not destination.exists()
    assert list(output.iterdir()) == []


def test_backup_space_estimate_includes_sqlite_sidecars_and_zip_overhead(
    tmp_path: Path,
) -> None:
    _paths, databases, output = _setup(tmp_path)
    connections: list[sqlite3.Connection] = []
    try:
        for identifier, database in databases.items():
            connection = sqlite3.connect(database.path, autocommit=True)
            connections.append(connection)
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute("PRAGMA wal_autocheckpoint = 0")
            if identifier == "common":
                connection.execute(
                    "INSERT INTO staff (staff_id, display_name, is_active) "
                    "VALUES (?, '容量確認', 1)",
                    (STAFF_ID,),
                )
            else:
                connection.execute("INSERT INTO item VALUES ('WAL 内の容量確認')")

        snapshot_bytes = sum(backup_bundle.database_size(item.path) for item in databases.values())
        validation_snapshot_bytes = backup_bundle.database_size(databases["common"].path)
        archive_overhead = max(
            backup_bundle._ARCHIVE_OVERHEAD_BYTES
            + backup_bundle._ARCHIVE_ENTRY_OVERHEAD_BYTES * (len(databases) + 1),
            snapshot_bytes // 100,
        )
        archive_bytes = snapshot_bytes + archive_overhead
        required_bytes = snapshot_bytes + validation_snapshot_bytes + archive_bytes
        expected_free = required_bytes + max(1024 * 1024, int(required_bytes * 0.1))
        checked_paths: list[Path] = []

        def enough_space(path: Path) -> SimpleNamespace:
            checked_paths.append(path)
            return SimpleNamespace(free=expected_free)

        manifest = _create(
            databases,
            output / "backup.zip",
            disk_usage=enough_space,
        )

        assert [item.database_id for item in manifest.databases] == ["common", "example"]
        assert checked_paths == [output]
        assert inspect_bundle_archive(output / "backup.zip") == manifest
    finally:
        for connection in connections:
            connection.close()


def test_backup_space_estimate_includes_work_log_photo_blob(tmp_path: Path) -> None:
    paths, databases, _output = _setup(tmp_path)
    create_work_log_database(paths.work_log_db_path)
    databases.update(work_log_backup_databases(paths.data_dir))
    estimate_without_photo = backup_bundle._backup_required_space(databases)
    image = Image.frombytes(
        "RGB",
        (1600, 1200),
        random.Random(0).randbytes(1600 * 1200 * 3),
    )
    image_data = io.BytesIO()
    image.save(image_data, format="JPEG", quality=80)
    photo_data = image_data.getvalue()

    with (
        closing(connect_work_log(paths.work_log_db_path)) as work_log,
        work_log_transaction(work_log),
    ):
        work_log.execute(
            "INSERT INTO incidents VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "incident",
                "client",
                "2026-04-01 00:00:00",
                "2026-04-01 01:00:00",
                "対応",
                1,
                "staff",
                "担当",
                "2026-04-01 00:00:00",
                "2026-04-01 00:00:00",
            ),
        )
        work_log.execute(
            "INSERT INTO incident_photos VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "photo",
                "incident",
                photo_data,
                "jpeg",
                10,
                10,
                len(photo_data),
                hashlib.sha256(photo_data).hexdigest(),
                "photo.jpg",
                None,
                "",
                0,
                0,
            ),
        )

    estimate_with_photo = backup_bundle._backup_required_space(databases)
    assert estimate_with_photo - estimate_without_photo >= len(photo_data)


def test_includes_committed_wal_content_without_changing_current_databases(
    tmp_path: Path,
) -> None:
    paths, databases, output = _setup(tmp_path)
    with (
        closing(sqlite3.connect(paths.common_db_path, autocommit=True)) as common,
        closing(sqlite3.connect(databases["example"].path, autocommit=True)) as example,
    ):
        for connection in (common, example):
            connection.execute("PRAGMA wal_autocheckpoint = 0")
        common.execute(
            "INSERT INTO staff (staff_id, display_name, is_active) VALUES (?, '担当A', 1)",
            (STAFF_ID,),
        )
        example.execute("INSERT INTO item VALUES ('WAL 内のデータ')")
        before = {path: _digest(path) for path in (paths.common_db_path, databases["example"].path)}

        _create(databases, output / "backup.zip")

        after = {path: _digest(path) for path in before}
    assert after == before
    extracted = tmp_path / "extracted"
    with zipfile.ZipFile(output / "backup.zip") as archive:
        archive.extractall(extracted)
    with closing(sqlite3.connect(extracted / "common.db")) as common:
        assert common.execute("SELECT staff_id FROM staff").fetchall() == [(STAFF_ID,)]
    with closing(sqlite3.connect(extracted / "example.db")) as example:
        assert example.execute("SELECT value FROM item ORDER BY rowid").fetchall() == [
            ("検針",),
            ("WAL 内のデータ",),
        ]
        assert example.execute("PRAGMA journal_mode").fetchone() == ("delete",)
    assert not list(extracted.glob("*-wal"))


def test_refuses_to_overwrite_existing_destination(tmp_path: Path) -> None:
    _paths, databases, output = _setup(tmp_path)
    destination = output / "backup.zip"
    destination.write_bytes("既存".encode())

    with pytest.raises(BackupBundleError, match="上書きしません"):
        _create(databases, destination)

    assert destination.read_bytes() == "既存".encode()
    assert list(output.iterdir()) == [destination]


@pytest.mark.parametrize("stage", ["capture", "validate", "common", "write", "verify", "replace"])
def test_failure_at_any_stage_leaves_no_artifact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stage: str
) -> None:
    failing = stage if stage in {"validate", "common"} else None
    paths, databases, output = _setup(tmp_path, fail=failing)
    destination = output / "backup.zip"
    verify = inspect_bundle_archive
    real_verify = inspect_bundle_archive

    if stage == "capture":
        monkeypatch.setattr(
            backup_bundle,
            "_capture_database",
            lambda *_args: (_ for _ in ()).throw(OSError("容量不足")),
        )
    elif stage == "write":
        real_write = backup_bundle._write_archive

        def failing_write(partial: Path, *args) -> None:
            real_write(partial, *args)
            raise OSError("書込み失敗")

        monkeypatch.setattr(backup_bundle, "_write_archive", failing_write)
    elif stage == "verify":

        def failing_verify(path: Path) -> BundleManifest:
            real_verify(path)
            raise BackupBundleError("再検査失敗")

        verify = failing_verify
    elif stage == "replace":
        monkeypatch.setattr(
            backup_bundle.os, "replace", lambda *_args: (_ for _ in ()).throw(OSError("確定失敗"))
        )
    before = {path: _digest(path) for path in (paths.common_db_path, databases["example"].path)}

    with pytest.raises(BackupBundleError):
        create_backup_bundle(
            destination,
            databases,
            kind="user",
            app_version="0.3.0",
            now=lambda: NOW,
            verify=verify,
        )

    assert list(output.iterdir()) == []
    assert {path: _digest(path) for path in before} == before


def test_rejects_a_verified_archive_that_differs_from_the_manifest(tmp_path: Path) -> None:
    _paths, databases, output = _setup(tmp_path)

    def other_manifest(path: Path) -> BundleManifest:
        manifest = inspect_bundle_archive(path)
        return manifest.model_copy(update={"kind": "automatic"})

    with pytest.raises(BackupBundleError, match="一致しません"):
        _create(databases, output / "backup.zip", verify=other_manifest)

    assert list(output.iterdir()) == []


def test_rejects_invalid_requests_without_creating_files(tmp_path: Path) -> None:
    paths, databases, output = _setup(tmp_path)
    without_common = {key: value for key, value in databases.items() if key != "common"}

    with pytest.raises(BackupBundleError, match="共通 DB の登録"):
        _create(without_common, output / "a.zip")
    with pytest.raises(BackupBundleError, match="フォルダー"):
        _create(databases, output / "missing" / "a.zip")
    with pytest.raises(BackupBundleError, match="タイムゾーン"):
        _create(databases, output / "a.zip", now=lambda: datetime(2026, 12, 1))
    with pytest.raises(BackupBundleError, match="同じ"):
        _create(databases, databases["example"].path)
    paths.common_db_path.unlink()
    with pytest.raises(BackupBundleError, match="共通 DB がありません"):
        _create(databases, output / "a.zip")

    assert list(output.iterdir()) == []


def test_rejects_orphan_sidecar_of_application_database(tmp_path: Path) -> None:
    _paths, databases, output = _setup(tmp_path, with_app=False)
    databases["example"].path.parent.mkdir(parents=True)
    Path(f"{databases['example'].path}-wal").write_bytes(b"orphan")

    with pytest.raises(BackupBundleError, match="関連ファイル"):
        _create(databases, output / "a.zip")

    assert list(output.iterdir()) == []


def test_common_backup_database_accepts_supported_schema_versions(tmp_path: Path) -> None:
    path = tmp_path / "common.db"
    create_database(path)
    database = common_backup_database(path)

    assert database.read_schema_version(path) == SCHEMA_VERSION
    database.migrate_candidate(path)
    database.validate_candidate(path)
    database.validate_against_common(path, path)
    with closing(open_database(path)) as conn:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.execute("UPDATE common_settings SET timezone = 'Invalid/Zone'")
    with pytest.raises(Exception, match="タイムゾーン"):
        database.validate_candidate(path)
    with closing(sqlite3.connect(path, autocommit=True)) as conn:
        conn.execute("PRAGMA user_version = 3")
    with pytest.raises(ValueError, match="対応していません"):
        database.migrate_candidate(path)


def test_inspect_accepts_a_consistent_archive(tmp_path: Path) -> None:
    path = tmp_path / "ok.zip"
    _write_zip(path, _good_entries())

    assert inspect_bundle_archive(path).databases[0].size == 4


@pytest.mark.parametrize(
    "case",
    [
        "not-zip",
        "missing-manifest",
        "extra-file",
        "traversal",
        "absolute",
        "directory",
        "duplicate",
        "missing-database",
        "size",
        "content",
        "bad-manifest",
        "no-common",
    ],
)
def test_inspect_rejects_malformed_archives(tmp_path: Path, case: str) -> None:
    path = tmp_path / "bad.zip"
    entries = _good_entries()
    if case == "not-zip":
        path.write_bytes(b"not a zip")
    else:
        if case == "missing-manifest":
            entries = entries[1:]
        elif case == "extra-file":
            entries.append(("notes.txt", b"x"))
        elif case == "traversal":
            entries.append(("../common.db", b"x"))
        elif case == "absolute":
            entries.append(("/common.db", b"x"))
        elif case == "directory":
            entries.append(("databases/", b""))
        elif case == "duplicate":
            entries.append(("common.db", b"data"))
        elif case == "missing-database":
            entries = entries[:1]
        elif case == "size":
            entries[1] = ("common.db", b"data!")
        elif case == "content":
            entries[1] = ("common.db", b"DATA")
        elif case == "bad-manifest":
            entries[0] = (MANIFEST_NAME, b"{}")
        elif case == "no-common":
            manifest = json.loads(entries[0][1])
            manifest["databases"][0].update(database_id="example", archive_path="example.db")
            entries = [(MANIFEST_NAME, json.dumps(manifest).encode()), ("example.db", b"data")]
        _write_zip(path, entries)

    with pytest.raises(BackupBundleError):
        inspect_bundle_archive(path)


def test_inspect_stops_reading_entries_that_exceed_the_declared_size(tmp_path: Path) -> None:
    path = tmp_path / "oversized.zip"
    entries = _good_entries()
    _write_zip(path, entries)
    manifest = json.loads(entries[0][1])
    manifest["databases"][0]["size"] = 2
    manifest["databases"][0]["sha256"] = hashlib.sha256(b"da").hexdigest()
    _write_zip(path, [(MANIFEST_NAME, json.dumps(manifest).encode()), entries[1]])

    with pytest.raises(BackupBundleError, match="サイズ"):
        inspect_bundle_archive(path)


def test_bundle_database_model_is_immutable_and_strict() -> None:
    item = BundleDatabase(
        database_id="common",
        archive_path="common.db",
        schema_version=1,
        sha256="a" * 64,
        size=1,
    )

    with pytest.raises(Exception, match="frozen"):
        item.size = 2  # type: ignore[misc]
