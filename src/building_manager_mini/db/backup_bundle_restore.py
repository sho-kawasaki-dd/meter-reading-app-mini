from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
import stat
import zipfile
import zlib
from collections.abc import Callable, Mapping
from contextlib import closing
from dataclasses import dataclass, replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import MappingProxyType
from typing import Protocol
from uuid import UUID, uuid4

from building_manager_mini.core.application_contracts import (
    BackupDatabase,
    validate_backup_databases,
)
from building_manager_mini.core.backup_bundle import (
    COMMON_DATABASE_ID,
    BackupBundleError,
    BundleDatabase,
    BundleDatabasePreview,
    BundleLineageChoiceRequired,
    BundleManifest,
    BundleRestorePreview,
    inspect_bundle_archive,
)
from building_manager_mini.core.settings_contracts import CommonSettingsError
from building_manager_mini.db.migrations import open_database_readonly

_CHUNK_BYTES = 1024 * 1024
_SIDECARS = ("-wal", "-shm", "-journal")
_DEFAULT_MARGIN_BYTES = 1024 * 1024
_DEFAULT_MARGIN_RATIO = 0.1


class DiskUsageResult(Protocol):
    @property
    def free(self) -> int: ...


type DiskUsage = Callable[[Path], DiskUsageResult]
type BusinessDateDependencies = Mapping[str, Callable[[], bool]]


@dataclass(frozen=True, slots=True)
class _ArchiveIdentity:
    device: int
    inode: int
    size: int
    modified_ns: int
    sha256: str


@dataclass(slots=True)
class PreparedBundleRestore:
    """復元プレビューと一時候補。使用後は close で候補ファイルを破棄する。"""

    source_path: Path
    workspace_parent: Path
    preview: BundleRestorePreview
    candidate_paths: Mapping[str, Path]
    preserved_database_digests: Mapping[str, str]
    lineage_choices: Mapping[str, str]
    lineage_assignments: Mapping[str, str]
    archive_identity: _ArchiveIdentity
    _temporary_directory: TemporaryDirectory[str]

    def close(self) -> None:
        self._temporary_directory.cleanup()

    def __enter__(self) -> PreparedBundleRestore:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()


def _regular_file(path: Path) -> os.stat_result:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise BackupBundleError(f"通常の単独ファイルではありません: {path}")
    return info


def _file_exists(path: Path) -> bool:
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    return True


