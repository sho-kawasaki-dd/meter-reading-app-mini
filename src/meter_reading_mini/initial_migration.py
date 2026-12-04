from __future__ import annotations

import logging
import os
import shutil
import sqlite3
from collections.abc import Callable, Generator, Mapping
from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import NoReturn
from uuid import uuid4

from building_manager_mini.core.backup_bundle import (
    BackupBundleError,
    classify_restore_source,
)
from building_manager_mini.core.legacy_restore import LegacyRestoreSource, LegacyStaffRecord
from building_manager_mini.core.recovery import PendingRecoveryError
from building_manager_mini.core.settings_contracts import CommonSettingsError, Staff
from building_manager_mini.core.settings_service import SettingsService
from building_manager_mini.db.backup_bundle_restore import (
    DiskUsage,
    database_size,
    require_available_space,
)
from building_manager_mini.db.migrations import (
    SQLITE_SIDECARS,
    inspect_database_readonly,
)
from building_manager_mini.db.migrations import open_database as open_common_database
from building_manager_mini.db.migrations import (
    validate_schema as validate_common_schema,
)
from building_manager_mini.db.recovery import (
    RegisteredDatabase,
    cancel_unpublished_initial_migration,
    complete_operation,
    mark_operation_applying,
    prepare_operation,
    recover_pending,
)
from building_manager_mini.db.settings_repository import SQLiteSettingsRepository
from building_manager_mini.db.settings_repository import transaction as common_transaction
from building_manager_mini.paths import AppPaths
from building_manager_mini.startup import StartupDatabaseState, validate_recovery_databases
from meter_reading_mini.core.errors import DomainError, MigrationError
from meter_reading_mini.db.backup import copy_database
from meter_reading_mini.db.connection import connect, connect_readonly
from meter_reading_mini.db.integrity import check_business_integrity, list_correction_staff_ids
from meter_reading_mini.db.legacy_migration import (
    LegacySettings,
    LockFactory,
    ensure_standalone_database,
    migrate_legacy_database,
    prepare_v6_candidate,
    publish_database_exclusively,
    read_legacy_settings,
)
from meter_reading_mini.db.migrations import (
    SCHEMA_VERSION,
    migrate_schema,
    migrate_v6_to_v7,
)

logger = logging.getLogger(__name__)

APPLICATION_ID = "meter-reading"
COMMON_DATABASE_ID = "common"


def require_correction_staff_in_common(
    meter: sqlite3.Connection, common: sqlite3.Connection
) -> None:
    """監査履歴が参照する担当者がすべて共通 DB にあることを検査する。"""
    repo = SQLiteSettingsRepository(common)
    for staff_id in list_correction_staff_ids(meter):
        if repo.get_staff(staff_id) is None:
            raise MigrationError(f"訂正記録の担当者 ID が共通 DB にありません: {staff_id}")
    table = meter.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'monthly_reading_dates'"
    ).fetchone()
    if table is not None:
        for (staff_id,) in meter.execute("SELECT DISTINCT staff_id FROM monthly_reading_dates"):
            if repo.get_staff(str(staff_id)) is None:
                raise MigrationError(f"月別検針日の担当者 ID が共通 DB にありません: {staff_id}")
    table = meter.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'measurement_definition_links'"
    ).fetchone()
    if table is not None:
        for (staff_id,) in meter.execute(
            "SELECT DISTINCT staff_id FROM measurement_definition_links"
        ):
            if repo.get_staff(str(staff_id)) is None:
                raise MigrationError(f"連動履歴の担当者 ID が共通 DB にありません: {staff_id}")


def validate_meter_common_references(
    common: sqlite3.Connection,
    meter: sqlite3.Connection,
    *,
    source_series_id: str,
    staff_id_map: Mapping[int, str],
    legacy_staff_ids: tuple[int, ...] | None = None,
    timezone: str | None = None,
) -> None:
    """検針 DB と共通 DB の担当者・系統・タイムゾーン参照を照合する。"""
    validate_common_schema(common)
    require_correction_staff_in_common(meter, common)
    series_row = meter.execute(
        "SELECT source_series_id FROM meter_app_metadata WHERE singleton = 1"
    ).fetchone()
    if series_row != (source_series_id,):
        raise MigrationError("検針 DB の移行元系統 UUID が一致しません。")
    repo = SQLiteSettingsRepository(common)
    actual_map = repo.list_legacy_staff_id_map(APPLICATION_ID, source_series_id)
    if actual_map != dict(staff_id_map) or len(set(actual_map.values())) != len(actual_map):
        raise MigrationError("共通 DB の担当者対応表と照合計画が一致しません。")
    if legacy_staff_ids is not None and not set(legacy_staff_ids).issubset(actual_map):
        raise MigrationError("共通 DB の担当者対応表に旧担当者が不足しています。")
    if timezone is not None and repo.get_timezone() != timezone:
        raise MigrationError("共通 DB の業務タイムゾーンが照合計画と一致しません。")


