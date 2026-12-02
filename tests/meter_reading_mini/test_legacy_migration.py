from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from building_manager_mini.core.settings_contracts import Staff
from building_manager_mini.db.migrations import open_database_readonly as open_common_readonly
from building_manager_mini.db.settings_repository import SQLiteSettingsRepository
from meter_reading_mini import initial_migration
from meter_reading_mini.core.errors import MigrationError
from meter_reading_mini.db import legacy_migration, migrations
from meter_reading_mini.db.connection import connect, connect_readonly
from meter_reading_mini.db.legacy_migration import migrate_legacy_database, read_legacy_settings
from meter_reading_mini.db.migrations import SCHEMA_SPECS, SCHEMA_VERSION
from meter_reading_mini.initial_migration import prepare_initial_migration_candidates


class FakeLock:
    def __init__(self, acquired: bool = True) -> None:
        self.acquired = acquired
        self.release_count = 0

    def try_acquire(self, timeout_ms: int = 100) -> bool:
        return self.acquired

    def release(self) -> None:
        self.release_count += 1


def _create_database(path: Path, version: int = 6) -> None:
    with closing(sqlite3.connect(path, autocommit=True)) as connection:
        spec = SCHEMA_SPECS[version]
        for table in spec.tables:
            connection.execute(table.sql)
        for index in spec.indexes:
            connection.execute(index.sql)
        for trigger in spec.triggers:
            connection.execute(trigger.sql)
        connection.execute(f"PRAGMA user_version = {version}")


def _migrate(new_path: Path, old_path: Path | None, **options: object) -> bool:
    options.setdefault("lock_factory", lambda _path: FakeLock())
    return migrate_legacy_database(
        new_path,
        old_path,
        common_database_path=_common_path(new_path),
        candidate_factory=prepare_initial_migration_candidates,
        **options,  # type: ignore[arg-type]
    )


def _common_path(new_path: Path) -> Path:
    return new_path.parent.parent / "common" / "common.db"


def test_read_legacy_settings_counts_correction_references_and_defaults_timezone() -> None:
    with closing(sqlite3.connect(":memory:", autocommit=True)) as connection:
        connection.execute("PRAGMA user_version = 6")
        connection.execute("CREATE TABLE staff (id INTEGER, name TEXT, is_active INTEGER)")
        connection.execute("CREATE TABLE assignment_calculation_corrections (staff_id INTEGER)")
        connection.execute("CREATE TABLE meter_app_settings (setting_key TEXT, setting_value TEXT)")
        connection.executemany(
            "INSERT INTO staff (id, name, is_active) VALUES (?, ?, ?)",
            [(3, "参照あり", 1), (8, "未参照", 0)],
        )
        connection.executemany(
            "INSERT INTO assignment_calculation_corrections (staff_id) VALUES (?)",
            [(3,), (3,)],
        )

        settings = read_legacy_settings(connection)

    assert settings.timezone == "Asia/Tokyo"
    assert [(staff.staff_id, staff.correction_reference_count) for staff in settings.staff] == [
        (3, 2),
        (8, 0),
    ]


def _paths(tmp_path: Path) -> tuple[Path, Path]:
    old_path = tmp_path / "old" / "meter_reading.db"
    new_path = tmp_path / "new" / "meter_reading" / "meter_reading.db"
    old_path.parent.mkdir()
    new_path.parent.mkdir(parents=True)
    _create_database(old_path)
    return old_path, new_path


def _leftovers(new_path: Path) -> list[Path]:
    return list(new_path.parent.glob(".meter-reading-initial-migration-*"))


def _assert_nothing_published(new_path: Path) -> None:
    assert not new_path.exists()
    assert not _common_path(new_path).exists()
    assert not _leftovers(new_path)


