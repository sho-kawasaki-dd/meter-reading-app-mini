from __future__ import annotations

import hashlib
import io
import json
import sqlite3
import zipfile
from contextlib import closing
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import NamedTuple
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from PIL import Image

from building_manager_mini.core.application_contracts import BackupDatabase
from building_manager_mini.core.backup_bundle import (
    MANIFEST_NAME,
    BackupBundleError,
    BundleLineageChoiceRequired,
    BundleManifest,
    inspect_bundle_archive,
)
from building_manager_mini.db.backup_bundle import (
    common_backup_database,
    create_backup_bundle,
)
from building_manager_mini.db.backup_bundle_recovery import apply_prepared_bundle_restore
from building_manager_mini.db.backup_bundle_restore import (
    prepare_restore_bundle,
    revalidate_restore_bundle,
)
from building_manager_mini.db.migrations import create_database, open_database
from building_manager_mini.db.recovery import RegisteredDatabase
from building_manager_mini.paths import AppPaths, ensure_dirs
from building_manager_mini.startup import (
    migrate_registered_application_database,
    register_backup_databases,
    register_recovery_databases,
    validate_application_migration_rollback,
    validate_recovery_databases,
    validate_registered_database_state,
)
from meter_reading_mini.db.migrations import open_database as open_meter_database
from meter_reading_mini.runtime import (
    meter_backup_databases,
    meter_recovery_databases,
    read_meter_series_id,
    validate_meter_backup_against_common,
)
from shift_mini.core.month_contracts import ShiftRequest
from shift_mini.db.migrations import open_database as open_shift_database
from shift_mini.db.month_repositories import SQLiteMonthRepository
from shift_mini.runtime import shift_backup_databases
from tests.shift_mini.test_database import (
    _confirm_valid_month,
    _insert_second_version_with_assignment_change,
    _insert_valid_month,
)
from tests.work_log_mini.test_integrity import _create_common
from tests.work_log_mini.test_mail_service import FakeComposer, _ready_mail, _recipient
from tests.work_log_mini.test_output_service import CLIENT_ID, STAFF_ID, CommonSettings, Renderer
from work_log_mini.core.content_hash import (
    calculate_content_hash,
    calculate_meter_comparison_hash,
    calculate_weather_comparison_hash,
)
from work_log_mini.core.contracts import ClientRecord, StaffRecord, TemplateFieldRecord
from work_log_mini.core.jma_daily_parser import WeatherField
from work_log_mini.core.mail_contracts import MailLaunchPending
from work_log_mini.core.mail_service import MailService
from work_log_mini.core.output_service import JournalOutputService
from work_log_mini.core.service import WorkLogService
from work_log_mini.core.shift_contracts import JournalShiftComparisonState
from work_log_mini.core.weather_values import serialize_manual_weather_value
from work_log_mini.db import migrations as work_log_migrations
from work_log_mini.db.connection import connect as connect_work_log
from work_log_mini.db.connection import transaction as work_log_transaction
from work_log_mini.db.integrity import _journal_content
from work_log_mini.db.mail_repository import SQLiteMailRepository
from work_log_mini.db.migrations import SCHEMA_VERSION as WORK_LOG_SCHEMA_VERSION
from work_log_mini.db.migrations import create_database as create_work_log_database
from work_log_mini.db.repositories import SQLiteJournalRepository
from work_log_mini.runtime import register_application as register_work_log_application
from work_log_mini.runtime import work_log_backup_databases
from work_log_mini.shift_adapter import create_shift_reader
from work_log_mini.ui.work_log_page import WorkLogPage

NOW = datetime(2026, 12, 1, tzinfo=UTC)


class _Usage(NamedTuple):
    free: int


def _example_database(path: Path, *, fail_common: bool = False) -> BackupDatabase:
    def read_version(candidate: Path) -> int:
        with closing(sqlite3.connect(f"{candidate.as_uri()}?mode=ro", uri=True)) as conn:
            return int(conn.execute("PRAGMA user_version").fetchone()[0])

    def validate(candidate: Path) -> None:
        with closing(sqlite3.connect(f"{candidate.as_uri()}?mode=ro", uri=True)) as conn:
            conn.execute("SELECT value FROM item").fetchall()

    def against_common(_candidate: Path, _common: Path) -> None:
        if fail_common:
            raise ValueError("DB 間参照が不正です")

    return BackupDatabase(path, read_version, lambda _path: None, validate, against_common)


def _create_example(path: Path, value: str = "現行") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, autocommit=True)) as connection:
        connection.execute("CREATE TABLE item (value TEXT NOT NULL)")
        connection.execute("INSERT INTO item VALUES (?)", (value,))
        connection.execute("PRAGMA user_version = 7")


def _environment(
    tmp_path: Path,
    *,
    with_meter: bool = True,
    with_work_log: bool = False,
    register_work_log: bool = False,
    with_shift: bool = False,
    register_shift: bool = False,
):
    data_root = tmp_path / "data"
    paths = AppPaths.from_root(data_root)
    ensure_dirs(paths)
    create_database(paths.common_db_path)
    if with_meter:
        _create_example(paths.db_path)
    if with_work_log:
        create_work_log_database(paths.work_log_db_path)
    if with_shift:
        with closing(open_shift_database(paths.shift_db_path)):
            pass
    applications = {"meter-reading": _example_database(paths.db_path)}
    if with_work_log or register_work_log:
        applications.update(work_log_backup_databases(data_root))
    if with_shift or register_shift:
        applications.update(shift_backup_databases(data_root))
    databases = register_backup_databases(
        paths,
        applications,
    )
    return paths, databases


def _create_bundle(path: Path, databases) -> BundleManifest:
    return create_backup_bundle(
        path,
        databases,
        kind="user",
        app_version="0.3.0",
        now=lambda: NOW,
    )


def _create_work_log_v1(path: Path) -> None:
    with closing(sqlite3.connect(path, autocommit=True)) as connection:
        for statement in work_log_migrations._statements(work_log_migrations._schema_sql(1)):
            connection.execute(statement)
        connection.execute("INSERT INTO work_log_settings (singleton) VALUES (1)")


def _create_work_log_v2(path: Path) -> None:
    with closing(sqlite3.connect(path, autocommit=True)) as connection:
        for statement in work_log_migrations._statements(work_log_migrations._schema_sql(2)):
            connection.execute(statement)
        connection.execute("INSERT INTO work_log_settings (singleton) VALUES (1)")


def _create_work_log_v5(path: Path) -> None:
    with closing(sqlite3.connect(path, autocommit=True)) as connection:
        for statement in work_log_migrations._statements(work_log_migrations._schema_sql(5)):
            connection.execute(statement)
        connection.execute("INSERT INTO work_log_settings (singleton) VALUES (1)")
        connection.execute("INSERT INTO weather_settings (singleton) VALUES (1)")


def _create_work_log_version(path: Path, version: int) -> None:
    with closing(sqlite3.connect(path, autocommit=True)) as connection:
        for statement in work_log_migrations._statements(work_log_migrations._schema_sql(version)):
            connection.execute(statement)
        connection.execute("INSERT INTO work_log_settings (singleton) VALUES (1)")
        if version >= 3:
            connection.execute("INSERT INTO weather_settings (singleton) VALUES (1)")


def _archive_identity(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _prepare(path: Path, databases, data_root: Path, *, dependencies=None, **kwargs):
    if dependencies is None:
        dependencies = {
            identifier: lambda: False for identifier in databases if identifier != "common"
        }
    return prepare_restore_bundle(
        path,
        databases,
        data_root,
        business_date_dependencies=dependencies,
        safety_margin_bytes=0,
        safety_margin_ratio=0,
        **kwargs,
    )


def _dump_database(path: Path) -> list[str]:
    with closing(
        sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, autocommit=True)
    ) as connection:
        return list(connection.iterdump())


