from __future__ import annotations

import hashlib
import io
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from threading import Event

import pytest
from PIL import Image
from pypdf import PdfReader
from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import QFileDialog, QLabel, QMessageBox, QPlainTextEdit

from meter_reading_mini.public_api.contracts import (
    MeterPublicApiDescription,
    MeterPublicTargetType,
    MeterPublicUsedFormulaVersion,
    MeterPublicValue,
    MeterPublicValueKind,
    MeterPublicValueStatus,
)
from tests.work_log_mini.test_journal_service import (
    CLIENT_ID,
    STAFF_ID,
    WEATHER_STATION_ID,
    CommonSettings,
    _incident,
    _photo_input,
)
from tests.work_log_mini.test_meter_settings import (
    DAILY_ID,
    FORMULA_ID,
    RAW_ID,
    SERIES_ID,
    WEEKLY_ID,
    _import_candidate,
    _item,
    _Reader,
)
from work_log_mini.core.content_hash import calculate_content_hash
from work_log_mini.core.contracts import (
    JournalFieldInput,
    MeterImportPreviewItem,
    StaffRecord,
    TemplateFieldRecord,
)
from work_log_mini.core.errors import WeatherFetchError, WorkLogError
from work_log_mini.core.jma_daily_parser import (
    JmaDailyPage,
    JmaDailyRecord,
    WeatherField,
    normalize_weather_value,
)
from work_log_mini.core.jma_station_url import JmaStationKind, JmaStationReference
from work_log_mini.core.output_contracts import PdfRenderResult
from work_log_mini.core.output_service import JournalOutputService, OutputWarning
from work_log_mini.core.service import WorkLogService
from work_log_mini.core.shift_contracts import (
    JournalShiftSnapshotRecord,
    ShiftApiDescription,
    ShiftReadDay,
    ShiftReadError,
    ShiftReadErrorCode,
    ShiftReadResponse,
)
from work_log_mini.core.weather_contracts import WeatherStationRecord
from work_log_mini.db.connection import connect
from work_log_mini.db.migrations import create_database
from work_log_mini.db.repositories import SQLiteJournalRepository
from work_log_mini.pdf_render.weasy_renderer import WeasyPrintPdfRenderer
from work_log_mini.ui.journal_editor_dialog import JournalEditorDialog
from work_log_mini.ui.output_dialog import OutputDialog, OutputDirectory, _file_name
from work_log_mini.ui.work_log_page import WorkLogPage

NOW = datetime(2026, 4, 5, 1, 2, 3, 555, tzinfo=UTC)


class Renderer:
    def __init__(self) -> None:
        self.html: list[str] = []

    def render(self, html, *, document_kind):
        assert "業務日誌" in html
        assert document_kind in {"daily", "monthly"}
        self.html.append(html)
        return PdfRenderResult(b"%PDF-1.7\nfake", 1)


@pytest.fixture
def environment(tmp_path: Path):
    path = tmp_path / "work_log.db"
    create_database(path)
    with closing(connect(path)) as connection:
        repository = SQLiteJournalRepository(connection)
        common = CommonSettings()
        service = WorkLogService(
            common, repository, weather_repository=repository, clock=lambda: NOW
        )
        service.replace_template_fields(
            CLIENT_ID, [TemplateFieldRecord("field", "内容", "text", 0)]
        )
        renderer = Renderer()
        output = JournalOutputService(service, repository, renderer, clock=lambda: NOW)
        yield connection, repository, common, service, output


def _create(service: WorkLogService, day: int):
    return service.create_journal(CLIENT_ID, date(2026, 4, day), STAFF_ID)


def _render(output, day=1, kind="daily_html"):
    plan = output.prepare(CLIENT_ID, date(2026, 4, day), kind, STAFF_ID)
    return output.render(output.complete(output.fetch(plan)))


def _shift_day(day: date, *, name: str = "旧氏名", unconfirmed: bool = False) -> ShiftReadDay:
    value = {
        "format_version": 1,
        "business_date": day.isoformat(),
        "status": "unconfirmed" if unconfirmed else "confirmed",
        "shift_types": []
        if unconfirmed
        else [
            {
                "shift_type_id": "00000000-0000-4000-8000-000000000011",
                "name": "日勤",
                "display_order": 0,
                "staff": [{"staff_id": "00000000-0000-4000-8000-000000000012", "name": name}],
            }
        ],
    }
    value_json = json.dumps(
        value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
    )
    return ShiftReadDay(
        day,
        7,
        1,
        value["status"],
        day.strftime("%Y-%m"),
        None if unconfirmed else "00000000-0000-4000-8000-000000000010",
        None if unconfirmed else 1,
        None if unconfirmed else f"{day.isoformat()}T00:00:00Z",
        "no_month" if unconfirmed else None,
        value_json,
        calculate_content_hash(value),
        f"{day.isoformat()} 00:00:00",
    )


def _store_shift_snapshot(repository, journal_id: str, day: ShiftReadDay) -> None:
    with repository.transaction():
        repository.save_journal_shift_snapshot(
            JournalShiftSnapshotRecord(
                journal_id,
                day.source_schema_version,
                day.source_api_version,
                day.status,
                day.target_month,
                day.shift_month_id,
                day.version,
                day.confirmed_at,
                day.unconfirmed_reason,
                day.value_json,
                day.daily_content_hash,
                day.retrieved_at,
            )
        )


class _ShiftReader:
    def __init__(self, days: dict[date, ShiftReadDay], *, error: bool = False) -> None:
        self.days = days
        self.error = error
        self.calls: list[tuple[date, date]] = []

    def describe(self) -> ShiftApiDescription:
        return ShiftApiDescription(7, 1)

    def read_days(self, start: date, end: date) -> ShiftReadResponse:
        self.calls.append((start, end))
        if self.error:
            raise ShiftReadError(ShiftReadErrorCode.DATABASE_UNREADABLE, "DB を読めません。")
        requested = tuple(
            date.fromordinal(start.toordinal() + offset) for offset in range((end - start).days + 1)
        )
        return ShiftReadResponse(
            ShiftApiDescription(7, 1),
            tuple(self.days.get(day, _shift_day(day)) for day in requested),
        )


def _enable_shift_for_client(service: WorkLogService) -> None:
    settings = list(service.list_client_shift_settings())
    settings[0] = replace(settings[0], include_in_daily_report=True)
    service.save_client_shift_settings(settings)