@dataclass(frozen=True, slots=True)
class InitialMigrationCandidates:
    common_path: Path
    meter_path: Path
    source_series_id: str
    staff_id_map: Mapping[int, str]
    timezone: str

    def validate_set(self, common_path: Path, meter_path: Path) -> None:
        """候補と反映後の DB に同じ整合性検査を適用する。"""
        with (
            inspect_database_readonly(common_path.absolute()) as common,
            inspect_database_readonly(meter_path.absolute()) as meter,
        ):
            reasons = check_business_integrity(meter)
            if reasons:
                raise MigrationError("検針 DB の業務整合性が不正です: " + "、".join(reasons))
            validate_meter_common_references(
                common,
                meter,
                source_series_id=self.source_series_id,
                staff_id_map=self.staff_id_map,
                timezone=self.timezone,
            )


@dataclass(frozen=True, slots=True)
class LegacyMeterRestoreCandidate:
    source_schema_version: int
    candidate_path: Path
    legacy_settings: LegacySettings


def _prepare_legacy_meter_v6_candidate(
    source_path: Path, candidate_path: Path
) -> tuple[int, LegacySettings]:
    if classify_restore_source(source_path) != "legacy_database":
        raise BackupBundleError("旧検針 DB の候補作成には SQLite の .db ファイルが必要です。")
    candidate_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        source_version = prepare_v6_candidate(
            source_path.absolute(),
            candidate_path,
            inspect_source=lambda path: inspect_database_readonly(
                path, workspace_parent=candidate_path.parent
            ),
        )
        with closing(connect_readonly(candidate_path, immutable=True)) as candidate:
            legacy_settings = read_legacy_settings(candidate)
    except (OSError, sqlite3.Error, DomainError) as error:
        raise MigrationError(f"旧単体 DB の候補を作成・検査できません: {error}") from error
    return source_version, legacy_settings


def prepare_legacy_meter_restore_source(
    source_path: Path, candidate_path: Path
) -> LegacyRestoreSource:
    """旧単体 DB を検査して、指定された一時パスに v6 候補を作る。"""
    source_version, legacy_settings = _prepare_legacy_meter_v6_candidate(
        source_path, candidate_path
    )
    return LegacyRestoreSource(
        source_version,
        candidate_path,
        tuple(
            LegacyStaffRecord(
                item.staff_id,
                item.name,
                item.is_active,
                item.correction_reference_count,
            )
            for item in legacy_settings.staff
        ),
        legacy_settings.timezone,
    )


def migrate_legacy_meter_restore_candidate(
    candidate_path: Path, source_series_id: str, staff_id_map: Mapping[int, str]
) -> None:
    """照合計画の系統 UUID・担当者 UUID を v6 候補へ適用して v7 化する。"""
    with closing(connect(candidate_path)) as meter:
        migrate_v6_to_v7(
            meter,
            source_series_id=source_series_id,
            staff_id_map=staff_id_map,
        )
        migrate_schema(meter, 7, SCHEMA_VERSION)
    ensure_standalone_database(candidate_path)