def _copy_database(source: sqlite3.Connection, destination: Path) -> None:
    with closing(sqlite3.connect(destination, autocommit=True)) as output:
        source.backup(output)


@pytest.mark.parametrize(("choice", "same_series"), [("same", True), ("separate", False)])
def test_uuidless_bundle_requires_lineage_confirmation_and_restores_selected_series(
    tmp_path: Path, choice: str, same_series: bool
) -> None:
    paths = AppPaths.from_root(tmp_path / "data")
    ensure_dirs(paths)
    create_database(paths.common_db_path)
    with closing(
        open_meter_database(paths.db_path, paths.backup_dir, backup_timestamp=lambda: "test")
    ):
        pass
    current_series_id = read_meter_series_id(paths.db_path)
    assert current_series_id is not None

    source_path = tmp_path / "source-meter.db"
    with closing(
        open_meter_database(source_path, paths.backup_dir, backup_timestamp=lambda: "test")
    ):
        pass
    with closing(sqlite3.connect(source_path, autocommit=True)) as connection:
        connection.execute("DELETE FROM meter_app_metadata")

    source_meter_database = replace(
        meter_backup_databases(paths.data_dir)["meter-reading"], path=source_path
    )
    source_databases = register_backup_databases(paths, {"meter-reading": source_meter_database})
    archive_path = tmp_path / "uuidless.zip"
    _create_bundle(archive_path, source_databases)
    databases = register_backup_databases(paths, meter_backup_databases(paths.data_dir))

    with pytest.raises(BundleLineageChoiceRequired) as required:
        _prepare(archive_path, databases, paths.data_dir)
    assert required.value.database_id == "meter-reading"
    assert required.value.current_lineage_id == current_series_id
    archive_contents = archive_path.read_bytes()
    archive_path.write_bytes(archive_contents + b"changed")
    with pytest.raises(BackupBundleError, match="確認後に復元元 ZIP が変更"):
        _prepare(
            archive_path,
            databases,
            paths.data_dir,
            lineage_choices={"meter-reading": choice},
            expected_archive_sha256=required.value.archive_sha256,
        )
    archive_path.write_bytes(archive_contents)

    recovery_databases = register_recovery_databases(
        paths, meter_recovery_databases(paths.data_dir)
    )

    def validate_set() -> None:
        validate_recovery_databases(recovery_databases)
        validate_meter_backup_against_common(paths.db_path, paths.common_db_path)

    prepared = _prepare(
        archive_path,
        databases,
        paths.data_dir,
        lineage_choices={"meter-reading": choice},
    )
    assigned_series_id = dict(prepared.preview.lineage_assignments)["meter-reading"]
    assert (assigned_series_id == current_series_id) is same_series
    before_current_db = paths.db_path.read_bytes()
    result = apply_prepared_bundle_restore(
        prepared,
        databases,
        recovery_databases,
        paths.recovery_pending_path,
        paths.safety_backup_root,
        paths.backup_root,
        paths.data_dir,
        operation_id=uuid4().hex,
        app_version="0.3.0",
        now=lambda: NOW,
        business_date_dependencies={"meter-reading": lambda: False},
        skip_automatic_backup=lambda _snapshots: False,
        copy_database=_copy_database,
        validate_set=validate_set,
    )

    assert read_meter_series_id(paths.db_path) == assigned_series_id
    assert before_current_db != paths.db_path.read_bytes()
    assert result.automatic_backup_path is not None
    assert result.automatic_backup_path.is_file()
    assert not paths.recovery_pending_path.exists()


def _insert_work_log_client_reference(
    paths: AppPaths,
    *,
    include_timezone_dependent_content: bool = False,
) -> str:
    client_id = "00000000-0000-4000-8000-000000000001"
    staff_id = "00000000-0000-4000-8000-000000000002"
    with closing(open_database(paths.common_db_path)) as common:
        common.execute(
            "INSERT INTO clients (client_id, display_name, display_order, is_active) "
            "VALUES (?, '復元対象', 0, 1)",
            (client_id,),
        )
        if include_timezone_dependent_content:
            common.execute(
                "INSERT INTO staff (staff_id, display_name, is_active) VALUES (?, '担当', 1)",
                (staff_id,),
            )
    with (
        closing(connect_work_log(paths.work_log_db_path)) as work_log,
        work_log_transaction(work_log),
    ):
        work_log.execute(
            "INSERT INTO client_template_fields "
            "(field_id, client_id, label, input_type, display_order) "
            "VALUES ('field', ?, '欄', 'text', 0)",
            (client_id,),
        )
        if include_timezone_dependent_content:
            content = {
                "business_date": "2026-01-01",
                "fields": [],
                "incidents": [
                    {
                        "starts_at": "2025-12-31 16:00:00",
                        "ends_at": "2025-12-31 17:00:00",
                        "content": "日付境界の対応",
                        "staff_names": ["担当"],
                    }
                ],
            }
            content_hash = calculate_content_hash(content)
            work_log.execute(
                "INSERT INTO incidents "
                "(incident_id, client_id, starts_at, ends_at, content, created_order, "
                "saved_by_staff_id, saved_by_name, created_at, updated_at) "
                "VALUES ('incident', ?, '2025-12-31 16:00:00', '2025-12-31 17:00:00', "
                "'日付境界の対応', 1, ?, '担当', '2025-12-31 16:00:00', "
                "'2025-12-31 16:00:00')",
                (client_id, staff_id),
            )
            work_log.execute(
                "INSERT INTO incident_staff "
                "(incident_id, staff_id, staff_name, display_order) "
                "VALUES ('incident', ?, '担当', 0)",
                (staff_id,),
            )
            work_log.execute(
                "INSERT INTO journals "
                "(journal_id, client_id, business_date, revision, content_hash, "
                "content_hash_version, created_at, updated_at, updated_by_staff_id, "
                "updated_by_name) "
                "VALUES ('journal', ?, '2026-01-01', 1, ?, 1, '2026-01-01 00:00:00', "
                "'2026-01-01 00:00:00', ?, '担当')",
                (client_id, content_hash, staff_id),
            )
            work_log.execute(
                "INSERT INTO journal_revisions "
                "(journal_id, revision, saved_at, saved_by_staff_id, saved_by_name, "
                "content_hash, content_hash_version, reason) "
                "VALUES ('journal', 1, '2026-01-01 00:00:00', ?, '担当', ?, 1, 'journal_saved')",
                (staff_id, content_hash),
            )
    return client_id


