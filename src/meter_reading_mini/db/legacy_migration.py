from __future__ import annotations

import os
import sqlite3
import stat
import tempfile
from collections.abc import Callable
from contextlib import AbstractContextManager, closing
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from meter_reading_mini.core.errors import (
    DomainError,
    MigrationError,
    SchemaTooNewError,
    UnmigratedDatabaseError,
    UnsupportedSchemaError,
)
from meter_reading_mini.db.backup import check_sqlite_integrity, copy_database
from meter_reading_mini.db.connection import connect, connect_readonly
from meter_reading_mini.db.integrity import check_business_integrity
from meter_reading_mini.db.migrations import (
    MIN_SUPPORTED_SCHEMA_VERSION,
    SCHEMA_VERSION,
    check_migration_prechecks,
    inspect_schema,
    migrate_schema,
)


class LegacyDatabaseLock(Protocol):
    def try_acquire(self, timeout_ms: int = 100) -> bool: ...

    def release(self) -> None: ...


LockFactory = Callable[[Path], LegacyDatabaseLock]
_SIDECAR_SUFFIXES = ("-wal", "-shm", "-journal")
_LEGACY_SCHEMA_VERSION = 6


@dataclass(frozen=True, slots=True)
class LegacyStaff:
    staff_id: int
    name: str
    is_active: bool


@dataclass(frozen=True, slots=True)
class LegacySettings:
    staff: tuple[LegacyStaff, ...]
    timezone: str


def _inspect_source(conn: sqlite3.Connection, *, max_version: int) -> int:
    version_row = conn.execute("PRAGMA user_version").fetchone()
    if version_row is None:
        raise UnsupportedSchemaError("旧 DB のスキーマ版を確認できません。")
    version = int(version_row[0])
    if version > max_version:
        raise SchemaTooNewError(
            f"旧 DB のスキーマ版 {version} は対応版 {max_version} より新しいため移行できません。"
        )
    if version < MIN_SUPPORTED_SCHEMA_VERSION:
        raise UnsupportedSchemaError(f"旧 DB のスキーマ版 {version} はサポートされていません。")
    schema_reasons = inspect_schema(conn, version)
    if schema_reasons:
        raise UnsupportedSchemaError("旧 DB のスキーマが不正です: " + "、".join(schema_reasons))
    integrity_reasons = check_sqlite_integrity(conn)
    if integrity_reasons:
        raise MigrationError("旧 DB の検査に失敗しました: " + "、".join(integrity_reasons))
    return version


def prepare_v6_candidate(
    source_path: Path,
    candidate_path: Path,
    *,
    inspect_source: Callable[[Path], AbstractContextManager[sqlite3.Connection]],
) -> None:
    """原本の読取専用検査と複製を行い、呼出し側の一時領域だけで v6 へ移行する。"""
    with inspect_source(source_path) as source:
        version = _inspect_source(source, max_version=_LEGACY_SCHEMA_VERSION)
        copy_database(source, candidate_path)
    with closing(connect(candidate_path)) as candidate:
        check_migration_prechecks(candidate, version, _LEGACY_SCHEMA_VERSION)
        migrate_schema(candidate, version, _LEGACY_SCHEMA_VERSION)
    ensure_standalone_database(candidate_path)


def read_legacy_settings(conn: sqlite3.Connection) -> LegacySettings:
    if conn.execute("PRAGMA user_version").fetchone() != (_LEGACY_SCHEMA_VERSION,):
        raise UnsupportedSchemaError("旧設定の読取対象は検針 DB v6 です。")
    staff: list[LegacyStaff] = []
    ids_by_name: dict[str, int] = {}
    for staff_id, name, is_active in conn.execute(
        "SELECT id, name, is_active FROM staff ORDER BY id"
    ):
        if staff_id <= 0:
            raise MigrationError(f"旧担当者 ID が不正です: {staff_id}")
        if not isinstance(name, str) or not (normalized := name.strip()):
            raise MigrationError(f"旧担当者 ID {staff_id} の氏名が空または不正です。")
        if normalized in ids_by_name:
            raise MigrationError(
                f"旧担当者 ID {ids_by_name[normalized]} と {staff_id} の氏名が"
                "前後空白の除去後に重複しています。"
            )
        ids_by_name[normalized] = staff_id
        staff.append(LegacyStaff(staff_id, normalized, bool(is_active)))

    row = conn.execute(
        "SELECT setting_value FROM meter_app_settings WHERE setting_key = 'app.timezone.v1'"
    ).fetchone()
    timezone = "Asia/Tokyo" if row is None else row[0]
    if not isinstance(timezone, str):
        raise MigrationError("旧 DB の業務タイムゾーン設定が不正です。")
    try:
        ZoneInfo(timezone)
    except (ValueError, ZoneInfoNotFoundError) as error:
        raise MigrationError(f"旧 DB の業務タイムゾーンが不正です: {timezone!r}") from error
    return LegacySettings(tuple(staff), timezone)