def test_migration_publishes_v7_and_common_from_wal_data_without_changing_old_files(
    tmp_path: Path,
) -> None:
    old_path, new_path = _paths(tmp_path)
    old_backup = old_path.parent / "backups" / "existing.db"
    old_backup.parent.mkdir()
    old_backup.write_bytes(b"old backup")
    lock = FakeLock()

    with closing(connect(old_path)) as source:
        source.execute("PRAGMA wal_autocheckpoint = 0")
        source.execute("INSERT INTO staff (id, name, is_active) VALUES (7, '旧担当', 0)")
        source.execute(
            "INSERT INTO meter_app_settings (setting_key, setting_value, updated_at) "
            "VALUES ('migration.test', '保持確認', '2026-02-04 03:00:00')"
        )
        assert Path(f"{old_path}-wal").stat().st_size > 0
        before = {path: path.read_bytes() for path in old_path.parent.rglob("*") if path.is_file()}

        assert _migrate(new_path, old_path, lock_factory=lambda _path: lock)

        assert lock.release_count == 1
        assert {
            path: path.read_bytes() for path in old_path.parent.rglob("*") if path.is_file()
        } == before
    with (
        closing(connect_readonly(new_path)) as meter,
        closing(open_common_readonly(_common_path(new_path))) as common,
    ):
        assert meter.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)
        assert meter.execute(
            "SELECT setting_value FROM meter_app_settings WHERE setting_key = 'migration.test'"
        ).fetchall() == [("保持確認",)]
        series_id = meter.execute("SELECT source_series_id FROM meter_app_metadata").fetchone()[0]
        mapping = SQLiteSettingsRepository(common).list_legacy_staff_id_map(
            "meter-reading", series_id
        )
        assert SQLiteSettingsRepository(common).get_staff(mapping[7]) == Staff(
            mapping[7], "旧担当", False, ""
        )
    assert new_path.stat().st_nlink == 1
    assert _common_path(new_path).stat().st_nlink == 1
    assert not _leftovers(new_path)
    assert not _migrate(
        new_path,
        old_path,
        lock_factory=lambda _path: pytest.fail("既存 DB のため旧ロックを再取得しました"),
    )


@pytest.mark.parametrize("version", range(1, 7))
def test_every_legacy_version_is_migrated_without_changing_source(
    tmp_path: Path, version: int
) -> None:
    old_path = tmp_path / "old" / "meter_reading.db"
    new_path = tmp_path / "new" / "meter_reading" / "meter_reading.db"
    old_path.parent.mkdir()
    new_path.parent.mkdir(parents=True)
    _create_database(old_path, 1)
    with closing(connect(old_path)) as connection:
        migrations.migrate_schema(connection, 1, version)
    before = old_path.read_bytes()

    assert _migrate(new_path, old_path)

    assert old_path.read_bytes() == before
    with closing(connect_readonly(new_path)) as meter:
        assert meter.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)
    assert _common_path(new_path).is_file()


def test_migration_callbacks_bracket_database_publication(tmp_path: Path) -> None:
    old_path, new_path = _paths(tmp_path)
    events: list[str] = []

    def before_publish() -> None:
        assert not new_path.exists()
        assert not _common_path(new_path).exists()
        events.append("before")

    def after_publish() -> None:
        assert new_path.is_file()
        assert _common_path(new_path).is_file()
        events.append("after")

    assert _migrate(
        new_path,
        old_path,
        before_publish=before_publish,
        after_publish=after_publish,
        on_publication_conflict=lambda: pytest.fail("公開成功時は競合を通知しません"),
    )
    assert events == ["before", "after"]


def test_migration_refuses_old_database_when_old_lock_is_held(tmp_path: Path) -> None:
    old_path, new_path = _paths(tmp_path)
    lock = FakeLock(acquired=False)

    with pytest.raises(MigrationError, match="旧版の検針アプリが使用中"):
        _migrate(new_path, old_path, lock_factory=lambda _path: lock)

    _assert_nothing_published(new_path)
    assert lock.release_count == 0