def _insert_weather_items(paths: AppPaths) -> tuple[tuple[str, str, str], ...]:
    manual_json = serialize_manual_weather_value(WeatherField.WEATHER_DAY, "晴")
    fetched_value = {"status": "value", "value": "20", "quality": None, "raw": "20"}
    fetched_json = json.dumps(
        fetched_value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    station_id = "00000000-0000-4000-8000-000000000003"
    fetched_hash = calculate_weather_comparison_hash(
        "s1", "61", "47759", WeatherField.TEMPERATURE_MAX.value, fetched_value
    )
    with (
        closing(connect_work_log(paths.work_log_db_path)) as work_log,
        work_log_transaction(work_log),
    ):
        work_log.execute("UPDATE weather_settings SET available_time = '07:30'")
        work_log.execute(
            "INSERT INTO weather_stations "
            "(station_id, station_kind, prec_no, block_no, jma_station_name, display_name, "
            "observes_weather_day, observes_weather_night, observes_temperature_max, "
            "observes_temperature_min, observes_humidity_average, observes_humidity_minimum, "
            "confirmed_at, is_active, created_at) "
            "VALUES (?, 's1', '61', '47759', '京都', '京都', 1, 0, 1, 0, 0, 0, "
            "'2026-01-01 00:00:00', 1, '2026-01-01 00:00:00')",
            (station_id,),
        )
        work_log.execute(
            "INSERT INTO journal_weather_items (journal_id, item_id, source, value_json) "
            "VALUES ('journal', 'weather_day', 'manual', ?)",
            (manual_json,),
        )
        work_log.execute(
            "INSERT INTO journal_weather_items "
            "(journal_id, item_id, source, value_json, station_id, station_kind, prec_no, "
            "block_no, jma_station_name, observed_date, retrieved_at, comparison_hash) "
            "VALUES ('journal', 'temperature_max', 'fetched', ?, ?, 's1', '61', '47759', "
            "'京都', '2026-01-01', '2026-01-02 00:00:00', ?)",
            (fetched_json, station_id, fetched_hash),
        )
        digest = calculate_content_hash(
            _journal_content(work_log, "journal", date(2026, 1, 1), ZoneInfo("Asia/Tokyo"))
        )
        work_log.execute(
            "UPDATE journals SET content_hash = ? WHERE journal_id = 'journal'", (digest,)
        )
        work_log.execute(
            "UPDATE journal_revisions SET content_hash = ? WHERE journal_id = 'journal'",
            (digest,),
        )
    return (
        ("temperature_max", "fetched", fetched_json),
        ("weather_day", "manual", manual_json),
    )


class _RestoredWorkLogCommon:
    def __init__(self, client_id: str) -> None:
        self._client_id = client_id

    def list_clients(self, *, include_inactive: bool = False) -> list[ClientRecord]:
        del include_inactive
        return [ClientRecord(self._client_id, "復元対象", 0, True)]

    def list_staff(self, *, include_inactive: bool = False) -> list[StaffRecord]:
        del include_inactive
        return [StaffRecord("00000000-0000-4000-8000-000000000002", "担当", True)]

    def get_timezone(self) -> str:
        return "Asia/Tokyo"


def _work_log_restore_databases(paths: AppPaths, databases):
    recovery_databases = {
        identifier: RegisteredDatabase(database.path, database.validate_candidate)
        for identifier, database in databases.items()
    }

    def validate_set() -> None:
        for database in databases.values():
            database.validate_candidate(database.path)
        databases["work-log"].validate_against_common(
            paths.work_log_db_path,
            paths.common_db_path,
        )

    return recovery_databases, validate_set


def test_mail_backup_restore_keeps_sent_status_and_reconciles_outbox(tmp_path: Path, qtbot) -> None:
    paths, databases = _environment(tmp_path, with_meter=False, with_work_log=True)
    del databases["meter-reading"]
    _create_common(paths.common_db_path)
    common = CommonSettings()
    common.staff[0] = replace(common.staff[0], sender_address="sender@example.invalid")

    def services(connection):
        repository = SQLiteJournalRepository(connection)
        service = WorkLogService(
            common, repository, weather_repository=repository, clock=lambda: NOW
        )
        output = JournalOutputService(service, repository, Renderer(), clock=lambda: NOW)
        composer = FakeComposer()
        composer.identity_address = "sender@example.invalid"
        mail = MailService(
            service,
            output,
            SQLiteMailRepository(connection),
            paths.work_log_outbox_dir,
            composer,
            clock=lambda: NOW,
        )
        return service, output, mail

    with closing(connect_work_log(paths.work_log_db_path)) as connection:
        service, output, mail = services(connection)
        service.replace_template_fields(
            CLIENT_ID, [TemplateFieldRecord("field", "内容", "text", 0)]
        )
        mail.add_recipient(_recipient(CLIENT_ID, "to", "to@example.invalid", 0))
        preparation, rendered = _ready_mail(mail, service, output)
        selected = (preparation.recipients[0].recipient_id,)
        sent = mail.save_dispatch(preparation, rendered, selected)
        launch = mail.request_compose(sent)
        assert isinstance(launch, MailLaunchPending)
        mail.complete_launch(launch, 0)
        mail.record_result(sent.dispatch_id, "sent_confirmed", STAFF_ID)
        pending = mail.save_dispatch(preparation, rendered, selected)
        archive_path = tmp_path / "mail-backup.zip"
        _create_bundle(archive_path, databases)
        with zipfile.ZipFile(archive_path) as archive:
            assert set(archive.namelist()) == {"manifest.json", "common.db", "work-log.db"}
        mail.record_result(pending.dispatch_id, "not_sent", STAFF_ID)

    orphan = paths.work_log_outbox_dir / str(uuid4())
    orphan.mkdir()
    (orphan / "draft.pdf").write_bytes(b"synthetic")
    dependencies = {"work-log": lambda: False}
    recovery_databases, validate_set = _work_log_restore_databases(paths, databases)
    with _prepare(archive_path, databases, paths.data_dir, dependencies=dependencies) as prepared:
        apply_prepared_bundle_restore(
            prepared,
            databases,
            recovery_databases,
            paths.recovery_pending_path,
            paths.safety_backup_root,
            paths.backup_root,
            paths.data_dir,
            operation_id=uuid4().hex,
            app_version="0.3.0",
            now=lambda: NOW,
            business_date_dependencies=dependencies,
            skip_automatic_backup=lambda _snapshots: False,
            copy_database=_copy_database,
            validate_set=validate_set,
        )

    with closing(connect_work_log(paths.work_log_db_path)) as connection:
        service, output, mail = services(connection)
        page = WorkLogPage(service)
        qtbot.addWidget(page)
        page.all_period_checkbox.setChecked(True)
        page._apply_journal_search()
        page.set_output_service(output)
        page.set_mail_service(mail)
        page._refresh_journal_list()
        assert "v1 送付済み" in page.journal_list.item(0).text()
        journal_id = preparation.output_plan.snapshots[0].journal.journal_id
        assert mail.dispatch_status(journal_id, 1).has_unconfirmed_dispatch
        reconciliation = mail.reconcile_outbox()
        assert reconciliation.missing_dispatch_ids == (pending.dispatch_id,)
        assert reconciliation.orphan_directories == (orphan,)
        assert (orphan / "draft.pdf").read_bytes() == b"synthetic"


def test_prepares_verified_candidates_and_preview_without_changing_current_databases(
    tmp_path: Path,
) -> None:
    paths, databases = _environment(tmp_path)
    source = tmp_path / "backup.zip"
    _create_bundle(source, databases)
    before = {
        database.path: hashlib.sha256(database.path.read_bytes()).hexdigest()
        for database in databases.values()
    }

    prepared = _prepare(source, databases, paths.data_dir)
    workspace = prepared.candidate_paths["common"].parent
    try:
        assert prepared.preview.kind == "user"
        assert prepared.preview.created_at == "2026-12-01 00:00:00"
        assert prepared.preview.app_version == "0.3.0"
        assert prepared.preview.replacement_database_ids == ("common", "meter-reading")
        assert prepared.preview.preserved_database_ids == ()
        assert prepared.preview.will_create_automatic_backup
        assert prepared.preview.archive_sha256 == _archive_identity(source)
        assert [item.database_id for item in prepared.preview.databases] == [
            "common",
            "meter-reading",
        ]
        meter_preview = prepared.preview.databases[1]
        assert meter_preview.will_replace
        assert meter_preview.record_counts == (("item", 1),)
        assert prepared.candidate_paths["meter-reading"].is_file()
        assert inspect_bundle_archive(source).database("meter-reading") is not None
        assert {
            database.path: hashlib.sha256(database.path.read_bytes()).hexdigest()
            for database in databases.values()
        } == before
    finally:
        prepared.close()

    assert not workspace.exists()


@pytest.mark.parametrize(
    ("with_meter", "expected_ids"),
    [
        (True, ("common", "meter-reading")),
        (False, ("common",)),
    ],
)
def test_backup_omits_uncreated_registered_work_log_database(
    tmp_path: Path,
    with_meter: bool,
    expected_ids: tuple[str, ...],
) -> None:
    paths, databases = _environment(
        tmp_path,
        with_meter=with_meter,
        register_work_log=True,
    )
    assert not paths.work_log_db_path.exists()

    manifest = _create_bundle(tmp_path / "without-work-log.zip", databases)

    assert tuple(item.database_id for item in manifest.databases) == expected_ids
    assert "work-log" not in {item.database_id for item in manifest.databases}


def test_common_only_bundle_preserves_meter_database_and_checks_its_timezone(
    tmp_path: Path,
) -> None:
    paths, databases = _environment(tmp_path)
    common_only = {"common": databases["common"]}
    source = tmp_path / "common-only.zip"
    _create_bundle(source, common_only)
    before = hashlib.sha256(paths.db_path.read_bytes()).hexdigest()

    with _prepare(
        source,
        databases,
        paths.data_dir,
        dependencies={"meter-reading": lambda: True},
    ) as prepared:
        assert prepared.preview.replacement_database_ids == ("common",)
        assert prepared.preview.preserved_database_ids == ("meter-reading",)
        assert prepared.preview.databases[1].will_replace is False
        assert prepared.preview.databases[1].record_counts == (("item", 1),)

    assert hashlib.sha256(paths.db_path.read_bytes()).hexdigest() == before

    with closing(open_database(paths.common_db_path)) as connection:
        connection.execute("UPDATE common_settings SET timezone = 'America/New_York'")
    changed_common_digest = hashlib.sha256(paths.common_db_path.read_bytes()).hexdigest()

    with pytest.raises(BackupBundleError, match="業務タイムゾーン"):
        _prepare(
            source,
            databases,
            paths.data_dir,
            dependencies={"meter-reading": lambda: True},
        )
    assert hashlib.sha256(paths.db_path.read_bytes()).hexdigest() == before
    assert hashlib.sha256(paths.common_db_path.read_bytes()).hexdigest() == changed_common_digest


def test_common_only_preview_does_not_change_preserved_wal_database(
    tmp_path: Path,
) -> None:
    paths, databases = _environment(tmp_path)
    common_only = {"common": databases["common"]}
    source = tmp_path / "common-only.zip"
    _create_bundle(source, common_only)
    connection = sqlite3.connect(paths.db_path, autocommit=True)
    connection.execute("PRAGMA journal_mode = WAL")
    connection.execute("PRAGMA wal_autocheckpoint = 0")
    connection.execute("INSERT INTO item VALUES ('committed WAL row')")
    sidecars = (paths.db_path, *(Path(f"{paths.db_path}{suffix}") for suffix in ("-wal", "-shm")))
    before = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in sidecars}

    try:
        with _prepare(source, databases, paths.data_dir) as prepared:
            assert prepared.preview.preserved_database_ids == ("meter-reading",)
        assert {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in sidecars} == before
    finally:
        connection.close()


