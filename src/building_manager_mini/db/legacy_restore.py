from __future__ import annotations

import hashlib
import shutil
import sqlite3
import stat
from collections.abc import Callable, Mapping
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from types import MappingProxyType

from building_manager_mini.core.application_contracts import BackupDatabase, LegacyRestoreDatabase
from building_manager_mini.core.backup_bundle import (
    BackupBundleError,
    classify_restore_source,
)
from building_manager_mini.core.legacy_restore import (
    COMMON_DATABASE_ID,
    METER_DATABASE_ID,
    LegacyRestorePlan,
    LegacyRestorePreview,
    LegacyRestoreSource,
)
from building_manager_mini.core.settings_contracts import CommonSettingsError
from building_manager_mini.core.settings_service import SettingsService
from building_manager_mini.db.backup_bundle_restore import (
    DiskUsage,
    database_size,
    require_available_space,
)
from building_manager_mini.db.migrations import (
    SQLITE_SIDECARS,
)
from building_manager_mini.db.migrations import (
    open_database as open_common_database,
)
from building_manager_mini.db.migrations import (
    open_database_readonly as open_common_database_readonly,
)
from building_manager_mini.db.migrations import (
    validate_schema as validate_common_schema,
)
from building_manager_mini.db.settings_repository import SQLiteSettingsRepository, transaction

_IDENTITY_SIDECARS = ("-wal", "-journal")
_CHUNK_BYTES = 1024 * 1024


@dataclass(frozen=True, slots=True)
class _FileIdentity:
    device: int
    inode: int
    size: int
    modified_ns: int


@dataclass(frozen=True, slots=True)
class _SourceIdentity:
    main: _FileIdentity
    sidecars: tuple[tuple[str, _FileIdentity | None], ...]
    sha256: str


@dataclass(slots=True)
class PreparedLegacyRestore:
    """旧単体復元のプレビューと DB 非公開候補。使用後は close で破棄する。"""

    source_path: Path
    preview: LegacyRestorePreview
    candidate_paths: Mapping[str, Path]
    _source_identity: _SourceIdentity
    _current_identities: Mapping[str, tuple[_FileIdentity | None, ...]]
    _current_paths: Mapping[str, Path]
    _temporary_directory: TemporaryDirectory[str]

    def verify(self, source_path: Path, plan: LegacyRestorePlan) -> None:
        try:
            self._verify(source_path, plan)
        except BaseException:
            self.close()
            raise

    def _verify(self, source_path: Path, plan: LegacyRestorePlan) -> None:
        if source_path.absolute() != self.source_path:
            raise BackupBundleError("プレビュー後に復元元が変わりました。再選択してください。")
        if plan != self.preview.plan:
            raise BackupBundleError("プレビュー後に担当者等の照合計画が変わりました。")
        if _source_identity(source_path) != self._source_identity:
            raise BackupBundleError(
                "プレビュー後に復元元ファイルまたは関連ファイルが変更されました。"
            )
        for database_id, signatures in self._current_identities.items():
            path = self._current_database_path(database_id)
            if _database_identity(path) != signatures:
                raise BackupBundleError(
                    f"プレビュー後に現行 {database_id} DB が変更されました。再検査してください。"
                )

    def _current_database_path(self, database_id: str) -> Path:
        if database_id not in self._current_paths:
            raise BackupBundleError("現行 DB の再検査情報がありません。")
        return self._current_paths[database_id]

    def close(self) -> None:
        self._temporary_directory.cleanup()

    def __enter__(self) -> PreparedLegacyRestore:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()