def _archive_identity(path: Path) -> _ArchiveIdentity:
    info = _regular_file(path)
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        before = os.fstat(stream.fileno())
        while chunk := stream.read(_CHUNK_BYTES):
            digest.update(chunk)
        after = os.fstat(stream.fileno())
    final = _regular_file(path)
    signature_before = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
    signature_open_before = (
        before.st_dev,
        before.st_ino,
        before.st_size,
        before.st_mtime_ns,
    )
    signature_open_after = (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
    signature_final = (final.st_dev, final.st_ino, final.st_size, final.st_mtime_ns)
    if not (signature_before == signature_open_before == signature_open_after == signature_final):
        raise BackupBundleError(f"検査中にバックアップ ZIP が変更されました: {path}")
    return _ArchiveIdentity(*signature_final, digest.hexdigest())


def _database_size(path: Path) -> int:
    if not _file_exists(path):
        if any(_file_exists(Path(f"{path}{suffix}")) for suffix in _SIDECARS):
            raise BackupBundleError(f"本体 DB がなく関連ファイルだけが残っています: {path}")
        return 0
    total = _regular_file(path).st_size
    for suffix in _SIDECARS:
        sidecar = Path(f"{path}{suffix}")
        if _file_exists(sidecar):
            total += _regular_file(sidecar).st_size
    return total


def _revalidation_preview(preview: BundleRestorePreview) -> BundleRestorePreview:
    return replace(
        preview,
        databases=tuple(
            replace(database, size=0) if not database.will_replace else database
            for database in preview.databases
        ),
    )


def _database_content_digest(path: Path) -> str:
    digest = hashlib.sha256()
    uri = f"{path.resolve().as_uri()}?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as connection:
        for pragma in ("application_id", "user_version"):
            value = connection.execute(f"PRAGMA {pragma}").fetchone()[0]
            digest.update(f"{pragma}={value}\n".encode("ascii"))
        for statement in connection.iterdump():
            digest.update(statement.encode("utf-8"))
            digest.update(b"\n")
    return digest.hexdigest()


def database_size(path: Path) -> int:
    """DB 本体と SQLite 関連ファイルの合計サイズを返す。"""
    return _database_size(path)


def require_available_space(
    data_root: Path,
    required_bytes: int,
    *,
    disk_usage: DiskUsage = shutil.disk_usage,
    safety_margin_bytes: int = _DEFAULT_MARGIN_BYTES,
    safety_margin_ratio: float = _DEFAULT_MARGIN_RATIO,
) -> int:
    """候補・保全・バックアップ用の空き容量を確認し、必要量を返す。"""
    if required_bytes < 0 or safety_margin_bytes < 0 or not 0 <= safety_margin_ratio < 1:
        raise ValueError("空き容量の必要量または安全マージンが不正です。")
    if not data_root.is_dir():
        raise BackupBundleError(f"一時候補の保存先がありません: {data_root}")
    required = required_bytes + max(safety_margin_bytes, int(required_bytes * safety_margin_ratio))
    available = disk_usage(data_root).free
    if type(available) is not int or available < required:
        raise BackupBundleError(
            f"復元に必要な空き容量がありません (必要: {required} bytes、空き: {available} bytes)。"
        )
    return required


def _file_signature(path: Path) -> tuple[int, int, int, int] | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise BackupBundleError(f"通常の単独ファイルではありません: {path}")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _snapshot_current_database(source: Path, destination: Path) -> Path:
    sources = (source, *(Path(f"{source}{suffix}") for suffix in _SIDECARS))
    before = tuple(_file_signature(path) for path in sources)
    if before[0] is None:
        raise BackupBundleError(f"現行 DB がありません: {source}")
    journal = before[-1]
    if journal is not None and journal[2] > 0:
        raise BackupBundleError(f"未処理のロールバックジャーナルがあるため検査できません: {source}")

    shutil.copyfile(source, destination)
    wal_signature = before[1]
    wal_path = Path(f"{source}-wal")
    if wal_signature is not None:
        shutil.copyfile(wal_path, Path(f"{destination}-wal"))
    if tuple(_file_signature(path) for path in sources) != before:
        raise BackupBundleError(f"検査中に現行 DB が変更されました: {source}")
    return destination


def _required_space(
    manifest: BundleManifest,
    databases: Mapping[str, BackupDatabase],
    *,
    margin_bytes: int,
    margin_ratio: float,
) -> int:
    if margin_bytes < 0 or not 0 <= margin_ratio < 1:
        raise ValueError("空き容量の安全マージン設定が不正です。")

    included_ids = {item.database_id for item in manifest.databases}
    extraction = sum(item.size for item in manifest.databases)
    current_sizes: dict[str, int] = {}
    for identifier, database in databases.items():
        if identifier in included_ids and not _file_exists(database.path):
            current_sizes[identifier] = sum(
                _regular_file(sidecar).st_size
                for suffix in _SIDECARS
                if _file_exists(sidecar := Path(f"{database.path}{suffix}"))
            )
        else:
            current_sizes[identifier] = _database_size(database.path)
    preserved_snapshots = sum(
        size for identifier, size in current_sizes.items() if identifier not in included_ids
    )
    safety_copies = sum(
        current_sizes[item.database_id]
        for item in manifest.databases
        if item.database_id in current_sizes
    )
    automatic_bundle = (
        sum(current_sizes.values()) if _file_exists(databases[COMMON_DATABASE_ID].path) else 0
    )
    return extraction + preserved_snapshots + safety_copies + automatic_bundle


def _extract_database(archive: zipfile.ZipFile, item: BundleDatabase, destination: Path) -> None:
    digest = hashlib.sha256()
    size = 0
    try:
        with archive.open(item.archive_path) as source, destination.open("xb") as output:
            while chunk := source.read(_CHUNK_BYTES):
                size += len(chunk)
                if size > item.size:
                    raise BackupBundleError(
                        f"展開サイズが manifest を超えました: {item.database_id}"
                    )
                output.write(chunk)
                digest.update(chunk)
            output.flush()
            os.fsync(output.fileno())
    except BackupBundleError:
        raise
    except (OSError, RuntimeError, zipfile.BadZipFile, zlib.error, EOFError) as error:
        raise BackupBundleError(f"ZIP 内の DB を展開できません: {item.database_id}") from error
    if size != item.size or digest.hexdigest() != item.sha256:
        raise BackupBundleError(
            f"展開した DB のサイズまたは SHA-256 が一致しません: {item.database_id}"
        )


def _normalize_candidate(path: Path) -> None:
    with closing(sqlite3.connect(path, autocommit=True)) as connection:
        connection.execute("PRAGMA busy_timeout = 5000")
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        mode = connection.execute("PRAGMA journal_mode = DELETE").fetchone()
        if mode is None or str(mode[0]).lower() != "delete":
            raise BackupBundleError(f"復元候補を単独ファイルにできません: {path}")
    for suffix in _SIDECARS:
        sidecar = Path(f"{path}{suffix}")
        if _file_exists(sidecar):
            raise BackupBundleError(f"復元候補に関連ファイルが残っています: {sidecar}")


def _schema_version(database: BackupDatabase, path: Path) -> int:
    version = database.read_schema_version(path)
    if type(version) is not int or version <= 0:
        raise BackupBundleError(f"DB のスキーマ版が不正です: {path}")
    return version


def _record_counts(path: Path) -> tuple[tuple[str, int], ...]:
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as connection:
        connection.execute("PRAGMA query_only = ON")
        tables = [
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' "
                "AND name NOT GLOB 'sqlite_*' ORDER BY name"
            )
        ]
        counts: list[tuple[str, int]] = []
        for name in tables:
            quoted_name = '"' + name.replace('"', '""') + '"'
            row = connection.execute(f"SELECT count(*) FROM {quoted_name}").fetchone()
            if row is None or type(row[0]) is not int or row[0] < 0:
                raise BackupBundleError(f"DB の件数を取得できません: {name}")
            counts.append((name, row[0]))
        return tuple(counts)