def test_common_only_bundle_reports_absent_meter_database_as_not_replaced(
    tmp_path: Path,
) -> None:
    paths, databases = _environment(tmp_path, with_meter=False)
    source = tmp_path / "common-only.zip"
    _create_bundle(source, {"common": databases["common"]})

    with _prepare(source, databases, paths.data_dir) as prepared:
        meter_preview = prepared.preview.databases[1]
        assert prepared.preview.will_create_automatic_backup
        assert meter_preview.database_id == "meter-reading"
        assert not meter_preview.will_replace
        assert meter_preview.source_schema_version == 0
        assert meter_preview.record_counts == ()


def test_common_only_restore_preserves_registered_shift_database(tmp_path: Path) -> None:
    paths, databases = _environment(
        tmp_path, with_meter=False, with_shift=True, register_shift=True
    )
    source = tmp_path / "common-only.zip"
    _create_bundle(source, {"common": databases["common"]})
    before = paths.shift_db_path.read_bytes()

    with _prepare(source, databases, paths.data_dir) as prepared:
        assert prepared.preview.replacement_database_ids == ("common",)
        assert "shift" in prepared.preview.preserved_database_ids

    assert paths.shift_db_path.read_bytes() == before


def test_common_only_restore_blocks_timezone_change_when_shift_has_date_dependencies(
    tmp_path: Path,
) -> None:
    paths, databases = _environment(
        tmp_path, with_meter=False, with_shift=True, register_shift=True
    )
    source_common_path = tmp_path / "different-timezone.db"
    create_database(source_common_path)
    with closing(sqlite3.connect(source_common_path, autocommit=True)) as connection:
        connection.execute(
            "UPDATE common_settings SET timezone = 'America/New_York' WHERE singleton = 1"
        )
    source = tmp_path / "timezone-change.zip"
    _create_bundle(source, {"common": common_backup_database(source_common_path)})
    before = paths.shift_db_path.read_bytes()

    with pytest.raises(BackupBundleError, match="業務タイムゾーン"):
        _prepare(
            source,
            databases,
            paths.data_dir,
            dependencies={"shift": lambda: True},
        )

    assert paths.shift_db_path.read_bytes() == before


def test_orphan_sidecar_is_rejected_before_candidate_creation(tmp_path: Path) -> None:
    paths, databases = _environment(tmp_path, with_meter=False)
    source = tmp_path / "common-only.zip"
    _create_bundle(source, {"common": databases["common"]})
    sidecar = Path(f"{paths.db_path}-wal")
    sidecar.write_bytes(b"orphan")

    with pytest.raises(BackupBundleError, match="関連ファイル"):
        _prepare(source, databases, paths.data_dir)

    assert not list(paths.data_dir.glob(".restore-bundle-*"))


def test_missing_dependency_checker_is_not_assumed_to_mean_no_dependencies(
    tmp_path: Path,
) -> None:
    paths, databases = _environment(tmp_path)
    source = tmp_path / "common-only.zip"
    _create_bundle(source, {"common": databases["common"]})

    with pytest.raises(BackupBundleError, match="業務日依存を判定できません"):
        _prepare(source, databases, paths.data_dir, dependencies={})

    assert not list(paths.data_dir.glob(".restore-bundle-*"))


def test_business_data_without_current_common_timezone_is_rejected(tmp_path: Path) -> None:
    paths, databases = _environment(tmp_path)
    source = tmp_path / "common-only.zip"
    _create_bundle(source, {"common": databases["common"]})
    paths.common_db_path.unlink()
    for suffix in ("-wal", "-shm", "-journal"):
        Path(f"{paths.common_db_path}{suffix}").unlink(missing_ok=True)

    with pytest.raises(BackupBundleError, match="現行の共通 DB がなく"):
        _prepare(
            source,
            databases,
            paths.data_dir,
            dependencies={"meter-reading": lambda: True},
        )

    assert not list(paths.data_dir.glob(".restore-bundle-*"))


def test_missing_current_common_database_is_reported_as_no_automatic_zip(
    tmp_path: Path,
) -> None:
    paths, databases = _environment(tmp_path)
    source = tmp_path / "backup.zip"
    _create_bundle(source, databases)
    paths.common_db_path.unlink()
    for suffix in ("-wal", "-shm", "-journal"):
        Path(f"{paths.common_db_path}{suffix}").unlink(missing_ok=True)

    with _prepare(source, databases, paths.data_dir) as prepared:
        assert not prepared.preview.will_create_automatic_backup


def test_manifest_schema_version_must_match_extracted_database(tmp_path: Path) -> None:
    paths, databases = _environment(tmp_path)
    source = tmp_path / "backup.zip"
    _create_bundle(source, databases)
    with zipfile.ZipFile(source) as archive:
        entries = [(name, archive.read(name)) for name in archive.namelist()]
    manifest = json.loads(dict(entries)[MANIFEST_NAME])
    meter = next(item for item in manifest["databases"] if item["database_id"] == "meter-reading")
    meter["schema_version"] = 6
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr(MANIFEST_NAME, json.dumps(manifest))
        for name, data in entries:
            if name != MANIFEST_NAME:
                archive.writestr(name, data)

    with pytest.raises(BackupBundleError, match="スキーマ版が一致しません"):
        _prepare(source, databases, paths.data_dir)

    assert not list(paths.data_dir.glob(".restore-bundle-*"))


