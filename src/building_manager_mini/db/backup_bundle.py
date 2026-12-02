from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
import stat
import zipfile
from collections.abc import Callable, Mapping
from contextlib import closing, suppress
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from building_manager_mini.core.application_contracts import (
    BackupDatabase,
    validate_backup_databases,
)
from building_manager_mini.core.backup_bundle import (
    BUNDLE_FORMAT,
    BUNDLE_FORMAT_VERSION,
    COMMON_DATABASE_ID,
    MANIFEST_NAME,
    BackupBundleError,
    BundleDatabase,
    BundleKind,
    BundleManifest,
    bundle_archive_path,
    format_manifest_datetime,
    inspect_bundle_archive,
    serialize_manifest,
)
from building_manager_mini.core.settings_contracts import CommonSettingsError
from building_manager_mini.db.backup_bundle_restore import (
    DiskUsage,
    database_size,
    require_available_space,
)
from building_manager_mini.db.migrations import (
    SCHEMA_VERSION,
    migrate_schema,
    validate_supported_schema,
)

_SIDECARS = ("-wal", "-shm", "-journal")
_COPY_CHUNK_BYTES = 1024 * 1024
_BUSY_TIMEOUT_MS = 5000
_ARCHIVE_OVERHEAD_BYTES = 1024 * 1024
_ARCHIVE_ENTRY_OVERHEAD_BYTES = 1024


def common_backup_database(path: Path) -> BackupDatabase:
    """共通 DB (必須収録) のバックアップ対象登録。"""

    def read_schema_version(candidate: Path) -> int:
        with closing(_open_readonly(candidate)) as connection:
            return _user_version(connection)

    def migrate_candidate(candidate: Path) -> None:
        with closing(sqlite3.connect(candidate, autocommit=True)) as connection:
            row = connection.execute("PRAGMA user_version").fetchone()
            version = None if row is None else row[0]
            if type(version) is not int or version not in {1, SCHEMA_VERSION}:
                raise ValueError(f"共通 DB のスキーマ版 {version} は復元に対応していません。")
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("PRAGMA busy_timeout = 5000")
            migrate_schema(connection)

    def validate_candidate(candidate: Path) -> None:
        with closing(_open_readonly(candidate)) as connection:
            validate_supported_schema(connection)

    return BackupDatabase(
        path=path,
        read_schema_version=read_schema_version,
        migrate_candidate=migrate_candidate,
        validate_candidate=validate_candidate,
        validate_against_common=lambda _candidate, _common: None,
    )


def _open_readonly(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, autocommit=True)
    try:
        connection.execute("PRAGMA query_only = ON")
        connection.execute(f"PRAGMA busy_timeout = {_BUSY_TIMEOUT_MS}")
    except BaseException:
        connection.close()
        raise
    return connection


def _user_version(connection: sqlite3.Connection) -> int:
    row = connection.execute("PRAGMA user_version").fetchone()
    if row is None or type(row[0]) is not int:
        raise ValueError("DB のスキーマ版を確認できません。")
    return row[0]


def _require_regular_file(path: Path) -> None:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise OSError(f"DB が通常の単独ファイルではありません: {path}")


def _exists(path: Path) -> bool:
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    return True


def _require_no_sidecars(path: Path) -> None:
    for suffix in _SIDECARS:
        sidecar = Path(f"{path}{suffix}")
        if _exists(sidecar):
            raise BackupBundleError(f"取得した DB に関連ファイルが残っています: {sidecar}")


def _capture_database(source: Path, snapshot: Path) -> None:
    """現行 DB を変更せず、確定済みの内容を単独ファイルとして取得する。"""
    with (
        closing(_open_readonly(source)) as reader,
        closing(sqlite3.connect(snapshot, autocommit=True)) as writer,
    ):
        reader.backup(writer)
        mode = writer.execute("PRAGMA journal_mode = DELETE").fetchone()
        if mode is None or str(mode[0]).lower() != "delete":
            raise BackupBundleError(f"取得した DB を単独ファイルにできません: {snapshot}")
    _require_no_sidecars(snapshot)


def _file_digest(path: Path) -> tuple[int, str]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as stream:
        while chunk := stream.read(_COPY_CHUNK_BYTES):
            size += len(chunk)
            digest.update(chunk)
    return size, digest.hexdigest()


def _backup_required_space(databases: Mapping[str, BackupDatabase]) -> int:
    sizes = {identifier: database_size(database.path) for identifier, database in databases.items()}
    snapshot_bytes = sum(sizes.values())
    validation_snapshot_bytes = sizes[COMMON_DATABASE_ID] if len(databases) > 1 else 0
    archive_overhead = max(
        _ARCHIVE_OVERHEAD_BYTES + _ARCHIVE_ENTRY_OVERHEAD_BYTES * (len(databases) + 1),
        snapshot_bytes // 100,
    )
    archive_bytes = snapshot_bytes + archive_overhead
    return snapshot_bytes + validation_snapshot_bytes + archive_bytes