def prepare_legacy_restore(
    source_path: Path,
    plan: LegacyRestorePlan,
    *,
    data_root: Path,
    common_database_path: Path,
    meter_database_path: Path,
    meter_restore: LegacyRestoreDatabase,
    backup_databases: Mapping[str, BackupDatabase] | None = None,
    has_business_date_dependencies: Callable[[], object],
    skip_automatic_backup: Callable[[Mapping[str, Path]], object],
    disk_usage: DiskUsage = shutil.disk_usage,
) -> PreparedLegacyRestore:
    """旧単体 DB と照合計画から、検査済み候補と変更のないプレビューを作る。"""
    if classify_restore_source(source_path) != "legacy_database":
        raise BackupBundleError("旧単体復元には SQLite の .db ファイルが必要です。")
    if not data_root.is_dir():
        raise BackupBundleError(f"一時候補の保存先がありません: {data_root}")
    if not common_database_path.is_file():
        raise BackupBundleError("共通 DB がないため旧単体復元の候補を作成できません。")

    database_paths = {
        COMMON_DATABASE_ID: common_database_path.absolute(),
        METER_DATABASE_ID: meter_database_path.absolute(),
    }
    registered_databases = backup_databases or {}
    for identifier, database in registered_databases.items():
        path = database.path.absolute()
        if identifier in database_paths:
            if database_paths[identifier] != path:
                raise BackupBundleError(f"復元対象 DB のパスが一致しません: {identifier}")
        else:
            database_paths[identifier] = path
    initial_identities = {
        identifier: _database_identity(path) for identifier, path in database_paths.items()
    }
    source_identity = _source_identity(source_path)
    current_sizes = {identifier: database_size(path) for identifier, path in database_paths.items()}
    source_size = database_size(source_path)
    required = (
        source_size
        + max(current_sizes[COMMON_DATABASE_ID], 64 * 1024)
        + sum(current_sizes.values()) * 2
    )
    require_available_space(data_root, required, disk_usage=disk_usage)

    _validate_replacement_plan(plan)
    if not callable(has_business_date_dependencies) or not callable(skip_automatic_backup):
        raise TypeError("旧単体復元の検査処理が不正です。")
    if plan.timezone_changed:
        has_dependencies = has_business_date_dependencies()
        if type(has_dependencies) is not bool or has_dependencies:
            raise BackupBundleError(
                "業務日依存データがある、または判定できないためタイムゾーンを変更できません。"
            )
    temporary_directory = TemporaryDirectory(prefix=".legacy-restore-", dir=data_root)
    workspace = Path(temporary_directory.name)
    try:
        meter_candidate = workspace / "meter_reading_v6.db"
        source = meter_restore.prepare_candidate(source_path.absolute(), meter_candidate)
        if source.candidate_path.absolute() != meter_candidate.absolute():
            raise BackupBundleError("旧 DB 候補の保存先が不正です。")
        _validate_plan_source(plan, source)

        with closing(
            open_common_database_readonly(database_paths[COMMON_DATABASE_ID])
        ) as current_common:
            validate_common_schema(current_common)
            current_repository = SQLiteSettingsRepository(current_common)
            current_timezone = current_repository.get_timezone()
            current_staff_ids = {
                staff.staff_id for staff in current_repository.list_staff(include_inactive=True)
            }
            current_series_map = current_repository.list_legacy_staff_id_map(
                METER_DATABASE_ID, plan.source_series_id
            )
        if plan.timezone_changed != (plan.timezone != current_timezone):
            raise BackupBundleError("照合計画のタイムゾーン変更状態が現行設定と一致しません。")
        current_series_id = (
            meter_restore.read_series_id(database_paths[METER_DATABASE_ID])
            if initial_identities[METER_DATABASE_ID][0] is not None
            else None
        )
        _validate_current_plan(
            plan,
            current_series_id,
            current_staff_ids,
            current_series_map,
        )
        source_record_counts = _record_counts(meter_candidate)

        common_candidate = database_paths[COMMON_DATABASE_ID]
        candidate_paths: dict[str, Path] = {METER_DATABASE_ID: meter_candidate}
        if COMMON_DATABASE_ID in plan.replacement_database_ids:
            common_candidate = workspace / "common.db"
            _copy_with_backup(database_paths[COMMON_DATABASE_ID], common_candidate)
            with closing(open_common_database(common_candidate)) as common:
                SettingsService(
                    SQLiteSettingsRepository(common),
                    transaction_factory=lambda: transaction(common),
                    has_business_date_dependencies=lambda: False,
                ).apply_legacy_restore(
                    source_application=METER_DATABASE_ID,
                    source_database_id=plan.source_series_id,
                    staff_to_add=plan.staff_to_add,
                    mapping_additions=plan.mapping_additions,
                    timezone=plan.timezone if plan.timezone_changed else None,
                )
            _ensure_standalone(common_candidate)
            candidate_paths[COMMON_DATABASE_ID] = common_candidate

        staff_id_map = dict(plan.staff_id_map)
        source_staff_ids = {item.legacy_staff_id for item in source.legacy_staff}
        source_staff_map = {
            legacy_id: staff_id
            for legacy_id, staff_id in staff_id_map.items()
            if legacy_id in source_staff_ids
        }
        meter_restore.migrate_candidate(meter_candidate, plan.source_series_id, source_staff_map)
        with closing(open_common_database_readonly(common_candidate)) as common:
            validate_common_schema(common)
            candidate_timezone = SQLiteSettingsRepository(common).get_timezone()
        if plan.timezone_changed:
            if current_timezone == plan.timezone or candidate_timezone != plan.timezone:
                raise BackupBundleError("業務タイムゾーンの候補が照合計画と一致しません。")
        elif candidate_timezone != current_timezone:
            raise BackupBundleError("復元候補で業務タイムゾーンが変更されています。")

        legacy_ids = tuple(sorted(item.legacy_staff_id for item in source.legacy_staff))
        meter_restore.validate_set(
            meter_candidate,
            common_candidate,
            plan.source_series_id,
            staff_id_map,
            legacy_ids,
        )
        for identifier, database in registered_databases.items():
            if (
                identifier in {COMMON_DATABASE_ID, METER_DATABASE_ID}
                or initial_identities[identifier][0] is None
            ):
                continue
            database.validate_candidate(database_paths[identifier])
            database.validate_against_common(database_paths[identifier], common_candidate)
        _ensure_standalone(meter_candidate)
        source_identity_after = _source_identity(source_path)
        current_identities_after = {
            identifier: _database_identity(path) for identifier, path in database_paths.items()
        }
        if source_identity_after != source_identity:
            raise BackupBundleError("候補作成中に復元元が変更されました。")
        if current_identities_after != initial_identities:
            changed = sorted(
                identifier
                for identifier, identity in current_identities_after.items()
                if identity != initial_identities[identifier]
            )
            raise BackupBundleError("候補作成中に現行 DB が変更されました: " + "、".join(changed))

        existing_databases = {
            identifier: path
            for identifier, path in database_paths.items()
            if initial_identities[identifier][0] is not None
        }
        should_skip_backup = skip_automatic_backup(MappingProxyType(existing_databases))
        if type(should_skip_backup) is not bool:
            raise BackupBundleError("自動保全 ZIP の判定結果が不正です。")
        will_create_automatic_backup = bool(existing_databases) and not should_skip_backup
        preview = LegacyRestorePreview(
            source_schema_version=source.source_schema_version,
            source_sha256=source_identity.sha256,
            source_timezone=source.legacy_timezone,
            source_record_counts=source_record_counts,
            plan=plan,
            will_create_automatic_backup=will_create_automatic_backup,
        )
        prepared = PreparedLegacyRestore(
            source_path=source_path.absolute(),
            preview=preview,
            candidate_paths=MappingProxyType(candidate_paths),
            _source_identity=source_identity,
            _current_identities=MappingProxyType(current_identities_after),
            _current_paths=MappingProxyType(database_paths),
            _temporary_directory=temporary_directory,
        )
        return prepared
    except BackupBundleError:
        temporary_directory.cleanup()
        raise
    except (OSError, sqlite3.Error, ValueError, TypeError, CommonSettingsError) as error:
        temporary_directory.cleanup()
        raise BackupBundleError(f"旧単体復元の候補を作成・検査できません: {error}") from error
    except BaseException:
        temporary_directory.cleanup()
        raise