def test_revalidation_discards_preview_when_preserved_database_changes(
    tmp_path: Path,
) -> None:
    paths, databases = _environment(tmp_path)
    source = tmp_path / "common-only.zip"
    _create_bundle(source, {"common": databases["common"]})
    prepared = _prepare(source, databases, paths.data_dir)
    workspace = prepared.candidate_paths["common"].parent
    with closing(sqlite3.connect(paths.db_path, autocommit=True)) as connection:
        connection.execute("UPDATE item SET value = '同じ件数の変更'")

    with pytest.raises(BackupBundleError, match="対象外 DB が変更"):
        revalidate_restore_bundle(
            prepared,
            databases,
            business_date_dependencies={"meter-reading": lambda: False},
        )

    assert not workspace.exists()


def test_revalidation_accepts_preserved_database_wal_checkpoint(tmp_path: Path) -> None:
    paths, databases = _environment(
        tmp_path, with_meter=False, with_shift=True, register_shift=True
    )
    source = tmp_path / "common-only.zip"
    _create_bundle(source, {"common": databases["common"]})

    with closing(sqlite3.connect(paths.shift_db_path, autocommit=True)) as connection:
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("PRAGMA wal_autocheckpoint = 0")
        connection.execute("PRAGMA user_version = 8")
        connection.execute("PRAGMA user_version = 7")
        wal_path = Path(f"{paths.shift_db_path}-wal")
        assert wal_path.stat().st_size > 0
        prepared = _prepare(source, databases, paths.data_dir)

    prepared_shift = next(
        item for item in prepared.preview.databases if item.database_id == "shift"
    )
    prepared_size = prepared_shift.size
    prepared_record_counts = prepared_shift.record_counts
    assert not wal_path.exists()

    try:
        refreshed = revalidate_restore_bundle(
            prepared,
            databases,
            business_date_dependencies={
                "meter-reading": lambda: False,
                "shift": lambda: False,
            },
        )
    finally:
        prepared.close()

    with refreshed:
        refreshed_shift = next(
            item for item in refreshed.preview.databases if item.database_id == "shift"
        )
        assert refreshed_shift.size != prepared_size
        assert refreshed_shift.record_counts == prepared_record_counts


def test_rejects_bundle_with_an_unregistered_database(tmp_path: Path) -> None:
    paths, databases = _environment(tmp_path)
    unknown_path = tmp_path / "unknown.db"
    _create_example(unknown_path)
    source = tmp_path / "unknown.zip"
    _create_bundle(
        source,
        {
            "common": databases["common"],
            "unknown": _example_database(unknown_path),
        },
    )

    with pytest.raises(BackupBundleError, match="未登録"):
        _prepare(source, databases, paths.data_dir)
    assert not list(paths.data_dir.glob(".restore-bundle-*"))


def test_insufficient_space_is_rejected_before_temporary_files_are_created(
    tmp_path: Path,
) -> None:
    paths, databases = _environment(tmp_path)
    source = tmp_path / "backup.zip"
    _create_bundle(source, databases)
    before = {path: path.read_bytes() for path in (paths.common_db_path, paths.db_path)}

    with pytest.raises(BackupBundleError, match="空き容量"):
        _prepare(
            source,
            databases,
            paths.data_dir,
            disk_usage=lambda _path: _Usage(0),
        )

    assert {path: path.read_bytes() for path in before} == before
    assert not list(paths.data_dir.glob(".restore-bundle-*"))


def test_rejects_db_that_fails_cross_database_validation_and_cleans_candidates(
    tmp_path: Path,
) -> None:
    paths, databases = _environment(tmp_path)
    source = tmp_path / "backup.zip"
    _create_bundle(source, databases)
    failing = register_backup_databases(
        paths,
        {"meter-reading": _example_database(paths.db_path, fail_common=True)},
    )
    before = {path: path.read_bytes() for path in (paths.common_db_path, paths.db_path)}

    with pytest.raises(BackupBundleError, match="DB 間参照"):
        _prepare(source, failing, paths.data_dir)

    assert {path: path.read_bytes() for path in before} == before
    assert not list(paths.data_dir.glob(".restore-bundle-*"))


def test_revalidation_rejects_changed_archive_and_removes_old_candidate(
    tmp_path: Path,
) -> None:
    paths, databases = _environment(tmp_path)
    source = tmp_path / "backup.zip"
    _create_bundle(source, databases)
    prepared = _prepare(source, databases, paths.data_dir)
    workspace = prepared.candidate_paths["common"].parent
    source.write_bytes(source.read_bytes() + b"changed")

    with pytest.raises(BackupBundleError, match="変更"):
        revalidate_restore_bundle(
            prepared,
            databases,
            business_date_dependencies={"meter-reading": lambda: False},
            disk_usage=lambda _path: _Usage(10**12),
        )

    assert not workspace.exists()


def test_rejects_payload_hash_mismatch_without_leaving_temporary_files(
    tmp_path: Path,
) -> None:
    paths, databases = _environment(tmp_path)
    source = tmp_path / "backup.zip"
    _create_bundle(source, databases)
    with zipfile.ZipFile(source) as archive:
        entries = [(name, archive.read(name)) for name in archive.namelist()]
    manifest = json.loads(dict(entries)[MANIFEST_NAME])
    meter = next(item for item in manifest["databases"] if item["database_id"] == "meter-reading")
    meter["sha256"] = "0" * 64
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr(MANIFEST_NAME, json.dumps(manifest))
        for name, data in entries:
            if name != MANIFEST_NAME:
                archive.writestr(name, data)

    with pytest.raises(BackupBundleError, match="SHA-256"):
        _prepare(source, databases, paths.data_dir)

    assert not list(paths.data_dir.glob(".restore-bundle-*"))