@contextmanager
def prepare_legacy_meter_restore_candidate(
    source_path: Path,
    paths: AppPaths,
    *,
    disk_usage: DiskUsage = shutil.disk_usage,
) -> Generator[LegacyMeterRestoreCandidate]:
    """旧単体 DB を検査し、一時領域に v6 候補と旧設定情報を準備する。"""
    if classify_restore_source(source_path) != "legacy_database":
        raise BackupBundleError("旧検針 DB の候補作成には SQLite の .db ファイルが必要です。")
    if not paths.data_dir.is_dir():
        raise BackupBundleError(f"一時候補の保存先がありません: {paths.data_dir}")

    current_sizes = {
        database_id: database_size(database_path)
        for database_id, database_path in (
            (COMMON_DATABASE_ID, paths.common_db_path),
            (APPLICATION_ID, paths.db_path),
        )
    }
    source_size = database_size(source_path)
    common_candidate_size = max(current_sizes[COMMON_DATABASE_ID], 64 * 1024)
    current_total = sum(current_sizes.values())
    required = source_size + common_candidate_size + current_total * 2
    require_available_space(paths.data_dir, required, disk_usage=disk_usage)

    with TemporaryDirectory(prefix=".legacy-meter-restore-", dir=paths.data_dir) as directory:
        candidate_path = Path(directory) / "meter_reading_v6.db"
        try:
            source_version, legacy_settings = _prepare_legacy_meter_v6_candidate(
                source_path, candidate_path
            )
        except (OSError, sqlite3.Error, DomainError) as error:
            raise MigrationError(f"旧単体 DB の候補を作成・検査できません: {error}") from error
        yield LegacyMeterRestoreCandidate(
            source_version,
            candidate_path,
            legacy_settings,
        )


@contextmanager
def prepare_initial_migration_candidates(
    source_path: Path, workspace_parent: Path
) -> Generator[InitialMigrationCandidates]:
    """正式パスを変更せず、検査済みの候補を一時領域の寿命内だけ貸し出す。"""
    with TemporaryDirectory(
        prefix=".meter-reading-initial-migration-", dir=workspace_parent
    ) as directory:
        workspace = Path(directory)
        meter_path = workspace / "meter_reading.db"
        common_path = workspace / "common.db"
        try:
            prepare_v6_candidate(
                source_path.absolute(),
                meter_path,
                inspect_source=lambda path: inspect_database_readonly(
                    path, workspace_parent=workspace
                ),
            )
            with closing(connect_readonly(meter_path, immutable=True)) as meter:
                legacy = read_legacy_settings(meter)
            source_series_id = str(uuid4())
            staff = {
                row.staff_id: Staff(str(uuid4()), row.name, row.is_active, "")
                for row in legacy.staff
            }
            with closing(open_common_database(common_path)) as common:
                SettingsService(
                    SQLiteSettingsRepository(common),
                    transaction_factory=lambda: common_transaction(common),
                    has_business_date_dependencies=lambda: False,
                ).register_legacy_settings(
                    source_application=APPLICATION_ID,
                    source_database_id=source_series_id,
                    staff_by_legacy_id=staff,
                    timezone=legacy.timezone,
                )
            staff_id_map = {old_id: row.staff_id for old_id, row in staff.items()}
            with closing(connect(meter_path)) as meter:
                migrate_v6_to_v7(
                    meter, source_series_id=source_series_id, staff_id_map=staff_id_map
                )
                migrate_schema(meter, 7, SCHEMA_VERSION)
            for path in (common_path, meter_path):
                ensure_standalone_database(path)
            candidates = InitialMigrationCandidates(
                common_path, meter_path, source_series_id, staff_id_map, legacy.timezone
            )
            candidates.validate_set(common_path, meter_path)
        except (CommonSettingsError, OSError, sqlite3.Error) as error:
            raise MigrationError(f"初回移行の候補を作成・検査できません: {error}") from error
        yield candidates


@dataclass(frozen=True, slots=True)
class InitialMigrationResult:
    automatic_backup_path: Path | None


def _migration_targets(
    databases: Mapping[str, RegisteredDatabase],
) -> tuple[str, str]:
    if COMMON_DATABASE_ID not in databases or APPLICATION_ID not in databases:
        raise ValueError("初回移行には共通 DB と検針 DB の登録が必要です。")
    return COMMON_DATABASE_ID, APPLICATION_ID


def _restore_original_state(paths: AppPaths, databases: Mapping[str, RegisteredDatabase]) -> None:
    recover_pending(
        paths.recovery_pending_path,
        paths.safety_backup_root,
        databases,
        validate_set=lambda: validate_recovery_databases(databases),
    )


