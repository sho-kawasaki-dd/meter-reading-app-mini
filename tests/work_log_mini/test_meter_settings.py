from __future__ import annotations

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QMessageBox

from meter_reading_mini.public_api.contracts import (
    MeterPublicApiDescription,
    MeterPublicApiError,
    MeterPublicApiErrorCode,
    MeterPublicCalculationMethod,
    MeterPublicCatalog,
    MeterPublicCategory,
    MeterPublicDefinition,
    MeterPublicFormula,
    MeterPublicFormulaCycleGroup,
    MeterPublicFormulaTerm,
    MeterPublicFormulaVersion,
    MeterPublicInformation,
    MeterPublicInformationCode,
    MeterPublicMissingReason,
    MeterPublicMissingReasonCode,
    MeterPublicPurpose,
    MeterPublicReading,
    MeterPublicReadingCycle,
    MeterPublicReadingStatus,
    MeterPublicReadRequest,
    MeterPublicReadResponse,
    MeterPublicReplacementRole,
    MeterPublicTargetType,
    MeterPublicUsedFormulaVersion,
    MeterPublicValue,
    MeterPublicValueKind,
    MeterPublicValueSchema,
    MeterPublicValueStatus,
    MeterPublicWarning,
    MeterPublicWarningCode,
)
from work_log_mini.core.contracts import (
    ClientMeterItemRecord,
    ClientMeterPermissionRecord,
    ClientMeterSettings,
    ClientRecord,
    JournalFieldInput,
    JournalMeterComparisonState,
    JournalMeterItemReviewInput,
    JournalSearchQuery,
    MeterImportPreviewItem,
    StaffRecord,
    TemplateFieldRecord,
)
from work_log_mini.core.errors import WorkLogError
from work_log_mini.core.jma_daily_parser import WeatherField
from work_log_mini.core.meter_values import (
    format_meter_value,
    serialize_meter_value,
    validate_meter_value,
)
from work_log_mini.core.service import WorkLogService
from work_log_mini.db.connection import connect, transaction
from work_log_mini.db.integrity import validate_database
from work_log_mini.db.migrations import SCHEMA_VERSION, create_database
from work_log_mini.db.repositories import SQLiteJournalRepository
from work_log_mini.ui.journal_editor_dialog import JournalEditorDialog, _MeterImportDialog
from work_log_mini.ui.meter_settings_dialog import (
    MeterItemEditorDialog,
    MeterSettingsDialog,
)
from work_log_mini.ui.work_log_page import WorkLogPage

CLIENT_ID = "00000000-0000-4000-8000-000000000001"
SERIES_ID = "00000000-0000-4000-8000-000000000002"
DAILY_ID = "daily-definition"
WEEKLY_ID = "weekly-definition"
RAW_ID = "raw-definition"
FORMULA_ID = "formula-id"


def _catalog() -> MeterPublicCatalog:
    return MeterPublicCatalog(
        definitions=(
            MeterPublicDefinition(
                DAILY_ID,
                "日次電力量",
                "location-daily",
                "共用設備",
                "kWh",
                MeterPublicCategory.ELECTRICITY,
                MeterPublicPurpose.OPERATIONAL,
                MeterPublicCalculationMethod.DELTA,
                MeterPublicValueSchema.DECIMAL_STRING,
                MeterPublicReadingCycle.DAILY_1X,
                2,
                True,
            ),
            MeterPublicDefinition(
                WEEKLY_ID,
                "週次電力量",
                "location-weekly",
                "共用設備",
                "kWh",
                MeterPublicCategory.ELECTRICITY,
                MeterPublicPurpose.OPERATIONAL,
                MeterPublicCalculationMethod.DELTA,
                MeterPublicValueSchema.DECIMAL_STRING,
                MeterPublicReadingCycle.WEEKLY,
                2,
                True,
            ),
            MeterPublicDefinition(
                RAW_ID,
                "無効な実測値",
                "location-raw",
                "機械室",
                "m3",
                MeterPublicCategory.GAS,
                MeterPublicPurpose.BILLING,
                MeterPublicCalculationMethod.RAW_ONLY,
                MeterPublicValueSchema.DECIMAL_STRING,
                MeterPublicReadingCycle.MONTHLY,
                1,
                False,
            ),
        ),
        formulas=(
            MeterPublicFormula(
                FORMULA_ID,
                "週次合計",
                "kWh",
                MeterPublicCategory.ELECTRICITY,
                MeterPublicPurpose.OPERATIONAL,
                MeterPublicFormulaCycleGroup.WEEKLY,
                2,
                (
                    MeterPublicFormulaVersion(
                        date(2026, 1, 1),
                        True,
                        True,
                        (
                            MeterPublicFormulaTerm(DAILY_ID, Decimal("1"), 0),
                            MeterPublicFormulaTerm(WEEKLY_ID, Decimal("1"), 1),
                            MeterPublicFormulaTerm(RAW_ID, Decimal("1"), 2),
                        ),
                    ),
                ),
            ),
        ),
    )


class _Reader:
    def describe(self) -> MeterPublicApiDescription:
        return MeterPublicApiDescription(SERIES_ID, 9)

    def list_catalog(self) -> MeterPublicCatalog:
        return _catalog()

    def read_values(self, request: MeterPublicReadRequest) -> MeterPublicReadResponse:
        raise NotImplementedError


class _Common:
    def __init__(self, *, active: bool = True) -> None:
        self.active = active

    def list_clients(self, *, include_inactive: bool = False) -> list[ClientRecord]:
        del include_inactive
        return [ClientRecord(CLIENT_ID, "建物", 0, self.active)]

    def list_staff(self, *, include_inactive: bool = False) -> list[StaffRecord]:
        del include_inactive
        return [StaffRecord("staff", "担当", True)]

    def get_timezone(self) -> str:
        return "Asia/Tokyo"


@pytest.fixture
def meter_service(tmp_path: Path):
    path = tmp_path / "work_log.db"
    create_database(path)
    with closing(connect(path)) as connection:
        repository = SQLiteJournalRepository(connection)
        service = WorkLogService(
            _Common(),
            repository,
            meter_reader_factory=lambda _timezone: _Reader(),
            meter_settings_repository=repository,
        )
        yield connection, repository, service


def _item(
    target_id: str,
    target_type: str,
    value_kind: str,
    order: int,
    *,
    only_reading_days: bool = False,
    item_id: str | None = None,
) -> ClientMeterItemRecord:
    return ClientMeterItemRecord(
        item_id or str(uuid4()),
        CLIENT_ID,
        SERIES_ID,
        target_type,
        target_id,
        value_kind,
        only_reading_days,
        f"表示 {order}",
        order,
    )


def _import_candidate(item: ClientMeterItemRecord, amount: str) -> MeterImportPreviewItem:
    return MeterImportPreviewItem(
        item,
        MeterPublicApiDescription(SERIES_ID, 9),
        "operational",
        MeterPublicValue(
            MeterPublicTargetType.DEFINITION,
            item.target_id,
            MeterPublicValueKind.DAILY_USAGE,
            MeterPublicValueStatus.CONFIRMED,
            Decimal(amount),
            "kWh",
            2,
            date(2026, 4, 1),
            date(2026, 4, 2),
            used_measurement_definition_ids=(item.target_id,),
        ),
        None,
    )


def test_meter_settings_save_catalog_rules_and_report_formula_warnings(meter_service) -> None:
    connection, repository, service = meter_service
    formula_item = _item(FORMULA_ID, "formula", "period_total", 0)
    weekly_item = _item(WEEKLY_ID, "definition", "day_readings", 1, only_reading_days=True)

    service.save_client_meter_settings(
        CLIENT_ID,
        SERIES_ID,
        [DAILY_ID],
        [formula_item, weekly_item],
    )

    permissions = repository.list_client_meter_permissions(CLIENT_ID)
    assert len(permissions) == 1
    assert (
        permissions[0].client_id,
        permissions[0].source_series_id,
        permissions[0].measurement_definition_id,
    ) == (CLIENT_ID, SERIES_ID, DAILY_ID)
    assert repository.list_client_meter_items(CLIENT_ID) == [
        formula_item,
        weekly_item,
    ]
    settings = service.get_client_meter_settings(CLIENT_ID)
    warning_by_item = dict(settings.item_warnings)
    assert "未許可の構成項目" in warning_by_item[formula_item.item_id]
    assert "無効化された構成項目" in warning_by_item[formula_item.item_id]
    assert settings.permission_warnings == ()
    assert connection.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)


def test_meter_settings_reject_daily_reading_day_filter_and_invalid_formula_kind(
    meter_service,
) -> None:
    _connection, _repository, service = meter_service
    with pytest.raises(WorkLogError, match="検針日のみ表示"):
        service.save_client_meter_settings(
            CLIENT_ID,
            SERIES_ID,
            [],
            [_item(DAILY_ID, "definition", "daily_usage", 0, only_reading_days=True)],
        )
    with pytest.raises(WorkLogError, match="集計式には"):
        service.save_client_meter_settings(
            CLIENT_ID,
            SERIES_ID,
            [],
            [_item(FORMULA_ID, "formula", "day_readings", 0)],
        )
    with pytest.raises(WorkLogError, match="期間最大値"):
        service.save_client_meter_settings(
            CLIENT_ID,
            SERIES_ID,
            [],
            [_item(WEEKLY_ID, "definition", "period_max", 0)],
        )