def test_prepare_rejects_invalid_format_staff_and_client(environment) -> None:
    _, _, _, _, output = environment
    with pytest.raises(WorkLogError, match="出力形式"):
        output.prepare(CLIENT_ID, date(2026, 4, 1), "invalid", STAFF_ID)
    with pytest.raises(WorkLogError, match="出力担当者"):
        output.prepare(CLIENT_ID, date(2026, 4, 1), "daily_html", "")
    with pytest.raises(WorkLogError, match="クライアント"):
        output.prepare("missing", date(2026, 4, 1), "daily_html", STAFF_ID)


def test_daily_html_and_pdf_history_and_export_status(environment, tmp_path: Path) -> None:
    connection, _repo, common, service, output = environment
    journal = _create(service, 1)
    common.staff.append(StaffRecord("second", "別担当", True))
    service.set_last_saved_staff_id("second")
    html = _render(output)
    target = tmp_path / "日誌.html"
    result = output.save(html, target)
    assert result.sha256 == hashlib.sha256(target.read_bytes()).hexdigest()
    assert result.byte_count == target.stat().st_size
    assert result.page_count is None
    assert service.get_last_saved_staff_id() == STAFF_ID
    assert output.latest_pdf(journal.journal_id) == (None, False)
    assert "2026-04-05 10:02:03" in target.read_text(encoding="utf-8")
    row = connection.execute(
        "SELECT exported_at, exported_by_name, file_name, sha256, warnings_json "
        "FROM journal_exports WHERE export_id = ?",
        (result.export_id,),
    ).fetchone()
    assert row == ("2026-04-05 01:02:03", "担当", "日誌.html", result.sha256, "[]")
    pdf = _render(output, kind="daily_pdf")
    pdf_result = output.save(pdf, tmp_path / "日誌.pdf")
    latest, newer = output.latest_pdf(journal.journal_id)
    assert latest is not None and latest.export_id == pdf_result.export_id and not newer
    service.save_journal(journal.journal_id, [JournalFieldInput("field", "変更", None)], STAFF_ID)
    assert output.latest_pdf(journal.journal_id)[1]
    assert result.revisions == ((date(2026, 4, 1), 1),)


def test_output_dialog_writes_confirmed_output_and_remembers_directory(
    environment, tmp_path, qtbot, monkeypatch
) -> None:
    connection, _, _, service, output = environment
    journal = _create(service, 1)
    directory = OutputDirectory()
    dialog = OutputDialog(
        output, CLIENT_ID, journal.business_date, "daily_html", STAFF_ID, directory
    )
    qtbot.addWidget(dialog)
    dialog.show()
    qtbot.waitUntil(dialog.output_button.isEnabled, timeout=10000)
    assert not dialog.progress_bar.isVisible()
    selected = tmp_path / "out.html"
    defaults = []
    monkeypatch.setattr(
        QFileDialog,
        "getSaveFileName",
        lambda _parent, _title, default, _filter: (defaults.append(default) or str(selected), ""),
    )
    monkeypatch.setattr(QMessageBox, "information", lambda *_args: QMessageBox.StandardButton.Ok)
    monkeypatch.setattr("work_log_mini.ui.output_dialog.utc_now", lambda: NOW)
    dialog.output_button.click()
    qtbot.waitUntil(lambda: selected.exists(), timeout=10000)
    qtbot.waitUntil(lambda: dialog.result() == dialog.DialogCode.Accepted, timeout=10000)
    assert directory.path == tmp_path
    assert defaults[0].endswith("_業務日誌_2026-04-01_v1.html")
    assert "業務日誌" in selected.read_text(encoding="utf-8")
    assert connection.execute("SELECT exported_at FROM journal_exports").fetchone() == (
        "2026-04-05 01:02:03",
    )
    assert output.latest_pdf(journal.journal_id) == (None, False)

    next_dialog = OutputDialog(
        output, CLIENT_ID, journal.business_date, "daily_html", STAFF_ID, directory
    )
    qtbot.addWidget(next_dialog)
    next_dialog.show()
    qtbot.waitUntil(next_dialog.output_button.isEnabled, timeout=10000)
    next_defaults = []
    monkeypatch.setattr(
        QFileDialog,
        "getSaveFileName",
        lambda _parent, _title, default, _filter: (next_defaults.append(default) or "", ""),
    )
    next_dialog.output_button.click()
    assert next_defaults[0].startswith(str(tmp_path))
    next_dialog.reject()


def test_output_confirmation_shows_warnings_missing_and_revoked(environment, qtbot, monkeypatch):
    _, _, _, service, output = environment
    _create(service, 1)
    original = output.complete

    def complete(work):
        return replace(
            original(work),
            warnings=(OutputWarning(date(2026, 4, 1), "天気", "未入力"),),
            revoked=(OutputWarning(date(2026, 4, 1), "検針", "提出許可の取消"),),
        )

    monkeypatch.setattr(output, "complete", complete)
    dialog = OutputDialog(
        output, CLIENT_ID, date(2026, 4, 1), "monthly_pdf", STAFF_ID, OutputDirectory()
    )
    qtbot.addWidget(dialog)
    dialog.show()
    qtbot.waitUntil(lambda: dialog.details.count() > 0, timeout=10000)
    text = "\n".join(dialog.details.item(i).text() for i in range(dialog.details.count()))
    assert "天気" in text and "未入力" in text and "提出許可の取消" in text
    assert "未作成日" in text and "2026-04-02" in text
    assert "担当" in dialog.status.text() and "予想サイズ" in dialog.status.text()
    assert not dialog.output_button.isEnabled()


def test_output_cancel_discards_worker_result(environment, qtbot, monkeypatch):
    connection, _, _, service, output = environment
    _create(service, 1)
    entered, release, finished = Event(), Event(), Event()
    original = output.fetch

    def fetch(plan, *, cancel_event):
        entered.set()
        assert release.wait(10)
        try:
            return original(plan, cancel_event=cancel_event)
        finally:
            finished.set()

    monkeypatch.setattr(output, "fetch", fetch)
    dialog = OutputDialog(
        output, CLIENT_ID, date(2026, 4, 1), "daily_html", STAFF_ID, OutputDirectory()
    )
    qtbot.addWidget(dialog)
    dialog.show()
    qtbot.waitUntil(entered.is_set, timeout=10000)
    assert dialog.progress_bar.isVisible()
    generation = dialog._generation
    dialog.reject()
    assert not dialog.progress_bar.isVisible()
    release.set()
    qtbot.waitUntil(finished.is_set, timeout=10000)
    dialog._finished(generation, object(), None)
    assert dialog._confirmation is None
    assert connection.execute("SELECT COUNT(*) FROM journal_exports").fetchone() == (0,)