def _validate_replacement_plan(plan: LegacyRestorePlan) -> None:
    expected_replacements = (
        (COMMON_DATABASE_ID, METER_DATABASE_ID)
        if plan.staff_to_add or plan.mapping_additions or plan.timezone_changed
        else (METER_DATABASE_ID,)
    )
    if plan.replacement_database_ids != expected_replacements:
        raise BackupBundleError("照合計画の置換対象 DB が変更内容と一致しません。")
    mapping = dict(plan.staff_id_map)
    if (
        len(mapping) != len(plan.staff_id_map)
        or len(set(mapping.values())) != len(mapping)
        or tuple(sorted(mapping)) != tuple(item[0] for item in plan.staff_id_map)
    ):
        raise BackupBundleError("照合計画の担当者対応表が 1 対 1 ではありません。")
    additions = dict(plan.mapping_additions)
    if len(additions) != len(plan.mapping_additions) or any(
        mapping.get(legacy_id) != staff_id for legacy_id, staff_id in additions.items()
    ):
        raise BackupBundleError("照合計画の追加対応表が不正です。")
    expected_additions = {
        match.legacy_staff_id: match.common_staff_id
        for match in plan.staff_matches
        if match.disposition != "reused"
    }
    if additions != expected_additions:
        raise BackupBundleError("照合計画の対応表追加が担当者の照合結果と一致しません。")
    added_staff_ids = {
        match.common_staff_id for match in plan.staff_matches if match.disposition == "added"
    }
    if added_staff_ids != {staff.staff_id for staff in plan.staff_to_add}:
        raise BackupBundleError("照合計画の新規担当者と対応表が一致しません。")


