from __future__ import annotations

import stat
from collections.abc import Callable, Mapping
from contextlib import closing
from pathlib import Path
from typing import Protocol

from building_manager_mini.db.migrations import open_database_readonly
from building_manager_mini.db.recovery import (
    RegisteredDatabase,
    recover_pending,
)
from building_manager_mini.paths import AppPaths


class RecoveryHandler(Protocol):
    def __call__(
        self,
        pending_path: Path,
        safety_root: Path,
        databases: Mapping[str, RegisteredDatabase],
        *,
        validate_set: Callable[[], None],
    ) -> bool: ...


def register_recovery_databases(
    paths: AppPaths,
    application_databases: Mapping[str, RegisteredDatabase],
) -> dict[str, RegisteredDatabase]:
    if "common" in application_databases:
        raise ValueError("common DB は共通基盤が登録します。")
    return {
        "common": RegisteredDatabase(paths.common_db_path, _validate_common_database),
        **application_databases,
    }


def validate_recovery_databases(databases: Mapping[str, RegisteredDatabase]) -> None:
    for database in databases.values():
        try:
            info = database.path.lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError(f"DB が通常の単独ファイルではありません: {database.path}")
        database.validate(database.path)


def recover_pending_at_startup(
    paths: AppPaths,
    databases: Mapping[str, RegisteredDatabase],
    *,
    recovery_handler: RecoveryHandler = recover_pending,
) -> bool:
    return recovery_handler(
        paths.recovery_pending_path,
        paths.safety_backup_root,
        databases,
        validate_set=lambda: validate_recovery_databases(databases),
    )


def _validate_common_database(path: Path) -> None:
    with closing(open_database_readonly(path)):
        pass
