from __future__ import annotations

import os
import sqlite3
import stat
from collections.abc import Callable
from contextlib import AbstractContextManager, closing, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from meter_reading_mini.core.errors import (
    DomainError,
    MigrationError,
    SchemaTooNewError,
    UnsupportedSchemaError,
)
from meter_reading_mini.db.backup import check_sqlite_integrity, copy_database
from meter_reading_mini.db.connection import connect
from meter_reading_mini.db.migrations import (
    MIN_SUPPORTED_SCHEMA_VERSION,
    check_migration_prechecks,
    inspect_schema,
    migrate_schema,
)


class LegacyDatabaseLock(Protocol):
    def try_acquire(self, timeout_ms: int = 100) -> bool: ...

    def release(self) -> None: ...


class MigrationCandidates(Protocol):
    """公開前の共通 DB・検針 DB 候補。呼出し側の一時領域の寿命内だけ有効である。"""

    @property
    def common_path(self) -> Path: ...

    @property
    def meter_path(self) -> Path: ...


CandidateFactory = Callable[[Path, Path], AbstractContextManager[MigrationCandidates]]
LockFactory = Callable[[Path], LegacyDatabaseLock]
_SIDECAR_SUFFIXES = ("-wal", "-shm", "-journal")
LEGACY_SCHEMA_VERSION = 6


@dataclass(frozen=True, slots=True)
class LegacyStaff:
    staff_id: int
    name: str
    is_active: bool
    correction_reference_count: int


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
) -> int:
    """原本の読取専用検査と複製を行い、呼出し側の一時領域だけで v6 へ移行する。"""
    with inspect_source(source_path) as source:
        version = _inspect_source(source, max_version=LEGACY_SCHEMA_VERSION)
        copy_database(source, candidate_path)
    with closing(connect(candidate_path)) as candidate:
        check_migration_prechecks(candidate, version, LEGACY_SCHEMA_VERSION)
        migrate_schema(candidate, version, LEGACY_SCHEMA_VERSION)
    ensure_standalone_database(candidate_path)
    return version


def read_legacy_settings(conn: sqlite3.Connection) -> LegacySettings:
    if conn.execute("PRAGMA user_version").fetchone() != (LEGACY_SCHEMA_VERSION,):
        raise UnsupportedSchemaError("旧設定の読取対象は検針 DB v6 です。")
    staff: list[LegacyStaff] = []
    ids_by_name: dict[str, int] = {}
    reference_counts = {
        staff_id: count
        for staff_id, count in conn.execute(
            "SELECT staff_id, COUNT(*) FROM assignment_calculation_corrections GROUP BY staff_id"
        )
    }
    if any(
        type(staff_id) is not int or type(count) is not int or count < 0
        for staff_id, count in reference_counts.items()
    ):
        raise MigrationError("旧担当者の訂正記録参照件数が不正です。")
    for staff_id, name, is_active in conn.execute(
        "SELECT id, name, is_active FROM staff ORDER BY id"
    ):
        if type(staff_id) is not int or staff_id <= 0:
            raise MigrationError(f"旧担当者 ID が不正です: {staff_id}")
        if not isinstance(name, str) or not (normalized := name.strip()):
            raise MigrationError(f"旧担当者 ID {staff_id} の氏名が空または不正です。")
        if type(is_active) is not int or is_active not in (0, 1):
            raise MigrationError(f"旧担当者 ID {staff_id} の有効状態が不正です。")
        if normalized in ids_by_name:
            raise MigrationError(
                f"旧担当者 ID {ids_by_name[normalized]} と {staff_id} の氏名が"
                "前後空白の除去後に重複しています。"
            )
        ids_by_name[normalized] = staff_id
        staff.append(
            LegacyStaff(
                staff_id,
                normalized,
                bool(is_active),
                reference_counts.pop(staff_id, 0),
            )
        )
    if reference_counts:
        raise MigrationError(
            "訂正記録が存在しない旧担当者 ID を参照しています: "
            + "、".join(map(str, sorted(reference_counts)))
        )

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
    common_database_path: Path,
    candidate_factory: CandidateFactory,
    lock_factory: LockFactory,
    before_publish: Callable[[], None] | None = None,
    after_publish: Callable[[], None] | None = None,
    on_publication_conflict: Callable[[], None] | None = None,
) -> bool:
    """旧 DB を変更せず、検査済みの候補 (v7 検針 DB と共通 DB) を作って正式パスへ公開する。

    公開は共通 DB、検針 DB の順に os.link で行い、どちらかが既存なら上書きせず
    公開済みの側を除去して False を返す。
    """

    new_database_path = Path(new_database_path)
    if _path_exists(new_database_path):
        return False
    if legacy_database_path is None or not _path_exists(legacy_database_path):
        return False
    if _path_exists(common_database_path):
        raise MigrationError(
            "共通 DB が存在するため、旧 DB の初回複製を実行できません。旧 DB は変更していません。"
        )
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
            common_database_path,
            legacy_database_path,
            candidate_factory=candidate_factory,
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


def publish_database_exclusively(candidate: Path, destination: Path) -> None:
    """既存の正式 DB を上書きせずに公開し、候補側の名前を除いて単独ファイルにする。"""
    os.link(candidate, destination)
    candidate.unlink()


def _copy_and_validate(
    new_database_path: Path,
    common_database_path: Path,
    legacy_database_path: Path,
    *,
    candidate_factory: CandidateFactory,
    before_publish: Callable[[], None] | None,
    after_publish: Callable[[], None] | None,
    on_publication_conflict: Callable[[], None] | None,
) -> bool:
    published: list[Path] = []
    try:
        with candidate_factory(legacy_database_path, new_database_path.parent) as candidates:
            if before_publish is not None:
                before_publish()
            common_database_path.parent.mkdir(parents=True, exist_ok=True)
            try:
                publish_database_exclusively(candidates.common_path, common_database_path)
                published.append(common_database_path)
                publish_database_exclusively(candidates.meter_path, new_database_path)
                published.append(new_database_path)
            except FileExistsError:
                for path in reversed(published):
                    path.unlink()
                if on_publication_conflict is not None:
                    on_publication_conflict()
                return False
            except BaseException:
                for path in reversed(published):
                    with suppress(OSError):
                        path.unlink()
                raise
        if after_publish is not None:
            after_publish()
        return True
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
