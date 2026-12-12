from __future__ import annotations

import os
import sqlite3
import stat
from collections.abc import Callable, Mapping, Sequence
from contextlib import closing, suppress
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Literal, Protocol

from building_manager_mini.core.application_contracts import BackupDatabase
from building_manager_mini.core.backup_bundle import (
    COMMON_DATABASE_ID,
    BackupBundleError,
)
from building_manager_mini.core.backup_restore_service import (
    BundleRestoreFailure,
    BundleRestoreResult,
    LegacyRestoreResult,
)
from building_manager_mini.db.backup_bundle import create_backup_bundle
from building_manager_mini.db.backup_bundle_restore import (
    BusinessDateDependencies,
    DiskUsage,
    PreparedBundleRestore,
    prepare_restore_bundle,
    revalidate_restore_bundle,
)
from building_manager_mini.db.recovery import (
    RegisteredDatabase,
    complete_operation,
    mark_operation_applying,
    prepare_operation,
    recover_pending,
)


class _DatabaseCopier(Protocol):
    def __call__(self, source: sqlite3.Connection, destination: Path) -> None: ...


type AutomaticBackupSkip = Callable[[Mapping[str, Path]], bool]


def copy_database(source: sqlite3.Connection, destination: Path) -> None:
    with closing(sqlite3.connect(destination, autocommit=True)) as output:
        source.backup(output)
        mode = output.execute("PRAGMA journal_mode = DELETE").fetchone()
        if mode is None or str(mode[0]).lower() != "delete":
            raise sqlite3.DatabaseError(f"保全 DB を単独ファイルにできません: {destination}")


def create_verified_automatic_backup(
    snapshots: Mapping[str, Path],
    databases: Mapping[str, BackupDatabase],
    backup_root: Path,
    data_root: Path,
    *,
    operation_id: str,
    app_version: str,
    now: Callable[[], datetime],
    skip: AutomaticBackupSkip,
    disk_usage: DiskUsage | None = None,
) -> Path | None:
    """保全スナップショットから自動 ZIP を作り、通常の復元候補検査で検証する。"""
    if skip(snapshots):
        return None
    if COMMON_DATABASE_ID not in snapshots:
        raise BackupBundleError("自動保全 ZIP には共通 DB が必要です。")
    unknown = set(snapshots) - set(databases)
    if unknown:
        raise BackupBundleError(f"未登録の DB を自動保全できません: {sorted(unknown)[0]}")

    snapshot_databases = {
        identifier: replace(databases[identifier], path=path)
        for identifier, path in snapshots.items()
    }
    destination = backup_root / f"automatic-{operation_id}.zip"
    created = False
    try:
        manifest = create_backup_bundle(
            destination,
            snapshot_databases,
            kind="automatic",
            app_version=app_version,
            now=now,
        )
        created = True
        dependencies: BusinessDateDependencies = {
            identifier: lambda: False
            for identifier in snapshot_databases
            if identifier != COMMON_DATABASE_ID
        }
        if disk_usage is not None:
            prepared_restore = prepare_restore_bundle(
                destination,
                snapshot_databases,
                data_root,
                business_date_dependencies=dependencies,
                disk_usage=disk_usage,
                allow_missing_lineage=True,
            )
        else:
            prepared_restore = prepare_restore_bundle(
                destination,
                snapshot_databases,
                data_root,
                business_date_dependencies=dependencies,
                allow_missing_lineage=True,
            )
        with prepared_restore:
            if (
                prepared_restore.preview.kind != "automatic"
                or set(prepared_restore.preview.replacement_database_ids) != set(snapshots)
                or prepared_restore.preview.replacement_database_ids[0] != COMMON_DATABASE_ID
            ):
                raise BackupBundleError("自動保全 ZIP を復元候補として検証できません。")
        if manifest.kind != "automatic":
            raise BackupBundleError("自動保全 ZIP の種別が一致しません。")
        return destination
    except Exception:
        if created:
            with suppress(FileNotFoundError):
                destination.unlink()
        raise