def test_stale_worker_response_does_not_clear_active_progress(environment, qtbot, monkeypatch):
    _, _, _, service, output = environment
    journal = _create(service, 1)
    entered, release, finished = Event(), Event(), Event()
    original = output.fetch

    def fetch(plan, *, cancel_event):
        entered.set()
        try:
            assert release.wait(10)
            return original(plan, cancel_event=cancel_event)
        finally:
            finished.set()

    monkeypatch.setattr(output, "fetch", fetch)
    dialog = OutputDialog(
        output, CLIENT_ID, journal.business_date, "daily_html", STAFF_ID, OutputDirectory()
    )
    qtbot.addWidget(dialog)
    dialog.show()
    qtbot.waitUntil(entered.is_set, timeout=10000)
    generation = dialog._generation

    dialog._finished(generation - 1, object(), None)

    assert dialog.progress_bar.isVisible()
    assert dialog._cancel is not None
    release.set()
    qtbot.waitUntil(finished.is_set, timeout=10000)
    qtbot.waitUntil(dialog.output_button.isEnabled, timeout=10000)
    assert not dialog.progress_bar.isVisible()
    dialog.reject()


def test_output_filename_sanitizes_client_name(environment):
    _, _, _, service, output = environment
    _create(service, 1)
    plan = output.prepare(CLIENT_ID, date(2026, 4, 1), "daily_pdf", STAFF_ID)
    monthly_plan = output.prepare(CLIENT_ID, date(2026, 4, 1), "monthly_pdf", STAFF_ID)
    assert _file_name(monthly_plan) == "建物_業務日誌_2026-04.pdf"
    plan = replace(plan, snapshots=(replace(plan.snapshots[0], client_name='A<>:"/\\|?*\n'),))
    assert _file_name(plan) == "A___________業務日誌_2026-04-01_v1.pdf"
    plan = replace(plan, snapshots=(replace(plan.snapshots[0], client_name="CON.txt"),))
    assert _file_name(plan) == "_CON.txt_業務日誌_2026-04-01_v1.pdf"


def test_output_revalidates_revision_after_render(environment, tmp_path, qtbot, monkeypatch):
    connection, _, _, service, output = environment
    journal = _create(service, 1)
    entered, release, finished = Event(), Event(), Event()
    original = output.render

    def render(confirmation, *, allow_warnings, exported_at):
        entered.set()
        try:
            assert release.wait(10)
            return original(confirmation, allow_warnings=allow_warnings, exported_at=exported_at)
        finally:
            finished.set()

    monkeypatch.setattr(output, "render", render)
    destination = tmp_path / "out.html"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_args: (str(destination), ""))
    errors = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _parent, _title, text: errors.append(text))
    dialog = OutputDialog(
        output, CLIENT_ID, journal.business_date, "daily_html", STAFF_ID, OutputDirectory()
    )
    qtbot.addWidget(dialog)
    dialog.show()
    qtbot.waitUntil(dialog.output_button.isEnabled, timeout=10000)
    dialog.output_button.click()
    qtbot.waitUntil(entered.is_set, timeout=10000)
    service.save_journal(journal.journal_id, [JournalFieldInput("field", "変更", None)], STAFF_ID)
    release.set()
    qtbot.waitUntil(finished.is_set, timeout=10000)
    qtbot.waitUntil(lambda: bool(errors), timeout=10000)
    assert "変更" in errors[0]
    assert not destination.exists()
    assert connection.execute("SELECT COUNT(*) FROM journal_exports").fetchone() == (0,)


def test_cancel_during_render_does_not_save(environment, tmp_path, qtbot, monkeypatch):
    connection, _, _, service, output = environment
    journal = _create(service, 1)
    entered, release, finished = Event(), Event(), Event()
    original = output.render

    def render(confirmation, *, allow_warnings, exported_at):
        entered.set()
        try:
            assert release.wait(10)
            return original(confirmation, allow_warnings=allow_warnings, exported_at=exported_at)
        finally:
            finished.set()

    monkeypatch.setattr(output, "render", render)
    destination = tmp_path / "out.html"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_args: (str(destination), ""))
    dialog = OutputDialog(
        output, CLIENT_ID, journal.business_date, "daily_html", STAFF_ID, OutputDirectory()
    )
    qtbot.addWidget(dialog)
    dialog.show()
    qtbot.waitUntil(dialog.output_button.isEnabled, timeout=10000)
    dialog.output_button.click()
    qtbot.waitUntil(entered.is_set, timeout=10000)
    assert dialog.progress_bar.isVisible()
    generation = dialog._generation
    dialog.reject()
    release.set()
    qtbot.waitUntil(finished.is_set, timeout=10000)
    dialog._finished(generation, object(), None)
    assert not destination.exists()
    assert connection.execute("SELECT COUNT(*) FROM journal_exports").fetchone() == (0,)


def test_unexpected_error_is_logged_without_business_data(environment, qtbot, monkeypatch, caplog):
    _, _, _, service, output = environment
    journal = _create(service, 1)
    errors = []
    monkeypatch.setattr(QMessageBox, "critical", lambda _parent, _title, text: errors.append(text))

    def fail(*_args):
        raise RuntimeError("秘密の業務情報")

    monkeypatch.setattr(output, "prepare", fail)
    dialog = OutputDialog(
        output, CLIENT_ID, journal.business_date, "daily_html", STAFF_ID, OutputDirectory()
    )
    qtbot.addWidget(dialog)
    dialog.show()
    qtbot.waitUntil(lambda: bool(errors), timeout=10000)
    assert "秘密の業務情報" not in caplog.text
    assert "RuntimeError" in caplog.text
    assert "失敗" in errors[0]


@pytest.mark.parametrize(
    ("method", "message"),
    [("render", "PDF 出力の実行環境がありません"), ("save", "書き込みに失敗しました")],
)
def test_output_failure_shows_message(environment, tmp_path, qtbot, monkeypatch, method, message):
    _, _, _, service, output = environment
    journal = _create(service, 1)
    destination = tmp_path / "out.pdf"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_args: (str(destination), ""))
    errors = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _parent, _title, text: errors.append(text))

    def fail(*_args, **_kwargs):
        raise WorkLogError(message)

    monkeypatch.setattr(output, method, fail)
    dialog = OutputDialog(
        output, CLIENT_ID, journal.business_date, "daily_pdf", STAFF_ID, OutputDirectory()
    )
    qtbot.addWidget(dialog)
    dialog.show()
    qtbot.waitUntil(dialog.output_button.isEnabled, timeout=10000)
    dialog.output_button.click()
    qtbot.waitUntil(lambda: bool(errors), timeout=10000)
    assert errors == [message]
    assert not destination.exists()