def _abort_migration(
    paths: AppPaths, databases: Mapping[str, RegisteredDatabase], error: Exception
) -> NoReturn:
    """反映済みの DB を含む全対象を保全時点へ戻す。戻せない場合は起動禁止の例外を送出する。"""
    logger.error("初回移行を中止し、保全時点へ戻します", exc_info=error)
    try:
        _restore_original_state(paths, databases)
    except PendingRecoveryError as recovery_error:
        raise recovery_error from error
    detail = error.message if isinstance(error, DomainError) else str(error)
    raise MigrationError(
        f"初回移行を完了できなかったため、移行前の状態へ戻しました。原因: {detail}"
    ) from error


def _require_standalone_database(path: Path) -> None:
    """置換前に WAL を確定し、旧 WAL を新 DB へ持ち込まないよう関連ファイルの除去を確認する。"""
    with closing(connect(path)) as connection:
        checkpoint = connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
    if checkpoint is None or tuple(checkpoint) != (0, 0, 0):
        raise MigrationError(f"検針 DB の確定データを整理できません: {checkpoint}")
    for suffix in SQLITE_SIDECARS:
        sidecar = Path(f"{path}{suffix}")
        if sidecar.exists():
            raise MigrationError(f"検針 DB の関連ファイルが残っているため置換できません: {sidecar}")


def migrate_current_root_database(
    paths: AppPaths,
    databases: Mapping[str, RegisteredDatabase],
    *,
    validate_meter_database: Callable[[Path], None],
) -> InitialMigrationResult:
    """新しい保存先にある共通 DB なしの検針 DB (v1～v6) を v7 へ移行し、共通 DB を作る。

    全体ロック取得・中断復旧の後、検針・共通 DB の接続がない状態で呼び出す。
    旧検針 DB は単体の自動保全 (backups/initial-migration-<操作ID>.db) へ残し、
    失敗時は共通 DB を不存在、検針 DB を移行前の内容へ戻す。
    """
    common_id, meter_id = _migration_targets(databases)
    if paths.common_db_path.exists():
        raise MigrationError("共通 DB が存在するため、検針 DB の初回移行を実行できません。")
    if not paths.db_path.is_file():
        raise MigrationError(f"移行対象の検針 DB がありません: {paths.db_path}")

    operation_id = uuid4().hex

    def create_standalone_backup(snapshots: Mapping[str, Path]) -> Path:
        if set(snapshots) != {meter_id}:
            raise ValueError("初回移行用の単体自動保全を作成できません。")
        backup_path = paths.backup_root / f"initial-migration-{operation_id}.db"
        partial_path = backup_path.with_name(backup_path.name + ".partial")
        try:
            shutil.copyfile(snapshots[meter_id], partial_path)
            validate_meter_database(partial_path)
            os.replace(partial_path, backup_path)
        finally:
            with suppress(FileNotFoundError):
                partial_path.unlink()
        return backup_path

    with prepare_initial_migration_candidates(paths.db_path, paths.meter_reading_dir) as candidates:
        record = prepare_operation(
            paths.recovery_pending_path,
            paths.safety_backup_root,
            databases,
            [common_id, meter_id],
            operation_id=operation_id,
            operation_kind="initial_migration",
            copy_database=copy_database,
            create_and_verify_backup=create_standalone_backup,
        )
        try:
            mark_operation_applying(
                paths.recovery_pending_path, paths.safety_backup_root, databases
            )
            _require_standalone_database(paths.db_path)
            paths.common_db_path.parent.mkdir(parents=True, exist_ok=True)
            publish_database_exclusively(candidates.common_path, paths.common_db_path)
            os.replace(candidates.meter_path, paths.db_path)
        except Exception as error:
            _abort_migration(paths, databases, error)

    try:
        if not complete_operation(
            paths.recovery_pending_path,
            paths.safety_backup_root,
            databases,
            validate_set=lambda: candidates.validate_set(paths.common_db_path, paths.db_path),
        ):
            raise PendingRecoveryError("初回移行の中断記録が完了前に失われました。")
    except Exception as error:
        _abort_migration(paths, databases, error)
    return InitialMigrationResult(
        Path(record.automatic_backup_path) if record.automatic_backup_path else None
    )


