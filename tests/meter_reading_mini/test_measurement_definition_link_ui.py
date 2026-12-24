from __future__ import annotations

import json
import sqlite3
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from playwright.sync_api import expect
from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import QMessageBox
from pytestqt.qtbot import QtBot

from meter_reading_mini.app_context import AppContext, create_app_context
from meter_reading_mini.core.contract_models import (
    CalculationMethod,
    Category,
    Purpose,
    ReadingCycle,
    ResultStatus,
    ValueSchema,
)
from meter_reading_mini.core.measurement_definition_link_service import (
    MeasurementDefinitionLinkCandidate,
)
from meter_reading_mini.core.meter_reading_sync_repositories import (
    ManualReadingInput,
    MeasurementDefinitionCreateRequest,
    MeasurementDefinitionLinkRecord,
    MeterMasterCreateRequest,
)
from meter_reading_mini.core.mobile_reading import MobileReadingResult, parse_mobile_reading_result
from meter_reading_mini.core.mobile_reading_import import MobileReadingWarningCode
from meter_reading_mini.core.previous_reading import PreviousReadingSource
from meter_reading_mini.core.reading_preview import ManualReadingPreview
from meter_reading_mini.db.connection import transaction
from meter_reading_mini.db.repositories import SQLiteRepository
from meter_reading_mini.ui.dialogs.direct_reading_dialog import DirectReadingDialog
from meter_reading_mini.ui.dialogs.master_dialog import MasterDialog
from meter_reading_mini.ui.dialogs.measurement_definition_link_dialog import (
    MeasurementDefinitionLinkDialog,
)
from meter_reading_mini.ui.dialogs.meter_replacement_dialog import MeterReplacementDialog
from meter_reading_mini.ui.models.mobile_reading_preview_model import (
    MobileReadingPreviewTableModel,
    preview_summary_text,
)
from meter_reading_mini.ui.staff_selection_memory import StaffSelectionMemory
from meter_reading_mini.ui.widgets.assignment_correction_page import AssignmentCorrectionPage

from .conftest import SheetBrowser, TestStaffRepository, build_test_staff_repository
from .mobile_draft_helpers import export_draft, import_text, reload_and_wait, wait_saved
from .reading_service_helpers import (
    DEFINITION_ID,
    LOCATION_ID,
    METER_ID,
    SHEET_ID,
    STAFF_ID,
    build_services,
    create_plan,
    mobile_submission,
)

NOW = datetime(2026, 2, 5, 0, 0, tzinfo=UTC)
LINKED_ID = "definition-link-ui-linked"