@pytest.mark.parametrize("version", [7, 999])
def test_v7_or_newer_old_database_is_not_copied(tmp_path: Path, version: int) -> None:
    old_path, new_path = _paths(tmp_path)
    with closing(connect(old_path)) as connection:
        connection.execute(f"PRAGMA user_version = {version}")
    before = old_path.read_bytes()

    with pytest.raises(MigrationError, match="新しい"):
        _migrate(new_path, old_path)

    _assert_nothing_published(new_path)
    assert old_path.read_bytes() == before


def test_zero_version_old_database_is_not_published(tmp_path: Path) -> None:
    old_path, new_path = _paths(tmp_path)
    with closing(connect(old_path)) as connection:
        connection.execute("PRAGMA user_version = 0")

    with pytest.raises(MigrationError, match="サポートされていません"):
        _migrate(new_path, old_path)

    _assert_nothing_published(new_path)


def test_invalid_staff_name_stops_migration_without_publishing(tmp_path: Path) -> None:
    old_path, new_path = _paths(tmp_path)
    with closing(connect(old_path)) as connection:
        connection.executemany(
            "INSERT INTO staff (id, name) VALUES (?, ?)", [(1, "同名"), (2, " 同名 ")]
        )

    with pytest.raises(MigrationError, match="重複"):
        _migrate(new_path, old_path)

    _assert_nothing_published(new_path)


def test_failure_after_candidate_creation_keeps_old_database_and_allows_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old_path, new_path = _paths(tmp_path)
    before = old_path.read_bytes()

    def fail_integrity(_conn: sqlite3.Connection) -> list[str]:
        raise MigrationError("テスト用の移行失敗")

    original = initial_migration.check_business_integrity
    monkeypatch.setattr(initial_migration, "check_business_integrity", fail_integrity)

    with pytest.raises(MigrationError, match="テスト用の移行失敗"):
        _migrate(new_path, old_path)

    _assert_nothing_published(new_path)
    assert old_path.read_bytes() == before

    monkeypatch.setattr(initial_migration, "check_business_integrity", original)
    assert _migrate(new_path, old_path)


def test_interrupted_sqlite_copy_leaves_no_formal_database_and_allows_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old_path, new_path = _paths(tmp_path)

    def interrupt_copy(source: sqlite3.Connection, destination: Path) -> None:
        destination.write_bytes(b"partial copy")
        raise OSError("copy interrupted")

    original = legacy_migration.copy_database
    monkeypatch.setattr(legacy_migration, "copy_database", interrupt_copy)

    with pytest.raises(MigrationError, match="copy interrupted"):
        _migrate(new_path, old_path)

    _assert_nothing_published(new_path)
    monkeypatch.setattr(legacy_migration, "copy_database", original)
    assert _migrate(new_path, old_path)


def test_existing_new_database_is_never_replaced(tmp_path: Path) -> None:
    old_path, new_path = _paths(tmp_path)
    new_path.write_bytes(b"invalid existing destination")

    assert not _migrate(
        new_path,
        old_path,
        lock_factory=lambda _path: pytest.fail("新 DB があるのに旧ロックを取得しました"),
    )

    assert new_path.read_bytes() == b"invalid existing destination"
    assert not _common_path(new_path).exists()


def test_existing_common_database_stops_copy_without_touching_it(tmp_path: Path) -> None:
    old_path, new_path = _paths(tmp_path)
    common = _common_path(new_path)
    common.parent.mkdir()
    common.write_bytes(b"existing common")

    with pytest.raises(MigrationError, match="共通 DB が存在"):
        _migrate(
            new_path,
            old_path,
            lock_factory=lambda _path: pytest.fail("共通 DB があるのに旧ロックを取得しました"),
        )

    assert common.read_bytes() == b"existing common"
    assert not new_path.exists()