def _require_checkpointed_database(path: Path) -> None:
    if path.exists():
        with closing(sqlite3.connect(path, autocommit=True)) as connection:
            connection.execute("PRAGMA busy_timeout = 5000")
            checkpoint = connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        if (
            checkpoint is None
            or checkpoint[0] != 0
            or (checkpoint[1] != -1 and checkpoint[1] != checkpoint[2])
        ):
            raise BackupBundleError(f"DB のチェックポイントを完了できません: {path}")
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = Path(f"{path}{suffix}")
        if sidecar.exists():
            if not path.exists():
                try:
                    info = sidecar.lstat()
                except FileNotFoundError:
                    continue
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise BackupBundleError(
                        f"DB の関連ファイルが通常の単独ファイルではありません: {sidecar}"
                    )
                sidecar.unlink()
                continue
            raise BackupBundleError(f"DB の関連ファイルが残っているため置換できません: {sidecar}")


def apply_prepared_bundle_restore(
    prepared: PreparedBundleRestore,
    backup_databases: Mapping[str, BackupDatabase],
    recovery_databases: Mapping[str, RegisteredDatabase],
    pending_path: Path,
    safety_root: Path,
    backup_root: Path,
    data_root: Path,
    *,
    operation_id: str,
    app_version: str,
    now: Callable[[], datetime],
    business_date_dependencies: BusinessDateDependencies,
    skip_automatic_backup: AutomaticBackupSkip,
    copy_database: _DatabaseCopier,
    validate_set: Callable[[], None],
    disk_usage: DiskUsage | None = None,
) -> BundleRestoreResult:
    """全体ロック下で全アプリの接続を閉じた後、中断復旧記録のもとで組 DB を反映する。"""
    refreshed = revalidate_restore_bundle(
        prepared,
        backup_databases,
        business_date_dependencies=business_date_dependencies,
        **({"disk_usage": disk_usage} if disk_usage is not None else {}),
    )
    with refreshed:
        replacement_ids = refreshed.preview.replacement_database_ids
        if (
            not replacement_ids
            or replacement_ids[0] != COMMON_DATABASE_ID
            or set(replacement_ids) - set(recovery_databases)
        ):
            raise BackupBundleError("復元対象と復旧対象 DB の登録が一致しません。")
        for identifier, backup_database in backup_databases.items():
            recovery_database = recovery_databases.get(identifier)
            if (
                recovery_database is not None
                and recovery_database.path.absolute() != backup_database.path.absolute()
            ):
                raise BackupBundleError(
                    f"バックアップ・復旧対象の DB パスが一致しません: {identifier}"
                )

        def create_backup(snapshots: Mapping[str, Path]) -> Path | None:
            return create_verified_automatic_backup(
                snapshots,
                backup_databases,
                backup_root,
                data_root,
                operation_id=operation_id,
                app_version=app_version,
                now=now,
                skip=skip_automatic_backup,
                disk_usage=disk_usage,
            )

        record = None
        applying = False
        try:
            record = prepare_operation(
                pending_path,
                safety_root,
                recovery_databases,
                replacement_ids,
                operation_id=operation_id,
                operation_kind="restore_bundle",
                copy_database=copy_database,
                create_and_verify_backup=create_backup,
            )
            mark_operation_applying(pending_path, safety_root, recovery_databases)
            applying = True
            for identifier in replacement_ids:
                database_path = recovery_databases[identifier].path
                _require_checkpointed_database(database_path)
                database_path.parent.mkdir(parents=True, exist_ok=True)
                os.replace(refreshed.candidate_paths[identifier], database_path)
            if not complete_operation(
                pending_path,
                safety_root,
                recovery_databases,
                validate_set=validate_set,
            ):
                raise BackupBundleError("復元の中断記録が完了前に失われました。")
        except Exception as error:
            if record is None:
                raise BundleRestoreFailure(
                    str(error),
                    state="unchanged",
                    backup_path=None,
                ) from error
            try:
                recovered = recover_pending(
                    pending_path,
                    safety_root,
                    recovery_databases,
                    validate_set=validate_set,
                )
                if applying and not recovered:
                    raise RuntimeError("復元を巻き戻す中断記録がありません。")
            except Exception as recovery_error:
                recovery_backup = safety_root / operation_id
                raise BundleRestoreFailure(
                    f"{error}\n復旧処理にも失敗しました: {recovery_error}",
                    state="recovery_pending",
                    backup_path=recovery_backup,
                ) from recovery_error
            automatic_backup = (
                Path(record.automatic_backup_path)
                if record.automatic_backup_path is not None
                else None
            )
            if automatic_backup is not None and not automatic_backup.is_file():
                automatic_backup = None
            raise BundleRestoreFailure(
                str(error),
                state="rolled_back" if applying else "unchanged",
                backup_path=automatic_backup,
            ) from error

        automatic_backup = (
            Path(record.automatic_backup_path) if record.automatic_backup_path else None
        )
        retained_safety = (
            safety_root / operation_id
            if automatic_backup is None and any(target.existed for target in record.targets)
            else None
        )
        return BundleRestoreResult(automatic_backup, retained_safety)