def test_meter_settings_configuration_does_not_change_existing_journal(
    meter_service,
) -> None:
    connection, _repository, service = meter_service
    with transaction(connection):
        connection.execute(
            "INSERT INTO journals VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "journal",
                CLIENT_ID,
                "2026-04-01",
                3,
                "a" * 64,
                1,
                "2026-04-01 00:00:00",
                "2026-04-01 00:00:00",
                "staff",
                "担当",
            ),
        )
    service.save_client_meter_settings(
        CLIENT_ID,
        SERIES_ID,
        [DAILY_ID],
        [_item(DAILY_ID, "definition", "daily_usage", 0)],
    )
    assert connection.execute(
        "SELECT revision, content_hash, updated_at FROM journals WHERE journal_id = 'journal'"
    ).fetchone() == (3, "a" * 64, "2026-04-01 00:00:00")


def test_inactive_client_cannot_change_meter_settings(meter_service) -> None:
    connection, repository, _service = meter_service
    service = WorkLogService(
        _Common(active=False),
        repository,
        meter_reader_factory=lambda _timezone: _Reader(),
        meter_settings_repository=repository,
    )
    with pytest.raises(WorkLogError, match="閲覧専用"):
        service.save_client_meter_settings(CLIENT_ID, SERIES_ID, [], [])
    with pytest.raises(WorkLogError, match="閲覧専用"):
        service.delete_client_meter_item(CLIENT_ID, "missing")
    assert connection.execute("SELECT COUNT(*) FROM client_meter_items").fetchone() == (0,)


def test_meter_settings_remain_viewable_and_deletable_without_reader(meter_service) -> None:
    _connection, repository, service = meter_service
    configured = _item(DAILY_ID, "definition", "daily_usage", 0)
    service.save_client_meter_settings(CLIENT_ID, SERIES_ID, [DAILY_ID], [configured])
    unavailable = WorkLogService(_Common(), repository, meter_settings_repository=repository)
    settings = unavailable.get_client_meter_settings(CLIENT_ID)
    assert settings.items == (configured,)
    assert settings.permissions[0].measurement_definition_id == DAILY_ID
    assert settings.source_error

    unavailable.delete_client_meter_item(CLIENT_ID, configured.item_id)
    unavailable.delete_client_meter_permission(CLIENT_ID, SERIES_ID, DAILY_ID)
    assert repository.list_client_meter_items(CLIENT_ID) == []
    assert repository.list_client_meter_permissions(CLIENT_ID) == []


def test_meter_api_failure_keeps_saved_settings_available_for_deletion(meter_service) -> None:
    _connection, repository, service = meter_service
    configured = _item(DAILY_ID, "definition", "daily_usage", 0)
    service.save_client_meter_settings(CLIENT_ID, SERIES_ID, [DAILY_ID], [configured])

    class FailedReader:
        def describe(self) -> MeterPublicApiDescription:
            raise MeterPublicApiError(
                MeterPublicApiErrorCode.MIGRATION_REQUIRED,
                "検針 DB の移行が必要です。",
            )

        def list_catalog(self) -> MeterPublicCatalog:
            raise AssertionError("カタログ取得は describe 失敗後に呼ばれません。")

        def read_values(self, request: MeterPublicReadRequest) -> MeterPublicReadResponse:
            raise AssertionError("値の取得は describe 失敗後に呼ばれません。")

    unavailable = WorkLogService(
        _Common(),
        repository,
        meter_reader_factory=lambda _timezone: FailedReader(),
        meter_settings_repository=repository,
    )
    settings = unavailable.get_client_meter_settings(CLIENT_ID)
    assert settings.items == (configured,)
    assert settings.source_error == "検針 DB の移行が必要です。"


def test_import_preview_requires_permission_for_all_applied_formula_versions(
    meter_service, monkeypatch: pytest.MonkeyPatch
) -> None:
    connection, repository, _service = meter_service
    requested_timezones: list[str] = []

    class PreviewReader(_Reader):
        def read_values(self, request: MeterPublicReadRequest) -> MeterPublicReadResponse:
            values = []
            for item in request.items:
                used_ids = (
                    (DAILY_ID, WEEKLY_ID, RAW_ID)
                    if item.target_id == FORMULA_ID
                    else (item.target_id,)
                )
                versions = (
                    (
                        MeterPublicUsedFormulaVersion(FORMULA_ID, date(2026, 1, 1), (DAILY_ID,)),
                        MeterPublicUsedFormulaVersion(
                            FORMULA_ID, date(2026, 3, 1), (WEEKLY_ID, RAW_ID)
                        ),
                    )
                    if item.target_type is MeterPublicTargetType.FORMULA
                    else ()
                )
                values.append(
                    MeterPublicValue(
                        item.target_type,
                        item.target_id,
                        item.value_kind,
                        MeterPublicValueStatus.NOT_READING_DAY
                        if item.show_only_on_reading_days
                        else MeterPublicValueStatus.CONFIRMED,
                        None if item.show_only_on_reading_days else Decimal("0"),
                        "kWh",
                        2,
                        date(2026, 4, 1),
                        date(2026, 4, 2),
                        used_measurement_definition_ids=used_ids,
                        used_formula_versions=versions,
                    )
                )
            return MeterPublicReadResponse(self.describe(), tuple(values), self.list_catalog())

    def factory(timezone):
        requested_timezones.append(str(timezone))
        return PreviewReader()

    service = WorkLogService(
        _Common(), repository, meter_reader_factory=factory, meter_settings_repository=repository
    )
    monkeypatch.setattr(
        "work_log_mini.core.service.utc_now", lambda: datetime(2026, 4, 2, tzinfo=UTC)
    )
    journal = service.create_journal(CLIENT_ID, date(2026, 4, 1), "staff")
    items = [
        _item(DAILY_ID, "definition", "daily_usage", 0),
        _item(FORMULA_ID, "formula", "period_total", 1),
        _item(RAW_ID, "definition", "day_readings", 2),
        _item(WEEKLY_ID, "definition", "daily_usage", 3, only_reading_days=True),
    ]
    service.save_client_meter_settings(CLIENT_ID, SERIES_ID, [DAILY_ID], items)
    incompatible = _item(WEEKLY_ID, "definition", "period_max", 4)
    connection.execute(
        "INSERT INTO client_meter_items VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            incompatible.item_id,
            incompatible.client_id,
            incompatible.source_series_id,
            incompatible.target_type,
            incompatible.target_id,
            incompatible.value_kind,
            int(incompatible.show_on_reading_days_only),
            incompatible.label,
            incompatible.display_order,
        ),
    )
    changes = connection.total_changes
    preview = service.preview_meter_import(journal.journal_id)
    assert connection.total_changes == changes
    assert preview[0].value is not None and preview[0].value.value == Decimal("0")
    assert preview[1].value is None and preview[1].error is not None
    assert WEEKLY_ID in preview[1].error and RAW_ID in preview[1].error
    assert preview[2].value is None and preview[2].error == "取得元で削除・無効化"
    assert preview[3].value is None and preview[3].error is not None
    assert "未許可" in preview[3].error and WEEKLY_ID in preview[3].error
    assert preview[4].value is None and preview[4].error is not None
    assert "組み合わせ" in preview[4].error
    assert requested_timezones[-1] == "Asia/Tokyo"

    service.save_client_meter_settings(CLIENT_ID, SERIES_ID, [DAILY_ID, WEEKLY_ID, RAW_ID], items)
    preview = service.preview_meter_import(journal.journal_id)
    assert preview[1].value is not None
    assert preview[1].value.used_formula_versions[1].measurement_definition_ids == (
        WEEKLY_ID,
        RAW_ID,
    )
    assert preview[1].purpose == "operational"
    assert preview[3].value is not None
    assert preview[3].value.status is MeterPublicValueStatus.NOT_READING_DAY


def test_import_preview_rejects_future_dates_and_inactive_clients(
    meter_service, monkeypatch: pytest.MonkeyPatch
) -> None:
    _connection, repository, service = meter_service
    monkeypatch.setattr(
        "work_log_mini.core.service.utc_now", lambda: datetime(2026, 4, 1, tzinfo=UTC)
    )
    journal = service.create_journal(CLIENT_ID, date(2026, 4, 2), "staff")
    with pytest.raises(WorkLogError, match="未来"):
        service.preview_meter_import(journal.journal_id)
    inactive = WorkLogService(
        _Common(active=False), repository, meter_settings_repository=repository
    )
    with pytest.raises(WorkLogError, match="無効化"):
        inactive.preview_meter_import(journal.journal_id)


@pytest.mark.parametrize("target_type", ["definition", "formula"])
def test_import_preview_rejects_daily_target_with_reading_day_filter(
    meter_service, monkeypatch: pytest.MonkeyPatch, target_type: str
) -> None:
    connection, repository, service = meter_service
    monkeypatch.setattr(
        "work_log_mini.core.service.utc_now", lambda: datetime(2026, 4, 2, tzinfo=UTC)
    )
    journal = service.create_journal(CLIENT_ID, date(2026, 4, 1), "staff")
    target_id = DAILY_ID if target_type == "definition" else FORMULA_ID
    item = _item(target_id, target_type, "daily_usage", 0)
    service.save_client_meter_settings(CLIENT_ID, SERIES_ID, [DAILY_ID], [item])
    connection.execute(
        "UPDATE client_meter_items SET show_on_reading_days_only = 1 WHERE item_id = ?",
        (item.item_id,),
    )

    class DailyReader(_Reader):
        def list_catalog(self) -> MeterPublicCatalog:
            catalog = super().list_catalog()
            return replace(
                catalog,
                formulas=(
                    replace(catalog.formulas[0], cycle_group=MeterPublicFormulaCycleGroup.DAILY),
                ),
            )

        def read_values(self, request: MeterPublicReadRequest) -> MeterPublicReadResponse:
            pytest.fail("選択できない日次項目を読み取ってはいけません。")

    daily = WorkLogService(
        _Common(),
        repository,
        meter_reader_factory=lambda _zone: DailyReader(),
        meter_settings_repository=repository,
    )
    preview = daily.preview_meter_import(journal.journal_id)
    assert preview[0].value is None
    assert preview[0].error and "日次" in preview[0].error


