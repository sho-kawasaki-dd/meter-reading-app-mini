from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from building_manager_mini.core.legacy_restore import LegacyRestoreSource
from building_manager_mini.paths import AppPaths


@dataclass(frozen=True, slots=True)
class RegisteredDatabase:
    """単体検査と、必要な場合の共通 DB を含む候補集合の検査。"""

    path: Path
    validate: Callable[[Path], None]
    validate_against_common: Callable[[Path, Path | None], None] | None = None


@dataclass(frozen=True, slots=True)
class ApplicationDatabaseMigration:
    """登録アプリ DB の旧版検査と原子的な現行版への移行を提供する。"""

    current_version: int
    supported_legacy_versions: frozenset[int]
    read_schema_version: Callable[[Path], int]
    validate_schema_version: Callable[[Path, int], None]
    validate_against_common: Callable[[Path, Path, int], None]
    migrate: Callable[[Path], None]
    externally_migrated_versions: frozenset[int] = frozenset()

    def __post_init__(self) -> None:
        if (
            type(self.current_version) is not int
            or self.current_version < 1
            or not self.supported_legacy_versions
            or any(
                type(version) is not int or version < 1 or version >= self.current_version
                for version in self.supported_legacy_versions
            )
        ):
            raise ValueError("アプリ DB の移行元・移行先スキーマ版が不正です。")
        if not all(
            callable(callback)
            for callback in (
                self.read_schema_version,
                self.validate_schema_version,
                self.validate_against_common,
                self.migrate,
            )
        ):
            raise TypeError("アプリ DB の移行処理はすべて呼び出し可能である必要があります。")
        if (
            type(self.externally_migrated_versions) is not frozenset
            or any(
                type(version) is not int or version < 1 or version >= self.current_version
                for version in self.externally_migrated_versions
            )
            or bool(self.externally_migrated_versions & self.supported_legacy_versions)
        ):
            raise ValueError("アプリ DB の独自移行対象版が不正です。")


def _empty_database_migrations() -> dict[str, ApplicationDatabaseMigration]:
    return {}


_BACKUP_IDENTIFIER = re.compile(r"[a-z][a-z0-9-]*\Z")


@dataclass(frozen=True, slots=True)
class BackupDatabase:
    """バックアップ ZIP に収録する DB の拡張点。識別名は登録マッピングのキーで表す。

    検査関数は不正な DB に対して ValueError を送出する。
    """

    path: Path
    read_schema_version: Callable[[Path], int]
    # 一時コピー上で現行のスキーマ版へ段階移行する。収録できない版は ValueError で拒否する。
    migrate_candidate: Callable[[Path], None]
    # 版別スキーマ検査と業務整合性検査 (Decimal 値・状態と値の対応・交換境界等)。
    validate_candidate: Callable[[Path], None]
    # 第 1 引数は検査対象 DB の候補、第 2 引数は共通 DB の候補。担当者・系統の整合を検査する。
    validate_against_common: Callable[[Path, Path], None]
    read_lineage_id: Callable[[Path], str | None] | None = None
    assign_lineage_id: Callable[[Path, str], None] | None = None

    def __post_init__(self) -> None:
        if not all(
            callable(callback)
            for callback in (
                self.read_schema_version,
                self.migrate_candidate,
                self.validate_candidate,
                self.validate_against_common,
            )
        ):
            raise TypeError("バックアップ対象 DB の処理はすべて呼び出し可能である必要があります。")
        if (self.read_lineage_id is None) != (self.assign_lineage_id is None):
            raise TypeError("系統 ID の読取と付与は両方登録してください。")
        if self.read_lineage_id is not None and not callable(self.read_lineage_id):
            raise TypeError("系統 ID の読取処理が呼び出し可能ではありません。")
        if self.assign_lineage_id is not None and not callable(self.assign_lineage_id):
            raise TypeError("系統 ID の付与処理が呼び出し可能ではありません。")


@dataclass(frozen=True, slots=True)
class LegacyRestoreDatabase:
    """旧単体復元で検針固有の候補作成・移行・DB 間検査を提供する。"""

    read_schema_version: Callable[[Path], int]
    prepare_candidate: Callable[[Path, Path], LegacyRestoreSource]
    migrate_candidate: Callable[[Path, str, Mapping[int, str]], None]
    validate_set: Callable[[Path, Path, str, Mapping[int, str], tuple[int, ...]], None]
    read_series_id: Callable[[Path], str | None]

    def __post_init__(self) -> None:
        if not all(
            callable(callback)
            for callback in (
                self.read_schema_version,
                self.prepare_candidate,
                self.migrate_candidate,
                self.validate_set,
                self.read_series_id,
            )
        ):
            raise TypeError("旧単体復元の候補処理はすべて呼び出し可能である必要があります。")