def test_editor_blocks_unsaved_output_and_disables_during_fetch(environment, qtbot, monkeypatch):
    _, _, _, service, output = environment
    journal = _create(service, 1)
    dialog = JournalEditorDialog(
        service,
        journal,
        client_name="建物",
        client_is_active=True,
        staff=service.list_staff(),
        selected_staff_id=STAFF_ID,
        output_service=output,
    )
    qtbot.addWidget(dialog)
    errors = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _parent, _title, text: errors.append(text))
    edit = dialog._value_edits[journal.fields[0].field_id]
    assert isinstance(edit, QPlainTextEdit)
    edit.setPlainText("未保存")
    dialog.html_output_button.click()
    assert errors and "先に保存" in errors[0]
    dialog._weather_cancel_event = Event()
    dialog._refresh_state()
    assert not dialog.html_output_button.isEnabled() and not dialog.pdf_output_button.isEnabled()
    dialog._weather_cancel_event = None
    edit.setPlainText(journal.fields[0].value or "")


def test_editor_and_list_show_output_status(environment, qtbot, tmp_path):
    _, _, _, service, output = environment
    journal = _create(service, 1)
    page = WorkLogPage(service)
    qtbot.addWidget(page)
    previous_month = page.business_date_edit.date().addMonths(-1)
    assert (page.month_edit.date().year(), page.month_edit.date().month()) == (
        previous_month.year(),
        previous_month.month(),
    )
    page.all_period_checkbox.setChecked(True)
    page._apply_journal_search()
    page.set_output_service(output)
    assert "未出力" in page.journal_list.item(0).text()
    output.save(_render(output, kind="daily_pdf"), tmp_path / "out.pdf")
    page._refresh_journal_list()
    assert "v1 出力済み" in page.journal_list.item(0).text()
    dialog = JournalEditorDialog(
        service,
        journal,
        client_name="建物",
        client_is_active=False,
        staff=service.list_staff(),
        selected_staff_id=STAFF_ID,
        output_service=output,
    )
    qtbot.addWidget(dialog)
    assert dialog.html_output_button.isEnabled()
    assert dialog.pdf_output_button.isEnabled()
    assert "最後の PDF" in dialog.header_label.text()
    assert any(
        "値・備考はどちらも" in label.text()
        for label in dialog.field_container.findChildren(QLabel)
    )
    service.save_journal(journal.journal_id, [JournalFieldInput("field", "変更", None)], STAFF_ID)
    page._refresh_journal_list()
    assert "より新しい" in page.journal_list.item(0).text()
    page.journal_search_edit.setText("変更")
    page._apply_journal_search()
    assert "より新しい" in page.journal_list.item(0).text()
    assert page.journal_list.item(0).data(Qt.ItemDataRole.UserRole + 4) is not None


def test_monthly_output_uses_selected_month(environment, qtbot, monkeypatch):
    _, _, _, service, output = environment
    page = WorkLogPage(service)
    qtbot.addWidget(page)
    page.set_output_service(output)
    page.staff_combo.setCurrentIndex(page.staff_combo.findData(STAFF_ID))
    page.month_edit.setDate(QDate(2026, 3, 17))
    captured = {}

    class FakeOutputDialog:
        def __init__(self, *args):
            captured["args"] = args

        def exec(self):
            return 0

    monkeypatch.setattr("work_log_mini.ui.work_log_page.OutputDialog", FakeOutputDialog)
    page.monthly_output_button.click()

    args = captured["args"]
    assert args[:5] == (output, CLIENT_ID, date(2026, 3, 1), "monthly_pdf", STAFF_ID)
    assert args[5] is page._output_directory


def test_real_pdf_renderer_produces_recorded_file(environment, tmp_path: Path) -> None:
    _, repository, _, service, _ = environment
    _create(service, 1)
    output = JournalOutputService(service, repository, WeasyPrintPdfRenderer(), clock=lambda: NOW)
    result = output.save(_render(output, kind="daily_pdf"), tmp_path / "report.pdf")
    reader = PdfReader(tmp_path / "report.pdf")
    assert len(reader.pages) == result.page_count == 1
    assert "業務日誌" in reader.pages[0].extract_text()


def test_monthly_limits_dates_and_records_one_export(environment, tmp_path: Path) -> None:
    connection, _, common, service, output = environment
    first = _create(service, 1)
    third = _create(service, 3)
    _create(service, 6)
    service.create_handover_note("提出しない申し送り", None, STAFF_ID)
    common.clients[0] = common.clients[0].__class__(CLIENT_ID, "建物", 0, False)
    plan = output.prepare(CLIENT_ID, date(2026, 4, 1), "monthly_pdf", STAFF_ID)
    assert [s.journal.business_date for s in plan.snapshots] == [date(2026, 4, 1), date(2026, 4, 3)]
    assert plan.missing_dates == (date(2026, 4, 2), date(2026, 4, 4), date(2026, 4, 5))
    result = output.save(output.render(output.complete(output.fetch(plan))), tmp_path / "month.pdf")
    assert result.revisions == ((date(2026, 4, 1), 1), (date(2026, 4, 3), 1))
    assert connection.execute(
        "SELECT period_start_date, period_end_date FROM journal_exports WHERE export_id = ?",
        (result.export_id,),
    ).fetchone() == ("2026-04-01", "2026-04-05")
    assert connection.execute(
        "SELECT journal_id FROM journal_export_entries WHERE export_id = ? ORDER BY business_date",
        (result.export_id,),
    ).fetchall() == [(first.journal_id,), (third.journal_id,)]
    entries = connection.execute(
        "SELECT business_date, revision, content_hash FROM journal_export_entries "
        "WHERE export_id = ? ORDER BY business_date",
        (result.export_id,),
    ).fetchall()
    assert entries == [
        (
            snapshot.journal.business_date.isoformat(),
            snapshot.journal.revision,
            snapshot.journal.content_hash,
        )
        for snapshot in plan.snapshots
    ]
    history = connection.execute(
        "SELECT * FROM journal_exports WHERE export_id = ?", (result.export_id,)
    ).fetchone()
    assert "提出しない申し送り" not in repr((history, entries))
    with pytest.raises(WorkLogError, match="日誌がありません"):
        output.prepare(CLIENT_ID, date(2026, 5, 1), "monthly_pdf", STAFF_ID)
    with pytest.raises(WorkLogError, match="日誌がありません"):
        output.prepare(CLIENT_ID, date(2026, 3, 1), "monthly_pdf", STAFF_ID)


