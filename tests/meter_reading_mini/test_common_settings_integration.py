from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from building_manager_mini.core.settings_contracts import Staff
from building_manager_mini.db.migrations import open_database, open_database_readonly
from building_manager_mini.db.settings_repository import SQLiteSettingsRepository, transaction
from meter_reading_mini.app_context import (
    CommonStaffRepositoryAdapter,
    build_common_timezone_provider,
    create_app_context,
)


def test_meter_context_reads_common_staff_and_timezone_without_write_access(
    memory_conn: sqlite3.Connection, tmp_path: Path
) -> None:
    common_path = tmp_path / "common.db"
    with closing(open_database(common_path)) as writer:
        settings = SQLiteSettingsRepository(writer)
        with transaction(writer):
            settings.insert_staff(
                Staff(
                    "11111111-1111-4111-8111-111111111111",
                    "共通担当",
                    True,
                    "",
                )
            )

    common_connection = open_database_readonly(common_path)
    common_settings = SQLiteSettingsRepository(common_connection)
    staff_repository = CommonStaffRepositoryAdapter(common_settings)
    timezone_provider = build_common_timezone_provider(common_settings)
    context = create_app_context(
        memory_conn,
        staff_repository=staff_repository,
        timezone_provider=timezone_provider,
    )
    try:
        assert common_connection.execute("PRAGMA query_only").fetchone() == (1,)
        assert context.staff.list_staff()[0].display_name == "共通担当"
        assert (
            context.staff.require_active_staff("11111111-1111-4111-8111-111111111111").staff_id
            == "11111111-1111-4111-8111-111111111111"
        )
        assert context.timezone_provider().key == "Asia/Tokyo"
        assert not hasattr(context.staff, "create_staff")
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            common_connection.execute("UPDATE common_settings SET timezone = 'UTC'")
    finally:
        common_connection.close()


def test_common_timezone_provider_reads_updated_value(
    memory_conn: sqlite3.Connection, tmp_path: Path
) -> None:
    common_path = tmp_path / "common.db"
    with closing(open_database(common_path)) as writer:
        writer_settings = SQLiteSettingsRepository(writer)
        readonly = open_database_readonly(common_path)
        try:
            provider = build_common_timezone_provider(SQLiteSettingsRepository(readonly))
            assert provider().key == "Asia/Tokyo"
            with transaction(writer):
                writer_settings.set_timezone("UTC")
            assert provider().key == "UTC"
        finally:
            readonly.close()