def test_import_preview_reports_missing_source_and_another_series(
    meter_service, monkeypatch: pytest.MonkeyPatch
) -> None:
    connection, repository, service = meter_service
    monkeypatch.setattr(
        "work_log_mini.core.service.utc_now", lambda: datetime(2026, 4, 2, tzinfo=UTC)
    )
    journal = service.create_journal(CLIENT_ID, date(2026, 4, 1), "staff")
    items = [
        _item(DAILY_ID, "definition", "daily_usage", 0),
        _item(WEEKLY_ID, "definition", "daily_usage", 1),
    ]
    service.save_client_meter_settings(CLIENT_ID, SERIES_ID, [DAILY_ID, WEEKLY_ID], items)
    connection.execute(
        "UPDATE client_meter_items SET source_series_id = 'other-series' WHERE item_id = ?",
        (items[0].item_id,),
    )
    connection.execute(
        "UPDATE client_meter_items SET target_id = 'deleted' WHERE item_id = ?",
        (items[1].item_id,),
    )
    changes = connection.total_changes
    preview = service.preview_meter_import(journal.journal_id)
    assert connection.total_changes == changes
    assert preview[0].error == "取得元で削除・無効化 (別系統)"
    assert preview[1].error == "取得元で削除・無効化"

    unavailable = WorkLogService(_Common(), repository, meter_settings_repository=repository)
    preview = unavailable.preview_meter_import(journal.journal_id)
    assert all(item.value is None and item.error for item in preview)


def test_import_preview_does_not_use_values_after_source_changes(
    meter_service, monkeypatch: pytest.MonkeyPatch
) -> None:
    _connection, repository, service = meter_service
    monkeypatch.setattr(
        "work_log_mini.core.service.utc_now", lambda: datetime(2026, 4, 2, tzinfo=UTC)
    )
    journal = service.create_journal(CLIENT_ID, date(2026, 4, 1), "staff")
    item = _item(DAILY_ID, "definition", "daily_usage", 0)
    service.save_client_meter_settings(CLIENT_ID, SERIES_ID, [DAILY_ID], [item])

    class ChangedReader(_Reader):
        def read_values(self, request: MeterPublicReadRequest) -> MeterPublicReadResponse:
            return MeterPublicReadResponse(
                MeterPublicApiDescription("other-series", 9), (), self.list_catalog()
            )

    changed = WorkLogService(
        _Common(),
        repository,
        meter_reader_factory=lambda _timezone: ChangedReader(),
        meter_settings_repository=repository,
    )
    preview = changed.preview_meter_import(journal.journal_id)
    assert preview[0].value is None
    assert preview[0].error and "系統が変更" in preview[0].error