def _write_archive(
    partial: Path,
    manifest: BundleManifest,
    snapshots: Mapping[str, Path],
    modified: datetime,
) -> None:
    timestamp = modified.astimezone(UTC).timetuple()[:6]
    with partial.open("xb") as output:
        with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            info = zipfile.ZipInfo(MANIFEST_NAME, timestamp)
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, serialize_manifest(manifest))
            for item in manifest.databases:
                info = zipfile.ZipInfo(item.archive_path, timestamp)
                info.compress_type = zipfile.ZIP_DEFLATED
                info.file_size = item.size
                with (
                    snapshots[item.database_id].open("rb") as source,
                    archive.open(info, "w") as entry,
                ):
                    shutil.copyfileobj(source, entry, _COPY_CHUNK_BYTES)
        output.flush()
        os.fsync(output.fileno())


def create_backup_bundle(
    destination: Path,
    databases: Mapping[str, BackupDatabase],
    *,
    kind: BundleKind,
    app_version: str,
    now: Callable[[], datetime],
    verify: Callable[[Path], BundleManifest] = inspect_bundle_archive,
    disk_usage: DiskUsage = shutil.disk_usage,
) -> BundleManifest:
    """共通 DB (必須) と作成済みのアプリ DB を 1 つの ZIP に収める。

    現行 DB は読取専用で開いて取得するだけで変更しない。全体ロックと書込み禁止は呼び出し側で
    確保する。`databases` には共通 DB を必ず含め、検査関数は不正を ValueError で通知する。
    """
    destination = destination.absolute()
    partial = destination.with_name(f"{destination.name}.{uuid4().hex}.partial")
    try:
        if COMMON_DATABASE_ID not in databases:
            raise BackupBundleError("バックアップには共通 DB の登録が必要です。")
        validate_backup_databases(databases, reserved=frozenset())
        if not destination.parent.is_dir():
            raise BackupBundleError(f"保存先のフォルダーがありません: {destination.parent}")
        if destination in {database.path.absolute() for database in databases.values()}:
            raise BackupBundleError("保存先が対象 DB と同じです。")
        if _exists(destination):
            raise BackupBundleError(
                f"保存先に同名のファイルがあるため上書きしません: {destination}"
            )
        if not _exists(databases[COMMON_DATABASE_ID].path):
            raise BackupBundleError(f"共通 DB がありません: {databases[COMMON_DATABASE_ID].path}")
        required_space = _backup_required_space(databases)
        require_available_space(
            destination.parent,
            required_space,
            disk_usage=disk_usage,
        )

        created = now()
        created_at = format_manifest_datetime(created)
        ordered = [COMMON_DATABASE_ID, *sorted(set(databases) - {COMMON_DATABASE_ID})]
        with TemporaryDirectory(prefix=".backup-bundle-", dir=destination.parent) as directory:
            workspace = Path(directory)
            snapshots: dict[str, Path] = {}
            for identifier in ordered:
                source = databases[identifier].path
                if not _exists(source):
                    if identifier == COMMON_DATABASE_ID:
                        raise BackupBundleError(f"共通 DB がありません: {source}")
                    for suffix in _SIDECARS:
                        if _exists(Path(f"{source}{suffix}")):
                            raise BackupBundleError(
                                f"本体 DB がなく関連ファイルだけが残っています: {source}{suffix}"
                            )
                    continue
                _require_regular_file(source)
                snapshot = workspace / bundle_archive_path(identifier)
                _capture_database(source, snapshot)
                snapshots[identifier] = snapshot

            entries: list[BundleDatabase] = []
            for identifier, snapshot in snapshots.items():
                database = databases[identifier]
                version = database.read_schema_version(snapshot)
                database.validate_candidate(snapshot)
                size, digest = _file_digest(snapshot)
                if size <= 0:
                    raise BackupBundleError(f"取得した DB が空です: {identifier}")
                entries.append(
                    BundleDatabase(
                        database_id=identifier,
                        archive_path=bundle_archive_path(identifier),
                        schema_version=version,
                        sha256=digest,
                        size=size,
                    )
                )
            common_snapshot = snapshots[COMMON_DATABASE_ID]
            common_validation_snapshot = common_snapshot
            if len(snapshots) > 1:
                common_validation_snapshot = workspace / ".common-validation.db"
                _capture_database(common_snapshot, common_validation_snapshot)
                databases[COMMON_DATABASE_ID].migrate_candidate(common_validation_snapshot)
                databases[COMMON_DATABASE_ID].validate_candidate(common_validation_snapshot)
            for identifier, snapshot in snapshots.items():
                databases[identifier].validate_against_common(
                    snapshot,
                    common_validation_snapshot,
                )

            manifest = BundleManifest(
                format=BUNDLE_FORMAT,
                format_version=BUNDLE_FORMAT_VERSION,
                kind=kind,
                created_at=created_at,
                app_version=app_version,
                databases=entries,
            )
            _write_archive(partial, manifest, snapshots, created)
            if verify(partial) != manifest:
                raise BackupBundleError("作成した ZIP の内容が manifest と一致しません。")
            if _exists(destination):
                raise BackupBundleError(
                    f"保存先に同名のファイルがあるため上書きしません: {destination}"
                )
            os.replace(partial, destination)
            return manifest
    except BackupBundleError:
        raise
    except (OSError, sqlite3.Error, ValueError, TypeError, CommonSettingsError) as error:
        raise BackupBundleError(f"バックアップ ZIP を作成できません: {error}") from error
    finally:
        with suppress(FileNotFoundError):
            partial.unlink()