def test_monthly_photo_history_covers_both_days_and_excludes_private_photo(
    environment, tmp_path: Path
) -> None:
    connection, _, _, service, output = environment
    _create(service, 1)
    _create(service, 2)
    image = io.BytesIO()
    Image.new("RGB", (20, 10), "red").save(image, "JPEG")
    image_data = image.getvalue()
    service.create_incident(
        CLIENT_ID,
        _incident(
            datetime(2026, 4, 1, 23),
            datetime(2026, 4, 2, 1),
            photos=(
                _photo_input(None, image_data, 0, description="公開", include_in_submission=True),
                _photo_input(
                    None, image_data, 1, description="非公開", include_in_submission=False
                ),
            ),
        ),
        STAFF_ID,
    )
    plan = output.prepare(CLIENT_ID, date(2026, 4, 1), "monthly_pdf", STAFF_ID)
    changes = connection.total_changes
    with ThreadPoolExecutor(max_workers=1) as executor:
        work = executor.submit(output.fetch, plan).result()
    assert connection.total_changes == changes
    output_hash = hashlib.sha256(
        work.documents[0].document.incidents[0].photos[0].image_data
    ).hexdigest()
    result = output.save(output.render(output.complete(work)), tmp_path / "month.pdf")
    rows = connection.execute(
        "SELECT journal_id, source_sha256, output_sha256 FROM journal_export_photos "
        "WHERE export_id = ? ORDER BY journal_id",
        (result.export_id,),
    ).fetchall()
    assert len(rows) == 2
    assert {row[0] for row in rows} == {s.journal.journal_id for s in plan.snapshots}
    assert all(row[1:] == (hashlib.sha256(image_data).hexdigest(), output_hash) for row in rows)