def apply_prepared_legacy_restore(
    source_path: Path,
    legacy_database_path: Path | None,
    replacement_database_ids: Sequence[str],
    candidate_paths: Mapping[str, Path],
    revalidate: Callable[[], tuple[Sequence[str], Mapping[str, Path]]],
    backup_databases: Mapping[str, BackupDatabase],
    recovery_databases: Mapping[str, RegisteredDatabase],
    pending_path: Path,
    safety_root: Path,
    backup_root: Path,
    data_root: Path,
    *,
    operation_id: str,
    app_version: str,
    now: Callable[[], datetime],
    skip_automatic_backup: AutomaticBackupSkip,
    copy_database: _DatabaseCopier,
    validate_startup_state: Callable[[bool, int | None, bool, bool], None],
    validate_set: Callable[[], None],
    series_choice: Literal["same", "separate"],
    added_staff_count: int,
) -> LegacyRestoreResult:
    """再検証済みの旧単体候補を、共通 DB・検針 DB の順に復元する。

    再検証コールバックは復元元の識別情報と照合計画を再確認し、候補パスを返す。
    """
    replacement_ids = tuple(replacement_database_ids)
    if replacement_ids not in {("meter-reading",), ("common", "meter-reading")}:
        raise BackupBundleError("旧単体復元の置換対象が不正です。")
    if (
        series_choice not in {"same", "separate"}
        or type(added_staff_count) is not int
        or added_staff_count < 0
    ):
        raise BackupBundleError("旧単体復元の照合結果が不正です。")
    if set(candidate_paths) != set(replacement_ids):
        raise BackupBundleError("旧単体復元の候補と置換対象が一致しません。")

    refreshed_ids, refreshed_candidates = revalidate()
    if tuple(refreshed_ids) != replacement_ids or set(refreshed_candidates) != set(replacement_ids):
        raise BackupBundleError("再検証後に旧単体復元の照合計画が変わりました。")
    if any(
        refreshed_candidates[identifier].absolute() != candidate_paths[identifier].absolute()
        for identifier in replacement_ids
    ):
        raise BackupBundleError("再検証後に旧単体復元の候補が変わりました。")
    candidate_paths_resolved = [path.absolute() for path in refreshed_candidates.values()]
    if len(set(candidate_paths_resolved)) != len(candidate_paths_resolved) or any(
        candidate.absolute() == recovery_databases[identifier].path.absolute()
        for identifier, candidate in refreshed_candidates.items()
        if identifier in recovery_databases
    ):
        raise BackupBundleError("旧単体復元の候補 DB パスが不正です。")
    if set(recovery_databases) != set(backup_databases):
        raise BackupBundleError("復旧対象 DB とバックアップ対象 DB の登録が一致しません。")
    if not {"common", "meter-reading"}.issubset(backup_databases):
        raise BackupBundleError("共通 DB と検針 DB の復元登録が必要です。")

    meter_path = recovery_databases["meter-reading"].path
    try:
        meter_version = (
            backup_databases["meter-reading"].read_schema_version(meter_path)
            if meter_path.is_file()
            else None
        )
    except Exception as error:
        raise BundleRestoreFailure(
            f"現行の検針 DB の状態を判定できません: {error}",
            state="unchanged",
            backup_path=None,
        ) from error
    common_exists = recovery_databases["common"].path.is_file()
    legacy_exists = legacy_database_path is not None and legacy_database_path.is_file()
    restoring_legacy_database = (
        legacy_database_path is not None
        and source_path.absolute() == legacy_database_path.absolute()
    )
    try:
        validate_startup_state(
            common_exists,
            meter_version,
            legacy_exists,
            restoring_legacy_database,
        )
    except Exception as error:
        raise BundleRestoreFailure(
            str(error),
            state="unchanged",
            backup_path=None,
        ) from error

    for identifier, backup_database in backup_databases.items():
        recovery_database = recovery_databases.get(identifier)
        if (
            recovery_database is not None
            and recovery_database.path.absolute() != backup_database.path.absolute()
        ):
            raise BackupBundleError(f"バックアップ・復旧対象の DB パスが一致しません: {identifier}")

    candidate_common = refreshed_candidates.get("common", recovery_databases["common"].path)
    try:
        for identifier, candidate in refreshed_candidates.items():
            if not candidate.is_file():
                raise BackupBundleError(f"旧単体復元の候補 DB がありません: {candidate}")
            _require_checkpointed_database(candidate)
            backup_databases[identifier].validate_candidate(candidate)
            if identifier != COMMON_DATABASE_ID:
                backup_databases[identifier].validate_against_common(candidate, candidate_common)
        for identifier, database in backup_databases.items():
            if identifier in replacement_ids or identifier == COMMON_DATABASE_ID:
                continue
            recovery_database = recovery_databases.get(identifier)
            if recovery_database is None:
                raise BackupBundleError(f"復元対象外 DB の登録がありません: {identifier}")
            if recovery_database.path.is_file():
                database.validate_candidate(recovery_database.path)
                database.validate_against_common(recovery_database.path, candidate_common)
    except Exception as error:
        raise BundleRestoreFailure(
            str(error),
            state="unchanged",
            backup_path=None,
        ) from error

    def create_backup(snapshots: Mapping[str, Path]) -> Path | None:
        return create_verified_automatic_backup(
            snapshots,
            backup_databases,
            backup_root,
            data_root,
            operation_id=operation_id,
            app_version=app_version,
            now=now,
            skip=skip_automatic_backup,
        )

    def validate_restored_set() -> None:
        validate_set()
        common_path = recovery_databases[COMMON_DATABASE_ID].path
        for identifier, database in backup_databases.items():
            if identifier == COMMON_DATABASE_ID:
                continue
            recovery_database = recovery_databases.get(identifier)
            if recovery_database is not None and recovery_database.path.is_file():
                database.validate_against_common(recovery_database.path, common_path)

    record = None
    applying = False
    try:
        record = prepare_operation(
            pending_path,
            safety_root,
            recovery_databases,
            replacement_ids,
            operation_id=operation_id,
            operation_kind="restore_legacy",
            copy_database=copy_database,
            create_and_verify_backup=create_backup,
        )
        mark_operation_applying(pending_path, safety_root, recovery_databases)
        applying = True
        for identifier in replacement_ids:
            database_path = recovery_databases[identifier].path
            _require_checkpointed_database(database_path)
            database_path.parent.mkdir(parents=True, exist_ok=True)
            os.replace(refreshed_candidates[identifier], database_path)

        if not complete_operation(
            pending_path,
            safety_root,
            recovery_databases,
            validate_set=validate_restored_set,
        ):
            raise BackupBundleError("旧単体復元の中断記録が完了前に失われました。")
    except Exception as error:
        if record is None:
            raise BundleRestoreFailure(
                str(error),
                state="unchanged",
                backup_path=None,
            ) from error
        try:
            recovered = recover_pending(
                pending_path,
                safety_root,
                recovery_databases,
                validate_set=validate_restored_set,
            )
            if applying and not recovered:
                raise RuntimeError("旧単体復元を巻き戻す中断記録がありません。")
        except Exception as recovery_error:
            raise BundleRestoreFailure(
                f"{error}\n復旧処理にも失敗しました: {recovery_error}",
                state="recovery_pending",
                backup_path=safety_root / operation_id,
            ) from recovery_error
        automatic_backup = (
            Path(record.automatic_backup_path) if record.automatic_backup_path is not None else None
        )
        if automatic_backup is not None and not automatic_backup.is_file():
            automatic_backup = None
        raise BundleRestoreFailure(
            str(error),
            state="rolled_back" if applying else "unchanged",
            backup_path=automatic_backup,
        ) from error

    automatic_backup = Path(record.automatic_backup_path) if record.automatic_backup_path else None
    retained_safety = (
        safety_root / operation_id
        if automatic_backup is None and any(target.existed for target in record.targets)
        else None
    )
    return LegacyRestoreResult(
        automatic_backup,
        retained_safety,
        series_choice,
        added_staff_count,
    )