def test_three_database_bundle_round_trips_and_automatic_backup_restores(
    tmp_path: Path,
) -> None:
    paths, databases = _environment(tmp_path, with_work_log=True)
    _insert_work_log_client_reference(paths, include_timezone_dependent_content=True)
    image = Image.new("RGB", (10, 20), "blue")
    image_data = io.BytesIO()
    image.save(image_data, format="JPEG")
    encoded_photo = image_data.getvalue()
    with (
        closing(connect_work_log(paths.work_log_db_path)) as work_log,
        work_log_transaction(work_log),
    ):
        value = {
            "status": "該当なし",
            "value": None,
            "unit": "kWh",
            "decimal_places": 2,
            "missing_reasons": [],
            "warnings": [],
            "occurrence_date": None,
            "occurrence_at": None,
            "excluded_day_count": 0,
            "day_readings": [],
        }
        sources = [{"measurement_definition_id": "definition", "formula_effective_from_date": None}]
        work_log.execute(
            "INSERT INTO journal_meter_items VALUES "
            "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "meter-item",
                "journal",
                "client-item",
                0,
                "検針値",
                "day_readings",
                "definition",
                "definition",
                "operational",
                0,
                "meter-reading",
                "series",
                7,
                1,
                "2026-01-01",
                "2026-01-02",
                "2026-01-01 01:00:00",
                json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
                calculate_meter_comparison_hash(value, sources),
            ),
        )
        work_log.execute(
            "INSERT INTO journal_meter_item_sources VALUES (?, ?, ?, ?)",
            ("source", "meter-item", "definition", None),
        )
        digest = calculate_content_hash(
            _journal_content(work_log, "journal", date(2026, 1, 1), ZoneInfo("Asia/Tokyo"))
        )
        work_log.execute("UPDATE journals SET content_hash = ?", (digest,))
        work_log.execute("UPDATE journal_revisions SET content_hash = ?", (digest,))
        work_log.execute(
            "INSERT INTO incident_photos VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "photo",
                "incident",
                encoded_photo,
                "jpeg",
                10,
                20,
                len(encoded_photo),
                hashlib.sha256(encoded_photo).hexdigest(),
                "photo.jpg",
                None,
                "添付写真",
                0,
                0,
            ),
        )
    database_paths = [database.path for database in databases.values()]
    original_state = {path: _dump_database(path) for path in database_paths}
    source = tmp_path / "three-database.zip"
    _create_bundle(source, databases)

    with closing(open_database(paths.common_db_path)) as common:
        common.execute(
            "UPDATE clients SET display_name = '現行名' WHERE client_id = ?",
            ("00000000-0000-4000-8000-000000000001",),
        )
    with closing(sqlite3.connect(paths.db_path, autocommit=True)) as meter:
        meter.execute("UPDATE item SET value = '現行の検針'")
    with (
        closing(connect_work_log(paths.work_log_db_path)) as work_log,
        work_log_transaction(work_log),
    ):
        work_log.execute("UPDATE work_log_settings SET max_photo_count = 20")
    before_restore = {path: _dump_database(path) for path in database_paths}

    dependencies = {identifier: lambda: False for identifier in ("meter-reading", "work-log")}
    recovery_databases, validate_set = _work_log_restore_databases(paths, databases)

    def apply(source_path: Path, operation_id: str):
        prepared = _prepare(source_path, databases, paths.data_dir, dependencies=dependencies)
        return apply_prepared_bundle_restore(
            prepared,
            databases,
            recovery_databases,
            paths.recovery_pending_path,
            paths.safety_backup_root,
            paths.backup_root,
            paths.data_dir,
            operation_id=operation_id,
            app_version="0.3.0",
            now=lambda: NOW,
            business_date_dependencies=dependencies,
            skip_automatic_backup=lambda _snapshots: False,
            copy_database=_copy_database,
            validate_set=validate_set,
        )

    result = apply(source, "a" * 32)

    assert {path: _dump_database(path) for path in database_paths} == original_state
    assert result.automatic_backup_path is not None
    assert {
        item.database_id for item in inspect_bundle_archive(result.automatic_backup_path).databases
    } == {"common", "meter-reading", "work-log"}

    apply(result.automatic_backup_path, "b" * 32)

    assert {path: _dump_database(path) for path in database_paths} == before_restore

    with zipfile.ZipFile(source) as archive:
        entries = {name: archive.read(name) for name in archive.namelist()}
    manifest = json.loads(entries[MANIFEST_NAME])
    item = next(entry for entry in manifest["databases"] if entry["database_id"] == "work-log")
    candidate = tmp_path / "tampered.db"
    candidate.write_bytes(entries[item["archive_path"]])
    with closing(sqlite3.connect(candidate, autocommit=True)) as connection:
        connection.execute("UPDATE journal_meter_items SET label = '改ざん'")
    altered = candidate.read_bytes()
    item["sha256"] = hashlib.sha256(altered).hexdigest()
    item["size"] = len(altered)
    entries[item["archive_path"]] = altered
    entries[MANIFEST_NAME] = json.dumps(manifest).encode()
    tampered = tmp_path / "tampered.zip"
    with zipfile.ZipFile(tampered, "w") as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    with pytest.raises(BackupBundleError, match="内容ハッシュ"):
        _prepare(tampered, databases, paths.data_dir, dependencies=dependencies)


def test_four_database_bundle_restores_shift_versions_and_history(tmp_path: Path) -> None:
    paths, databases = _environment(tmp_path, with_work_log=True, with_shift=True)
    staff_id = STAFF_ID
    _create_common(paths.common_db_path)
    with closing(open_shift_database(paths.shift_db_path)) as shift:
        month_id = _insert_valid_month(shift, staff_id)
        months = SQLiteMonthRepository(shift)
        target = months.list_targets(month_id)[0]
        months.save_request(
            ShiftRequest(
                str(uuid4()),
                target.shift_month_target_id,
                "2027-04-15",
                "day_off",
                None,
                None,
                None,
                False,
                "high",
                staff_id,
                "担当者",
                "2027-04-01T00:00:00Z",
            )
        )
        _confirm_valid_month(shift, month_id, staff_id)

    with closing(connect_work_log(paths.work_log_db_path)) as work_log:
        work_log_service = WorkLogService(
            _RestoredWorkLogCommon(CLIENT_ID),
            SQLiteJournalRepository(work_log),
            shift_reader=create_shift_reader(paths.shift_db_path),
            clock=lambda: NOW,
        )
        journal = work_log_service.create_journal(CLIENT_ID, date(2027, 4, 1), staff_id)
        snapshot = work_log_service.fetch_journal_shift_snapshot(journal.journal_id)
        work_log_service.save_journal(journal.journal_id, [], staff_id, shift_snapshot=snapshot)

    with closing(open_shift_database(paths.shift_db_path)) as shift:
        _insert_second_version_with_assignment_change(shift, month_id)
        shift.execute(
            """
            INSERT INTO shift_exports (
                export_id, shift_month_id, export_kind, version, format,
                content_sha256, file_name, byte_count, file_sha256, page_count,
                exported_by_staff_id, exported_by_name_snapshot, exported_at
            ) VALUES (?, ?, 'confirmed', 2, 'csv', ?, '2027-04.csv', 10, ?, NULL, ?,
                      '担当者', '2027-04-02T00:00:00Z')
            """,
            (str(uuid4()), month_id, "a" * 64, "b" * 64, staff_id),
        )
    databases["shift"].validate_against_common(paths.shift_db_path, paths.common_db_path)
    database_paths = [database.path for database in databases.values()]
    original = {path: _dump_database(path) for path in database_paths}
    source = tmp_path / "four-database.zip"
    _create_bundle(source, databases)
    with closing(open_shift_database(paths.shift_db_path)) as shift:
        shift.execute("DELETE FROM shift_exports")
    with closing(open_database(paths.common_db_path)) as common:
        common.execute(
            "UPDATE staff SET display_name = '現行担当者' WHERE staff_id = ?", (staff_id,)
        )

    dependencies = {identifier: lambda: False for identifier in databases if identifier != "common"}
    recovery_databases = {
        identifier: RegisteredDatabase(database.path, database.validate_candidate)
        for identifier, database in databases.items()
    }

    def validate_set() -> None:
        for identifier, database in databases.items():
            database.validate_candidate(database.path)
            if identifier != "common":
                database.validate_against_common(database.path, paths.common_db_path)

    prepared = _prepare(source, databases, paths.data_dir, dependencies=dependencies)
    apply_prepared_bundle_restore(
        prepared,
        databases,
        recovery_databases,
        paths.recovery_pending_path,
        paths.safety_backup_root,
        paths.backup_root,
        paths.data_dir,
        operation_id="c" * 32,
        app_version="0.3.0",
        now=lambda: NOW,
        business_date_dependencies=dependencies,
        skip_automatic_backup=lambda _snapshots: False,
        copy_database=_copy_database,
        validate_set=validate_set,
    )
    assert {path: _dump_database(path) for path in database_paths} == original
    with closing(connect_work_log(paths.work_log_db_path)) as work_log:
        restored_service = WorkLogService(
            _RestoredWorkLogCommon(CLIENT_ID),
            SQLiteJournalRepository(work_log),
            shift_reader=create_shift_reader(paths.shift_db_path),
            clock=lambda: NOW,
        )
        comparison = restored_service.recompare_journal_shift_snapshot(journal.journal_id)
    assert comparison.state is JournalShiftComparisonState.CHANGED
    with closing(open_shift_database(paths.shift_db_path)) as shift:
        for table, count in (
            ("shift_month_versions", 2),
            ("shift_version_requests", 2),
            ("shift_version_assignment_changes", 1),
            ("shift_version_support_changes", 1),
            ("shift_exports", 1),
        ):
            assert shift.execute(f"SELECT COUNT(*) FROM {table}").fetchone() == (count,)