def test_meter_snapshots_save_replace_and_remove_with_journal_versions(
    meter_service, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    connection, repository, service = meter_service
    monkeypatch.setattr(
        "work_log_mini.core.service.utc_now", lambda: datetime(2026, 4, 2, tzinfo=UTC)
    )
    journal = service.create_journal(CLIENT_ID, date(2026, 4, 1), "staff")
    item = _item(DAILY_ID, "definition", "daily_usage", 0)
    service.save_client_meter_settings(CLIENT_ID, SERIES_ID, [DAILY_ID], [item])

    staged = service.merge_meter_import(journal.journal_id, [], [_import_candidate(item, "0")])
    assert connection.execute("SELECT COUNT(*) FROM journal_meter_items").fetchone() == (0,)
    saved = service.save_journal(journal.journal_id, [], "staff", staged)
    assert saved.revision == 2
    assert connection.execute(
        "SELECT reason FROM journal_revisions WHERE revision = 2"
    ).fetchone() == ("meter_imported",)
    stored = service.get_journal_meter_items(journal.journal_id)
    assert len(stored) == 1
    snapshot_id = stored[0].journal_meter_item_id
    assert '"value":"0"' in stored[0].value_json
    validate_database(tmp_path / "work_log.db")

    connection.execute(
        "INSERT INTO journal_meter_item_reviews VALUES (?, 1, 'kept', '差分あり', NULL, "
        "'staff', '担当', '2026-04-02 00:00:00')",
        (snapshot_id,),
    )
    monkeypatch.setattr(
        "work_log_mini.core.service.utc_now", lambda: datetime(2026, 4, 2, 0, 1, tzinfo=UTC)
    )
    reimported = service.merge_meter_import(
        journal.journal_id, stored, [_import_candidate(item, "0")]
    )
    assert reimported[0].journal_meter_item_id == snapshot_id
    assert service.save_journal(journal.journal_id, [], "staff", reimported).revision == 2
    with_info = _import_candidate(item, "0")
    assert with_info.value is not None
    with_info = replace(
        with_info,
        value=replace(
            with_info.value,
            information=(MeterPublicInformation(MeterPublicInformationCode.CARRYOVER, 1),),
        ),
    )
    assert "繰越" in service.format_meter_preview(with_info)
    informed = service.merge_meter_import(journal.journal_id, reimported, [with_info])
    assert informed[0].value_json == reimported[0].value_json
    assert informed[0].comparison_hash == reimported[0].comparison_hash
    assert service.save_journal(journal.journal_id, [], "staff", informed).revision == 2
    changed = service.merge_meter_import(
        journal.journal_id, reimported, [_import_candidate(item, "1.25")]
    )
    assert service.save_journal(journal.journal_id, [], "staff", changed).revision == 3
    assert connection.execute(
        "SELECT COUNT(*) FROM journal_meter_item_reviews WHERE journal_meter_item_id = ?",
        (snapshot_id,),
    ).fetchone() == (1,)
    assert service.save_journal(journal.journal_id, [], "staff", []).revision == 4
    assert repository.list_journal_meter_items(journal.journal_id) == []


def test_meter_and_weather_save_prioritizes_meter_revision_reason(meter_service) -> None:
    connection, _repository, service = meter_service
    journal = service.create_journal(CLIENT_ID, date(2026, 4, 1), "staff")
    item = _item(DAILY_ID, "definition", "daily_usage", 0)
    service.save_client_meter_settings(CLIENT_ID, SERIES_ID, [DAILY_ID], [item])
    meter_items = service.merge_meter_import(journal.journal_id, [], [_import_candidate(item, "0")])

    saved = service.save_journal(
        journal.journal_id,
        [],
        "staff",
        meter_items,
        weather_inputs={WeatherField.WEATHER_DAY: "晴"},
    )
    assert saved.revision == journal.revision + 1
    assert connection.execute(
        "SELECT reason FROM journal_revisions WHERE journal_id = ? AND revision = ?",
        (journal.journal_id, saved.revision),
    ).fetchone() == ("meter_imported",)
    unchanged = service.save_journal(
        journal.journal_id,
        [],
        "staff",
        meter_items,
        weather_inputs={WeatherField.WEATHER_DAY: "晴"},
    )
    assert unchanged.revision == saved.revision
    changed = service.save_journal(
        journal.journal_id,
        [],
        "staff",
        meter_items,
        weather_inputs={WeatherField.WEATHER_DAY: "雨"},
    )
    assert changed.revision == saved.revision + 1
    assert connection.execute(
        "SELECT reason FROM journal_revisions WHERE journal_id = ? AND revision = ?",
        (journal.journal_id, changed.revision),
    ).fetchone() == ("weather_updated",)


def test_meter_recompare_keep_and_update_preserve_revision_rules(
    meter_service, monkeypatch: pytest.MonkeyPatch
) -> None:
    connection, repository, _service = meter_service
    monkeypatch.setattr(
        "work_log_mini.core.service.utc_now", lambda: datetime(2026, 4, 2, tzinfo=UTC)
    )
    journal = WorkLogService(_Common(), repository).create_journal(
        CLIENT_ID, date(2026, 4, 1), "staff"
    )
    item = _item(DAILY_ID, "definition", "daily_usage", 0)
    service = WorkLogService(
        _Common(),
        repository,
        meter_reader_factory=lambda _zone: _Reader(),
        meter_settings_repository=repository,
    )
    service.save_client_meter_settings(CLIENT_ID, SERIES_ID, [DAILY_ID], [item])
    stored = service.merge_meter_import(journal.journal_id, [], [_import_candidate(item, "0")])
    journal = service.save_journal(journal.journal_id, [], "staff", stored)
    latest_value = Decimal("1.25")

    class ComparisonReader(_Reader):
        def read_values(self, request: MeterPublicReadRequest) -> MeterPublicReadResponse:
            values = tuple(
                MeterPublicValue(
                    requested.target_type,
                    requested.target_id,
                    requested.value_kind,
                    MeterPublicValueStatus.CONFIRMED,
                    latest_value,
                    "kWh",
                    2,
                    request.business_date,
                    date(2026, 4, 2),
                    used_measurement_definition_ids=(requested.target_id,),
                )
                for requested in request.items
            )
            return MeterPublicReadResponse(self.describe(), values, self.list_catalog())

    service = WorkLogService(
        _Common(),
        repository,
        meter_reader_factory=lambda _zone: ComparisonReader(),
        meter_settings_repository=repository,
    )
    before = connection.execute(
        "SELECT revision, content_hash, updated_at FROM journals WHERE journal_id = ?",
        (journal.journal_id,),
    ).fetchone()
    changes = connection.total_changes
    comparison = service.recompare_journal_meter_items(journal.journal_id)[0]
    assert connection.total_changes == changes
    assert comparison.state is JournalMeterComparisonState.CHANGED
    assert comparison.latest_value_json and '"value":"1.25"' in comparison.latest_value_json
    assert comparison.can_update
    plan = service.prepare_journal_meter_comparison(journal.journal_id)
    with ThreadPoolExecutor(max_workers=1) as executor:
        results = executor.submit(service.fetch_journal_meter_comparison, plan).result()
    assert connection.total_changes == changes
    assert service.complete_journal_meter_comparison(plan, results) == (comparison,)
    with pytest.raises(WorkLogError, match="比較結果が要求と一致"):
        service.complete_journal_meter_comparison(plan, ())

    service.keep_journal_meter_item(journal.journal_id, comparison, "staff")
    assert (
        connection.execute(
            "SELECT revision, content_hash, updated_at FROM journals WHERE journal_id = ?",
            (journal.journal_id,),
        ).fetchone()
        == before
    )
    confirmed = service.recompare_journal_meter_items(journal.journal_id)[0]
    assert confirmed.confirmed

    latest_value = Decimal("2")
    changed_again = service.recompare_journal_meter_items(journal.journal_id)[0]
    assert changed_again.state is JournalMeterComparisonState.CHANGED
    assert not changed_again.confirmed
    latest_value = Decimal("1.25")
    confirmed = service.recompare_journal_meter_items(journal.journal_id)[0]
    assert confirmed.confirmed

    latest, review = service.stage_latest_meter_item(journal.journal_id, confirmed)
    updated = service.save_journal(journal.journal_id, [], "staff", [latest], [review])
    assert updated.revision == journal.revision + 1
    assert '"value":"1.25"' in service.get_journal_meter_items(journal.journal_id)[0].value_json
    assert connection.execute(
        "SELECT selection, comparison_state, reviewed_latest_hash "
        "FROM journal_meter_item_reviews ORDER BY review_number"
    ).fetchall() == [
        ("kept", JournalMeterComparisonState.CHANGED.value, comparison.latest_comparison_hash),
        ("updated", JournalMeterComparisonState.CHANGED.value, review.reviewed_latest_hash),
    ]

    latest_value = Decimal("2")

    class DisabledDefinitionReader(ComparisonReader):
        def list_catalog(self) -> MeterPublicCatalog:
            catalog = super().list_catalog()
            return replace(
                catalog,
                definitions=tuple(
                    replace(definition, is_active=False)
                    if definition.measurement_definition_id == DAILY_ID
                    else definition
                    for definition in catalog.definitions
                ),
            )

    disabled_service = WorkLogService(
        _Common(),
        repository,
        meter_reader_factory=lambda _zone: DisabledDefinitionReader(),
        meter_settings_repository=repository,
    )
    disabled = disabled_service.recompare_journal_meter_items(journal.journal_id)[0]
    assert disabled.state is JournalMeterComparisonState.SOURCE_MISSING
    assert disabled.latest_item is not None
    assert disabled.can_update
    latest, disabled_review = disabled_service.stage_latest_meter_item(journal.journal_id, disabled)
    disabled_service.save_journal(journal.journal_id, [], "staff", [latest], [disabled_review])
    assert (
        '"value":"2"' in disabled_service.get_journal_meter_items(journal.journal_id)[0].value_json
    )


def test_meter_recompare_reports_other_series_and_revoked_permission(
    meter_service, monkeypatch: pytest.MonkeyPatch
) -> None:
    connection, repository, _service = meter_service
    monkeypatch.setattr(
        "work_log_mini.core.service.utc_now", lambda: datetime(2026, 4, 2, tzinfo=UTC)
    )
    service = WorkLogService(
        _Common(),
        repository,
        meter_reader_factory=lambda _zone: _Reader(),
        meter_settings_repository=repository,
    )
    journal = service.create_journal(CLIENT_ID, date(2026, 4, 1), "staff")
    item = _item(DAILY_ID, "definition", "daily_usage", 0)
    service.save_client_meter_settings(CLIENT_ID, SERIES_ID, [DAILY_ID], [item])
    staged = service.merge_meter_import(journal.journal_id, [], [_import_candidate(item, "0")])
    service.save_journal(journal.journal_id, [], "staff", staged)
    connection.execute(
        "UPDATE journal_meter_items SET source_series_id = 'another-series' "
        "WHERE journal_meter_item_id = ?",
        (staged[0].journal_meter_item_id,),
    )

    class Reader(_Reader):
        def read_values(self, request: MeterPublicReadRequest) -> MeterPublicReadResponse:
            pytest.fail("別系統の写しを現在の検針 DB へ問い合わせてはいけません。")

    current = WorkLogService(
        _Common(),
        repository,
        meter_reader_factory=lambda _zone: Reader(),
        meter_settings_repository=repository,
    )
    comparison = current.recompare_journal_meter_items(journal.journal_id)[0]
    assert current.get_revoked_journal_meter_items(journal.journal_id) == (comparison.item,)
    assert comparison.state is JournalMeterComparisonState.SOURCE_MISSING
    assert comparison.detail == "別系統"
    assert comparison.latest_comparison_hash is None
    plan = current.prepare_journal_meter_comparison(journal.journal_id)
    changes = connection.total_changes
    with ThreadPoolExecutor(max_workers=1) as executor:
        results = executor.submit(current.fetch_journal_meter_comparison, plan).result()
    assert connection.total_changes == changes
    assert current.complete_journal_meter_comparison(plan, results) == (comparison,)
    current.keep_journal_meter_item(journal.journal_id, comparison, "staff")
    with pytest.raises(WorkLogError, match="確認内容が変更"):
        current.complete_journal_meter_comparison(plan, results)
    assert current.recompare_journal_meter_items(journal.journal_id)[0].confirmed

    connection.execute(
        "UPDATE journal_meter_items SET source_series_id = ? WHERE journal_meter_item_id = ?",
        (SERIES_ID, staged[0].journal_meter_item_id),
    )
    unavailable = WorkLogService(_Common(), repository, meter_settings_repository=repository)
    plan = unavailable.prepare_journal_meter_comparison(journal.journal_id)
    results = unavailable.fetch_journal_meter_comparison(plan)
    current.delete_client_meter_permission(CLIENT_ID, SERIES_ID, DAILY_ID)
    with pytest.raises(WorkLogError, match="変更されています"):
        unavailable.complete_journal_meter_comparison(plan, results)
    assert unavailable.get_revoked_journal_meter_items(journal.journal_id) == tuple(staged)
    assert unavailable.recompare_journal_meter_items(journal.journal_id)[0].state is (
        JournalMeterComparisonState.RETRIEVAL_FAILED
    )
    readonly = WorkLogService(
        _Common(active=False), repository, meter_settings_repository=repository
    )
    changes = connection.total_changes
    assert readonly.get_revoked_journal_meter_items(journal.journal_id) == tuple(staged)
    assert connection.total_changes == changes
    latest_value = Decimal("2")

    class RevokedPermissionReader(Reader):
        def read_values(self, request: MeterPublicReadRequest) -> MeterPublicReadResponse:
            values = tuple(
                MeterPublicValue(
                    requested.target_type,
                    requested.target_id,
                    requested.value_kind,
                    MeterPublicValueStatus.CONFIRMED,
                    latest_value,
                    "kWh",
                    2,
                    request.business_date,
                    date(2026, 4, 2),
                    used_measurement_definition_ids=(requested.target_id,),
                )
                for requested in request.items
            )
            return MeterPublicReadResponse(self.describe(), values, self.list_catalog())

    revoked = WorkLogService(
        _Common(),
        repository,
        meter_reader_factory=lambda _zone: RevokedPermissionReader(),
        meter_settings_repository=repository,
    ).recompare_journal_meter_items(journal.journal_id)[0]
    assert revoked.state is JournalMeterComparisonState.CHANGED
    assert revoked.permission_revoked
    assert not revoked.can_update


def test_meter_recompare_returns_failure_state_for_unavailable_reader(meter_service) -> None:
    _connection, repository, _service = meter_service
    service = WorkLogService(
        _Common(),
        repository,
        meter_reader_factory=lambda _zone: _Reader(),
        meter_settings_repository=repository,
    )
    journal = service.create_journal(CLIENT_ID, date(2026, 4, 1), "staff")
    item = _item(DAILY_ID, "definition", "daily_usage", 0)
    service.save_client_meter_settings(CLIENT_ID, SERIES_ID, [DAILY_ID], [item])
    saved = service.merge_meter_import(journal.journal_id, [], [_import_candidate(item, "0")])
    service.save_journal(journal.journal_id, [], "staff", saved)

    class FailedReader(_Reader):
        def describe(self) -> MeterPublicApiDescription:
            raise MeterPublicApiError(
                MeterPublicApiErrorCode.DATABASE_NOT_FOUND, "検針 DB がありません。"
            )

    failed = WorkLogService(
        _Common(),
        repository,
        meter_reader_factory=lambda _zone: FailedReader(),
        meter_settings_repository=repository,
    ).recompare_journal_meter_items(journal.journal_id)[0]
    assert failed.state is JournalMeterComparisonState.RETRIEVAL_FAILED
    assert failed.error and "検針 DB がありません" in failed.error


def test_meter_recompare_keeps_formula_with_disabled_definition_but_marks_no_active_version(
    meter_service, monkeypatch: pytest.MonkeyPatch
) -> None:
    _connection, repository, _service = meter_service
    monkeypatch.setattr(
        "work_log_mini.core.service.utc_now", lambda: datetime(2026, 4, 2, tzinfo=UTC)
    )
    service = WorkLogService(
        _Common(),
        repository,
        meter_reader_factory=lambda _zone: _Reader(),
        meter_settings_repository=repository,
    )
    journal = service.create_journal(CLIENT_ID, date(2026, 4, 1), "staff")
    item = _item(FORMULA_ID, "formula", "period_total", 0)
    service.save_client_meter_settings(CLIENT_ID, SERIES_ID, [DAILY_ID, WEEKLY_ID, RAW_ID], [item])
    formula_version = MeterPublicUsedFormulaVersion(
        FORMULA_ID, date(2026, 1, 1), (DAILY_ID, WEEKLY_ID, RAW_ID)
    )

    def formula_value(*, active: bool) -> MeterPublicValue:
        return MeterPublicValue(
            MeterPublicTargetType.FORMULA,
            FORMULA_ID,
            MeterPublicValueKind.PERIOD_TOTAL,
            (MeterPublicValueStatus.CONFIRMED if active else MeterPublicValueStatus.UNAVAILABLE),
            Decimal("10") if active else None,
            "kWh",
            2,
            date(2026, 4, 1),
            date(2026, 4, 2),
            missing_reasons=(
                ()
                if active
                else (MeterPublicMissingReason(MeterPublicMissingReasonCode.UNMEASURED, 1),)
            ),
            information=(
                (MeterPublicInformation(MeterPublicInformationCode.DISABLED_DEFINITION, 1),)
                if active
                else ()
            ),
            used_measurement_definition_ids=((DAILY_ID, WEEKLY_ID, RAW_ID) if active else ()),
            used_formula_versions=(formula_version,) if active else (),
        )

    initial = MeterImportPreviewItem(
        item,
        MeterPublicApiDescription(SERIES_ID, 9),
        "operational",
        formula_value(active=True),
        None,
    )
    staged = service.merge_meter_import(journal.journal_id, [], [initial])
    service.save_journal(journal.journal_id, [], "staff", staged)
    assert service.get_revoked_journal_meter_items(journal.journal_id) == ()
    service.delete_client_meter_permission(CLIENT_ID, SERIES_ID, RAW_ID)
    assert service.get_revoked_journal_meter_items(journal.journal_id) == tuple(staged)
    service.save_client_meter_settings(CLIENT_ID, SERIES_ID, [DAILY_ID, WEEKLY_ID, RAW_ID], [item])

    class FormulaReader(_Reader):
        active = True

        def list_catalog(self) -> MeterPublicCatalog:
            catalog = super().list_catalog()
            if self.active:
                return catalog
            return replace(
                catalog,
                formulas=(
                    replace(
                        catalog.formulas[0],
                        versions=(replace(catalog.formulas[0].versions[0], is_active=False),),
                    ),
                ),
            )

        def read_values(self, request: MeterPublicReadRequest) -> MeterPublicReadResponse:
            value = formula_value(active=self.active)
            return MeterPublicReadResponse(self.describe(), (value,), self.list_catalog())

    reader = FormulaReader()
    comparing = WorkLogService(
        _Common(),
        repository,
        meter_reader_factory=lambda _zone: reader,
        meter_settings_repository=repository,
    )
    same = comparing.recompare_journal_meter_items(journal.journal_id)[0]
    assert same.state is JournalMeterComparisonState.MATCH
    assert same.detail and "無効化された測定定義" in same.detail

    reader.active = False
    unavailable = comparing.recompare_journal_meter_items(journal.journal_id)[0]
    assert unavailable.state is JournalMeterComparisonState.SOURCE_MISSING
    assert unavailable.latest_comparison_hash is None
    assert unavailable.latest_item is None
    assert not unavailable.can_update
    comparing.keep_journal_meter_item(journal.journal_id, unavailable, "staff")
    assert comparing.recompare_journal_meter_items(journal.journal_id)[0].confirmed
    reader.active = True
    restored = comparing.recompare_journal_meter_items(journal.journal_id)[0]
    assert restored.state is JournalMeterComparisonState.MATCH
    assert not restored.confirmed


def test_meter_and_field_changes_share_revision_reason_and_hidden_items_affect_hash(
    meter_service, monkeypatch: pytest.MonkeyPatch
) -> None:
    connection, _, service = meter_service
    monkeypatch.setattr(
        "work_log_mini.core.service.utc_now", lambda: datetime(2026, 4, 2, tzinfo=UTC)
    )
    service.replace_template_fields(CLIENT_ID, [TemplateFieldRecord("field", "欄", "text", 0)])
    journal = service.create_journal(CLIENT_ID, date(2026, 4, 1), "staff")
    item = _item(WEEKLY_ID, "definition", "daily_usage", 0, only_reading_days=True)
    service.save_client_meter_settings(CLIENT_ID, SERIES_ID, [WEEKLY_ID], [item])
    candidate = _import_candidate(item, "0")
    assert candidate.value is not None
    hidden = replace(
        candidate,
        value=replace(candidate.value, status=MeterPublicValueStatus.NOT_READING_DAY, value=None),
    )
    staged = service.merge_meter_import(journal.journal_id, [], [hidden])
    saved = service.save_journal(
        journal.journal_id, [JournalFieldInput("field", "同時変更", None)], "staff", staged
    )
    assert saved.revision == 2 and saved.content_hash != journal.content_hash
    assert connection.execute(
        "SELECT reason FROM journal_revisions WHERE revision = 2"
    ).fetchone() == ("meter_imported",)
    changed = service.save_journal(
        journal.journal_id, [JournalFieldInput("field", "欄のみ", None)], "staff", staged
    )
    assert changed.revision == 3
    assert connection.execute(
        "SELECT reason FROM journal_revisions WHERE revision = 3"
    ).fetchone() == ("journal_saved",)
    removed = service.save_journal(
        journal.journal_id, [JournalFieldInput("field", "欄のみ", None)], "staff", []
    )
    assert removed.revision == 4 and removed.content_hash != changed.content_hash


def test_meter_snapshot_preserves_power_factor_display_value() -> None:
    value = MeterPublicValue(
        MeterPublicTargetType.DEFINITION,
        RAW_ID,
        MeterPublicValueKind.DAY_READINGS,
        MeterPublicValueStatus.CONFIRMED,
        None,
        "%",
        2,
        date(2026, 4, 1),
        date(2026, 4, 2),
        day_readings=(
            MeterPublicReading(
                "08:00",
                datetime(2026, 4, 1, tzinfo=UTC),
                MeterPublicReadingStatus.MEASURED,
                "95.5%（遅れ）",
            ),
        ),
        used_measurement_definition_ids=(RAW_ID,),
    )
    serialized, _comparison_hash, _sources = serialize_meter_value(value)
    content = json.loads(serialized)
    validate_meter_value(content, "day_readings")
    assert content["day_readings"][0]["display_value"] == "95.5%（遅れ）"
    assert content["day_readings"][0]["decimal_value"] is None


def test_meter_display_preserves_missing_readings_and_local_times() -> None:
    value = MeterPublicValue(
        MeterPublicTargetType.DEFINITION,
        DAILY_ID,
        MeterPublicValueKind.DAY_READINGS,
        MeterPublicValueStatus.REFERENCE_WITH_MISSING,
        None,
        "kWh",
        2,
        date(2026, 4, 1),
        date(2026, 4, 2),
        missing_reasons=(MeterPublicMissingReason(MeterPublicMissingReasonCode.UNMEASURED, 1),),
        warnings=(MeterPublicWarning(MeterPublicWarningCode.NEGATIVE, 1),),
        day_readings=(
            MeterPublicReading(
                "午前",
                datetime(2026, 3, 31, 23, tzinfo=UTC),
                MeterPublicReadingStatus.REPLACED,
                Decimal("10.50"),
                replacement_role=MeterPublicReplacementRole.OLD_METER_FINAL,
            ),
            MeterPublicReading(
                "午後",
                datetime(2026, 4, 1, 4, tzinfo=UTC),
                MeterPublicReadingStatus.AUTO_CLOSED,
                None,
            ),
        ),
        used_measurement_definition_ids=(DAILY_ID,),
    )
    serialized, _, _ = serialize_meter_value(value)
    shown = format_meter_value(serialized, "day_readings", ZoneInfo("Asia/Tokyo"))
    assert "2026-04-01 08:00:00" in shown
    assert "旧メーター最終値" in shown and "10.50 kWh" in shown
    assert "自動締切・未検針" in shown and "負の値" in shown
    search = format_meter_value(serialized, "day_readings", ZoneInfo("Asia/Tokyo"), for_search=True)
    assert "未検針" in search and "負の値" not in search
    assert "2026-04-01 08:00:00" not in search


def test_extreme_display_shows_occurrence_and_excluded_days() -> None:
    value = MeterPublicValue(
        MeterPublicTargetType.DEFINITION,
        DAILY_ID,
        MeterPublicValueKind.PERIOD_MAX,
        MeterPublicValueStatus.REFERENCE_WITH_MISSING,
        Decimal("15.25"),
        "kWh",
        2,
        date(2026, 4, 1),
        date(2026, 4, 2),
        missing_reasons=(MeterPublicMissingReason(MeterPublicMissingReasonCode.UNMEASURED, 1),),
        occurrence_date=date(2026, 4, 1),
        occurrence_at=datetime(2026, 3, 31, 23, tzinfo=UTC),
        excluded_day_count=1,
        used_measurement_definition_ids=(DAILY_ID,),
    )
    serialized, _, _ = serialize_meter_value(value)
    shown = format_meter_value(serialized, "period_max", ZoneInfo("Asia/Tokyo"))
    assert "15.25 kWh" in shown
    assert "発生: 2026-04-01 08:00:00" in shown
    assert "除外: 1 日" in shown and "未検針" in shown


@pytest.mark.parametrize(
    ("field", "invalid_value"),
    [
        ("occurrence_date", 20260401),
        ("occurrence_date", "2026-2-01"),
        ("occurrence_date", "2026-02-30"),
        ("occurrence_at", "2026-04-01T08:00:00"),
    ],
)
def test_meter_snapshot_rejects_invalid_occurrence_date_and_time(
    field: str, invalid_value: object
) -> None:
    content: dict[str, object] = {
        "status": MeterPublicValueStatus.CONFIRMED.value,
        "value": None,
        "unit": "kWh",
        "decimal_places": 2,
        "missing_reasons": [],
        "warnings": [],
        "occurrence_date": None,
        "occurrence_at": None,
        "excluded_day_count": 0,
        "day_readings": [
            {
                "reading_session": "08:00",
                "scheduled_at": "2026-04-01 08:00:00",
                "status": MeterPublicReadingStatus.MEASURED.value,
                "decimal_value": "1.0",
                "display_value": None,
                "replacement_role": None,
            }
        ],
    }
    content[field] = invalid_value

    with pytest.raises(ValueError, match="日付・日時が不正"):
        validate_meter_value(content, MeterPublicValueKind.DAY_READINGS.value)


def test_meter_serialization_rejects_non_finite_values_and_naive_datetimes() -> None:
    non_finite = MeterPublicValue(
        MeterPublicTargetType.DEFINITION,
        DAILY_ID,
        MeterPublicValueKind.PERIOD_TOTAL,
        MeterPublicValueStatus.CONFIRMED,
        Decimal("NaN"),
        "kWh",
        2,
        date(2026, 4, 1),
        date(2026, 4, 2),
    )
    with pytest.raises(ValueError, match="有限の数値"):
        serialize_meter_value(non_finite)

    naive_occurrence = MeterPublicValue(
        MeterPublicTargetType.DEFINITION,
        DAILY_ID,
        MeterPublicValueKind.PERIOD_MAX,
        MeterPublicValueStatus.CONFIRMED,
        Decimal("1.0"),
        "kWh",
        2,
        date(2026, 4, 1),
        date(2026, 4, 2),
        occurrence_date=date(2026, 4, 1),
        occurrence_at=datetime(2026, 4, 1, 8),
    )
    with pytest.raises(ValueError, match="タイムゾーンがありません"):
        serialize_meter_value(naive_occurrence)


def test_meter_snapshot_save_rechecks_permissions(
    meter_service, monkeypatch: pytest.MonkeyPatch
) -> None:
    connection, _repository, service = meter_service
    monkeypatch.setattr(
        "work_log_mini.core.service.utc_now", lambda: datetime(2026, 4, 2, tzinfo=UTC)
    )
    journal = service.create_journal(CLIENT_ID, date(2026, 4, 1), "staff")
    item = _item(DAILY_ID, "definition", "daily_usage", 0)
    service.save_client_meter_settings(CLIENT_ID, SERIES_ID, [DAILY_ID], [item])
    staged = service.merge_meter_import(journal.journal_id, [], [_import_candidate(item, "1")])
    service.delete_client_meter_permission(CLIENT_ID, SERIES_ID, DAILY_ID)
    with pytest.raises(WorkLogError, match="提出許可"):
        service.save_journal(journal.journal_id, [], "staff", staged)
    assert connection.execute("SELECT COUNT(*) FROM journal_meter_items").fetchone() == (0,)
    assert connection.execute("SELECT revision FROM journals").fetchone() == (1,)


def test_meter_import_ui_stages_saves_hides_and_removes_items(
    meter_service, monkeypatch: pytest.MonkeyPatch, qapp
) -> None:
    connection, repository, _service = meter_service
    monkeypatch.setattr(
        "work_log_mini.core.service.utc_now", lambda: datetime(2026, 4, 2, tzinfo=UTC)
    )
    monkeypatch.setattr(QMessageBox, "warning", lambda *_args: pytest.fail("警告ダイアログ"))
    monkeypatch.setattr(QMessageBox, "critical", lambda *_args: pytest.fail("エラーダイアログ"))

    class PreviewReader(_Reader):
        def read_values(self, request: MeterPublicReadRequest) -> MeterPublicReadResponse:
            values = tuple(
                MeterPublicValue(
                    item.target_type,
                    item.target_id,
                    item.value_kind,
                    MeterPublicValueStatus.NOT_READING_DAY
                    if item.show_only_on_reading_days
                    else MeterPublicValueStatus.CONFIRMED,
                    None if item.show_only_on_reading_days else Decimal("0"),
                    "kWh",
                    2,
                    date(2026, 4, 1),
                    date(2026, 4, 2),
                    used_measurement_definition_ids=(item.target_id,),
                )
                for item in request.items
            )
            return MeterPublicReadResponse(self.describe(), values, self.list_catalog())

    service = WorkLogService(
        _Common(),
        repository,
        meter_reader_factory=lambda _zone: PreviewReader(),
        meter_settings_repository=repository,
    )
    journal = service.create_journal(CLIENT_ID, date(2026, 4, 1), "staff")
    items = [
        _item(DAILY_ID, "definition", "daily_usage", 0),
        _item(WEEKLY_ID, "definition", "daily_usage", 1, only_reading_days=True),
    ]
    service.save_client_meter_settings(CLIENT_ID, SERIES_ID, [DAILY_ID, WEEKLY_ID], items)
    page = WorkLogPage(service)
    dialog = JournalEditorDialog(
        service,
        journal,
        client_name="建物",
        client_is_active=True,
        staff=service.list_staff(),
        selected_staff_id="staff",
        parent=page,
    )
    dialog.show()
    qapp.processEvents()
    assert dialog.meter_import_button.isEnabled()

    monkeypatch.setattr(
        "work_log_mini.ui.journal_editor_dialog._MeterImportDialog.exec",
        lambda _self: QDialog.DialogCode.Rejected,
    )
    dialog._import_meter()
    assert not dialog.has_unsaved_changes()

    def accept(dialog):
        assert dialog.items.count() == 2
        assert "検針日以外" in dialog.items.item(1).text()
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr("work_log_mini.ui.journal_editor_dialog._MeterImportDialog.exec", accept)
    dialog._import_meter()
    assert dialog.has_unsaved_changes()
    assert connection.execute("SELECT COUNT(*) FROM journal_meter_items").fetchone() == (0,)
    assert dialog.meter_list.count() == 1
    assert "1 件" in dialog.meter_summary.text()
    dialog.meter_show_hidden.setChecked(True)
    assert dialog.meter_list.count() == 2
    monkeypatch.setattr(QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Discard)
    dialog.reject()
    dialog = JournalEditorDialog(
        service,
        journal,
        client_name="建物",
        client_is_active=True,
        staff=service.list_staff(),
        selected_staff_id="staff",
        parent=page,
    )
    assert not dialog.has_unsaved_changes()
    assert dialog.meter_list.count() == 0
    assert connection.execute("SELECT COUNT(*) FROM journal_meter_items").fetchone() == (0,)
    dialog._import_meter()
    assert dialog.save_changes()
    assert not dialog.has_unsaved_changes()
    assert connection.execute("SELECT COUNT(*) FROM journal_meter_items").fetchone() == (2,)
    saved = service.get_journal(CLIENT_ID, journal.business_date)
    assert saved is not None and saved.revision == 2

    def reject_reader(_timezone):
        raise AssertionError("検索時に検針 DB を参照してはいけません。")

    search_service = WorkLogService(
        _Common(),
        repository,
        meter_reader_factory=reject_reader,
        meter_settings_repository=repository,
    )
    hits = search_service.search_journals(JournalSearchQuery(CLIENT_ID, None, None, "表示 0"))
    assert len(hits) == 1 and hits[0].matches[0].source_type == "meter"
    assert search_service.search_journals(JournalSearchQuery(CLIENT_ID, None, None, "表示 1")) == []

    before = service.get_journal_meter_items(journal.journal_id)
    reordered = [items[1], replace(items[0], label="変更後")]
    service.save_client_meter_settings(CLIENT_ID, SERIES_ID, [DAILY_ID, WEEKLY_ID], reordered)

    def accept_one(dialog):
        dialog.items.item(0).setCheckState(Qt.CheckState.Unchecked)
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(
        "work_log_mini.ui.journal_editor_dialog._MeterImportDialog.exec",
        accept_one,
    )
    dialog._import_meter()
    assert dialog.has_unsaved_changes()
    assert dialog.save_changes()
    after = service.get_journal_meter_items(journal.journal_id)
    assert [item.journal_meter_item_id for item in after] == [
        item.journal_meter_item_id for item in before
    ]
    assert [item.label for item in after] == ["変更後", items[1].label]
    saved = service.get_journal(CLIENT_ID, journal.business_date)
    assert saved is not None and saved.revision == 3

    dialog.meter_list.setCurrentRow(0)
    dialog._remove_meter_item()
    assert dialog.has_unsaved_changes()
    assert dialog.save_changes()
    assert connection.execute("SELECT COUNT(*) FROM journal_meter_items").fetchone() == (1,)
    saved = service.get_journal(CLIENT_ID, journal.business_date)
    assert saved is not None and saved.revision == 4
    dialog.close()
    page.close()


def test_weather_search_excludes_unsaved_editor_input(meter_service, qtbot) -> None:
    _connection, _repository, service = meter_service
    journal = service.create_journal(CLIENT_ID, date(2026, 4, 1), "staff")
    dialog = JournalEditorDialog(
        service,
        journal,
        client_name="建物",
        client_is_active=True,
        staff=service.list_staff(),
        selected_staff_id="staff",
    )
    qtbot.addWidget(dialog)
    query = JournalSearchQuery(CLIENT_ID, None, None, "晴")

    dialog.weather_edits[WeatherField.WEATHER_DAY].setText("晴")
    assert service.search_journals(query) == []
    assert dialog.save_changes()
    assert [hit.journal_id for hit in service.search_journals(query)] == [journal.journal_id]

    dialog.weather_edits[WeatherField.WEATHER_DAY].setText("雨")
    assert service.search_journals(query)
    assert service.search_journals(JournalSearchQuery(CLIENT_ID, None, None, "雨")) == []
    assert dialog.save_changes()


def test_meter_diff_note_can_stage_latest_value_from_journal_page(
    meter_service, monkeypatch: pytest.MonkeyPatch, qapp
) -> None:
    _connection, repository, _service = meter_service
    monkeypatch.setattr(
        "work_log_mini.core.service.utc_now", lambda: datetime(2026, 4, 2, tzinfo=UTC)
    )
    latest_value = Decimal("0")

    class ComparisonReader(_Reader):
        def read_values(self, request: MeterPublicReadRequest) -> MeterPublicReadResponse:
            values = tuple(
                MeterPublicValue(
                    requested.target_type,
                    requested.target_id,
                    requested.value_kind,
                    MeterPublicValueStatus.CONFIRMED,
                    latest_value,
                    "kWh",
                    2,
                    request.business_date,
                    date(2026, 4, 2),
                    used_measurement_definition_ids=(requested.target_id,),
                )
                for requested in request.items
            )
            return MeterPublicReadResponse(self.describe(), values, self.list_catalog())

    service = WorkLogService(
        _Common(),
        repository,
        meter_reader_factory=lambda _zone: ComparisonReader(),
        meter_settings_repository=repository,
    )
    journal = service.create_journal(CLIENT_ID, date(2026, 4, 1), "staff")
    item = _item(
        WEEKLY_ID,
        "definition",
        "daily_usage",
        0,
        only_reading_days=True,
    )
    service.save_client_meter_settings(CLIENT_ID, SERIES_ID, [WEEKLY_ID], [item])
    candidate = _import_candidate(item, "0")
    assert candidate.value is not None
    hidden = replace(
        candidate,
        value=replace(
            candidate.value,
            status=MeterPublicValueStatus.NOT_READING_DAY,
            value=None,
        ),
    )
    initial = service.merge_meter_import(journal.journal_id, [], [hidden])
    service.save_journal(journal.journal_id, [], "staff", initial)

    latest_value = Decimal("3.5")
    recompare = service.recompare_journal_meter_items
    recompare_calls: list[str] = []

    def counted_recompare(journal_id: str):
        recompare_calls.append(journal_id)
        return recompare(journal_id)

    monkeypatch.setattr(service, "recompare_journal_meter_items", counted_recompare)
    page = WorkLogPage(service)
    dialog = JournalEditorDialog(
        service,
        journal,
        client_name="建物",
        client_is_active=True,
        staff=service.list_staff(),
        selected_staff_id="staff",
        parent=page,
    )
    dialog.show()
    qapp.processEvents()
    assert recompare_calls == [journal.journal_id]
    assert dialog.tabs.tabText(2) == "検針データ (1) !"
    assert not dialog.meter_attention_label.isHidden()
    dialog.tabs.setCurrentIndex(0)
    dialog.open_meter_tab_button.click()
    assert dialog.tabs.currentIndex() == 2
    dialog.hide()
    dialog.show()
    qapp.processEvents()
    assert recompare_calls == [journal.journal_id]
    assert dialog.meter_list.count() == 1
    assert "差分あり" in dialog.meter_list.item(0).text()
    assert '"value":"3.5"' not in dialog.meter_list.item(0).text()
    assert "3.5 kWh" in dialog.meter_list.item(0).text()

    dialog.close()
    latest_value = Decimal("4.25")
    dialog = JournalEditorDialog(
        service,
        journal,
        client_name="建物",
        client_is_active=True,
        staff=service.list_staff(),
        selected_staff_id="staff",
        parent=page,
    )
    dialog.show()
    qapp.processEvents()
    assert recompare_calls == [journal.journal_id, journal.journal_id]
    assert "4.25 kWh" in dialog.meter_list.item(0).text()
    latest_value = Decimal("3.5")
    dialog.meter_recompare_button.click()
    qapp.processEvents()
    assert recompare_calls == [journal.journal_id] * 3
    assert "3.5 kWh" in dialog.meter_list.item(0).text()

    dialog.meter_list.setCurrentRow(0)
    assert dialog.meter_update_button.isEnabled()
    dialog.meter_update_button.click()
    assert dialog.has_unsaved_changes()
    assert dialog.tabs.tabText(2).startswith("検針データ (1)")
    assert "●" in dialog.tabs.tabText(2)
    assert dialog.save_changes()
    updated_item = service.get_journal_meter_items(journal.journal_id)[0]
    assert '"value":"3.5"' in updated_item.value_json
    assert (
        repository.get_latest_journal_meter_item_review(
            updated_item.journal_meter_item_id
        ).selection
        == "updated"
    )
    latest_value = Decimal("4")
    dialog.meter_recompare_button.click()
    qapp.processEvents()
    dialog.meter_list.setCurrentRow(0)
    assert dialog.meter_keep_button.isEnabled()
    dialog.staff_combo.setCurrentIndex(-1)
    assert not dialog.staff_reason_label.isHidden()
    assert not dialog.meter_keep_button.isEnabled()
    dialog.staff_combo.setCurrentIndex(dialog.staff_combo.findData("staff"))
    assert dialog.meter_keep_button.isEnabled()
    dialog.meter_keep_button.click()
    kept_item = service.get_journal_meter_items(journal.journal_id)[0]
    assert (
        repository.get_latest_journal_meter_item_review(kept_item.journal_meter_item_id).selection
        == "kept"
    )
    assert "!" not in dialog.tabs.tabText(2)
    dialog.close()
    page.close()


def test_meter_import_preview_disables_unavailable_items(meter_service, qapp) -> None:
    _connection, _repository, service = meter_service
    valid = _import_candidate(_item(DAILY_ID, "definition", "daily_usage", 0), "0")
    invalid = MeterImportPreviewItem(
        _item(WEEKLY_ID, "definition", "daily_usage", 1),
        None,
        None,
        None,
        "未許可の測定定義",
    )
    page = WorkLogPage(service)
    dialog = _MeterImportDialog(service, (valid, invalid), page)
    assert "未許可" in dialog.items.item(1).text()
    assert not dialog.items.item(1).flags() & Qt.ItemFlag.ItemIsEnabled
    assert dialog.selected_items() == (valid,)
    dialog.close()
    page.close()


def test_meter_import_ui_is_read_only_for_inactive_client(
    meter_service, monkeypatch: pytest.MonkeyPatch, qapp
) -> None:
    connection, repository, service = meter_service
    monkeypatch.setattr(
        "work_log_mini.core.service.utc_now", lambda: datetime(2026, 4, 1, tzinfo=UTC)
    )
    service.replace_template_fields(
        CLIENT_ID,
        [TemplateFieldRecord("field", "作業内容", "text", 0)],
    )
    journal = service.create_journal(CLIENT_ID, date(2026, 4, 1), "staff")
    item = _item(DAILY_ID, "definition", "daily_usage", 0)
    service.save_client_meter_settings(CLIENT_ID, SERIES_ID, [DAILY_ID], [item])
    staged = service.merge_meter_import(journal.journal_id, [], [_import_candidate(item, "1")])
    service.save_journal(
        journal.journal_id,
        [JournalFieldInput("field", None, None)],
        "staff",
        staged,
    )
    inactive_service = WorkLogService(
        _Common(active=False), repository, meter_settings_repository=repository
    )
    page = WorkLogPage(inactive_service)
    inactive_journal = inactive_service.get_journal(CLIENT_ID, date(2026, 4, 1))
    assert inactive_journal is not None
    dialog = JournalEditorDialog(
        inactive_service,
        inactive_journal,
        client_name="建物 (無効)",
        client_is_active=False,
        staff=inactive_service.list_staff(),
        selected_staff_id="staff",
        parent=page,
    )
    dialog.show()
    qapp.processEvents()
    assert dialog.meter_list.count() == 1
    assert not dialog.meter_import_button.isEnabled()
    assert not dialog.meter_remove_button.isEnabled()
    assert not dialog.save_button.isEnabled()
    assert dialog._value_edits["field"].isReadOnly()
    dialog._import_meter()
    dialog.meter_list.setCurrentRow(0)
    dialog._remove_meter_item()
    assert not dialog.has_unsaved_changes()
    assert connection.execute("SELECT COUNT(*) FROM journal_meter_items").fetchone() == (1,)
    dialog.close()
    page.close()


@pytest.mark.parametrize("failure_point", ["item", "sources", "review", "revision", "commit"])
def test_meter_snapshot_save_rolls_back_all_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure_point: str
) -> None:
    path = tmp_path / "work_log.db"
    create_database(path)
    with closing(connect(path)) as connection:
        repository = SQLiteJournalRepository(connection)
        service = WorkLogService(
            _Common(),
            repository,
            meter_reader_factory=lambda _zone: _Reader(),
            meter_settings_repository=repository,
        )
        monkeypatch.setattr(
            "work_log_mini.core.service.utc_now", lambda: datetime(2026, 4, 2, tzinfo=UTC)
        )
        journal = service.create_journal(CLIENT_ID, date(2026, 4, 1), "staff")
        item = _item(DAILY_ID, "definition", "daily_usage", 0)
        service.save_client_meter_settings(CLIENT_ID, SERIES_ID, [DAILY_ID], [item])
        staged = service.merge_meter_import(journal.journal_id, [], [_import_candidate(item, "1")])
        review = JournalMeterItemReviewInput(
            staged[0].journal_meter_item_id,
            "updated",
            JournalMeterComparisonState.CHANGED.value,
            staged[0].comparison_hash,
        )
        execute = repository._execute_write
        executemany = repository._executemany_write
        update = repository.update_journal

        def fail_write(query: str, values: tuple[object, ...]):
            result = execute(query, values)
            if failure_point == "item" and query.startswith("INSERT INTO journal_meter_items "):
                raise RuntimeError("写し保存の失敗")
            if failure_point == "review" and query.startswith(
                "INSERT INTO journal_meter_item_reviews "
            ):
                raise RuntimeError("確認記録の保存失敗")
            return result

        def fail_sources(query: str, values: list[tuple[object, ...]]) -> None:
            executemany(query, values)
            if failure_point == "sources" and query.startswith(
                "INSERT INTO journal_meter_item_sources"
            ):
                raise RuntimeError("使用元保存の失敗")

        def fail_revision(**kwargs):
            update(**kwargs)
            if failure_point == "revision":
                raise RuntimeError("版上げの失敗")
            if failure_point == "commit":
                connection.execute("PRAGMA defer_foreign_keys = ON")
                connection.execute(
                    "INSERT INTO journal_revisions VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        "missing",
                        1,
                        "2026-04-02 00:00:00",
                        "staff",
                        "担当",
                        "0" * 64,
                        1,
                        "journal_saved",
                    ),
                )

        monkeypatch.setattr(repository, "_execute_write", fail_write)
        monkeypatch.setattr(repository, "_executemany_write", fail_sources)
        monkeypatch.setattr(repository, "update_journal", fail_revision)
        with pytest.raises((RuntimeError, sqlite3.IntegrityError)):
            service.save_journal(journal.journal_id, [], "staff", staged, [review])
        assert connection.execute("SELECT COUNT(*) FROM journal_meter_items").fetchone() == (0,)
        assert connection.execute("SELECT COUNT(*) FROM journal_meter_item_sources").fetchone() == (
            0,
        )
        assert connection.execute("SELECT COUNT(*) FROM journal_meter_item_reviews").fetchone() == (
            0,
        )
        assert connection.execute("SELECT revision, content_hash FROM journals").fetchone() == (
            1,
            journal.content_hash,
        )
        assert connection.execute("SELECT COUNT(*) FROM journal_revisions").fetchone() == (1,)


