from __future__ import annotations

import hashlib
import json
import ntpath
import re
import stat
import zipfile
import zlib
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, ValidationError, field_validator, model_validator

from building_manager_mini.core.settings_contracts import CommonSettingsError

BUNDLE_FORMAT = "building-manager-mini-backup"
BUNDLE_FORMAT_VERSION = 1
MANIFEST_NAME = "manifest.json"
COMMON_DATABASE_ID = "common"
MANIFEST_DATETIME_FORMAT = "%Y-%m-%d %H:%M:%S"

_MAX_MANIFEST_BYTES = 1024 * 1024
_READ_CHUNK_BYTES = 1024 * 1024
_IDENTIFIER = re.compile(r"[a-z][a-z0-9-]*\Z")
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_ARCHIVE_ERRORS = (
    zipfile.BadZipFile,
    OSError,
    RuntimeError,
    NotImplementedError,
    zlib.error,
    EOFError,
)

type BundleKind = Literal["user", "automatic"]
type RestoreSourceKind = Literal["bundle", "legacy_database"]

_SQLITE_HEADER = b"SQLite format 3\x00"
_ZIP_HEADERS = (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")


@dataclass(frozen=True, slots=True)
class BundleDatabasePreview:
    database_id: str
    source_schema_version: int
    candidate_schema_version: int
    size: int
    record_counts: tuple[tuple[str, int], ...]
    warnings: tuple[str, ...]
    will_replace: bool


@dataclass(frozen=True, slots=True)
class BundleRestorePreview:
    kind: BundleKind
    created_at: str
    app_version: str
    databases: tuple[BundleDatabasePreview, ...]
    replacement_database_ids: tuple[str, ...]
    preserved_database_ids: tuple[str, ...]
    will_create_automatic_backup: bool
    archive_sha256: str
    lineage_assignments: tuple[tuple[str, str], ...] = ()


class BackupBundleError(CommonSettingsError):
    pass


class BundleLineageChoiceRequired(BackupBundleError):
    def __init__(
        self, database_id: str, current_lineage_id: str | None, archive_sha256: str
    ) -> None:
        super().__init__("バックアップ DB に系統 UUID がありません。系統の扱いを選択してください。")
        self.database_id = database_id
        self.current_lineage_id = current_lineage_id
        self.archive_sha256 = archive_sha256


def classify_restore_source(path: Path) -> RestoreSourceKind:
    """拡張子とファイルヘッダーの両方を検査して復元元の形式を返す。"""
    try:
        info = path.lstat()
    except OSError as error:
        raise BackupBundleError(f"復元元ファイルを確認できません: {path} ({error})") from error
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise BackupBundleError(f"通常の単独ファイルではありません: {path}")

    try:
        with path.open("rb") as stream:
            header = stream.read(len(_SQLITE_HEADER))
    except OSError as error:
        raise BackupBundleError(f"復元元ファイルを読み込めません: {path} ({error})") from error

    suffix = path.suffix.casefold()
    if suffix == ".zip":
        if any(header.startswith(signature) for signature in _ZIP_HEADERS):
            return "bundle"
        if header.startswith(_SQLITE_HEADER):
            raise BackupBundleError("拡張子は ZIP ですが、内容は SQLite DB です。")
        raise BackupBundleError("拡張子は ZIP ですが、ZIP ヘッダーがありません。")
    if suffix == ".db":
        if header.startswith(_SQLITE_HEADER):
            return "legacy_database"
        if any(header.startswith(signature) for signature in _ZIP_HEADERS):
            raise BackupBundleError("拡張子は DB ですが、内容は ZIP です。")
        raise BackupBundleError("拡張子は DB ですが、SQLite ヘッダーがありません。")
    raise BackupBundleError("復元元は ZIP または旧検針 DB (.db) を指定してください。")


def bundle_archive_path(database_id: str) -> str:
    """識別名から決まる ZIP 内の固定パス。"""
    if _IDENTIFIER.fullmatch(database_id) is None:
        raise BackupBundleError(f"バックアップ対象 DB の識別名が不正です: {database_id}")
    return f"{database_id}.db"


class BundleDatabase(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    database_id: str
    archive_path: str
    schema_version: int
    sha256: str
    size: int

    @field_validator("database_id")
    @classmethod
    def _check_database_id(cls, value: str) -> str:
        if _IDENTIFIER.fullmatch(value) is None:
            raise ValueError("DB の識別名が不正です。")
        return value

    @field_validator("sha256")
    @classmethod
    def _check_sha256(cls, value: str) -> str:
        if _SHA256.fullmatch(value) is None:
            raise ValueError("SHA-256 は小文字 16 進 64 桁で指定してください。")
        return value

    @field_validator("schema_version", "size")
    @classmethod
    def _check_positive(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("スキーマ版とサイズは正の整数で指定してください。")
        return value

    @model_validator(mode="after")
    def _check_archive_path(self) -> Self:
        if self.archive_path != bundle_archive_path(self.database_id):
            raise ValueError(f"ZIP 内パスが識別名と一致しません: {self.archive_path}")
        return self


class BundleManifest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    format: Literal["building-manager-mini-backup"]
    format_version: Literal[1]
    kind: BundleKind
    created_at: str
    app_version: str
    databases: list[BundleDatabase]

    @field_validator("created_at")
    @classmethod
    def _check_created_at(cls, value: str) -> str:
        try:
            parsed = datetime.strptime(value, MANIFEST_DATETIME_FORMAT)
        except ValueError as error:
            raise ValueError(
                "作成時刻は UTC の YYYY-MM-DD HH:MM:SS 形式で指定してください。"
            ) from error
        if parsed.strftime(MANIFEST_DATETIME_FORMAT) != value:
            raise ValueError("作成時刻は UTC の YYYY-MM-DD HH:MM:SS 形式で指定してください。")
        return value

    @field_validator("app_version")
    @classmethod
    def _check_app_version(cls, value: str) -> str:
        if not value.strip() or value != value.strip() or len(value) > 64:
            raise ValueError("アプリ版は前後に空白のない 64 文字以内の文字列で指定してください。")
        return value

    @model_validator(mode="after")
    def _check_databases(self) -> Self:
        identifiers = [database.database_id for database in self.databases]
        if len(set(identifiers)) != len(identifiers):
            raise ValueError("DB の識別名が重複しています。")
        if COMMON_DATABASE_ID not in identifiers:
            raise ValueError("共通 DB が収録されていません。")
        return self

    def database(self, database_id: str) -> BundleDatabase | None:
        return next((item for item in self.databases if item.database_id == database_id), None)


def format_manifest_datetime(value: datetime) -> str:
    if value.tzinfo is None or value.utcoffset() is None:
        raise BackupBundleError("作成時刻にはタイムゾーン付きの日時を指定してください。")
    return value.astimezone(UTC).strftime(MANIFEST_DATETIME_FORMAT)


def serialize_manifest(manifest: BundleManifest) -> bytes:
    document = manifest.model_dump(mode="json")
    return (json.dumps(document, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def _reject_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"manifest に重複する項目があります: {key}")
        result[key] = value
    return result


def parse_manifest(data: bytes) -> BundleManifest:
    """未知キー・重複キー・型違いを拒否して manifest を読み込む。"""
    if len(data) > _MAX_MANIFEST_BYTES:
        raise BackupBundleError("manifest が大きすぎます。")
    try:
        document: object = json.loads(
            data.decode("utf-8"), object_pairs_hook=_reject_duplicate_keys
        )
        return BundleManifest.model_validate(document)
    except (UnicodeDecodeError, ValueError, ValidationError) as error:
        raise BackupBundleError(f"manifest が不正です: {error}") from error


def inspect_bundle_archive(path: Path, *, verify_content: bool = True) -> BundleManifest:
    """ZIP の項目と manifest・各 DB の実体 (サイズ・SHA-256) の一致を検査する。"""
    try:
        with zipfile.ZipFile(path) as archive:
            infos = archive.infolist()
            names = [info.filename for info in infos]
            if len(set(names)) != len(names):
                raise BackupBundleError("ZIP に同名の項目があります。")
            if any(info.is_dir() for info in infos):
                raise BackupBundleError("ZIP にディレクトリ項目があります。")
            if any(_unsafe_archive_name(name) for name in names):
                raise BackupBundleError("ZIP に絶対パスまたは規定外パスがあります。")
            by_name = {info.filename: info for info in infos}
            manifest_info = by_name.get(MANIFEST_NAME)
            if manifest_info is None:
                raise BackupBundleError("ZIP に manifest.json がありません。")
            if manifest_info.flag_bits & 0x1:
                raise BackupBundleError("暗号化された ZIP は復元できません。")
            if manifest_info.file_size > _MAX_MANIFEST_BYTES:
                raise BackupBundleError("manifest が大きすぎます。")
            with archive.open(manifest_info) as stream:
                manifest = parse_manifest(stream.read(_MAX_MANIFEST_BYTES + 1))
            expected = {MANIFEST_NAME, *(item.archive_path for item in manifest.databases)}
            unexpected = sorted(set(names) - expected)
            if unexpected:
                raise BackupBundleError(f"ZIP に manifest 外のファイルがあります: {unexpected[0]}")
            for item in manifest.databases:
                info = by_name.get(item.archive_path)
                if info is None:
                    raise BackupBundleError(f"ZIP に DB がありません: {item.archive_path}")
                if info.file_size != item.size:
                    raise BackupBundleError(
                        f"DB のサイズが manifest と一致しません: {item.database_id}"
                    )
                if info.flag_bits & 0x1:
                    raise BackupBundleError("暗号化された ZIP は復元できません。")
                if verify_content:
                    _check_entry_content(archive, info, item)
            return manifest
    except BackupBundleError:
        raise
    except _ARCHIVE_ERRORS as error:
        raise BackupBundleError(f"バックアップ ZIP を検査できません: {error}") from error


def _unsafe_archive_name(name: str) -> bool:
    drive, _tail = ntpath.splitdrive(name)
    parts = name.replace("\\", "/").split("/")
    return (
        "\x00" in name
        or bool(drive)
        or name.startswith(("/", "\\"))
        or "\\" in name
        or any(part in {".", ".."} for part in parts)
    )


def _check_entry_content(
    archive: zipfile.ZipFile, info: zipfile.ZipInfo, item: BundleDatabase
) -> None:
    digest = hashlib.sha256()
    size = 0
    with archive.open(info) as stream:
        while chunk := stream.read(_READ_CHUNK_BYTES):
            size += len(chunk)
            if size > item.size:
                raise BackupBundleError(
                    f"DB のサイズが manifest と一致しません: {item.database_id}"
                )
            digest.update(chunk)
    if size != item.size or digest.hexdigest() != item.sha256:
        raise BackupBundleError(f"DB の内容が manifest と一致しません: {item.database_id}")
