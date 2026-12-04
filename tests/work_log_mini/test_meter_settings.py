from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import date
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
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
    MeterPublicPurpose,
    MeterPublicReadingCycle,
    MeterPublicValueSchema,
)
from work_log_mini.core.contracts import (
    ClientMeterItemRecord,
    ClientMeterPermissionRecord,
    ClientMeterSettings,
    ClientRecord,
    StaffRecord,
)
from work_log_mini.core.errors import WorkLogError
from work_log_mini.core.service import WorkLogService
from work_log_mini.db.connection import connect, transaction
from work_log_mini.db.migrations import create_database
from work_log_mini.db.repositories import SQLiteJournalRepository
from work_log_mini.ui.meter_settings_dialog import (
    MeterItemEditorDialog,
    MeterSettingsDialog,
)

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
    assert connection.execute("PRAGMA user_version").fetchone() == (2,)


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

    unavailable = WorkLogService(
        _Common(),
        repository,
        meter_reader_factory=lambda _timezone: FailedReader(),
        meter_settings_repository=repository,
    )
    settings = unavailable.get_client_meter_settings(CLIENT_ID)
    assert settings.items == (configured,)
    assert settings.source_error == "検針 DB の移行が必要です。"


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