def _common_timezone(path: Path) -> str:
    with closing(open_database_readonly(path)) as connection:
        row = connection.execute(
            "SELECT timezone FROM common_settings WHERE singleton = 1"
        ).fetchone()
    if row is None or not isinstance(row[0], str):
        raise BackupBundleError(f"共通 DB の業務タイムゾーンを取得できません: {path}")
    return row[0]


def _validate_dependencies(
    dependencies: BusinessDateDependencies,
    database_ids: set[str],
) -> None:
    if set(dependencies) - database_ids:
        raise BackupBundleError("業務日依存データ判定の DB 登録が一致しません。")
    if any(not callable(check) for check in dependencies.values()):
        raise BackupBundleError("業務日依存データ判定の登録が不正です。")


def prepare_restore_bundle(
    source_path: Path,
    databases: Mapping[str, BackupDatabase],
    data_root: Path,
    *,
    business_date_dependencies: BusinessDateDependencies,
    disk_usage: DiskUsage = shutil.disk_usage,
    safety_margin_bytes: int = _DEFAULT_MARGIN_BYTES,
    safety_margin_ratio: float = _DEFAULT_MARGIN_RATIO,
    expected_archive_identity: _ArchiveIdentity | None = None,
    expected_archive_sha256: str | None = None,
    lineage_choices: Mapping[str, str] | None = None,
    lineage_assignments: Mapping[str, str] | None = None,
    allow_missing_lineage: bool = False,
) -> PreparedBundleRestore:
    """ZIP を検査し、現行 DB を変更せずに移行・業務検査済み候補とプレビューを作る。"""
    temporary_directory: TemporaryDirectory[str] | None = None
    try:
        validate_backup_databases(databases, reserved=frozenset())
        if COMMON_DATABASE_ID not in databases:
            raise BackupBundleError("復元には共通 DB の登録が必要です。")
        _validate_dependencies(business_date_dependencies, set(databases) - {COMMON_DATABASE_ID})
        choices = dict(lineage_choices or {})
        expected_lineage_ids = dict(lineage_assignments or {})
        if set(choices) - set(databases) or set(expected_lineage_ids) - set(databases):
            raise BackupBundleError("系統 ID の復元指定が登録 DB と一致しません。")
        if any(choice not in {"same", "separate"} for choice in choices.values()):
            raise BackupBundleError("系統の扱いの選択が不正です。")

        source = source_path.absolute()
        archive_identity = _archive_identity(source)
        if (
            expected_archive_sha256 is not None
            and archive_identity.sha256 != expected_archive_sha256
        ):
            raise BackupBundleError(
                "系統の確認後に復元元 ZIP が変更されました。再選択してください。"
            )
        if expected_archive_identity is not None and archive_identity != expected_archive_identity:
            raise BackupBundleError(
                "プレビュー後に復元元 ZIP が変更されました。再選択してください。"
            )
        manifest = inspect_bundle_archive(source, verify_content=False)
        archive_database_ids = {item.database_id for item in manifest.databases}
        if set(choices) - archive_database_ids or set(expected_lineage_ids) - archive_database_ids:
            raise BackupBundleError("系統 ID の復元指定が ZIP の収録 DB と一致しません。")
        unknown = sorted({item.database_id for item in manifest.databases} - set(databases))
        if unknown:
            raise BackupBundleError(f"未登録の DB が ZIP に含まれています: {unknown[0]}")

        required = _required_space(
            manifest,
            databases,
            margin_bytes=safety_margin_bytes,
            margin_ratio=safety_margin_ratio,
        )
        require_available_space(
            data_root,
            required,
            disk_usage=disk_usage,
            safety_margin_bytes=safety_margin_bytes,
            safety_margin_ratio=safety_margin_ratio,
        )

        temporary_directory = TemporaryDirectory(prefix=".restore-bundle-", dir=data_root)
        workspace = Path(temporary_directory.name)
        candidate_paths: dict[str, Path] = {}
        preview_databases: list[BundleDatabasePreview] = []
        assigned_lineage_ids: dict[str, str] = {}
        with zipfile.ZipFile(source) as archive:
            for item in manifest.databases:
                candidate = workspace / f"{item.database_id}.db"
                _extract_database(archive, item, candidate)
                candidate_paths[item.database_id] = candidate

        if _archive_identity(source) != archive_identity:
            raise BackupBundleError("検査中にバックアップ ZIP が変更されました。")

        for item in manifest.databases:
            database = databases[item.database_id]
            candidate = candidate_paths[item.database_id]
            if item.database_id in choices and database.read_lineage_id is None:
                raise BackupBundleError(
                    f"系統 ID を扱えない DB に系統の選択が指定されています: {item.database_id}"
                )
            source_version = _schema_version(database, candidate)
            if source_version != item.schema_version:
                raise BackupBundleError(
                    f"manifest と DB のスキーマ版が一致しません: {item.database_id}"
                )
            database.migrate_candidate(candidate)
            _normalize_candidate(candidate)
            if database.read_lineage_id is not None and database.assign_lineage_id is not None:
                candidate_lineage_id = database.read_lineage_id(candidate)
                if candidate_lineage_id is None and not allow_missing_lineage:
                    choice = choices.get(item.database_id)
                    current_lineage_id = (
                        database.read_lineage_id(database.path)
                        if _file_exists(database.path)
                        else None
                    )
                    if choice is None:
                        raise BundleLineageChoiceRequired(
                            item.database_id, current_lineage_id, archive_identity.sha256
                        )
                    if choice == "same":
                        if current_lineage_id is None:
                            raise BackupBundleError(
                                "現行 DB に系統 UUID がないため、同じ系統は選択できません。"
                            )
                        assigned_id = current_lineage_id
                    else:
                        assigned_id = expected_lineage_ids.get(item.database_id, str(uuid4()))
                    try:
                        if str(UUID(assigned_id)) != assigned_id:
                            raise ValueError
                    except ValueError as error:
                        raise BackupBundleError("系統 UUID の形式が不正です。") from error
                    database.assign_lineage_id(candidate, assigned_id)
                    assigned_lineage_ids[item.database_id] = assigned_id
            candidate_version = _schema_version(database, candidate)
            database.validate_candidate(candidate)
            preview_databases.append(
                BundleDatabasePreview(
                    database_id=item.database_id,
                    source_schema_version=source_version,
                    candidate_schema_version=candidate_version,
                    size=item.size,
                    record_counts=_record_counts(candidate),
                    warnings=(
                        (f"スキーマ v{source_version} から v{candidate_version} へ移行します。",)
                        if source_version != candidate_version
                        else ()
                    ),
                    will_replace=True,
                )
            )

        common_candidate = candidate_paths[COMMON_DATABASE_ID]
        for item in manifest.databases:
            if item.database_id != COMMON_DATABASE_ID:
                databases[item.database_id].validate_against_common(
                    candidate_paths[item.database_id], common_candidate
                )

        preserved_ids = sorted(set(databases) - {item.database_id for item in manifest.databases})
        preserved_snapshots: dict[str, Path] = {}
        preserved_database_digests: dict[str, str] = {}
        dependent_preserved: list[str] = []
        for identifier in preserved_ids:
            database = databases[identifier]
            if not _file_exists(database.path):
                if any(_file_exists(Path(f"{database.path}{suffix}")) for suffix in _SIDECARS):
                    raise BackupBundleError(
                        f"復元対象外 DB の本体がなく関連ファイルだけが残っています: {database.path}"
                    )
                continue
            snapshot = _snapshot_current_database(
                database.path, workspace / f".current-{identifier}.db"
            )
            preserved_snapshots[identifier] = snapshot
            database.validate_candidate(snapshot)
            database.validate_against_common(snapshot, common_candidate)
            preserved_database_digests[identifier] = _database_content_digest(snapshot)
            dependency_check = business_date_dependencies.get(identifier)
            if dependency_check is None:
                raise BackupBundleError(f"復元対象外 DB の業務日依存を判定できません: {identifier}")
            has_dependencies = dependency_check()
            if type(has_dependencies) is not bool:
                raise BackupBundleError(f"業務日依存データの判定結果が不正です: {identifier}")
            if has_dependencies:
                dependent_preserved.append(identifier)

        if dependent_preserved:
            current_common = databases[COMMON_DATABASE_ID].path
            if not _file_exists(current_common):
                raise BackupBundleError(
                    "復元対象外 DB に業務日依存データがありますが、現行の共通 DB がなく"
                    "タイムゾーンを照合できません。"
                )
            common_snapshot = _snapshot_current_database(
                current_common, workspace / ".current-common.db"
            )
            databases[COMMON_DATABASE_ID].validate_candidate(common_snapshot)
            if _common_timezone(common_snapshot) != _common_timezone(common_candidate):
                raise BackupBundleError(
                    "復元対象外 DB に業務日依存データがあるため、"
                    "現行と異なる業務タイムゾーンの共通 DB は復元できません。"
                )

        for identifier in preserved_ids:
            snapshot = preserved_snapshots.get(identifier)
            preview_databases.append(
                BundleDatabasePreview(
                    database_id=identifier,
                    source_schema_version=(
                        _schema_version(databases[identifier], snapshot)
                        if snapshot is not None
                        else 0
                    ),
                    candidate_schema_version=(
                        _schema_version(databases[identifier], snapshot)
                        if snapshot is not None
                        else 0
                    ),
                    size=_database_size(snapshot) if snapshot is not None else 0,
                    record_counts=(_record_counts(snapshot) if snapshot is not None else ()),
                    warnings=("ZIP に含まれないため置換しません。",),
                    will_replace=False,
                )
            )

        current_exists = _file_exists(databases[COMMON_DATABASE_ID].path) and any(
            _file_exists(database.path) for database in databases.values()
        )
        preview = BundleRestorePreview(
            kind=manifest.kind,
            created_at=manifest.created_at,
            app_version=manifest.app_version,
            databases=tuple(
                sorted(
                    preview_databases,
                    key=lambda database: (
                        database.database_id != COMMON_DATABASE_ID,
                        database.database_id,
                    ),
                )
            ),
            replacement_database_ids=tuple(item.database_id for item in manifest.databases),
            preserved_database_ids=tuple(preserved_ids),
            will_create_automatic_backup=current_exists,
            archive_sha256=archive_identity.sha256,
            lineage_assignments=tuple(sorted(assigned_lineage_ids.items())),
        )
        return PreparedBundleRestore(
            source_path=source,
            workspace_parent=data_root,
            preview=preview,
            candidate_paths=MappingProxyType(candidate_paths),
            preserved_database_digests=MappingProxyType(preserved_database_digests),
            lineage_choices=MappingProxyType(choices),
            lineage_assignments=MappingProxyType(assigned_lineage_ids),
            archive_identity=archive_identity,
            _temporary_directory=temporary_directory,
        )
    except BackupBundleError:
        if temporary_directory is not None:
            temporary_directory.cleanup()
        raise
    except (
        OSError,
        sqlite3.Error,
        ValueError,
        TypeError,
        CommonSettingsError,
        zipfile.BadZipFile,
        zlib.error,
        EOFError,
    ) as error:
        if temporary_directory is not None:
            temporary_directory.cleanup()
        raise BackupBundleError(f"復元候補を検査できません: {error}") from error


def revalidate_restore_bundle(
    prepared: PreparedBundleRestore,
    databases: Mapping[str, BackupDatabase],
    *,
    business_date_dependencies: BusinessDateDependencies,
    disk_usage: DiskUsage = shutil.disk_usage,
) -> PreparedBundleRestore:
    """確定直前に同一 ZIP を再検査し、更新済み候補へ置き換える。"""
    try:
        refreshed = prepare_restore_bundle(
            prepared.source_path,
            databases,
            prepared.workspace_parent,
            business_date_dependencies=business_date_dependencies,
            disk_usage=disk_usage,
            expected_archive_identity=prepared.archive_identity,
            lineage_choices=prepared.lineage_choices,
            lineage_assignments=prepared.lineage_assignments,
        )
        if _revalidation_preview(refreshed.preview) != _revalidation_preview(prepared.preview):
            refreshed.close()
            raise BackupBundleError("復元候補がプレビュー時と異なります。再選択してください。")
        if refreshed.preserved_database_digests != prepared.preserved_database_digests:
            refreshed.close()
            raise BackupBundleError(
                "プレビュー後に復元対象外 DB が変更されました。再選択してください。"
            )
    except Exception:
        prepared.close()
        raise
    prepared.close()
    return refreshed