def migrate_legacy_root_database(
    paths: AppPaths,
    legacy_database_path: Path | None,
    databases: Mapping[str, RegisteredDatabase],
    *,
    lock_factory: LockFactory,
) -> bool:
    """旧保存先の検針 DB (v1～v6) を変更せず、新しい保存先へ v7 と共通 DB として複製する。

    両 DB とも元々不存在のため自動保全は作らない。公開前の競合は記録を取り消し、
    公開後の失敗は両 DB を不存在へ戻す。
    """
    common_id, meter_id = _migration_targets(databases)
    operation_id = uuid4().hex
    captured: list[InitialMigrationCandidates] = []
    prepared = False
    cancelled = False

    @contextmanager
    def capture_candidates(
        source: Path, workspace_parent: Path
    ) -> Generator[InitialMigrationCandidates]:
        with prepare_initial_migration_candidates(source, workspace_parent) as candidates:
            captured.append(candidates)
            yield candidates

    def unexpected_backup(_snapshots: Mapping[str, Path]) -> Path:
        raise ValueError("両 DB が不存在の初回複製では自動保全を作成しません。")

    def before_publish() -> None:
        nonlocal prepared
        prepare_operation(
            paths.recovery_pending_path,
            paths.safety_backup_root,
            databases,
            [common_id, meter_id],
            operation_id=operation_id,
            operation_kind="initial_migration",
            copy_database=copy_database,
            create_and_verify_backup=unexpected_backup,
        )
        prepared = True
        mark_operation_applying(paths.recovery_pending_path, paths.safety_backup_root, databases)

    def after_publish() -> None:
        if not complete_operation(
            paths.recovery_pending_path,
            paths.safety_backup_root,
            databases,
            validate_set=lambda: captured[0].validate_set(paths.common_db_path, paths.db_path),
        ):
            raise PendingRecoveryError("旧 DB 移行の中断記録が完了前に失われました。")

    def cancel_publication() -> None:
        nonlocal cancelled
        if not cancel_unpublished_initial_migration(
            paths.recovery_pending_path, paths.safety_backup_root, databases
        ):
            raise PendingRecoveryError("公開競合後の移行記録を確認できません。")
        cancelled = True

    try:
        return migrate_legacy_database(
            paths.db_path,
            legacy_database_path,
            common_database_path=paths.common_db_path,
            candidate_factory=capture_candidates,
            lock_factory=lock_factory,
            before_publish=before_publish,
            after_publish=after_publish,
            on_publication_conflict=cancel_publication,
        )
    except Exception as error:
        if prepared and not cancelled:
            _abort_migration(paths, databases, error)
        raise


def run_initial_migration(
    state: StartupDatabaseState,
    paths: AppPaths,
    legacy_database_path: Path | None,
    databases: Mapping[str, RegisteredDatabase],
    *,
    validate_meter_database: Callable[[Path], None],
    lock_factory: LockFactory,
    confirm_legacy_copy: Callable[[Path], bool],
    notify_completed: Callable[[Path | None, Path | None], None],
) -> None:
    """DB 状態判定の移行行に応じて初回移行を実行し、確認・完了を利用者へ知らせる。

    全体ロック取得・中断復旧の後、検針・共通 DB の接続がない状態で呼び出す。
    """
    try:
        if state == StartupDatabaseState.LEGACY_AT_CURRENT_PATH:
            result = migrate_current_root_database(
                paths, databases, validate_meter_database=validate_meter_database
            )
            notify_completed(None, result.automatic_backup_path)
        elif state == StartupDatabaseState.LEGACY_AT_OLD_PATH:
            if legacy_database_path is None:
                raise ValueError("旧保存先のパスがありません。")
            if not confirm_legacy_copy(legacy_database_path):
                raise MigrationError(
                    "初回移行を取り消しました。DB は作成・変更していません。"
                    "移行するときは、検針の選択または共通設定をもう一度開いてください。"
                )
            if migrate_legacy_root_database(
                paths, legacy_database_path, databases, lock_factory=lock_factory
            ):
                notify_completed(legacy_database_path, None)
        else:
            raise ValueError(f"初回移行の対象ではない状態です: {state}")
    except MigrationError as error:
        if state == StartupDatabaseState.LEGACY_AT_OLD_PATH:
            note = "旧 DB と旧バックアップは変更していません。"
        else:
            note = "移行前の検針 DB は元の状態です。"
        raise MigrationError(
            f"{error.message}\n{note}"
            "原因を解消してから、検針の選択または共通設定をもう一度開いてください。",
            error.backup_path,
        ) from error