def test_failure_immediately_before_publication_leaves_destinations_retryable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old_path, new_path = _paths(tmp_path)
    original_link = legacy_migration.os.link

    def fail_publication(source: Path, destination: Path) -> None:
        raise PermissionError("publish denied")

    monkeypatch.setattr(legacy_migration.os, "link", fail_publication)

    with pytest.raises(MigrationError, match="publish denied"):
        _migrate(new_path, old_path)

    _assert_nothing_published(new_path)

    monkeypatch.setattr(legacy_migration.os, "link", original_link)
    assert _migrate(new_path, old_path)
    assert new_path.is_file()
    assert _common_path(new_path).is_file()


def test_meter_publication_failure_removes_published_common_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old_path, new_path = _paths(tmp_path)
    original_link = legacy_migration.os.link

    def fail_meter_publication(source: Path, destination: Path) -> None:
        if destination == new_path:
            raise PermissionError("meter publish denied")
        original_link(source, destination)

    monkeypatch.setattr(legacy_migration.os, "link", fail_meter_publication)

    with pytest.raises(MigrationError, match="meter publish denied"):
        _migrate(new_path, old_path)

    _assert_nothing_published(new_path)


@pytest.mark.parametrize("racing", ["common", "meter"])
def test_destination_created_during_migration_is_not_overwritten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, racing: str
) -> None:
    old_path, new_path = _paths(tmp_path)
    racing_path = _common_path(new_path) if racing == "common" else new_path
    original_link = legacy_migration.os.link
    events: list[str] = []

    def create_destination_then_link(source: Path, destination: Path) -> None:
        if destination == racing_path:
            destination.write_bytes(b"created concurrently")
            raise FileExistsError(destination)
        original_link(source, destination)

    monkeypatch.setattr(legacy_migration.os, "link", create_destination_then_link)

    copied = _migrate(
        new_path,
        old_path,
        before_publish=lambda: events.append("before"),
        after_publish=lambda: pytest.fail("競合時に公開後コールバックを呼びません"),
        on_publication_conflict=lambda: events.append("conflict"),
    )

    assert not copied
    assert events == ["before", "conflict"]
    assert racing_path.read_bytes() == b"created concurrently"
    other = new_path if racing == "common" else _common_path(new_path)
    assert not other.exists()
    assert not _leftovers(new_path)


def test_corrupt_old_database_is_not_published(tmp_path: Path) -> None:
    old_path, new_path = _paths(tmp_path)
    old_path.write_bytes(b"not a database")
    lock = FakeLock()

    with pytest.raises(MigrationError, match="旧 DB"):
        _migrate(new_path, old_path, lock_factory=lambda _path: lock)

    _assert_nothing_published(new_path)
    assert lock.release_count == 1
    assert old_path.read_bytes() == b"not a database"


def test_unreadable_old_database_is_reported_without_creating_new_databases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old_path, new_path = _paths(tmp_path)
    lock = FakeLock()

    def deny_read(*_args: object, **_kwargs: object) -> sqlite3.Connection:
        raise PermissionError("access denied")

    monkeypatch.setattr(initial_migration, "inspect_database_readonly", deny_read)

    with pytest.raises(MigrationError, match="access denied"):
        _migrate(new_path, old_path, lock_factory=lambda _path: lock)

    _assert_nothing_published(new_path)
    assert lock.release_count == 1


def test_leftover_staging_directory_does_not_block_retry(tmp_path: Path) -> None:
    old_path, new_path = _paths(tmp_path)
    abandoned = new_path.parent / ".meter-reading-initial-migration-abandoned"
    abandoned.mkdir()
    (abandoned / "meter_reading.db").write_bytes(b"partial candidate")

    assert _migrate(new_path, old_path)

    assert new_path.is_file()
    assert (abandoned / "meter_reading.db").read_bytes() == b"partial candidate"


def test_missing_legacy_database_is_a_no_op(tmp_path: Path) -> None:
    _, new_path = _paths(tmp_path)

    assert _migrate(new_path, tmp_path / "missing" / "meter_reading.db") is False
    assert _migrate(new_path, None) is False
    _assert_nothing_published(new_path)