def validate_backup_databases(
    databases: Mapping[str, object], *, reserved: frozenset[str] = frozenset({"common"})
) -> None:
    """アプリが登録したバックアップ対象 DB の識別名・型・パス重複を検査する。"""
    seen_paths: set[Path] = set()
    for identifier, database in databases.items():
        if _BACKUP_IDENTIFIER.fullmatch(identifier) is None:
            raise ValueError(f"バックアップ対象 DB の識別名が不正です: {identifier}")
        if identifier in reserved:
            raise ValueError(f"共通基盤が登録する識別名は使用できません: {identifier}")
        if not isinstance(database, BackupDatabase):
            raise TypeError(f"バックアップ対象 DB の登録が不正です: {identifier}")
        key = database.path.absolute()
        if key in seen_paths:
            raise ValueError(f"バックアップ対象 DB のパスが重複しています: {database.path}")
        seen_paths.add(key)


class ApplicationRuntime(Protocol):
    def open_screen(self) -> object: ...

    def can_leave(self, page: object) -> bool: ...

    def shutdown(self) -> None: ...


class RuntimeFactory(Protocol):
    def __call__(
        self,
        paths: AppPaths,
        legacy_path: Path | None,
        /,
        *,
        open_common_settings: Callable[[], None],
        open_backup_restore: Callable[[], None],
    ) -> ApplicationRuntime: ...


type ApplicationInitializer = Callable[[AppPaths, object], None]
type ApplicationDiagnosticHandler = Callable[[Sequence[str]], int | None]


class ApplicationShutdown(Protocol):
    def __call__(self, runtime: ApplicationRuntime) -> None: ...


@dataclass(frozen=True, slots=True)
class ApplicationRegistration:
    application_id: str
    display_name: str
    recovery_databases: Callable[[Path], Mapping[str, RegisteredDatabase]]
    backup_databases: Callable[[Path], Mapping[str, BackupDatabase]]
    create_runtime: RuntimeFactory
    initialize_application: ApplicationInitializer
    screen_opener: Callable[[ApplicationRuntime], object]
    leave_confirmation: Callable[[ApplicationRuntime, object], bool]
    shutdown: ApplicationShutdown
    has_business_date_dependencies: Callable[[AppPaths], bool]
    reload_common_settings: Callable[[ApplicationRuntime], None]
    prepare_common_settings: Callable[[AppPaths, Path | None], None]
    skip_automatic_backup: Callable[[AppPaths, Mapping[str, Path]], bool]
    legacy_restore_database: LegacyRestoreDatabase | None = None
    database_migrations: Mapping[str, ApplicationDatabaseMigration] = field(
        default_factory=_empty_database_migrations
    )
    diagnostic_handler: ApplicationDiagnosticHandler | None = None
    icon_path: Path | None = None

    def __post_init__(self) -> None:
        if not self.application_id or not self.display_name:
            raise ValueError("アプリ識別子と表示名は空にできません。")
        if not all(
            callable(callback)
            for callback in (
                self.recovery_databases,
                self.backup_databases,
                self.create_runtime,
                self.initialize_application,
                self.screen_opener,
                self.leave_confirmation,
                self.shutdown,
                self.has_business_date_dependencies,
                self.reload_common_settings,
                self.prepare_common_settings,
                self.skip_automatic_backup,
            )
        ):
            raise TypeError("アプリ登録の処理はすべて呼び出し可能である必要があります。")
        if self.diagnostic_handler is not None and not callable(self.diagnostic_handler):
            raise TypeError("アプリ診断処理は呼び出し可能である必要があります。")
        for database_id in self.database_migrations:
            if _BACKUP_IDENTIFIER.fullmatch(database_id) is None:
                raise ValueError(f"アプリ DB の移行識別名が不正です: {database_id}")


def open_registered_screen(runtime: ApplicationRuntime) -> object:
    return runtime.open_screen()


def bundled_icon_path(filename: str) -> Path:
    return Path(__file__).resolve().parent.parent / "assets" / filename


def confirm_registered_leave(runtime: ApplicationRuntime, page: object) -> bool:
    return runtime.can_leave(page)


def shutdown_registered_application(runtime: ApplicationRuntime) -> None:
    runtime.shutdown()