def test_v1_work_log_bundle_is_migrated_on_the_restore_candidate(tmp_path: Path) -> None:
    paths, databases = _environment(tmp_path)
    _create_work_log_v1(paths.work_log_db_path)
    databases.update(work_log_backup_databases(paths.data_dir))
    source = tmp_path / "phase-three-v1.zip"
    _create_bundle(source, databases)

    dependencies = {identifier: lambda: False for identifier in ("meter-reading", "work-log")}
    recovery_databases, validate_set = _work_log_restore_databases(paths, databases)
    with _prepare(source, databases, paths.data_dir, dependencies=dependencies) as prepared:
        preview = next(
            item for item in prepared.preview.databases if item.database_id == "work-log"
        )
        assert preview.source_schema_version == 1
        assert preview.candidate_schema_version == WORK_LOG_SCHEMA_VERSION
        with closing(
            sqlite3.connect(
                f"{prepared.candidate_paths['work-log'].resolve().as_uri()}?mode=ro",
                uri=True,
                autocommit=True,
            )
        ) as candidate:
            assert candidate.execute("PRAGMA user_version").fetchone() == (WORK_LOG_SCHEMA_VERSION,)
            assert candidate.execute(
                "SELECT max_photo_count FROM work_log_settings"
            ).fetchone() == (10,)
            assert candidate.execute(
                "SELECT singleton, available_time FROM weather_settings"
            ).fetchone() == (1, "06:00")
            assert candidate.execute("SELECT COUNT(*) FROM journal_weather_items").fetchone() == (
                0,
            )
        apply_prepared_bundle_restore(
            prepared,
            databases,
            recovery_databases,
            paths.recovery_pending_path,
            paths.safety_backup_root,
            paths.backup_root,
            paths.data_dir,
            operation_id="f" * 32,
            app_version="0.3.0",
            now=lambda: NOW,
            business_date_dependencies=dependencies,
            skip_automatic_backup=lambda _snapshots: False,
            copy_database=_copy_database,
            validate_set=validate_set,
        )
    with closing(connect_work_log(paths.work_log_db_path)) as restored:
        assert restored.execute(
            "SELECT singleton, available_time FROM weather_settings"
        ).fetchone() == (1, "06:00")
        assert restored.execute("SELECT COUNT(*) FROM journal_weather_items").fetchone() == (0,)


def test_v1_startup_backup_is_restorable_after_application_migration(tmp_path: Path) -> None:
    paths, _ = _environment(tmp_path)
    _create_work_log_v1(paths.work_log_db_path)
    registration = register_work_log_application()
    migrations = registration.database_migrations
    recovery_databases = register_recovery_databases(
        paths,
        registration.recovery_databases(paths.data_dir),
        migrations,
    )
    backup_databases = register_backup_databases(
        paths,
        registration.backup_databases(paths.data_dir),
    )

    def validate_set() -> None:
        validate_registered_database_state(
            paths, (registration,), recovery_databases, backup_databases, migrations
        )

    validate_set()
    migration = migrations["work-log"]
    assert migrate_registered_application_database(
        paths,
        "work-log",
        migration,
        recovery_databases,
        backup_databases,
        app_version="0.3.0",
        validate_set=validate_set,
        validate_rollback_set=lambda: validate_application_migration_rollback(
            paths, recovery_databases, backup_databases, migrations
        ),
    )
    assert migration.read_schema_version(paths.work_log_db_path) == WORK_LOG_SCHEMA_VERSION
    automatic_bundles = list(paths.backup_root.glob("automatic-*.zip"))
    assert len(automatic_bundles) == 1
    work_log_archive = inspect_bundle_archive(automatic_bundles[0]).database("work-log")
    assert work_log_archive is not None
    assert work_log_archive.schema_version == 1

    dependencies = {"work-log": lambda: False}
    with _prepare(
        automatic_bundles[0],
        backup_databases,
        paths.data_dir,
        dependencies=dependencies,
    ) as prepared:
        work_log_preview = next(
            item for item in prepared.preview.databases if item.database_id == "work-log"
        )
        assert work_log_preview.source_schema_version == 1
        assert work_log_preview.candidate_schema_version == WORK_LOG_SCHEMA_VERSION
        apply_prepared_bundle_restore(
            prepared,
            backup_databases,
            recovery_databases,
            paths.recovery_pending_path,
            paths.safety_backup_root,
            paths.backup_root,
            paths.data_dir,
            operation_id="c" * 32,
            app_version="0.3.0",
            now=lambda: NOW,
            business_date_dependencies=dependencies,
            skip_automatic_backup=lambda _snapshots: False,
            copy_database=_copy_database,
            validate_set=validate_set,
        )

    assert migration.read_schema_version(paths.work_log_db_path) == WORK_LOG_SCHEMA_VERSION


def test_v2_work_log_bundle_is_migrated_and_restored_as_latest(tmp_path: Path) -> None:
    paths, _ = _environment(tmp_path, with_meter=False)
    _create_work_log_v2(paths.work_log_db_path)
    registration = register_work_log_application()
    migrations = registration.database_migrations
    recovery_databases = register_recovery_databases(
        paths,
        registration.recovery_databases(paths.data_dir),
        migrations,
    )
    backup_databases = register_backup_databases(
        paths,
        registration.backup_databases(paths.data_dir),
    )
    source = tmp_path / "phase-four-v2.zip"
    _create_bundle(source, backup_databases)
    dependencies = {"work-log": lambda: False}

    def validate_set() -> None:
        validate_registered_database_state(
            paths, (registration,), recovery_databases, backup_databases, migrations
        )

    with _prepare(
        source,
        backup_databases,
        paths.data_dir,
        dependencies=dependencies,
    ) as prepared:
        work_log_preview = next(
            item for item in prepared.preview.databases if item.database_id == "work-log"
        )
        assert work_log_preview.source_schema_version == 2
        assert work_log_preview.candidate_schema_version == WORK_LOG_SCHEMA_VERSION
        apply_prepared_bundle_restore(
            prepared,
            backup_databases,
            recovery_databases,
            paths.recovery_pending_path,
            paths.safety_backup_root,
            paths.backup_root,
            paths.data_dir,
            operation_id="d" * 32,
            app_version="0.3.0",
            now=lambda: NOW,
            business_date_dependencies=dependencies,
            skip_automatic_backup=lambda _snapshots: False,
            copy_database=_copy_database,
            validate_set=validate_set,
        )

    assert (
        migrations["work-log"].read_schema_version(paths.work_log_db_path)
        == WORK_LOG_SCHEMA_VERSION
    )
    with closing(connect_work_log(paths.work_log_db_path)) as connection:
        assert connection.execute(
            "SELECT singleton, available_time FROM weather_settings"
        ).fetchone() == (1, "06:00")
        assert connection.execute("SELECT COUNT(*) FROM journal_weather_items").fetchone() == (0,)


@pytest.mark.parametrize("version", [1, 2, 3, 4, 5, 6])
def test_legacy_work_log_bundle_is_migrated_and_restored_as_latest(
    tmp_path: Path, version: int
) -> None:
    paths, databases = _environment(tmp_path)
    _create_work_log_version(paths.work_log_db_path, version)
    databases.update(work_log_backup_databases(paths.data_dir))
    source = tmp_path / f"legacy-v{version}.zip"
    _create_bundle(source, databases)
    dependencies = {identifier: lambda: False for identifier in ("meter-reading", "work-log")}
    recovery_databases, validate_set = _work_log_restore_databases(paths, databases)

    with _prepare(source, databases, paths.data_dir, dependencies=dependencies) as prepared:
        preview = next(
            item for item in prepared.preview.databases if item.database_id == "work-log"
        )
        assert preview.source_schema_version == version
        assert preview.candidate_schema_version == WORK_LOG_SCHEMA_VERSION
        apply_prepared_bundle_restore(
            prepared,
            databases,
            recovery_databases,
            paths.recovery_pending_path,
            paths.safety_backup_root,
            paths.backup_root,
            paths.data_dir,
            operation_id="a" * 32,
            app_version="0.3.0",
            now=lambda: NOW,
            business_date_dependencies=dependencies,
            skip_automatic_backup=lambda _snapshots: False,
            copy_database=_copy_database,
            validate_set=validate_set,
        )

    with closing(connect_work_log(paths.work_log_db_path)) as restored:
        assert restored.execute("PRAGMA user_version").fetchone() == (WORK_LOG_SCHEMA_VERSION,)
        assert restored.execute("SELECT COUNT(*) FROM journal_exports").fetchone() == (0,)