class _DialogService:
    def __init__(self, settings: ClientMeterSettings) -> None:
        self.settings = settings
        self.deleted_items: list[str] = []
        self.deleted_permissions: list[tuple[str, str]] = []
        self.saved_settings: tuple[str, list[str], list[ClientMeterItemRecord]] | None = None

    def get_client_meter_settings(self, client_id: str) -> ClientMeterSettings:
        del client_id
        return self.settings

    def save_client_meter_settings(
        self,
        client_id: str,
        source_series_id: str,
        permission_ids: list[str],
        items: list[ClientMeterItemRecord],
    ) -> None:
        del client_id
        self.saved_settings = (source_series_id, permission_ids, items)

    def delete_client_meter_item(self, client_id: str, item_id: str) -> None:
        del client_id
        self.deleted_items.append(item_id)
        self.settings = ClientMeterSettings(
            tuple(self.settings.permissions),
            tuple(item for item in self.settings.items if item.item_id != item_id),
            self.settings.description,
            self.settings.catalog,
            self.settings.source_error,
        )

    def delete_client_meter_permission(
        self, client_id: str, source_series_id: str, measurement_definition_id: str
    ) -> None:
        del client_id
        self.deleted_permissions.append((source_series_id, measurement_definition_id))
        self.settings = ClientMeterSettings(
            tuple(
                item
                for item in self.settings.permissions
                if (item.source_series_id, item.measurement_definition_id)
                != (source_series_id, measurement_definition_id)
            ),
            self.settings.items,
            self.settings.description,
            self.settings.catalog,
            self.settings.source_error,
        )