def _validate_plan_source(plan: LegacyRestorePlan, source: LegacyRestoreSource) -> None:
    source_staff = {staff.legacy_staff_id: staff for staff in source.legacy_staff}
    mapping = dict(plan.staff_id_map)
    if not set(source_staff).issubset(mapping):
        raise BackupBundleError("照合計画が旧 DB の担当者全件を含んでいません。")
    matches = {match.legacy_staff_id: match for match in plan.staff_matches}
    if set(matches) != set(source_staff):
        raise BackupBundleError("照合計画の担当者一覧が旧 DB と一致しません。")
    for legacy_id, legacy_staff in source_staff.items():
        match = matches[legacy_id]
        if (
            match.legacy_display_name != legacy_staff.display_name
            or match.is_active != legacy_staff.is_active
            or match.correction_reference_count != legacy_staff.correction_reference_count
            or match.common_staff_id != mapping[legacy_id]
        ):
            raise BackupBundleError("照合計画の担当者情報が旧 DB と一致しません。")
        if match.disposition == "added":
            new_staff = next(
                staff for staff in plan.staff_to_add if staff.staff_id == match.common_staff_id
            )
            if not new_staff.display_name.strip() or new_staff.is_active != legacy_staff.is_active:
                raise BackupBundleError("照合計画の新規担当者情報が旧 DB と一致しません。")
    if plan.timezone != source.legacy_timezone:
        raise BackupBundleError("照合計画の業務タイムゾーンが旧 DB と一致しません。")