@pytest.fixture
def messages(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    result: list[str] = []
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(QMessageBox, "warning", lambda parent, title, text: result.append(text))
    monkeypatch.setattr(QMessageBox, "critical", lambda parent, title, text: result.append(text))
    return result


def _linked_services(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    *,
    existing_link: bool = True,
    staff_repository: TestStaffRepository | None = None,
) -> tuple[sqlite3.Connection, SQLiteRepository, AppContext]:
    connection, repository = file_database_repository
    build_services(connection, repository, multiplier=Decimal("2"), enable_links=True)
    with transaction(connection):
        repository.create_measurement_definition(
            MeasurementDefinitionCreateRequest(
                measurement_definition_id=LINKED_ID,
                location_id=LOCATION_ID,
                display_name="請求用水量",
                category=Category.WATER,
                unit="m3",
                value_schema=ValueSchema.DECIMAL_STRING,
                multiplier=Decimal("3"),
                decimal_places=2,
                warning_threshold=Decimal("100"),
                rollover_value=None,
                calculation_method=CalculationMethod.DELTA,
                reading_cycle=ReadingCycle.MONTHLY,
                purpose=Purpose.BILLING,
                generation_start_date=date(2026, 2, 1),
                initial_schedule_json=None,
                initial_meter_id=METER_ID,
            )
        )
        create_plan(repository, "link-source-plan", datetime(2026, 2, 4, 5, tzinfo=UTC))
        create_plan(
            repository,
            "link-linked-plan",
            datetime(2026, 2, 4, 5, tzinfo=UTC),
            measurement_definition_id=LINKED_ID,
        )
        if existing_link:
            repository.append_measurement_definition_link(
                MeasurementDefinitionLinkRecord(
                    linked_definition_id=LINKED_ID,
                    effective_from_date=date(2026, 2, 1),
                    source_definition_id=DEFINITION_ID,
                    staff_id=STAFF_ID,
                    staff_name="試験担当",
                    reason=None,
                    recorded_at=NOW,
                )
            )
    services = create_app_context(
        connection,
        clock=lambda: NOW,
        staff_repository=(
            staff_repository if staff_repository is not None else build_test_staff_repository()
        ),
    )
    return connection, repository, services


def test_linked_sheet_monthly_filter_roundtrip(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    sheet_browser: SheetBrowser,
) -> None:
    connection, _repository, services = _linked_services(file_database_repository)
    services.measurement_definitions.set_initial_reading(DEFINITION_ID, Decimal("10"))
    services.measurement_definitions.set_initial_reading(LINKED_ID, Decimal("20"))
    daily = services.mobile_reading_sheet.create_sheet(date(2026, 2, 4), cycle_groups=["daily"])
    daily_page = sheet_browser.open_html(daily.html, name="daily.html")
    daily_page.locator('.tab[data-tab="all"]').click()
    expect(
        daily_page.locator('.card[data-slot-id="link-source-plan"] .card-linked')
    ).to_contain_text("月次 (請求)")
    sheet = services.mobile_reading_sheet.create_sheet(date(2026, 2, 4), cycle_groups=["monthly"])
    assert sheet.slot_count == 1
    page = sheet_browser.open_html(sheet.html)
    page.locator('.tab[data-tab="all"]').click()
    card = page.locator('.card[data-slot-id="link-source-plan"]')
    expect(page.locator(".card")).to_have_count(1)
    expect(card.locator(".card-linked")).to_contain_text("月次 (請求)")
    card.locator(".raw").fill("60")
    expect(card).to_have_attribute("data-usage", "100")
    linked = card.locator('.linked-usage[data-linked-slot-id="link-linked-plan"]')
    expect(linked).to_contain_text("参考使用量: 120 m3")
    expect(linked).to_contain_text("警告閾値")
    card.locator(".confirm").click()
    expect(page.locator('.tab[data-tab="all"]')).to_contain_text("(1/1)")
    card.locator(".next").click()
    expect(card.locator(".next-message")).to_contain_text("未入力の枠はありません")
    page.locator(".unentered-toggle").check()
    expect(card).to_be_hidden()
    page.locator(".unentered-toggle").uncheck()
    wait_saved(page)
    draft = export_draft(page)
    reload_and_wait(page)
    assert export_draft(page) == draft
    card.locator(".raw").fill("65")
    import_text(page, json.dumps(draft, ensure_ascii=False))
    page.locator("#draft-confirm-import").click()
    expect(card.locator(".raw")).to_have_value("60")
    wait_saved(page)
    page.evaluate(
        """() => Object.defineProperty(navigator, "clipboard", {
          configurable: true, value: { writeText: () => Promise.reject(new Error("unavailable")) }
        })"""
    )
    page.locator("#result-copy").click()
    result = parse_mobile_reading_result(page.locator("#result-export-text").input_value())
    assert [entry.planned_reading_id for entry in result.entries] == ["link-source-plan"]
    preview = services.mobile_reading_import.preview(result)
    assert preview.summary.linked_copies == 1
    assert MobileReadingWarningCode.CYCLE_GROUP_MISMATCH not in {
        warning.code for warning in preview.rows[0].warnings
    }
    assert preview.rows[0].linked_rows[0].final.result is not None
    assert preview.rows[0].linked_rows[0].final.result.usage_delta == Decimal("120")
    model = MobileReadingPreviewTableModel()
    model.set_preview(preview, timezone=services.timezone_provider())
    assert model.rowCount() == 2
    assert model.index(1, 0).data() == "link-linked-plan"
    assert model.index(1, 6).data() == "連動"
    warning_text = model.index(1, 12).data()
    assert isinstance(warning_text, str) and "警告閾値" in warning_text
    assert "連動の書き写し 1 件" in preview_summary_text(preview)
    services.mobile_reading_import.commit(result, preview, staff_id=STAFF_ID)
    duplicate = services.mobile_reading_import.preview(result)
    assert duplicate.summary.duplicate == 1
    assert MobileReadingWarningCode.CYCLE_GROUP_MISMATCH not in {
        warning.code for warning in duplicate.rows[0].warnings
    }
    assert connection.execute(
        "SELECT planned_reading_id, raw_reading FROM reading_transactions "
        "WHERE planned_reading_id IN ('link-source-plan', 'link-linked-plan') "
        "ORDER BY planned_reading_id"
    ).fetchall() == [("link-linked-plan", "60"), ("link-source-plan", "60")]


def test_linked_input_preview_displays_source_and_copy(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
) -> None:
    _connection, _repository, services = _linked_services(file_database_repository)
    result = MobileReadingResult(
        sheet_id=SHEET_ID, entries=(mobile_submission("link-linked-plan", "30"),)
    )
    preview = services.mobile_reading_import.preview(result)
    model = MobileReadingPreviewTableModel()
    model.set_preview(preview, timezone=services.timezone_provider())
    assert model.rowCount() == 2
    assert model.index(0, 0).data() == "link-source-plan"
    assert model.index(1, 0).data() == "link-linked-plan"
    assert model.index(1, 6).data() == "連動"
    text = model.index(0, 12).data()
    assert isinstance(text, str) and "主定義へ置き換え" in text
    services.mobile_reading_import.commit(result, preview, staff_id=STAFF_ID)


def test_link_dialog_filters_candidates_previews_and_invalidates(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    qtbot: QtBot,
    messages: list[str],
) -> None:
    _connection, _repository, services = _linked_services(
        file_database_repository, existing_link=False
    )
    services.reading_writer.save_manual_reading(
        ManualReadingInput(
            "link-source-plan",
            ResultStatus.MEASURED,
            datetime(2026, 2, 4, 5, tzinfo=UTC),
            Decimal("100"),
            None,
        ),
        staff_id=STAFF_ID,
    )
    linked = services.measurement_definitions.get_measurement_definition(LINKED_ID)
    assert linked is not None
    dialog = MeasurementDefinitionLinkDialog(services, linked, StaffSelectionMemory())
    qtbot.addWidget(dialog)

    dialog.effective_date.setDate(QDate(2026, 2, 1))
    dialog.staff_combo.setCurrentIndex(dialog.staff_combo.findData(STAFF_ID))
    assert dialog.source_combo.findData(DEFINITION_ID) > 0
    assert "同じ定義です" in dialog.excluded_text.toPlainText()
    dialog.source_combo.setCurrentIndex(dialog.source_combo.findData(DEFINITION_ID))
    dialog.preview_button.click()
    assert dialog.apply_button.isEnabled()
    assert "主定義の結果を連動定義へ書き写す" in dialog.preview_text.toPlainText()

    dialog.reason_edit.setText("請求用に連動")
    assert not dialog.apply_button.isEnabled()
    assert not dialog.preview_text.toPlainText()
    dialog.preview_button.click()
    dialog.apply_button.click()

    assert messages == []
    assert dialog.result() == int(dialog.DialogCode.Accepted)
    history = services.measurement_definition_links.list_history(LINKED_ID)
    assert len(history) == 1
    assert history[0].source_definition_id == DEFINITION_ID
    assert history[0].reason == "請求用に連動"
    assert _connection.execute(
        "SELECT raw_reading FROM reading_transactions WHERE planned_reading_id = ?",
        ("link-linked-plan",),
    ).fetchone() == ("100",)


def test_link_dialog_excludes_mismatching_existing_results(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    qtbot: QtBot,
) -> None:
    _connection, _repository, services = _linked_services(
        file_database_repository, existing_link=False
    )
    for planned_id, value in (("link-source-plan", "100"), ("link-linked-plan", "101")):
        services.reading_writer.save_manual_reading(
            ManualReadingInput(
                planned_id,
                ResultStatus.MEASURED,
                datetime(2026, 2, 4, 5, tzinfo=UTC),
                Decimal(value),
                None,
            ),
            staff_id=STAFF_ID,
        )
    linked = services.measurement_definitions.get_measurement_definition(LINKED_ID)
    assert linked is not None
    dialog = MeasurementDefinitionLinkDialog(services, linked, StaffSelectionMemory())
    qtbot.addWidget(dialog)
    dialog.effective_date.setDate(QDate(2026, 2, 1))
    dialog.staff_combo.setCurrentIndex(dialog.staff_combo.findData(STAFF_ID))

    assert dialog.source_combo.findData(DEFINITION_ID) == -1
    assert "主定義と連動定義の既存結果が一致しません" in dialog.excluded_text.toPlainText()


def test_link_dialog_recalculates_candidates_only_when_candidate_context_changes(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    staff_repository = build_test_staff_repository()
    other_staff_id = "22222222-2222-4222-8222-222222222222"
    staff_repository.add_staff("別の試験担当", staff_id=other_staff_id)
    _connection, _repository, services = _linked_services(
        file_database_repository,
        existing_link=False,
        staff_repository=staff_repository,
    )
    list_candidates = services.measurement_definition_links.list_source_candidates
    calls: list[tuple[str, date, str | None]] = []

    def record_candidates(
        linked_definition_id: str, effective_from_date: date, staff_id: str | None
    ) -> list[MeasurementDefinitionLinkCandidate]:
        calls.append((linked_definition_id, effective_from_date, staff_id))
        return list_candidates(linked_definition_id, effective_from_date, staff_id)

    monkeypatch.setattr(
        services.measurement_definition_links, "list_source_candidates", record_candidates
    )
    linked = services.measurement_definitions.get_measurement_definition(LINKED_ID)
    assert linked is not None
    dialog = MeasurementDefinitionLinkDialog(services, linked, StaffSelectionMemory())
    qtbot.addWidget(dialog)
    assert len(calls) == 1

    dialog.staff_combo.setCurrentIndex(dialog.staff_combo.findData(STAFF_ID))
    assert len(calls) == 2
    dialog.source_combo.setCurrentIndex(dialog.source_combo.findData(DEFINITION_ID))
    dialog.preview_button.click()
    assert dialog.apply_button.isEnabled()

    dialog.staff_combo.setCurrentIndex(dialog.staff_combo.findData(other_staff_id))
    assert len(calls) == 2
    assert not dialog.apply_button.isEnabled()
    assert not dialog.preview_text.toPlainText()

    dialog.effective_date.setDate(QDate(2026, 2, 2))
    assert len(calls) == 3
    assert calls[-1][1] == date(2026, 2, 2)


def test_link_dialog_date_typing_invalidates_preview_until_date_is_committed(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _connection, _repository, services = _linked_services(
        file_database_repository, existing_link=False
    )
    list_candidates = services.measurement_definition_links.list_source_candidates
    calls: list[tuple[str, date, str | None]] = []

    def record_candidates(
        linked_definition_id: str, effective_from_date: date, staff_id: str | None
    ) -> list[MeasurementDefinitionLinkCandidate]:
        calls.append((linked_definition_id, effective_from_date, staff_id))
        return list_candidates(linked_definition_id, effective_from_date, staff_id)

    monkeypatch.setattr(
        services.measurement_definition_links, "list_source_candidates", record_candidates
    )
    linked = services.measurement_definitions.get_measurement_definition(LINKED_ID)
    assert linked is not None
    dialog = MeasurementDefinitionLinkDialog(services, linked, StaffSelectionMemory())
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.staff_combo.setCurrentIndex(dialog.staff_combo.findData(STAFF_ID))
    dialog.source_combo.setCurrentIndex(dialog.source_combo.findData(DEFINITION_ID))
    dialog.preview_button.click()
    assert dialog.apply_button.isEnabled()
    initial_call_count = len(calls)

    date_line_edit = dialog.effective_date.lineEdit()
    assert date_line_edit is not None
    date_line_edit.setFocus()
    date_line_edit.setSelection(8, 2)
    qtbot.keyClicks(date_line_edit, "02")

    assert len(calls) == initial_call_count
    assert not dialog.apply_button.isEnabled()
    assert not dialog.preview_text.toPlainText()
    assert dialog.effective_date.keyboardTracking() is False
    assert all(
        not button.autoDefault() and not button.isDefault()
        for button in (dialog.preview_button, dialog.apply_button)
    )

    qtbot.mouseClick(dialog.preview_button, Qt.MouseButton.LeftButton)
    assert len(calls) == initial_call_count + 1
    assert calls[-1][1] == date(2026, 2, 2)
    assert dialog._previewed is not None
    assert dialog._previewed[0].effective_from_date == date(2026, 2, 2)

    date_line_edit.setFocus()
    date_line_edit.setSelection(8, 2)
    qtbot.keyClicks(date_line_edit, "03")
    qtbot.keyClick(date_line_edit, Qt.Key.Key_Return)

    assert len(calls) == initial_call_count + 2
    assert calls[-1][1] == date(2026, 2, 3)
    assert dialog._previewed is None
    assert not dialog.apply_button.isEnabled()
    assert not dialog.preview_text.toPlainText()


def test_link_dialog_reports_unexpected_preview_errors(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    qtbot: QtBot,
    messages: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _connection, _repository, services = _linked_services(file_database_repository)
    linked = services.measurement_definitions.get_measurement_definition(LINKED_ID)
    assert linked is not None
    dialog = MeasurementDefinitionLinkDialog(services, linked, StaffSelectionMemory(), unlink=True)
    qtbot.addWidget(dialog)
    dialog.staff_combo.setCurrentIndex(dialog.staff_combo.findData(STAFF_ID))

    def fail_preview(_change: object) -> None:
        raise RuntimeError("連動プレビュー障害")

    monkeypatch.setattr(services.measurement_definition_links, "preview", fail_preview)
    dialog.preview_button.click()

    assert "予期しないエラーが発生しました" in messages[-1]
    assert not dialog.apply_button.isEnabled()


@pytest.mark.parametrize(
    ("results", "action_label"),
    [
        ((), "両方に結果がないため変更しない"),
        (
            (("link-source-plan", "100"), ("link-linked-plan", "100")),
            "一致する既存結果に連動元を記録する",
        ),
        ((("link-linked-plan", "100"),), "連動定義の結果を主定義へ移して両方を連動させる"),
    ],
)
def test_link_dialog_previews_each_existing_result_treatment(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    qtbot: QtBot,
    results: tuple[tuple[str, str], ...],
    action_label: str,
) -> None:
    _connection, _repository, services = _linked_services(
        file_database_repository, existing_link=False
    )
    for planned_id, value in results:
        services.reading_writer.save_manual_reading(
            ManualReadingInput(
                planned_id,
                ResultStatus.MEASURED,
                datetime(2026, 2, 4, 5, tzinfo=UTC),
                Decimal(value),
                None,
            ),
            staff_id=STAFF_ID,
        )
    linked = services.measurement_definitions.get_measurement_definition(LINKED_ID)
    assert linked is not None
    dialog = MeasurementDefinitionLinkDialog(services, linked, StaffSelectionMemory())
    qtbot.addWidget(dialog)
    dialog.effective_date.setDate(QDate(2026, 2, 1))
    dialog.staff_combo.setCurrentIndex(dialog.staff_combo.findData(STAFF_ID))
    dialog.source_combo.setCurrentIndex(dialog.source_combo.findData(DEFINITION_ID))
    dialog.preview_button.click()

    assert dialog.apply_button.isEnabled()
    assert action_label in dialog.preview_text.toPlainText()


def test_master_page_shows_link_source_and_history(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    qtbot: QtBot,
) -> None:
    _connection, _repository, services = _linked_services(file_database_repository)
    dialog = MasterDialog(services, StaffSelectionMemory())
    qtbot.addWidget(dialog)
    page = dialog.definition_page
    definition = services.measurement_definitions.get_measurement_definition(LINKED_ID)
    assert definition is not None
    page._load_definition(definition)

    assert "試験測定対象" in page.link_source_label.text()
    assert "2026/02/01" in page.link_source_label.text()
    assert "試験担当" in page.link_history_text.toPlainText()
    assert page.link_unlink_button.isEnabled()


def test_direct_input_from_linked_slot_previews_and_saves_both_definitions(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    qtbot: QtBot,
    messages: list[str],
) -> None:
    connection, _repository, services = _linked_services(file_database_repository)
    reading = next(
        item
        for item in services.reading_overview.get_overview(date(2026, 2, 4)).readings
        if item.planned_reading_id == "link-linked-plan"
    )
    dialog = DirectReadingDialog(services, reading, StaffSelectionMemory())
    qtbot.addWidget(dialog)
    dialog.staff_combo.setCurrentIndex(dialog.staff_combo.findData(STAFF_ID))
    assert "主定義" in dialog.information_label.text()

    dialog.value_edit.setText("110")

    assert dialog.save_button.isEnabled(), dialog.preview_text.toPlainText()
    assert "主定義: 試験測定対象" in dialog.preview_text.toPlainText()
    assert "連動定義: 請求用水量" in dialog.preview_text.toPlainText()
    dialog.save_button.click()

    assert messages == []
    assert connection.execute(
        "SELECT p.measurement_definition_id, r.raw_reading, r.linked_source_planned_reading_id "
        "FROM planned_readings p JOIN reading_transactions r USING (planned_reading_id) "
        "WHERE p.planned_reading_id IN ('link-source-plan', 'link-linked-plan') "
        "ORDER BY p.measurement_definition_id"
    ).fetchall() == [
        (LINKED_ID, "110", "link-source-plan"),
        (DEFINITION_ID, "110", None),
    ]


def test_direct_input_blocks_save_when_linked_preview_has_an_error(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    qtbot: QtBot,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _connection, _repository, services = _linked_services(file_database_repository)
    reading = next(
        item
        for item in services.reading_overview.get_overview(date(2026, 2, 4)).readings
        if item.planned_reading_id == "link-linked-plan"
    )
    dialog = DirectReadingDialog(services, reading, StaffSelectionMemory())
    qtbot.addWidget(dialog)
    dialog.staff_combo.setCurrentIndex(dialog.staff_combo.findData(STAFF_ID))
    dialog.value_edit.setText("110")
    assert dialog.save_button.isEnabled()

    linked_preview = ManualReadingPreview(
        None,
        PreviousReadingSource.NONE,
        None,
        False,
        False,
        "連動定義の後続再計算に失敗しました。",
    )
    preview = ManualReadingPreview(
        None,
        PreviousReadingSource.NONE,
        None,
        False,
        False,
        "連動定義で検証エラーがあります。",
        (("link-linked-plan", linked_preview),),
    )
    monkeypatch.setattr(
        services.reading_preview, "preview_manual_reading", lambda _request: preview
    )
    dialog.note_edit.setPlainText("再確認")

    assert not dialog.save_button.isEnabled()
    assert "連動定義の後続再計算に失敗しました" in dialog.preview_text.toPlainText()


def test_replacement_ui_uses_one_boundary_pair_for_linked_group(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    qtbot: QtBot,
    messages: list[str],
) -> None:
    connection, repository, services = _linked_services(file_database_repository)
    with transaction(connection):
        repository.create_meter_master(
            MeterMasterCreateRequest(
                meter_id="replacement-ui-new",
                location_id=LOCATION_ID,
                location_name="試験場所",
                meter_name="新メーター",
                category=Category.WATER,
            )
        )
    dialog = MeterReplacementDialog(
        services,
        StaffSelectionMemory(),
        location_id=LOCATION_ID,
        old_meter_id=METER_ID,
    )
    qtbot.addWidget(dialog)
    dialog.staff_combo.setCurrentIndex(dialog.staff_combo.findData(STAFF_ID))
    page = dialog.registration_page
    page.replaced_at.set_datetime(datetime(2026, 2, 4, 5, tzinfo=UTC))
    page.new_meter_combo.setCurrentIndex(page.new_meter_combo.findData("replacement-ui-new"))

    source_editor = page.definition_editors[DEFINITION_ID]
    linked_editor = page.definition_editors[LINKED_ID]
    source_editor.old_final_edit.setText("120")
    source_editor.new_initial_edit.setText("5")
    assert linked_editor.old_final_edit.isHidden()
    request = page._request()
    assert {
        (item.old_final_reading, item.new_initial_reading) for item in request.definition_readings
    } == {(Decimal("120"), Decimal("5"))}

    page.preview_button.click()
    assert page.apply_button.isEnabled(), page.preview_text.toPlainText()
    page.apply_button.click()
    assert messages == []
    history_page = dialog.history_page
    assert history_page._loaded is not None
    history_source = history_page.definition_editors[DEFINITION_ID]
    history_linked = history_page.definition_editors[LINKED_ID]
    assert history_linked.old_final_edit.isHidden()
    history_source.old_final_edit.setText("121")
    history_source.new_initial_edit.setText("6")
    correction = history_page._request()
    assert {
        (item.old_final_reading, item.new_initial_reading)
        for item in correction.definition_readings
    } == {(Decimal("121"), Decimal("6"))}


def test_assignment_correction_previews_group_rollover_updates(
    file_database_repository: tuple[sqlite3.Connection, SQLiteRepository],
    qtbot: QtBot,
) -> None:
    _connection, _repository, services = _linked_services(file_database_repository)
    page = AssignmentCorrectionPage(services, StaffSelectionMemory())
    qtbot.addWidget(page)
    page.definition_combo.setCurrentIndex(page.definition_combo.findData(DEFINITION_ID))
    page.staff_combo.setCurrentIndex(page.staff_combo.findData(STAFF_ID))
    page.rollover_edit.setText("1000")
    page.reason_edit.setText("連動グループ共通の補正")
    page.preview_button.click()

    assert page._previewed is not None
    assert len(page._previewed[1].group_updates) == 2
    assert "連動グループへの同時適用: 2 件" in page.preview_text.toPlainText()
    assert LINKED_ID in page.preview_text.toPlainText()
