from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Literal, Protocol
from uuid import uuid4

from building_manager_mini.core.application_contracts import (
    BackupDatabase,
    RegisteredDatabase,
)
from building_manager_mini.core.backup_bundle import BundleRestorePreview
from building_manager_mini.core.timeutil import utc_now
from building_manager_mini.paths import AppPaths

type AutomaticBackupSkip = Callable[[Mapping[str, Path]], bool]
type BusinessDateDependencies = Mapping[str, Callable[[], bool]]
type BackupCreator = Callable[[Path, str, Callable[[], datetime]], None]
type RestorePreparer = Callable[[Path, str, Callable[[], datetime]], BackupRestoreSession]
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


class BackupRestoreService:
    def __init__(
        self,
        paths: AppPaths,
        backup_databases: Mapping[str, BackupDatabase],
        *,
        skip_automatic_backup: AutomaticBackupSkip,
        create_backup: BackupCreator,
        prepare_restore: RestorePreparer,
        app_version: str,
        now: Callable[[], datetime] = utc_now,
    ) -> None:
        self._paths = paths
        self._backup_databases = backup_databases
        self._skip_automatic_backup = skip_automatic_backup
        self._create_backup = create_backup
        self._prepare_restore = prepare_restore
        self._app_version = app_version
        self._now = now

    def default_backup_filename(self) -> str:
        return f"backup-{self._now():%Y%m%d-%H%M%S}.zip"

    @property
    def backup_root(self) -> Path:
        return self._paths.backup_root

    def create_user_backup(self, destination: Path) -> None:
        self._create_backup(destination, self._app_version, self._now)

    def prepare_restore(self, source: Path) -> BackupRestoreSession:
        return self._prepare_restore(source, uuid4().hex, self._now)

    @staticmethod
    def discard_preview(session: BackupRestoreSession) -> None:
        session.discard()

    def automatic_backup_destination(self, session: BackupRestoreSession) -> Path | None:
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
    def restore(session: BackupRestoreSession) -> BundleRestoreResult:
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
    ) -> BackupRestoreService: ...