def test_meter_settings_dialog_disables_additions_but_allows_deletion_without_db(
    qtbot, monkeypatch
) -> None:
    old_item = _item(DAILY_ID, "definition", "daily_usage", 0)
    permission = ClientMeterPermissionRecord(CLIENT_ID, SERIES_ID, DAILY_ID, "now")
    settings = ClientMeterSettings(
        (permission,),
        (old_item,),
        None,
        None,
        "database not found",
    )
    service = _DialogService(settings)
    dialog = MeterSettingsDialog(service, CLIENT_ID, "建物", True)
    qtbot.addWidget(dialog)
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *_args, **_kwargs: QMessageBox.StandardButton.Yes,
    )

    assert not dialog.add_item_button.isEnabled()
    assert dialog.item_table.rowCount() == 1
    assert dialog.remove_item_button.isEnabled()
    dialog.item_table.selectRow(0)
    dialog.remove_item_button.click()
    assert service.deleted_items == [old_item.item_id]
    assert dialog.item_table.rowCount() == 0
    assert "読取に失敗" in dialog.source_label.text()


def test_meter_settings_dialog_filters_by_purpose_and_shows_formula_warnings(qtbot) -> None:
    formula_item = _item(FORMULA_ID, "formula", "period_total", 0)
    settings = ClientMeterSettings(
        (ClientMeterPermissionRecord(CLIENT_ID, SERIES_ID, DAILY_ID, "now"),),
        (formula_item,),
        MeterPublicApiDescription(SERIES_ID, 9),
        _catalog(),
        None,
        ((formula_item.item_id, "未許可の構成項目: weekly-definition"),),
        (),
    )
    dialog = MeterSettingsDialog(_DialogService(settings), CLIENT_ID, "建物", True)
    qtbot.addWidget(dialog)

    assert dialog.permission_purpose_combo.currentData() == "operational"
    assert dialog.permission_table.rowCount() == 2
    location_item = dialog.permission_table.item(0, 2)
    warning_item = dialog.item_table.item(0, 4)
    assert location_item is not None and location_item.text() == "共用設備"
    assert warning_item is not None and "未許可" in warning_item.text()
    dialog.permission_purpose_combo.setCurrentIndex(
        dialog.permission_purpose_combo.findData("billing")
    )
    assert dialog.permission_table.rowCount() == 1
    unit_item = dialog.permission_table.item(0, 3)
    assert unit_item is not None and unit_item.text() == "m3"