def migrate_legacy_database(
    new_database_path: Path,
    legacy_database_path: Path | None,
    *,
    lock_factory: LockFactory,
    before_publish: Callable[[], None] | None = None,
    after_publish: Callable[[], None] | None = None,
    on_publication_conflict: Callable[[], None] | None = None,
) -> bool:
    """旧 DB を変更せず、一時コピーを検査・移行して新しい正式パスへ反映する。"""

    new_database_path = Path(new_database_path)
    if _path_exists(new_database_path):
        return False
    if legacy_database_path is None or not _path_exists(legacy_database_path):
        return False
    try:
        legacy_mode = legacy_database_path.stat().st_mode
    except OSError as error:
        raise MigrationError(
            f"旧 DB の状態を確認できません: {legacy_database_path} ({error})"
        ) from error
    if not stat.S_ISREG(legacy_mode):
        raise MigrationError(f"旧 DB のパスが通常ファイルではありません: {legacy_database_path}")

    lock = lock_factory(legacy_database_path.parent / "meter_reading.lock")
    if not lock.try_acquire():
        raise MigrationError(
            "旧版の検針アプリが使用中のため移行を中止しました。"
            "旧版を終了してから新アプリを再起動してください。"
        )
    try:
        return _copy_and_validate(
            new_database_path,
            legacy_database_path,
            before_publish=before_publish,
            after_publish=after_publish,
            on_publication_conflict=on_publication_conflict,
        )
    finally:
        lock.release()


def _path_exists(path: Path) -> bool:
    try:
        path.stat()
    except FileNotFoundError:
        return False
    except OSError as error:
        raise MigrationError(f"DB の存在を確認できません: {path} ({error})") from error
    return True


def _copy_and_validate(
    new_database_path: Path,
    legacy_database_path: Path,
    *,
    before_publish: Callable[[], None] | None,
    after_publish: Callable[[], None] | None,
    on_publication_conflict: Callable[[], None] | None,
) -> bool:
    published = False
    try:
        with tempfile.TemporaryDirectory(
            prefix=".meter-reading-migration-", dir=new_database_path.parent
        ) as temporary_directory:
            candidate_path = Path(temporary_directory) / "meter_reading.db"
            with closing(connect_readonly(legacy_database_path)) as source:
                source_version = _inspect_source(source, max_version=SCHEMA_VERSION)
                if source_version < SCHEMA_VERSION:
                    raise UnmigratedDatabaseError(
                        f"旧 DB v{source_version} は共通設定への移行が必要です。"
                        "初回複製は行わず、移行処理の完了後に再試行してください。"
                    )
                copy_database(source, candidate_path)

            with closing(connect(candidate_path)) as candidate:
                business_reasons = check_business_integrity(candidate)
                if business_reasons:
                    raise MigrationError(
                        "複製した DB の業務整合性検査に失敗しました: " + "、".join(business_reasons)
                    )
                checkpoint = candidate.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
                if checkpoint is None or tuple(checkpoint) != (0, 0, 0):
                    raise MigrationError(f"一時 DB の確定データを整理できません: {checkpoint}")

            ensure_standalone_database(candidate_path)
            if before_publish is not None:
                before_publish()
            try:
                os.link(candidate_path, new_database_path)
            except FileExistsError:
                if on_publication_conflict is not None:
                    on_publication_conflict()
                return False
            published = True
        if published and after_publish is not None:
            after_publish()
        return published
    except (sqlite3.DatabaseError, OSError) as error:
        raise MigrationError(
            f"旧 DB を安全に複製できませんでした: {error}。"
            "旧 DB は変更していません。保存先の空き容量と権限を確認し、再起動してください。"
        ) from error
    except DomainError as error:
        raise MigrationError(
            f"旧 DB の移行を中止しました: {error.message} "
            "旧 DB は変更していません。原因を解消してから再起動してください。"
        ) from error


def ensure_standalone_database(path: Path) -> None:
    for suffix in _SIDECAR_SUFFIXES:
        sidecar = Path(f"{path}{suffix}")
        if sidecar.exists():
            if sidecar.stat().st_size:
                raise MigrationError(f"一時 DB に未確定の関連ファイルがあります: {sidecar}")
            sidecar.unlink()