@pytest.mark.parametrize("version", range(1, WORK_LOG_SCHEMA_VERSION))
def test_legacy_work_log_zip_versions_prepare_as_latest_schema(
    tmp_path: Path, version: int
) -> None:
    paths, databases = _environment(tmp_path)
    _create_work_log_version(paths.work_log_db_path, version)
    databases.update(work_log_backup_databases(paths.data_dir))
    source = tmp_path / f"legacy-work-log-v{version}.zip"
    _create_bundle(source, databases)
    dependencies = {identifier: lambda: False for identifier in ("meter-reading", "work-log")}

    with _prepare(source, databases, paths.data_dir, dependencies=dependencies) as prepared:
        preview = next(
            item for item in prepared.preview.databases if item.database_id == "work-log"
        )
        assert preview.source_schema_version == version
        assert preview.candidate_schema_version == WORK_LOG_SCHEMA_VERSION


def test_v5_startup_upgrade_uses_registered_application_migration(tmp_path: Path) -> None:
    paths, _ = _environment(tmp_path)
    _create_work_log_v5(paths.work_log_db_path)
    registration = register_work_log_application()
    migrations = registration.database_migrations
    recovery_databases = register_recovery_databases(
        paths,
        registration.recovery_databases(paths.data_dir),
        migrations,
    )
    backup_databases = register_backup_databases(
        paths,
        registration.backup_databases(paths.data_dir),
    )

    def validate_set() -> None:
        validate_registered_database_state(
            paths, (registration,), recovery_databases, backup_databases, migrations
        )

    migration = migrations["work-log"]
    assert 5 in migration.supported_legacy_versions
    assert migrate_registered_application_database(
        paths,
        "work-log",
        migration,
        recovery_databases,
        backup_databases,
        app_version="0.3.0",
        validate_set=validate_set,
        validate_rollback_set=lambda: validate_application_migration_rollback(
            paths, recovery_databases, backup_databases, migrations
        ),
    )
    assert migration.read_schema_version(paths.work_log_db_path) == WORK_LOG_SCHEMA_VERSION
    automatic_bundles = list(paths.backup_root.glob("automatic-*.zip"))
    assert len(automatic_bundles) == 1
    archive = inspect_bundle_archive(automatic_bundles[0]).database("work-log")
    assert archive is not None
    assert archive.schema_version == 5


@pytest.mark.parametrize("include_meter", [False, True])
def test_phase_two_bundles_preserve_work_log_and_reject_broken_client_references(
    tmp_path: Path,
    include_meter: bool,
) -> None:
    paths, databases = _environment(tmp_path, with_work_log=True)
    client_id = _insert_work_log_client_reference(paths, include_timezone_dependent_content=True)
    expected_weather_items = _insert_weather_items(paths)
    dependencies = {identifier: lambda: False for identifier in ("meter-reading", "work-log")}
    preserved_before = _dump_database(paths.work_log_db_path)
    matching_ids = ("common", "meter-reading") if include_meter else ("common",)
    matching_path = tmp_path / "matching-phase-two.zip"
    _create_bundle(
        matching_path,
        {identifier: databases[identifier] for identifier in matching_ids},
    )

    recovery_databases, validate_set = _work_log_restore_databases(paths, databases)
    with _prepare(matching_path, databases, paths.data_dir, dependencies=dependencies) as prepared:
        assert prepared.preview.replacement_database_ids == matching_ids
        assert "work-log" in prepared.preview.preserved_database_ids
        apply_prepared_bundle_restore(
            prepared,
            databases,
            recovery_databases,
            paths.recovery_pending_path,
            paths.safety_backup_root,
            paths.backup_root,
            paths.data_dir,
            operation_id="e" * 32,
            app_version="0.3.0",
            now=lambda: NOW,
            business_date_dependencies=dependencies,
            skip_automatic_backup=lambda _snapshots: False,
            copy_database=_copy_database,
            validate_set=validate_set,
        )
    assert _dump_database(paths.work_log_db_path) == preserved_before
    with closing(connect_work_log(paths.work_log_db_path)) as restored:
        assert restored.execute(
            "SELECT singleton, available_time FROM weather_settings"
        ).fetchone() == (1, "07:30")
        assert restored.execute(
            "SELECT item_id, source, value_json FROM journal_weather_items "
            "WHERE journal_id = 'journal'"
        ).fetchall() == list(expected_weather_items)
        repository = SQLiteJournalRepository(restored)
        service = WorkLogService(
            _RestoredWorkLogCommon(client_id),
            repository,
            weather_repository=repository,
            clock=lambda: datetime(2026, 1, 3, tzinfo=UTC),
        )
        visible_items = service.get_journal_weather_items("journal")
        assert [(item.item_id.value, item.source) for item in visible_items] == [
            ("temperature_max", "fetched"),
            ("weather_day", "manual"),
        ]
        comparison_plan = service.prepare_journal_weather_comparison("journal")
        assert comparison_plan.compare_existing
        assert len(comparison_plan.targets) == 1
        assert comparison_plan.targets[0].previous_items == (visible_items[0],)

    common_without_client = tmp_path / "common-without-client.db"
    create_database(common_without_client)
    incompatible_path = tmp_path / "incompatible-phase-two.zip"
    incompatible_databases = {
        "common": common_backup_database(common_without_client),
        **({"meter-reading": databases["meter-reading"]} if include_meter else {}),
    }
    _create_bundle(incompatible_path, incompatible_databases)
    before = {
        identifier: _dump_database(database.path) for identifier, database in databases.items()
    }

    with pytest.raises(BackupBundleError, match="存在しないクライアント"):
        _prepare(
            incompatible_path,
            databases,
            paths.data_dir,
            dependencies=dependencies,
        )

    assert {
        identifier: _dump_database(database.path) for identifier, database in databases.items()
    } == before


@pytest.mark.parametrize("include_meter", [False, True])
def test_phase_two_bundle_rejects_timezone_changed_work_log_hashes(
    tmp_path: Path,
    include_meter: bool,
) -> None:
    paths, databases = _environment(tmp_path, with_work_log=True)
    _insert_work_log_client_reference(paths, include_timezone_dependent_content=True)
    candidate_common = tmp_path / "common-with-different-timezone.db"
    with closing(sqlite3.connect(paths.common_db_path, autocommit=True)) as source:
        _copy_database(source, candidate_common)
    with closing(open_database(candidate_common)) as common:
        common.execute("UPDATE common_settings SET timezone = 'UTC' WHERE singleton = 1")

    included_ids = ("common", "meter-reading") if include_meter else ("common",)
    source_databases = {
        "common": common_backup_database(candidate_common),
        **({"meter-reading": databases["meter-reading"]} if include_meter else {}),
    }
    source = tmp_path / "timezone-mismatch.zip"
    _create_bundle(source, source_databases)
    before = {
        identifier: _dump_database(database.path) for identifier, database in databases.items()
    }
    dependencies = {identifier: lambda: False for identifier in ("meter-reading", "work-log")}

    assert set(included_ids) == set(source_databases)
    with pytest.raises(BackupBundleError, match="内容ハッシュを再計算"):
        _prepare(
            source,
            databases,
            paths.data_dir,
            dependencies=dependencies,
        )

    assert {
        identifier: _dump_database(database.path) for identifier, database in databases.items()
    } == before