def test_inactive_client_meter_settings_are_read_only(qtbot) -> None:
    item = _item(DAILY_ID, "definition", "daily_usage", 0)
    settings = ClientMeterSettings(
        (),
        (item,),
        MeterPublicApiDescription(SERIES_ID, 9),
        _catalog(),
        None,
    )
    dialog = MeterSettingsDialog(_DialogService(settings), CLIENT_ID, "旧建物", False)
    qtbot.addWidget(dialog)

    assert not dialog.item_table.isEnabled()
    assert not dialog.add_item_button.isEnabled()
    assert not dialog.remove_item_button.isEnabled()
    assert dialog.save_button is not None and not dialog.save_button.isEnabled()


def test_meter_settings_dialog_adds_and_reorders_items(qtbot, monkeypatch) -> None:
    first = _item(DAILY_ID, "definition", "daily_usage", 0)
    second = _item(WEEKLY_ID, "definition", "day_readings", 1, only_reading_days=True)
    settings = ClientMeterSettings(
        (ClientMeterPermissionRecord(CLIENT_ID, SERIES_ID, DAILY_ID, "now"),),
        (first, second),
        MeterPublicApiDescription(SERIES_ID, 9),
        _catalog(),
        None,
    )
    service = _DialogService(settings)
    dialog = MeterSettingsDialog(service, CLIENT_ID, "建物", True)
    qtbot.addWidget(dialog)

    def accept_new_item(editor: MeterItemEditorDialog) -> int:
        editor.label_edit.setText("追加項目")
        return int(QDialog.DialogCode.Accepted)

    monkeypatch.setattr(MeterItemEditorDialog, "exec", accept_new_item)
    dialog._add_item()
    assert dialog.item_table.rowCount() == 3

    dialog.item_table.selectRow(0)
    dialog._move_item(1)
    label_item = dialog.item_table.item(0, 2)
    assert label_item is not None
    label_item.setText("週次の表示名")
    dialog._save()

    assert service.saved_settings is not None
    _series, permission_ids, saved_items = service.saved_settings
    assert permission_ids == [DAILY_ID]
    assert [item.item_id for item in saved_items[:2]] == [second.item_id, first.item_id]
    assert saved_items[0].label == "週次の表示名"
    assert saved_items[0].display_order == 0