@pytest.mark.parametrize(
    "failure", ["revision", "hash", "staff", "history", "replace", "backup", "commit"]
)
def test_failure_rolls_back_history_and_preserves_existing_file(
    environment, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    connection, repository, common, service, output = environment
    journal = _create(service, 1)
    rendered = _render(output)
    destination = tmp_path / "report.html"
    destination.write_bytes(b"old")
    if failure == "revision":
        service.save_journal(
            journal.journal_id, [JournalFieldInput("field", "変更", None)], STAFF_ID
        )
    elif failure == "hash":
        connection.execute(
            "UPDATE journals SET content_hash = ? WHERE journal_id = ?",
            ("a" * 64, journal.journal_id),
        )
    elif failure == "staff":
        common.staff[0] = StaffRecord(STAFF_ID, "担当", False)
    elif failure == "history":

        def fail_history(_record):
            raise WorkLogError("履歴失敗")

        monkeypatch.setattr(repository, "record_export_in_transaction", fail_history)
    elif failure == "replace":
        import work_log_mini.core.output_service as module

        original = module.os.replace
        failed = False

        def fail_replace(source, target):
            nonlocal failed
            if Path(target) == destination and not failed:
                failed = True
                raise OSError("書込失敗")
            return original(source, target)

        monkeypatch.setattr(module.os, "replace", fail_replace)
    elif failure == "backup":
        original_unlink = Path.unlink
        failed = False

        def fail_backup_unlink(path, *args, **kwargs):
            nonlocal failed
            if path.name.startswith(".work-log-backup-") and not failed:
                failed = True
                raise OSError("退避ファイルを準備できません")
            return original_unlink(path, *args, **kwargs)

        monkeypatch.setattr(Path, "unlink", fail_backup_unlink)
    elif failure == "commit":

        def reject_commit(action, arg1, _arg2, _database, _trigger):
            return (
                sqlite3.SQLITE_DENY
                if action == sqlite3.SQLITE_TRANSACTION and arg1 == "COMMIT"
                else sqlite3.SQLITE_OK
            )

        connection.set_authorizer(reject_commit)
    with pytest.raises((WorkLogError, OSError, sqlite3.DatabaseError, BaseExceptionGroup)):
        output.save(rendered, destination)
    connection.set_authorizer(None)
    assert destination.read_bytes() == b"old"
    assert connection.execute("SELECT COUNT(*) FROM journal_exports").fetchone() == (0,)
    assert list(tmp_path.glob(".work-log-*")) == []


def test_restore_failure_reports_both_errors_and_keeps_backup(
    environment, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import work_log_mini.core.output_service as module

    connection, _, _, service, output = environment
    _create(service, 1)
    rendered = _render(output)
    destination = tmp_path / "report.html"
    destination.write_bytes(b"old")
    original = module.os.replace

    def fail_install_and_restore(source, target):
        if Path(target) == destination:
            raise OSError("書込または復旧に失敗")
        return original(source, target)

    monkeypatch.setattr(module.os, "replace", fail_install_and_restore)
    with pytest.raises(BaseExceptionGroup) as error:
        output.save(rendered, destination)
    assert len(error.value.exceptions) == 2
    backups = list(tmp_path.glob(".work-log-backup-*"))
    assert len(backups) == 1 and backups[0].read_bytes() == b"old"
    assert connection.execute("SELECT COUNT(*) FROM journal_exports").fetchone() == (0,)


def test_warning_consent_is_recorded_and_required(environment, tmp_path: Path) -> None:
    connection, repository, common, _, _ = environment
    service = WorkLogService(
        common,
        repository,
        weather_repository=repository,
        meter_reader_factory=lambda _: _Reader(),
        meter_settings_repository=repository,
        clock=lambda: NOW,
    )
    journal = _create(service, 1)
    item = _item(DAILY_ID, "definition", "daily_usage", 0)
    service.save_client_meter_settings(CLIENT_ID, SERIES_ID, [DAILY_ID], [item])
    staged = service.merge_meter_import(journal.journal_id, [], [_import_candidate(item, "0")])
    service.save_journal(
        journal.journal_id, [JournalFieldInput("field", None, None)], STAFF_ID, staged
    )
    unavailable = WorkLogService(
        common,
        repository,
        weather_repository=repository,
        meter_settings_repository=repository,
        clock=lambda: NOW,
    )
    output = JournalOutputService(unavailable, repository, Renderer(), clock=lambda: NOW)
    confirmation = output.complete(
        output.fetch(output.prepare(CLIENT_ID, date(2026, 4, 1), "daily_html", STAFF_ID))
    )
    assert [(warning.item, warning.reason) for warning in confirmation.warnings] == [
        (item.label, "取得失敗")
    ]
    with pytest.raises(WorkLogError, match="警告"):
        output.render(confirmation)
    result = output.save(output.render(confirmation, allow_warnings=True), tmp_path / "report.html")
    row = connection.execute(
        "SELECT warnings_json FROM journal_exports WHERE export_id = ?", (result.export_id,)
    ).fetchone()
    assert json.loads(row[0]) == [
        {"business_date": "2026-04-01", "item": item.label, "reason": "取得失敗"}
    ]


def test_monthly_shift_output_reads_once_and_uses_saved_snapshot(environment) -> None:
    _connection, repository, common, _, _ = environment
    reader = _ShiftReader(
        {
            date(2026, 4, 1): _shift_day(date(2026, 4, 1), name="新氏名"),
            date(2026, 4, 2): _shift_day(date(2026, 4, 2)),
            date(2026, 4, 3): _shift_day(date(2026, 4, 3)),
        }
    )
    service = WorkLogService(
        common, repository, weather_repository=repository, shift_reader=reader, clock=lambda: NOW
    )
    first = _create(service, 1)
    _create(service, 2)
    opted_out = _create(service, 3)
    _store_shift_snapshot(repository, first.journal_id, _shift_day(date(2026, 4, 1)))
    _enable_shift_for_client(service)
    with repository.transaction():
        repository.set_journal_shift_auto_import_opt_out(
            opted_out.journal_id, "2026-04-05 00:00:00"
        )
    renderer = Renderer()
    output = JournalOutputService(service, repository, renderer, clock=lambda: NOW)

    plan = output.prepare(CLIENT_ID, date(2026, 4, 1), "monthly_pdf", STAFF_ID)
    confirmation = output.complete(output.fetch(plan))
    rendered = output.render(confirmation, allow_warnings=True)

    assert reader.calls == [(date(2026, 4, 1), date(2026, 4, 3))]
    assert [(warning.business_date, warning.reason) for warning in confirmation.warnings] == [
        (date(2026, 4, 1), "差分あり"),
        (date(2026, 4, 2), "シフト未取込"),
    ]
    assert "旧氏名" in renderer.html[0]
    assert "新氏名" not in renderer.html[0]
    assert rendered.confirmation.work.documents[0].document.shift_roster == "日勤: 旧氏名"


def test_unconfirmed_shift_warning_is_independent_of_kept_diff(environment) -> None:
    _connection, repository, common, _, _ = environment
    reader = _ShiftReader({date(2026, 4, 1): _shift_day(date(2026, 4, 1))})
    service = WorkLogService(
        common, repository, weather_repository=repository, shift_reader=reader, clock=lambda: NOW
    )
    journal = _create(service, 1)
    unconfirmed = _shift_day(date(2026, 4, 1), unconfirmed=True)
    _store_shift_snapshot(repository, journal.journal_id, unconfirmed)
    with repository.transaction():
        repository.create_journal_shift_review(
            journal.journal_id,
            selection="kept",
            comparison_state="changed",
            reviewed_snapshot_hash=unconfirmed.daily_content_hash,
            reviewed_latest_hash=reader.days[date(2026, 4, 1)].daily_content_hash,
            staff_id=STAFF_ID,
            staff_name="担当",
            reviewed_at="2026-04-05 00:00:00",
        )
    output = JournalOutputService(service, repository, Renderer(), clock=lambda: NOW)

    confirmation = output.complete(
        output.fetch(output.prepare(CLIENT_ID, date(2026, 4, 1), "daily_html", STAFF_ID))
    )

    assert [(warning.item, warning.reason) for warning in confirmation.warnings] == [
        ("勤務者 (シフト)", "シフト未確定")
    ]


def test_shift_output_reports_read_failure_and_disabled_integration(environment) -> None:
    _connection, repository, common, _, _ = environment
    journal = _create(
        WorkLogService(common, repository, weather_repository=repository, clock=lambda: NOW), 1
    )
    _store_shift_snapshot(repository, journal.journal_id, _shift_day(date(2026, 4, 1)))
    failing_service = WorkLogService(
        common,
        repository,
        weather_repository=repository,
        shift_reader=_ShiftReader({}, error=True),
        clock=lambda: NOW,
    )
    failing_output = JournalOutputService(
        failing_service, repository, Renderer(), clock=lambda: NOW
    )
    failed = failing_output.complete(
        failing_output.fetch(
            failing_output.prepare(CLIENT_ID, date(2026, 4, 1), "daily_html", STAFF_ID)
        )
    )
    assert [(warning.item, warning.reason) for warning in failed.warnings] == [
        ("勤務者 (シフト)", "取得失敗")
    ]

    _create(WorkLogService(common, repository, weather_repository=repository, clock=lambda: NOW), 2)
    disabled_service = WorkLogService(
        common, repository, weather_repository=repository, clock=lambda: NOW
    )
    _enable_shift_for_client(disabled_service)
    disabled_output = JournalOutputService(
        disabled_service, repository, Renderer(), clock=lambda: NOW
    )
    disabled = disabled_output.complete(
        disabled_output.fetch(
            disabled_output.prepare(CLIENT_ID, date(2026, 4, 1), "monthly_pdf", STAFF_ID)
        )
    )
    assert [(warning.item, warning.reason) for warning in disabled.warnings] == [
        ("勤務者 (シフト)", "再比較不能")
    ]


@pytest.mark.parametrize("change", ["setting", "snapshot", "review"])
def test_shift_state_change_invalidates_output_plan(environment, change: str) -> None:
    _connection, repository, common, _, _ = environment
    reader = _ShiftReader({date(2026, 4, 1): _shift_day(date(2026, 4, 1))})
    service = WorkLogService(
        common, repository, weather_repository=repository, shift_reader=reader, clock=lambda: NOW
    )
    journal = _create(service, 1)
    _store_shift_snapshot(repository, journal.journal_id, _shift_day(date(2026, 4, 1)))
    output = JournalOutputService(service, repository, Renderer(), clock=lambda: NOW)
    plan = output.prepare(CLIENT_ID, date(2026, 4, 1), "daily_html", STAFF_ID)
    work = output.fetch(plan)
    if change == "setting":
        _enable_shift_for_client(service)
    elif change == "snapshot":
        _store_shift_snapshot(
            repository, journal.journal_id, _shift_day(date(2026, 4, 1), name="更新氏名")
        )
    else:
        with repository.transaction():
            repository.create_journal_shift_review(
                journal.journal_id,
                selection="kept",
                comparison_state="changed",
                reviewed_snapshot_hash="a" * 64,
                reviewed_latest_hash="b" * 64,
                staff_id=STAFF_ID,
                staff_name="担当",
                reviewed_at="2026-04-05 00:00:00",
            )

    with pytest.raises(WorkLogError, match="変更"):
        output.complete(work)


@pytest.mark.parametrize("revoke_before_prepare", [False, True])
@pytest.mark.parametrize("reader_kind", ["unavailable", "other_series", "deleted"])
def test_revoked_permission_blocks_export_even_when_meter_reader_fails(
    environment, revoke_before_prepare: bool, reader_kind: str
) -> None:
    from dataclasses import replace

    connection, repository, common, _, _ = environment
    service = WorkLogService(
        common,
        repository,
        weather_repository=repository,
        meter_reader_factory=lambda _: _Reader(),
        meter_settings_repository=repository,
        clock=lambda: NOW,
    )
    journal = _create(service, 1)
    item = _item(DAILY_ID, "definition", "daily_usage", 0)
    service.save_client_meter_settings(CLIENT_ID, SERIES_ID, [DAILY_ID], [item])
    staged = service.merge_meter_import(journal.journal_id, [], [_import_candidate(item, "0")])
    service.save_journal(
        journal.journal_id, [JournalFieldInput("field", None, None)], STAFF_ID, staged
    )

    class OtherSeriesReader(_Reader):
        def describe(self):
            return replace(super().describe(), source_series_id="other-series")

    class DeletedReader(_Reader):
        def list_catalog(self):
            return replace(super().list_catalog(), definitions=())

    factories = {
        "unavailable": None,
        "other_series": lambda _: OtherSeriesReader(),
        "deleted": lambda _: DeletedReader(),
    }
    unavailable = WorkLogService(
        common,
        repository,
        weather_repository=repository,
        meter_settings_repository=repository,
        meter_reader_factory=factories[reader_kind],
        clock=lambda: NOW,
    )
    output = JournalOutputService(unavailable, repository, Renderer(), clock=lambda: NOW)
    if revoke_before_prepare:
        service.delete_client_meter_permission(CLIENT_ID, SERIES_ID, DAILY_ID)
    plan = output.prepare(CLIENT_ID, journal.business_date, "daily_html", STAFF_ID)
    changes = connection.total_changes
    work = output.fetch(plan)
    assert connection.total_changes == changes
    if not revoke_before_prepare:
        service.delete_client_meter_permission(CLIENT_ID, SERIES_ID, DAILY_ID)
    confirmation = output.complete(work)
    assert [(w.business_date, w.item) for w in confirmation.revoked] == [
        (journal.business_date, item.label)
    ]
    expected_reason = "取得失敗" if reader_kind == "unavailable" else "取得元で削除・無効化"
    assert [(w.item, w.reason) for w in confirmation.warnings] == [(item.label, expected_reason)]
    with pytest.raises(WorkLogError, match="提出許可"):
        output.render(confirmation, allow_warnings=True)
    assert unavailable.get_journal_meter_items(journal.journal_id) == staged
    assert connection.execute("SELECT COUNT(*) FROM journal_exports").fetchone() == (0,)


def test_permission_revoked_after_render_blocks_save(environment, tmp_path: Path) -> None:
    connection, repository, common, _, _ = environment
    service = WorkLogService(
        common,
        repository,
        weather_repository=repository,
        meter_reader_factory=lambda _: _Reader(),
        meter_settings_repository=repository,
        clock=lambda: NOW,
    )
    journal = _create(service, 1)
    item = _item(DAILY_ID, "definition", "daily_usage", 0)
    service.save_client_meter_settings(CLIENT_ID, SERIES_ID, [DAILY_ID], [item])
    staged = service.merge_meter_import(journal.journal_id, [], [_import_candidate(item, "0")])
    service.save_journal(
        journal.journal_id, [JournalFieldInput("field", None, None)], STAFF_ID, staged
    )
    unavailable = WorkLogService(
        common,
        repository,
        weather_repository=repository,
        meter_settings_repository=repository,
        clock=lambda: NOW,
    )
    output = JournalOutputService(unavailable, repository, Renderer(), clock=lambda: NOW)
    confirmation = output.complete(
        output.fetch(output.prepare(CLIENT_ID, journal.business_date, "daily_html", STAFF_ID))
    )
    rendered = output.render(confirmation, allow_warnings=True)
    service.delete_client_meter_permission(CLIENT_ID, SERIES_ID, DAILY_ID)
    target = tmp_path / "report.html"
    target.write_bytes(b"old")
    with pytest.raises(WorkLogError, match="提出許可"):
        output.save(rendered, target)
    assert target.read_bytes() == b"old"
    assert connection.execute("SELECT COUNT(*) FROM journal_exports").fetchone() == (0,)


def test_formula_permission_uses_saved_version_sources_when_catalog_is_unavailable(
    environment,
) -> None:
    _, repository, common, _, _ = environment
    service = WorkLogService(
        common,
        repository,
        weather_repository=repository,
        meter_reader_factory=lambda _: _Reader(),
        meter_settings_repository=repository,
        clock=lambda: NOW,
    )
    journal = _create(service, 1)
    item = _item(FORMULA_ID, "formula", "period_total", 0)
    sources = (DAILY_ID, WEEKLY_ID, RAW_ID)
    service.save_client_meter_settings(CLIENT_ID, SERIES_ID, list(sources), [item])
    value = MeterPublicValue(
        MeterPublicTargetType.FORMULA,
        FORMULA_ID,
        MeterPublicValueKind.PERIOD_TOTAL,
        MeterPublicValueStatus.CONFIRMED,
        Decimal("10"),
        "kWh",
        2,
        date(2026, 4, 1),
        date(2026, 4, 2),
        used_measurement_definition_ids=sources,
        used_formula_versions=(
            MeterPublicUsedFormulaVersion(FORMULA_ID, date(2026, 1, 1), sources),
        ),
    )
    candidate = MeterImportPreviewItem(
        item, MeterPublicApiDescription(SERIES_ID, 9), "operational", value, None
    )
    staged = service.merge_meter_import(journal.journal_id, [], [candidate])
    service.save_journal(
        journal.journal_id, [JournalFieldInput("field", None, None)], STAFF_ID, staged
    )
    service.delete_client_meter_permission(CLIENT_ID, SERIES_ID, RAW_ID)
    common.clients[0] = common.clients[0].__class__(CLIENT_ID, "建物", 0, False)
    unavailable = WorkLogService(
        common,
        repository,
        weather_repository=repository,
        meter_settings_repository=repository,
        clock=lambda: NOW,
    )
    output = JournalOutputService(unavailable, repository, Renderer(), clock=lambda: NOW)
    plan = output.prepare(CLIENT_ID, journal.business_date, "daily_html", STAFF_ID)
    confirmation = output.complete(output.fetch(plan))
    assert [(warning.business_date, warning.item) for warning in confirmation.revoked] == [
        (journal.business_date, item.label)
    ]
    with pytest.raises(WorkLogError, match="提出許可"):
        output.render(confirmation, allow_warnings=True)


def test_confirmed_missing_meter_source_does_not_warn(environment) -> None:
    from dataclasses import replace

    _, repository, common, _, _ = environment
    service = WorkLogService(
        common,
        repository,
        weather_repository=repository,
        meter_reader_factory=lambda _: _Reader(),
        meter_settings_repository=repository,
        clock=lambda: NOW,
    )
    journal = _create(service, 1)
    item = _item(DAILY_ID, "definition", "daily_usage", 0)
    service.save_client_meter_settings(CLIENT_ID, SERIES_ID, [DAILY_ID], [item])
    staged = service.merge_meter_import(journal.journal_id, [], [_import_candidate(item, "0")])
    service.save_journal(
        journal.journal_id, [JournalFieldInput("field", None, None)], STAFF_ID, staged
    )

    class OtherSeriesReader(_Reader):
        def describe(self):
            return replace(super().describe(), source_series_id="other-series")

    service._meter_reader_factory = lambda _: OtherSeriesReader()
    comparison = service.recompare_journal_meter_items(journal.journal_id)[0]
    service.keep_journal_meter_item(journal.journal_id, comparison, STAFF_ID)
    output = JournalOutputService(service, repository, Renderer(), clock=lambda: NOW)
    confirmation = output.complete(
        output.fetch(output.prepare(CLIENT_ID, journal.business_date, "daily_html", STAFF_ID))
    )
    assert not confirmation.warnings
    assert not confirmation.revoked


def test_weather_pending_and_missing_exclude_hidden_and_unobserved(environment) -> None:
    connection, repository, common, _, _ = environment
    now = [NOW]
    value = ["20"]
    failed = [False]
    fields = frozenset(
        {
            WeatherField.TEMPERATURE_MAX,
            WeatherField.TEMPERATURE_MIN,
            WeatherField.TEMPERATURE_AVERAGE,
            WeatherField.PRECIPITATION_TOTAL,
        }
    )

    class Fetcher:
        def fetch_daily_page(self, station, year, month, **_kwargs):
            if failed[0]:
                raise WeatherFetchError("通信失敗")
            return JmaDailyPage(
                "京都",
                station.station_kind,
                year,
                month,
                fields,
                frozenset(),
                (
                    JmaDailyRecord(
                        1, {field: normalize_weather_value(value[0], field) for field in fields}
                    ),
                ),
            )

    service = WorkLogService(
        common,
        repository,
        weather_repository=repository,
        weather_fetcher=Fetcher(),
        clock=lambda: now[0],
    )
    repository.insert_weather_station(
        WeatherStationRecord(
            WEATHER_STATION_ID,
            JmaStationReference(JmaStationKind.OBSERVATORY, "61", "47772"),
            "京都",
            "京都",
            fields,
            "2026-04-01 00:00:00",
            True,
        )
    )
    service.save_client_weather_stations(CLIENT_ID, None, WEATHER_STATION_ID)
    service.save_client_weather_hidden_items(
        CLIENT_ID, frozenset({WeatherField.TEMPERATURE_AVERAGE})
    )
    journal = _create(service, 1)
    fetch_plan = service.prepare_journal_weather_fetch(
        journal.journal_id, (WeatherField.TEMPERATURE_MAX,)
    )
    fetched = service.stage_journal_weather(fetch_plan, service.fetch_journal_weather(fetch_plan))
    service.save_journal(
        journal.journal_id,
        [JournalFieldInput("field", None, None)],
        STAFF_ID,
        fetched_weather=fetched,
        weather_inputs={WeatherField.PRECIPITATION_TOTAL: "3"},
    )
    now[0] = datetime(2026, 4, 1, 1, tzinfo=UTC)
    output = JournalOutputService(service, repository, Renderer(), clock=lambda: now[0])
    plan = output.prepare(CLIENT_ID, journal.business_date, "daily_html", STAFF_ID)
    changes = connection.total_changes
    work = output.fetch(plan)
    assert connection.total_changes == changes
    confirmation = output.complete(work)
    assert {(warning.item, warning.reason) for warning in confirmation.warnings} == {
        ("最高気温", "比較保留"),
        ("最低気温", "未入力"),
    }
    now[0] = NOW
    value[0] = "21"
    service._weather_page_cache.clear()
    plan = output.prepare(CLIENT_ID, journal.business_date, "daily_html", STAFF_ID)
    with ThreadPoolExecutor(max_workers=1) as executor:
        work = executor.submit(output.fetch, plan).result()
    confirmation = output.complete(work)
    assert {(warning.item, warning.reason) for warning in confirmation.warnings} == {
        ("最高気温", "差分あり"),
        ("最低気温", "未入力"),
    }
    comparison = service.complete_journal_weather_comparison(
        plan.weather_plans[0], work.weather_results[0] or ()
    )[0]
    service.keep_journal_weather_item(journal.journal_id, comparison, STAFF_ID)
    plan = output.prepare(CLIENT_ID, journal.business_date, "daily_html", STAFF_ID)
    confirmation = output.complete(output.fetch(plan))
    assert {(warning.item, warning.reason) for warning in confirmation.warnings} == {
        ("最低気温", "未入力"),
    }
    failed[0] = True
    service._weather_page_cache.clear()
    plan = output.prepare(CLIENT_ID, journal.business_date, "daily_html", STAFF_ID)
    confirmation = output.complete(output.fetch(plan))
    assert {(warning.item, warning.reason) for warning in confirmation.warnings} == {
        ("最高気温", "取得失敗"),
        ("最低気温", "未入力"),
    }
