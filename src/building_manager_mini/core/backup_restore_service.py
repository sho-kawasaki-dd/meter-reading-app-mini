from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Literal, Protocol
from uuid import uuid4

from building_manager_mini.core.application_contracts import (
    BackupDatabase,
    LegacyRestoreDatabase,
    RegisteredDatabase,
)
from building_manager_mini.core.backup_bundle import (
    BackupBundleError,
    BundleRestorePreview,
    classify_restore_source,
)
from building_manager_mini.core.legacy_restore import (
    LegacyRestoreContext,
    LegacyRestorePlan,
    LegacyRestorePreview,
)
from building_manager_mini.core.timeutil import utc_now
from building_manager_mini.paths import AppPaths

type AutomaticBackupSkip = Callable[[Mapping[str, Path]], bool]
type BusinessDateDependencies = Mapping[str, Callable[[], bool]]
type BackupCreator = Callable[[Path, str, Callable[[], datetime]], None]
type RestorePreparer = Callable[
    [
        Path,
        str,
        Callable[[], datetime],
        tuple[str, Literal["same", "separate"], str] | None,
    ],
    BackupRestoreSession,
]
type LegacyRestorePreparer = Callable[
    [Path, LegacyRestorePlan, str, Callable[[], datetime]], LegacyRestoreSession
]
type LegacyRestoreInspector = Callable[[Path], LegacyRestoreContext]
type RestoreDatabaseState = Literal["unchanged", "rolled_back", "recovery_pending"]


class BundleRestoreFailure(Exception):
    def __init__(
        self,
        message: str,
        *,
        state: RestoreDatabaseState,
        backup_path: Path | None,
    ) -> None:
        super().__init__(message)
        self.state = state
        self.backup_path = backup_path


@dataclass(frozen=True, slots=True)
class BundleRestoreResult:
    automatic_backup_path: Path | None
    retained_safety_path: Path | None


@dataclass(frozen=True, slots=True)
class LegacyRestoreResult:
    automatic_backup_path: Path | None
    retained_safety_path: Path | None
    series_choice: Literal["same", "separate"]
    added_staff_count: int


@dataclass(slots=True)
class BackupRestoreSession:
    preview: BundleRestorePreview
    operation_id: str
    _discard: Callable[[], None] = field(repr=False)
    _restore: Callable[[], BundleRestoreResult] = field(repr=False)

    def discard(self) -> None:
        self._discard()

    def apply(self) -> BundleRestoreResult:
        return self._restore()


@dataclass(slots=True)
class LegacyRestoreSession:
    preview: LegacyRestorePreview
    operation_id: str
    _discard: Callable[[], None] = field(repr=False)
    _restore: Callable[[], LegacyRestoreResult] = field(repr=False)

    def discard(self) -> None:
        self._discard()

    def apply(self) -> LegacyRestoreResult:
        return self._restore()


class RestoreSession(Protocol):
    @property
    def preview(self) -> BundleRestorePreview | LegacyRestorePreview: ...

    @property
    def operation_id(self) -> str: ...

    def discard(self) -> None: ...

    def apply(self) -> BundleRestoreResult | LegacyRestoreResult: ...


class BackupRestoreService:
    def __init__(
        self,
        paths: AppPaths,
        backup_databases: Mapping[str, BackupDatabase],
        *,
        skip_automatic_backup: AutomaticBackupSkip,
        create_backup: BackupCreator,
        prepare_restore: RestorePreparer,
        prepare_legacy_restore: LegacyRestorePreparer | None = None,
        inspect_legacy_restore: LegacyRestoreInspector | None = None,
        read_legacy_schema_version: Callable[[Path], int] | None = None,
        app_version: str,
        now: Callable[[], datetime] = utc_now,
    ) -> None:
        self._paths = paths
        self._backup_databases = backup_databases
        self._skip_automatic_backup = skip_automatic_backup
        self._create_backup = create_backup
        self._prepare_restore = prepare_restore
        self._prepare_legacy_restore = prepare_legacy_restore
        self._inspect_legacy_restore = inspect_legacy_restore
        self._read_legacy_schema_version = read_legacy_schema_version
        self._app_version = app_version
        self._now = now

    def default_backup_filename(self) -> str:
        return f"backup-{self._now():%Y%m%d-%H%M%S}.zip"

    @property
    def backup_root(self) -> Path:
        return self._paths.backup_root

    def create_user_backup(self, destination: Path) -> None:
        self._create_backup(destination, self._app_version, self._now)

    def prepare_restore(
        self,
        source: Path,
        *,
        lineage_choice: tuple[str, Literal["same", "separate"], str] | None = None,
    ) -> BackupRestoreSession:
        return self._prepare_restore(source, uuid4().hex, self._now, lineage_choice)

    def prepare_legacy_restore(self, source: Path, plan: LegacyRestorePlan) -> LegacyRestoreSession:
        if self._prepare_legacy_restore is None:
            raise ValueError("旧検針 DB の単体復元は登録されていません。")
        return self._prepare_legacy_restore(source, plan, uuid4().hex, self._now)

    def inspect_legacy_restore_source(self, source: Path) -> LegacyRestoreContext:
        if self._inspect_legacy_restore is None or self._read_legacy_schema_version is None:
            raise ValueError("旧検針 DB の単体復元は登録されていません。")
        if classify_restore_source(source) != "legacy_database":
            raise BackupBundleError("旧単体復元には SQLite の .db ファイルを指定してください。")
        version = self._read_legacy_schema_version(source)
        if version >= 7:
            raise BackupBundleError("単体復元の対象外です。v7 以降は ZIP を使用してください。")
        if not 1 <= version <= 6:
            raise BackupBundleError(f"単体復元の対象外です。未対応のスキーマ版です: v{version}")
        return self._inspect_legacy_restore(source)

    @staticmethod
    def discard_preview(session: RestoreSession) -> None:
        session.discard()

    def automatic_backup_destination(self, session: RestoreSession) -> Path | None:
        if not session.preview.will_create_automatic_backup:
            return None
        current_databases = {
            identifier: database.path
            for identifier, database in self._backup_databases.items()
            if database.path.is_file()
        }
        if self._skip_automatic_backup(current_databases):
            return self._paths.safety_backup_root / session.operation_id
        return self._paths.backup_root / f"automatic-{session.operation_id}.zip"

    @staticmethod
    def restore(
        session: RestoreSession,
    ) -> BundleRestoreResult | LegacyRestoreResult:
        return session.apply()


class BackupRestoreServiceFactory(Protocol):
    def __call__(
        self,
        paths: AppPaths,
        backup_databases: Mapping[str, BackupDatabase],
        recovery_databases: Mapping[str, RegisteredDatabase],
        *,
        business_date_dependencies: BusinessDateDependencies,
        skip_automatic_backup: AutomaticBackupSkip,
        validate_set: Callable[[], None],
        app_version: str,
        legacy_restore_database: LegacyRestoreDatabase | None = None,
        legacy_database_path: Path | None = None,
    ) -> BackupRestoreService: ...