def test_meter_item_editor_defaults_non_daily_reading_day_only_filter(qtbot) -> None:
    settings = ClientMeterSettings(
        (),
        (),
        MeterPublicApiDescription(SERIES_ID, 9),
        _catalog(),
        None,
    )
    dialog = MeterItemEditorDialog(settings, CLIENT_ID)
    qtbot.addWidget(dialog)
    dialog.target_combo.setCurrentIndex(dialog.target_combo.findData(WEEKLY_ID))

    assert dialog.reading_days_checkbox.isChecked()
    assert dialog.reading_days_checkbox.isEnabled()
    assert dialog.item(0).show_on_reading_days_only

    daily_index = dialog.target_combo.findData(DAILY_ID)
    dialog.target_combo.setCurrentIndex(daily_index)
    assert not dialog.reading_days_checkbox.isChecked()
    assert not dialog.reading_days_checkbox.isEnabled()
    assert dialog.value_kind_combo.currentData() == "period_total"

    raw_index = dialog.target_combo.findData(RAW_ID)
    dialog.target_combo.setCurrentIndex(raw_index)
    labels = {
        dialog.value_kind_combo.itemData(index): dialog.value_kind_combo.itemText(index)
        for index in range(dialog.value_kind_combo.count())
    }
    assert labels["period_max"] == "月初〜対象業務日の最大値"
    assert labels["period_min"] == "月初〜対象業務日の最小値"


def test_formula_schema_check_rejects_definition_only_value_kind(meter_service) -> None:
    connection, _repository, _service = meter_service
    with pytest.raises(sqlite3.IntegrityError), transaction(connection):
        connection.execute(
            "INSERT INTO client_meter_items "
            "(item_id, client_id, source_series_id, target_type, target_id, value_kind, "
            "show_on_reading_days_only, label, display_order) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "invalid",
                CLIENT_ID,
                SERIES_ID,
                "formula",
                FORMULA_ID,
                "day_readings",
                0,
                "不正",
                0,
            ),
        )