def _validate_current_plan(
    plan: LegacyRestorePlan,
    current_series_id: str | None,
    current_staff_ids: set[str],
    current_series_map: Mapping[int, str],
) -> None:
    added_staff_ids = {staff.staff_id for staff in plan.staff_to_add}
    if added_staff_ids & current_staff_ids:
        raise BackupBundleError("照合計画の新規担当者が現行共通 DB と重複しています。")
    if set(dict(plan.staff_id_map).values()) - added_staff_ids - current_staff_ids:
        raise BackupBundleError("照合計画の既存担当者が共通 DB にありません。")
    if plan.series_choice == "same":
        if current_series_id != plan.source_series_id:
            raise BackupBundleError("現行検針 DB の系統 UUID が照合計画と一致しません。")
        expected_existing = dict(plan.staff_id_map)
        for legacy_id, _staff_id in plan.mapping_additions:
            expected_existing.pop(legacy_id, None)
        if dict(current_series_map) != expected_existing:
            raise BackupBundleError("現行の担当者対応表が照合計画から変更されています。")
    elif current_series_map:
        raise BackupBundleError("別系統の照合計画が現行の担当者対応表と衝突しています。")


def _source_identity(path: Path) -> _SourceIdentity:
    signatures = _database_identity(path)
    main_signature = signatures[0]
    if main_signature is None:
        raise BackupBundleError(f"復元元ファイルがありません: {path}")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(_CHUNK_BYTES):
            digest.update(chunk)
    if _database_identity(path) != signatures:
        raise BackupBundleError(f"識別中に復元元が変更されました: {path}")
    return _SourceIdentity(
        main_signature,
        tuple(zip(_IDENTITY_SIDECARS, signatures[1:], strict=True)),
        digest.hexdigest(),
    )


def _database_identity(path: Path) -> tuple[_FileIdentity | None, ...]:
    identity: list[_FileIdentity | None] = [_file_identity(path)]
    for suffix in _IDENTITY_SIDECARS:
        sidecar_identity = _file_identity(Path(f"{path}{suffix}"))
        # 読取専用 SQLite 接続が残す空の sidecar は DB 内容を変更しない。
        identity.append(
            sidecar_identity if sidecar_identity is None or sidecar_identity.size > 0 else None
        )
    return tuple(identity)


def _file_identity(path: Path) -> _FileIdentity | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise BackupBundleError(f"通常の単独ファイルではありません: {path}")
    return _FileIdentity(info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)


def _copy_with_backup(source_path: Path, destination_path: Path) -> None:
    before = _database_identity(source_path)
    with (
        closing(open_common_database_readonly(source_path)) as source,
        closing(sqlite3.connect(destination_path, autocommit=True)) as destination,
    ):
        source.backup(destination)
    if _database_identity(source_path) != before:
        raise BackupBundleError(f"共通 DB の複製中に現行 DB が変更されました: {source_path}")


def _ensure_standalone(path: Path) -> None:
    with closing(sqlite3.connect(path, autocommit=True)) as connection:
        connection.execute("PRAGMA busy_timeout = 5000")
        checkpoint = connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        if checkpoint is None or tuple(checkpoint) != (0, 0, 0):
            raise BackupBundleError(f"候補 DB の WAL を確定できません: {path}")
        mode = connection.execute("PRAGMA journal_mode = DELETE").fetchone()
        if mode is None or str(mode[0]).lower() != "delete":
            raise BackupBundleError(f"候補 DB を単独ファイルにできません: {path}")
    for suffix in SQLITE_SIDECARS:
        sidecar = Path(f"{path}{suffix}")
        try:
            sidecar.lstat()
        except FileNotFoundError:
            continue
        raise BackupBundleError(f"候補 DB に関連ファイルが残っています: {sidecar}")


def _record_counts(path: Path) -> tuple[tuple[str, int], ...]:
    with closing(
        sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, autocommit=True)
    ) as connection:
        connection.execute("PRAGMA query_only = ON")
        tables = connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' "
            "AND name NOT GLOB 'sqlite_*' ORDER BY name"
        )
        counts: list[tuple[str, int]] = []
        for (name,) in tables:
            quoted_name = '"' + str(name).replace('"', '""') + '"'
            row = connection.execute(f"SELECT count(*) FROM {quoted_name}").fetchone()
            if row is None or type(row[0]) is not int or row[0] < 0:
                raise BackupBundleError(f"旧 DB の件数を取得できません: {name}")
            counts.append((str(name), row[0]))
        return tuple(counts)
