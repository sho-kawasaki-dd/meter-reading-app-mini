from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import UTC, date, datetime
from io import BytesIO
from threading import Event

import pytest
from PIL import Image
from PySide6.QtCore import QDate, QMimeData, QPointF, Qt, QTime, QTimer, QUrl
from PySide6.QtGui import QColor, QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QTableWidgetItem,
    QWidget,
)

from building_manager_mini.ui.application_host import ApplicationHostWindow
from work_log_mini.core.content_hash import calculate_content_hash
from work_log_mini.core.contracts import (
    ClientRecord,
    ClientShiftSettingRecord,
    HandoverHistoryRecord,
    HandoverNoteRecord,
    IncidentInput,
    IncidentPhotoRecord,
    IncidentRecord,
    IncidentStaffRecord,
    JournalFieldInput,
    JournalFieldRecord,
    JournalListRecord,
    JournalMeterComparisonState,
    JournalMeterItemComparison,
    JournalMeterItemRecord,
    JournalMeterItemReviewInput,
    JournalRecord,
    JournalSearchHit,
    JournalSearchMatch,
    JournalSearchQuery,
    JournalShiftSnapshotRecord,
    MeterImportPreviewItem,
    ProcessedPhoto,
    StaffRecord,
    TemplateFieldRecord,
)
from work_log_mini.core.errors import IncidentConfirmationRequired, WorkLogError
from work_log_mini.core.jma_daily_parser import WeatherField
from work_log_mini.core.jma_station_url import JmaStationKind, JmaStationReference
from work_log_mini.core.photos import process_photo
from work_log_mini.core.shift_contracts import (
    JournalShiftComparison,
    JournalShiftComparisonState,
    JournalShiftReviewInput,
)
from work_log_mini.core.weather_contracts import (
    JournalWeatherContext,
    JournalWeatherFetchedItem,
    JournalWeatherFetchPlan,
    JournalWeatherFetchResult,
    JournalWeatherFetchTarget,
    JournalWeatherItemComparison,
    JournalWeatherItemRecord,
    JournalWeatherItemReviewInput,
    WeatherStationRecord,
)
from work_log_mini.core.weather_values import serialize_manual_weather_value
from work_log_mini.ui.handover_dialog import HandoverDialog
from work_log_mini.ui.incident_dialog import IncidentEditorDialog
from work_log_mini.ui.journal_editor_dialog import JournalEditorDialog
from work_log_mini.ui.settings_dialog import WorkLogSettingsDialog
from work_log_mini.ui.shift_settings_dialog import ShiftSettingsDialog
from work_log_mini.ui.template_dialog import TemplateEditorDialog
from work_log_mini.ui.work_log_page import WorkLogPage, _search_hit_display_line


class Service:
    def __init__(self) -> None:
        self.clients = [
            ClientRecord("client", "建物", 0, True),
            ClientRecord("inactive", "旧建物", 1, False),
        ]
        self.journals = [
            JournalListRecord("journal", date(2026, 4, 1), 1, "2026-04-01 00:00:00", "担当")
        ]
        self.other_journals: list[JournalListRecord] = []
        self.list_journal_clients: list[str] = []
        self.search_journal_queries: list[JournalSearchQuery] = []
        self.search_hits: list[JournalSearchHit] = []
        self.search_error: WorkLogError | None = None
        self.incidents: list[IncidentRecord] = []
        self.max_photo_count = 10
        self.handover_notes: list[HandoverNoteRecord] = []
        self.handover_reads: dict[tuple[str, str], str] = {}
        self.last_saved_staff_id: str | None = "staff"
        self.last_viewed_staff_id: str | None = "staff"
        self.journal_reads = 0
        self.journal = JournalRecord(
            "journal",
            "client",
            date(2026, 4, 1),
            1,
            "a" * 64,
            "2026-04-01 00:00:00",
            "担当",
            (JournalFieldRecord("field", "作業内容", "text", 0, "点検", None),),
        )
        self.meter_items: list[JournalMeterItemRecord] = []
        self.weather_items: dict[WeatherField, JournalWeatherItemRecord] = {}
        self.hidden_weather_items: frozenset[WeatherField] = frozenset()
        self.shift_snapshot: JournalShiftSnapshotRecord | None = None
        self.shift_opted_out = False
        self.shift_enabled = False
        self.shift_fetch_calls = 0
        self.shift_fetch_result: JournalShiftSnapshotRecord | None = None
        self.shift_comparison_result: JournalShiftComparison | None = None
        self.shift_review: JournalShiftReviewInput | None = None
        self.shift_keep_calls = 0
        self.shift_recompare_calls = 0
        self.shift_client_settings: dict[str, bool] = {}

    def business_timezone_name(self) -> str:
        return "Asia/Tokyo"

    @property
    def shift_integration_enabled(self) -> bool:
        return self.shift_enabled

    def get_client_shift_setting(self, client_id: str) -> bool:
        return self.shift_client_settings.get(client_id, False)

    def list_client_shift_settings(self) -> tuple[ClientShiftSettingRecord, ...]:
        return tuple(
            ClientShiftSettingRecord(
                client.client_id,
                client.display_name,
                client.is_active,
                self.shift_client_settings.get(client.client_id, False),
            )
            for client in self.clients
        )

    def save_client_shift_settings(self, settings: Sequence[ClientShiftSettingRecord]) -> None:
        self.shift_client_settings = {
            setting.client_id: setting.include_in_daily_report for setting in settings
        }

    def get_journal_shift_snapshot(self, journal_id: str) -> JournalShiftSnapshotRecord | None:
        del journal_id
        return self.shift_snapshot

    def is_journal_shift_auto_import_opted_out(self, journal_id: str) -> bool:
        del journal_id
        return self.shift_opted_out

    def fetch_journal_shift_snapshot(self, journal_id: str) -> JournalShiftSnapshotRecord:
        del journal_id
        self.shift_fetch_calls += 1
        if self.shift_fetch_result is None:
            raise WorkLogError("シフト取得は未対応です。")
        return self.shift_fetch_result

    def recompare_journal_shift_snapshot(self, journal_id: str) -> JournalShiftComparison:
        del journal_id
        self.shift_recompare_calls += 1
        if self.shift_comparison_result is None:
            raise WorkLogError("シフト比較は未対応です。")
        if self.shift_keep_calls:
            return replace(self.shift_comparison_result, confirmed=True)
        return self.shift_comparison_result

    def stage_latest_shift_snapshot(
        self, journal_id: str, comparison: JournalShiftComparison
    ) -> tuple[JournalShiftSnapshotRecord, JournalShiftReviewInput]:
        del journal_id, comparison
        if self.shift_fetch_result is None or self.shift_review is None:
            raise WorkLogError("シフト更新は未対応です。")
        return self.shift_fetch_result, self.shift_review

    def keep_journal_shift_snapshot(
        self, journal_id: str, comparison: JournalShiftComparison, staff_id: str
    ) -> None:
        del journal_id, comparison, staff_id
        self.shift_keep_calls += 1

    def get_journal_weather_items(self, journal_id: str) -> list[JournalWeatherItemRecord]:
        del journal_id
        return list(self.weather_items.values())

    def get_journal_weather_hidden_items(self, journal_id: str) -> frozenset[WeatherField]:
        del journal_id
        return self.hidden_weather_items

    def get_journal_weather_context(self, journal_id: str) -> JournalWeatherContext:
        del journal_id
        return JournalWeatherContext(
            datetime(2026, 4, 2, tzinfo=UTC), False, 60_000, None, None, ()
        )

    def prepare_journal_weather_fetch(
        self,
        journal_id: str,
        fields: tuple[WeatherField, ...] | None = None,
        *,
        include_manual_references: bool = False,
    ) -> JournalWeatherFetchPlan:
        del journal_id, fields, include_manual_references
        raise NotImplementedError

    def fetch_journal_weather(
        self,
        plan: JournalWeatherFetchPlan,
        *,
        cancel_event: Event | None = None,
        force_refresh: bool = True,
    ) -> tuple[JournalWeatherFetchResult, ...]:
        del plan, cancel_event, force_refresh
        return ()

    def prepare_journal_weather_comparison(self, journal_id: str) -> JournalWeatherFetchPlan:
        return JournalWeatherFetchPlan(
            journal_id, self.journal.business_date, datetime(2026, 4, 2, tzinfo=UTC), 0, (), False
        )

    def complete_journal_weather_comparison(
        self,
        plan: JournalWeatherFetchPlan,
        results: tuple[JournalWeatherFetchResult, ...],
    ) -> tuple[JournalWeatherItemComparison, ...]:
        del plan, results
        return ()

    def keep_journal_weather_item(
        self,
        journal_id: str,
        comparison: JournalWeatherItemComparison,
        staff_id: str,
    ) -> None:
        del journal_id, comparison, staff_id
        raise WorkLogError("テスト用サービスでは確認を記録できません。")

    def stage_journal_weather(
        self, plan: JournalWeatherFetchPlan, results: tuple[JournalWeatherFetchResult, ...]
    ) -> tuple[JournalWeatherFetchedItem, ...]:
        raise NotImplementedError

    def get_journal_meter_items(self, journal_id: str) -> list[JournalMeterItemRecord]:
        del journal_id
        return list(self.meter_items)

    def recompare_journal_meter_items(
        self, journal_id: str
    ) -> tuple[JournalMeterItemComparison, ...]:
        del journal_id
        return ()

    def stage_latest_meter_item(
        self, journal_id: str, comparison: JournalMeterItemComparison
    ) -> tuple[JournalMeterItemRecord, JournalMeterItemReviewInput]:
        del journal_id, comparison
        raise WorkLogError("テスト用サービスでは最新値を更新できません。")

    def keep_journal_meter_item(
        self, journal_id: str, comparison: JournalMeterItemComparison, staff_id: str
    ) -> None:
        del journal_id, comparison, staff_id
        raise WorkLogError("テスト用サービスでは確認を記録できません。")

    def preview_meter_import(self, journal_id: str) -> tuple[MeterImportPreviewItem, ...]:
        del journal_id
        return ()

    def merge_meter_import(
        self,
        journal_id: str,
        current: list[JournalMeterItemRecord],
        selected: tuple[MeterImportPreviewItem, ...],
    ) -> list[JournalMeterItemRecord]:
        del journal_id, selected
        return list(current)

    def format_meter_item(self, value_json: str, value_kind: str) -> str:
        del value_json, value_kind
        return "検針値"

    def format_meter_preview(self, preview: MeterImportPreviewItem) -> str:
        del preview
        return "検針値"

    def get_max_photo_count(self) -> int:
        return self.max_photo_count

    def set_max_photo_count(self, count: int) -> None:
        if type(count) is not int or not 1 <= count <= 50:
            raise WorkLogError("写真の上限枚数は 1〜50 枚で設定してください。")
        self.max_photo_count = count

    def list_handover_notes(
        self,
        staff_id: str | None,
        *,
        include_completed: bool = False,
        search_text: str = "",
    ) -> list[HandoverNoteRecord]:
        return [
            replace(
                note,
                read_at=self.handover_reads.get((note.note_id, staff_id))
                if staff_id is not None
                else None,
            )
            for note in self.handover_notes
            if note.state == "open" or (include_completed and note.state == "completed")
            if search_text.casefold() in note.content.casefold()
        ]

    def count_unread_handover_notes(self, staff_id: str) -> int:
        return sum(
            note.state == "open" and (note.note_id, staff_id) not in self.handover_reads
            for note in self.handover_notes
        )

    def create_handover_note(
        self, content: str, due_date: date | None, staff_id: str
    ) -> HandoverNoteRecord:
        note = HandoverNoteRecord(
            "new-note",
            content.strip(),
            due_date,
            "open",
            1,
            "担当",
            "2026-04-01 01:00:00",
            None,
            None,
            None,
            None,
            None,
            (
                HandoverHistoryRecord(
                    1,
                    content.strip(),
                    "open",
                    due_date,
                    "担当",
                    "2026-04-01 01:00:00",
                ),
            ),
        )
        self.handover_notes.append(note)
        self.handover_reads[(note.note_id, staff_id)] = "2026-04-01 01:00:00"
        return note

    def update_handover_note(
        self, note_id: str, content: str, due_date: date | None, staff_id: str
    ) -> HandoverNoteRecord:
        del staff_id
        note = self._find_handover(note_id)
        history = note.history + (
            HandoverHistoryRecord(
                len(note.history) + 1,
                note.content,
                note.state,
                note.due_date,
                "担当",
                "2026-04-01 02:00:00",
            ),
        )
        updated = replace(
            note,
            content=content.strip(),
            due_date=due_date,
            content_version=note.content_version + (note.content != content.strip()),
            history=history,
        )
        self._replace_handover(updated)
        return updated

    def complete_handover_note(self, note_id: str, staff_id: str) -> None:
        del staff_id
        note = self._find_handover(note_id)
        self._replace_handover(
            replace(
                note,
                state="completed",
                completed_by_name="担当",
                completed_at="2026-04-01 03:00:00",
            )
        )

    def reopen_handover_note(self, note_id: str, staff_id: str) -> None:
        del staff_id
        self._replace_handover(
            replace(
                self._find_handover(note_id),
                state="open",
                completed_by_name=None,
                completed_at=None,
            )
        )

    def delete_handover_note(self, note_id: str, staff_id: str) -> None:
        del staff_id
        self._replace_handover(
            replace(
                self._find_handover(note_id),
                state="deleted",
                deleted_by_name="担当",
                deleted_at="2026-04-01 04:00:00",
            )
        )

    def mark_handover_note_read(self, note_id: str, staff_id: str) -> None:
        self.handover_reads[(note_id, staff_id)] = "2026-04-01 05:00:00"

    def get_last_viewed_staff_id(self) -> str | None:
        return self.last_viewed_staff_id

    def set_last_viewed_staff_id(self, staff_id: str) -> None:
        self.last_viewed_staff_id = staff_id

    def _find_handover(self, note_id: str) -> HandoverNoteRecord:
        return next(note for note in self.handover_notes if note.note_id == note_id)

    def _replace_handover(self, updated: HandoverNoteRecord) -> None:
        self.handover_notes = [
            updated if note.note_id == updated.note_id else note for note in self.handover_notes
        ]

    def list_clients(self) -> list[ClientRecord]:
        return self.clients

    def list_staff(self) -> list[StaffRecord]:
        return [StaffRecord("staff", "担当", True)]

    def list_incident_staff(self) -> list[StaffRecord]:
        return [StaffRecord("staff", "担当", True), StaffRecord("inactive-staff", "元担当", False)]

    def list_incidents(self, client_id: str, business_date: date) -> list[IncidentRecord]:
        del client_id, business_date
        return self.incidents

    def create_incident(
        self,
        client_id: str,
        incident: IncidentInput,
        staff_id: str,
        *,
        confirm_long_duration: bool = False,
    ) -> IncidentRecord:
        assert client_id == "client"
        assert staff_id == "staff"
        del confirm_long_duration
        record = IncidentRecord(
            "incident",
            incident.starts_at,
            incident.ends_at,
            incident.content,
            tuple(IncidentStaffRecord(item, "担当", True) for item in incident.staff_ids),
            tuple(
                IncidentPhotoRecord(
                    photo.photo_id or f"photo-{index}",
                    photo.processed_photo,
                    photo.description,
                    photo.include_in_submission,
                    index,
                )
                for index, photo in enumerate(incident.photos)
            ),
        )
        self.incidents.append(record)
        self._advance_journal_revision()
        return record

    def update_incident(
        self,
        incident_id: str,
        incident: IncidentInput,
        staff_id: str,
        *,
        confirm_long_duration: bool = False,
    ) -> IncidentRecord:
        assert incident_id == "incident"
        assert staff_id == "staff"
        del confirm_long_duration
        record = IncidentRecord(
            incident_id,
            incident.starts_at,
            incident.ends_at,
            incident.content,
            tuple(IncidentStaffRecord(item, "担当", True) for item in incident.staff_ids),
            tuple(
                IncidentPhotoRecord(
                    photo.photo_id or f"photo-{index}",
                    photo.processed_photo,
                    photo.description,
                    photo.include_in_submission,
                    index,
                )
                for index, photo in enumerate(incident.photos)
            ),
        )
        self.incidents = [record]
        self._advance_journal_revision()
        return record

    def delete_incident(self, incident_id: str, staff_id: str) -> None:
        assert incident_id == "incident"
        assert staff_id == "staff"
        self.incidents.clear()
        self._advance_journal_revision()

    def _advance_journal_revision(self) -> None:
        revision = self.journal.revision + 1
        self.journal = replace(
            self.journal,
            revision=revision,
            content_hash=hashlib.sha256(str(revision).encode()).hexdigest(),
            updated_at=f"2026-04-0{revision} 00:00:00",
        )

    def get_last_saved_staff_id(self) -> str | None:
        return self.last_saved_staff_id

    def set_last_saved_staff_id(self, staff_id: str) -> None:
        assert staff_id == "staff"
        self.last_saved_staff_id = staff_id

    def business_date_today(self) -> date:
        return date(2026, 4, 1)

    def list_journals(self, client_id: str) -> list[JournalListRecord]:
        self.list_journal_clients.append(client_id)
        return self.journals if client_id == "client" else self.other_journals

    def search_journals(self, query: JournalSearchQuery) -> list[JournalSearchHit]:
        self.search_journal_queries.append(query)
        if self.search_error is not None:
            raise self.search_error
        return [
            hit
            for hit in self.search_hits
            if (query.start_date is None or query.start_date <= hit.business_date)
            and (query.end_date is None or hit.business_date <= query.end_date)
        ]

    def list_template_fields(self, client_id: str) -> list[TemplateFieldRecord]:
        assert client_id == "client"
        return []

    def get_journal(self, client_id: str, business_date: date) -> JournalRecord | None:
        self.journal_reads += 1
        return (
            self.journal
            if client_id == "client" and business_date == self.journal.business_date
            else None
        )

    def replace_template_fields(self, client_id: str, fields: list[TemplateFieldRecord]) -> None:
        assert client_id == "client"
        del fields

    def create_journal(self, client_id: str, business_date: date, staff_id: str) -> JournalRecord:
        assert client_id == "client"
        assert staff_id == "staff"
        return JournalRecord(
            "new-journal",
            client_id,
            business_date,
            1,
            "a" * 64,
            "2026-04-01 00:00:00",
            "担当",
            (),
        )

    def save_journal(
        self,
        journal_id: str,
        fields: list[JournalFieldInput],
        staff_id: str,
        meter_items: list[JournalMeterItemRecord] | None = None,
        meter_reviews: tuple[JournalMeterItemReviewInput, ...]
        | list[JournalMeterItemReviewInput] = (),
        weather_inputs: Mapping[WeatherField, str | None] | None = None,
        fetched_weather: Sequence[JournalWeatherFetchedItem] = (),
        weather_reviews: Sequence[JournalWeatherItemReviewInput] = (),
        shift_snapshot=None,
        remove_shift_snapshot: bool = False,
        shift_reviews: Sequence[JournalShiftReviewInput] = (),
    ) -> JournalRecord:
        assert journal_id == "journal"
        assert staff_id == "staff"
        assert not fetched_weather
        assert not weather_reviews
        self.shift_review = shift_reviews[0] if shift_reviews else None
        del meter_reviews
        if shift_snapshot is not None:
            self.shift_snapshot = shift_snapshot
            self.shift_opted_out = False
            self.shift_comparison_result = JournalShiftComparison(
                shift_snapshot,
                JournalShiftComparisonState.MATCH,
                shift_snapshot,
                None,
                False,
            )
        if remove_shift_snapshot:
            self.shift_snapshot = None
            self.shift_opted_out = True
        if meter_items is not None:
            self.meter_items = list(meter_items)
        if weather_inputs is not None:
            for field, value in weather_inputs.items():
                if value is None:
                    self.weather_items.pop(field, None)
                else:
                    self.weather_items[field] = JournalWeatherItemRecord(
                        field, "manual", serialize_manual_weather_value(field, value), None, None
                    )
        self.journal = JournalRecord(
            self.journal.journal_id,
            self.journal.client_id,
            self.journal.business_date,
            self.journal.revision + 1,
            "b" * 64,
            "2026-04-01 01:00:00",
            "担当",
            tuple(
                JournalFieldRecord(
                    field.field_id,
                    "作業内容",
                    "text",
                    0,
                    field.value,
                    field.note,
                )
                for field in fields
            ),
        )
        return self.journal


def test_work_log_page_shows_clients_and_journal_dates(qtbot) -> None:
    service = Service()
    page = WorkLogPage(service)
    qtbot.addWidget(page)

    assert page.client_combo.currentText() == "建物"
    assert page.journal_list.count() == 1
    item = page.journal_list.item(0)
    assert item.text() == "2026-04-01　版 1　最終変更: 担当"
    assert item.data(Qt.ItemDataRole.UserRole) == "journal"
    assert page.template_button.isEnabled()
    assert not hasattr(page, "save_button")


def test_work_log_page_explains_when_no_active_clients(qtbot) -> None:
    service = Service()
    service.clients = []
    page = WorkLogPage(service)
    qtbot.addWidget(page)

    assert not page.client_combo.isEnabled()
    assert page.journal_list.count() == 0
    assert "共通設定" in page.status_label.text()


def test_handover_is_readable_and_registerable_without_clients(qtbot) -> None:
    service = Service()
    service.clients = []
    service.handover_notes.append(
        HandoverNoteRecord(
            "existing-note",
            "設備点検の結果を共有",
            None,
            "open",
            1,
            "担当",
            "2026-04-01 01:00:00",
            None,
            None,
            None,
            None,
            None,
            (
                HandoverHistoryRecord(
                    1,
                    "設備点検の結果を共有",
                    "open",
                    None,
                    "担当",
                    "2026-04-01 01:00:00",
                ),
            ),
        )
    )
    page = WorkLogPage(service)
    qtbot.addWidget(page)

    assert not page.client_combo.isEnabled()
    assert page.handover_summary_label.text() == "未完了 1 件・期限切れ 0 件・未読 1 件"
    assert "font-weight: bold" in page.handover_summary_label.styleSheet()

    dialog = HandoverDialog(
        service,
        actor_id="staff",
        actor_name="担当",
        viewer_id="staff",
        viewer_name="担当",
        parent=page,
    )
    qtbot.addWidget(dialog)
    assert dialog.handover_list.count() == 1
    assert "未読" in dialog.handover_list.item(0).text()
    dialog.handover_list.setCurrentRow(0)
    assert dialog.handover_read_button.isEnabled()
    dialog.handover_read_button.click()
    assert service.count_unread_handover_notes("staff") == 0
    assert dialog.handover_unread_label.text() == "未読 0 件"

    dialog.handover_new_button.click()
    dialog.handover_content_edit.setPlainText("翌日の担当へ連絡")
    dialog.handover_add_button.click()

    assert len(service.handover_notes) == 2
    assert any(note.content == "翌日の担当へ連絡" for note in service.handover_notes)


def test_handover_dialog_is_opened_from_notice_and_refreshes_summary(qtbot, monkeypatch) -> None:
    service = Service()
    service.create_handover_note("期限切れの連絡", date(2026, 3, 31), "other")
    service.handover_reads.clear()
    opened: list[tuple[str | None, str | None]] = []

    def execute(dialog: HandoverDialog) -> int:
        opened.append((dialog._actor_id, dialog._viewer_id))
        service.mark_handover_note_read("new-note", "staff")
        return 0

    monkeypatch.setattr(HandoverDialog, "exec", execute)
    page = WorkLogPage(service)
    qtbot.addWidget(page)

    assert page.handover_summary_label.text() == "未完了 1 件・期限切れ 1 件・未読 1 件"
    page.open_handover_button.click()

    assert opened == [("staff", "staff")]
    assert page.handover_summary_label.text() == "未完了 1 件・期限切れ 1 件・未読 0 件"


def test_missing_operator_shows_warning_and_dialog_is_read_only(qtbot) -> None:
    service = Service()
    service.last_saved_staff_id = None
    service.create_handover_note("確認事項", None, "staff")
    page = WorkLogPage(service)
    qtbot.addWidget(page)

    assert not page.staff_warning_label.isHidden()
    page.staff_combo.setCurrentIndex(0)
    assert page.staff_warning_label.isHidden()

    dialog = HandoverDialog(
        service,
        actor_id=None,
        actor_name="",
        viewer_id="staff",
        viewer_name="担当",
    )
    qtbot.addWidget(dialog)
    dialog.handover_list.setCurrentRow(0)
    assert "未選択" in dialog.actor_label.text()
    assert dialog.handover_content_edit.isReadOnly()
    assert not dialog.handover_new_button.isEnabled()
    assert not dialog.handover_update_button.isEnabled()


def _shift_snapshot() -> JournalShiftSnapshotRecord:
    value = {
        "format_version": 1,
        "business_date": "2026-04-01",
        "status": "unconfirmed",
        "shift_types": [],
    }
    value_json = json.dumps(
        value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
    )
    return JournalShiftSnapshotRecord(
        journal_id="journal",
        source_schema_version=9,
        source_api_version=1,
        status="unconfirmed",
        target_month="2026-04",
        shift_month_id=None,
        version=None,
        confirmed_at=None,
        unconfirmed_reason="no_month",
        value_json=value_json,
        daily_content_hash=calculate_content_hash(value),
        retrieved_at="2026-04-01 00:00:00",
    )


def _confirmed_shift_snapshot(staff_name: str) -> JournalShiftSnapshotRecord:
    value = {
        "format_version": 1,
        "business_date": "2026-04-01",
        "status": "confirmed",
        "shift_types": [
            {
                "shift_type_id": "00000000-0000-4000-8000-000000000003",
                "name": "日勤",
                "display_order": 0,
                "staff": [
                    {
                        "staff_id": "00000000-0000-4000-8000-000000000004",
                        "name": staff_name,
                    }
                ],
            }
        ],
    }
    value_json = json.dumps(
        value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
    )
    return replace(
        _shift_snapshot(),
        status="confirmed",
        shift_month_id="00000000-0000-4000-8000-000000000005",
        version=1,
        confirmed_at="2026-04-01T00:00:00Z",
        unconfirmed_reason=None,
        value_json=value_json,
        daily_content_hash=calculate_content_hash(value),
    )


def test_shift_recomparison_shows_both_values_and_stages_latest_for_save(
    qtbot, monkeypatch
) -> None:
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_args, **_kwargs: QMessageBox.StandardButton.Discard
    )
    service = Service()
    service.shift_enabled = True
    snapshot = _confirmed_shift_snapshot("旧担当")
    latest = _confirmed_shift_snapshot("新担当")
    service.shift_snapshot = snapshot
    service.shift_fetch_result = latest
    service.shift_comparison_result = JournalShiftComparison(
        snapshot, JournalShiftComparisonState.CHANGED, latest, None, False
    )
    service.shift_review = JournalShiftReviewInput(
        "updated",
        JournalShiftComparisonState.CHANGED.value,
        snapshot.daily_content_hash,
        latest.daily_content_hash,
    )
    dialog = JournalEditorDialog(
        service,
        service.journal,
        client_name="建物",
        client_is_active=True,
        staff=service.list_staff(),
        selected_staff_id="staff",
        shift_integration_enabled=True,
    )
    qtbot.addWidget(dialog)
    dialog.show()

    assert service.shift_recompare_calls == 1
    assert "差分あり (要確認)" in dialog.shift_status_label.text()
    assert "旧担当" in dialog.shift_value_label.text()
    assert "新担当" in dialog.shift_latest_value_label.text()
    assert "!" in dialog.tabs.tabText(dialog._shift_tab_index)
    assert dialog.shift_update_button.isEnabled()
    assert dialog.shift_keep_button.isEnabled()

    dialog.shift_update_button.click()
    assert dialog.has_unsaved_changes()
    assert dialog.shift_snapshot_title_label.text() == "日誌の写し (未保存)"
    assert dialog.shift_value_label.text() == dialog.shift_latest_value_label.text()
    assert dialog.save_changes()
    assert service.shift_review is not None
    assert service.shift_review.selection == "updated"
    assert not dialog.has_unsaved_changes()
    assert "一致" in dialog.shift_status_label.text()


def test_shift_keep_is_immediate_and_failed_or_read_only_reviews_are_disabled(
    qtbot, monkeypatch
) -> None:
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_args, **_kwargs: QMessageBox.StandardButton.Discard
    )
    service = Service()
    service.shift_enabled = True
    snapshot = _confirmed_shift_snapshot("旧担当")
    latest = _confirmed_shift_snapshot("新担当")
    service.shift_snapshot = snapshot
    service.shift_comparison_result = JournalShiftComparison(
        snapshot, JournalShiftComparisonState.CHANGED, latest, None, False
    )
    dialog = JournalEditorDialog(
        service,
        service.journal,
        client_name="建物",
        client_is_active=True,
        staff=service.list_staff(),
        selected_staff_id="staff",
        shift_integration_enabled=True,
    )
    qtbot.addWidget(dialog)
    dialog.show()

    original_revision = service.journal.revision
    dialog.shift_keep_button.click()
    assert service.shift_keep_calls == 1
    assert service.journal.revision == original_revision
    assert "差分あり (確認済み)" in dialog.shift_status_label.text()
    assert "!" not in dialog.tabs.tabText(dialog._shift_tab_index)

    failed_service = Service()
    failed_service.shift_enabled = True
    failed_service.shift_snapshot = snapshot
    failed_service.shift_comparison_result = JournalShiftComparison(
        snapshot,
        JournalShiftComparisonState.RETRIEVAL_FAILED,
        None,
        "DB を読めません。",
        False,
    )
    failed_dialog = JournalEditorDialog(
        failed_service,
        failed_service.journal,
        client_name="建物",
        client_is_active=True,
        staff=failed_service.list_staff(),
        selected_staff_id="staff",
        shift_integration_enabled=True,
    )
    qtbot.addWidget(failed_dialog)
    failed_dialog.show()
    assert not failed_dialog.shift_update_button.isEnabled()
    assert not failed_dialog.shift_keep_button.isEnabled()
    assert "取得失敗" in failed_dialog.shift_status_label.text()

    service.shift_keep_calls = 0
    read_only_dialog = JournalEditorDialog(
        service,
        service.journal,
        client_name="旧建物",
        client_is_active=False,
        staff=service.list_staff(),
        selected_staff_id="staff",
        shift_integration_enabled=True,
    )
    qtbot.addWidget(read_only_dialog)
    read_only_dialog.show()
    assert not read_only_dialog.shift_update_button.isEnabled()
    assert not read_only_dialog.shift_keep_button.isEnabled()


def test_completed_handovers_can_be_searched_and_viewed(qtbot) -> None:
    service = Service()
    open_note = service.create_handover_note("対応済みの設備異常", date(2026, 4, 2), "staff")
    service.handover_notes[0] = replace(
        open_note,
        state="completed",
        completed_by_name="担当",
        completed_at="2026-04-02 01:00:00",
    )
    dialog = HandoverDialog(
        service,
        actor_id="staff",
        actor_name="担当",
        viewer_id="staff",
        viewer_name="担当",
    )
    qtbot.addWidget(dialog)

    assert dialog.handover_list.count() == 0
    dialog.show_completed_handovers.setChecked(True)
    assert dialog.handover_list.count() == 1
    dialog.handover_list.setCurrentRow(0)
    assert dialog.handover_content_edit.isReadOnly()
    assert "対応済みの設備異常" in dialog.handover_history_view.toPlainText()
    dialog.handover_search_edit.setText("該当なし")
    assert dialog.handover_list.count() == 0


def test_journal_editor_dialog_saves_journal_field_and_clears_dirty_state(qtbot) -> None:
    service = Service()
    page = WorkLogPage(service)
    qtbot.addWidget(page)
    dialog = JournalEditorDialog(
        service,
        service.journal,
        client_name="建物",
        client_is_active=True,
        staff=service.list_staff(),
        selected_staff_id="staff",
        parent=page,
    )
    qtbot.addWidget(dialog)
    assert not dialog.save_button.isEnabled()
    assert "版 1" in dialog.header_label.text()
    assert "最終変更: 担当" in dialog.header_label.text()
    dialog.show()

    value_editor = dialog._value_edits["field"]
    assert isinstance(value_editor, QPlainTextEdit)
    value_editor.setPlainText("巡回・点検")
    dialog._note_edits["field"].setPlainText("備考")
    assert dialog.has_unsaved_changes()
    assert dialog.save_button.isEnabled()
    assert dialog.status_label.text() == "未保存の変更があります。"
    assert "●" in dialog.tabs.tabText(0)

    dialog.save_button.click()

    assert service.journal.revision == 2
    assert service.journal.fields[0].value == "巡回・点検"
    assert service.journal.fields[0].note == "備考"
    assert not dialog.has_unsaved_changes()
    assert not dialog.save_button.isEnabled()
    assert dialog.isVisible()
    assert "版 2" in dialog.header_label.text()
    assert "2026-04-01 01:00:00 UTC" in dialog.header_label.text()
    assert dialog.status_label.text() == "版 2 を保存しました。"
    assert "●" not in dialog.tabs.tabText(0)


def test_shift_auto_import_is_unsaved_and_remove_persists_opt_out(qtbot) -> None:
    service = Service()
    service.shift_enabled = True
    service.shift_fetch_result = _shift_snapshot()
    dialog = JournalEditorDialog(
        service,
        service.journal,
        client_name="建物",
        client_is_active=True,
        staff=service.list_staff(),
        selected_staff_id="staff",
        shift_integration_enabled=True,
        shift_auto_import_enabled=True,
    )
    qtbot.addWidget(dialog)

    assert service.shift_fetch_calls == 1
    assert dialog.has_unsaved_changes()
    assert dialog.shift_value_label.text() == "シフト未確定"
    assert dialog.save_button.isEnabled()
    assert dialog.tabs.isTabVisible(dialog._shift_tab_index)

    dialog._remove_shift()
    assert dialog.has_unsaved_changes()
    assert dialog.shift_value_label.text() == "保存すると日誌からシフト写しを外します。"
    assert dialog.save_changes()
    assert service.shift_snapshot is None
    assert service.shift_opted_out
    assert not dialog.has_unsaved_changes()


@pytest.mark.parametrize(
    ("client_is_active", "auto_enabled", "existing_snapshot", "opted_out"),
    [
        (False, True, False, False),
        (True, False, False, False),
        (True, True, True, False),
        (True, True, False, True),
    ],
)
def test_shift_auto_import_skips_when_any_condition_is_missing(
    qtbot,
    client_is_active: bool,
    auto_enabled: bool,
    existing_snapshot: bool,
    opted_out: bool,
) -> None:
    service = Service()
    service.shift_enabled = True
    if existing_snapshot:
        service.shift_snapshot = _shift_snapshot()
    service.shift_opted_out = opted_out
    dialog = JournalEditorDialog(
        service,
        service.journal,
        client_name="建物",
        client_is_active=client_is_active,
        staff=service.list_staff(),
        selected_staff_id="staff",
        shift_integration_enabled=True,
        shift_auto_import_enabled=auto_enabled,
    )
    qtbot.addWidget(dialog)
    assert service.shift_fetch_calls == 0


def test_shift_settings_dialog_disables_inactive_clients(qtbot) -> None:
    settings = (
        ClientShiftSettingRecord("active", "有効", True, False),
        ClientShiftSettingRecord("inactive", "無効", False, True),
    )
    dialog = ShiftSettingsDialog(settings)
    qtbot.addWidget(dialog)
    active = dialog.settings_table.cellWidget(0, 1)
    inactive = dialog.settings_table.cellWidget(1, 1)
    assert isinstance(active, QCheckBox)
    assert isinstance(inactive, QCheckBox)
    assert active.isEnabled()
    assert active.isChecked() is False
    assert not inactive.isEnabled()
    assert inactive.isChecked()
    active.setChecked(True)
    assert [item.include_in_daily_report for item in dialog.settings()] == [True, True]


def test_journal_editor_dialog_requires_staff_and_closes_with_save_discard_or_cancel(
    qtbot, monkeypatch
) -> None:
    service = Service()
    service.last_saved_staff_id = None
    page = WorkLogPage(service)
    dialog = JournalEditorDialog(
        service,
        service.journal,
        client_name="建物",
        client_is_active=True,
        staff=service.list_staff(),
        selected_staff_id=None,
        parent=page,
    )
    qtbot.addWidget(dialog)
    assert dialog.selected_staff_id() is None
    assert not dialog.staff_reason_label.isHidden()
    assert not dialog.save_button.isEnabled()
    editor = dialog._value_edits["field"]
    assert isinstance(editor, QPlainTextEdit)
    editor.setPlainText("変更")
    assert dialog.has_unsaved_changes()
    assert not dialog.save_button.isEnabled()
    assert "保存担当者を選択してください" in dialog.staff_reason_label.text()

    answer = [QMessageBox.StandardButton.Cancel]
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *_args, **_kwargs: answer[0],
    )
    monkeypatch.setattr(QMessageBox, "warning", lambda *_args, **_kwargs: None)
    dialog.show()
    answer[0] = QMessageBox.StandardButton.Save
    dialog.reject()
    assert dialog.isVisible()
    assert dialog.has_unsaved_changes()
    assert editor.toPlainText() == "変更"
    assert service.journal.revision == 1

    answer[0] = QMessageBox.StandardButton.Cancel
    dialog.reject()
    assert dialog.isVisible()
    assert dialog.has_unsaved_changes()

    answer[0] = QMessageBox.StandardButton.Discard
    dialog.close()
    assert not dialog.isVisible()

    service = Service()
    page = WorkLogPage(service)
    dialog = JournalEditorDialog(
        service,
        service.journal,
        client_name="建物",
        client_is_active=True,
        staff=service.list_staff(),
        selected_staff_id="staff",
        parent=page,
    )
    qtbot.addWidget(dialog)
    editor = dialog._value_edits["field"]
    assert isinstance(editor, QPlainTextEdit)
    editor.setPlainText("保存して閉じる")
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *_args, **_kwargs: QMessageBox.StandardButton.Save,
    )
    dialog.show()
    dialog.close()
    assert not dialog.isVisible()
    assert dialog.result() == QDialog.DialogCode.Rejected
    assert service.journal.revision == 2
    assert service.journal.fields[0].value == "保存して閉じる"


@pytest.mark.parametrize(
    ("close_method", "answer", "should_close", "should_save"),
    [
        ("reject", QMessageBox.StandardButton.Save, True, True),
        ("reject", QMessageBox.StandardButton.Discard, True, False),
        ("reject", QMessageBox.StandardButton.Cancel, False, False),
        ("close", QMessageBox.StandardButton.Save, True, True),
        ("close", QMessageBox.StandardButton.Discard, True, False),
        ("close", QMessageBox.StandardButton.Cancel, False, False),
        ("escape", QMessageBox.StandardButton.Save, True, True),
        ("escape", QMessageBox.StandardButton.Discard, True, False),
        ("escape", QMessageBox.StandardButton.Cancel, False, False),
    ],
)
@pytest.mark.parametrize("change_kind", ["field", "weather"])
def test_journal_editor_close_choices_work_for_reject_and_window_close(
    qtbot, monkeypatch, close_method, answer, should_close, should_save, change_kind
) -> None:
    service = Service()
    dialog = JournalEditorDialog(
        service,
        service.journal,
        client_name="建物",
        client_is_active=True,
        staff=service.list_staff(),
        selected_staff_id="staff",
    )
    qtbot.addWidget(dialog)
    editor = dialog._value_edits["field"]
    assert isinstance(editor, QPlainTextEdit)
    if change_kind == "field":
        editor.setPlainText("閉じる選択")
    else:
        dialog.weather_edits[WeatherField.WEATHER_DAY].setText("晴")
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *_args, **_kwargs: answer,
    )
    dialog.show()

    if close_method == "escape":
        qtbot.keyClick(dialog, Qt.Key.Key_Escape)
    else:
        getattr(dialog, close_method)()

    assert dialog.isVisible() == (not should_close)
    assert service.journal.revision == (2 if should_save else 1)
    if should_save:
        if change_kind == "field":
            assert service.journal.fields[0].value == "閉じる選択"
        else:
            assert service.weather_items[WeatherField.WEATHER_DAY].source == "manual"
    elif not should_close:
        assert dialog.has_unsaved_changes()
        if change_kind == "field":
            assert editor.toPlainText() == "閉じる選択"
        else:
            assert dialog.weather_edits[WeatherField.WEATHER_DAY].text() == "晴"
        monkeypatch.setattr(
            QMessageBox, "question", lambda *_args, **_kwargs: QMessageBox.StandardButton.Discard
        )
        dialog.close()


def test_weather_unsaved_changes_are_saved_on_application_close_during_modal_dialog(
    qtbot, monkeypatch
) -> None:
    service = Service()
    dialog = JournalEditorDialog(
        service,
        service.journal,
        client_name="建物",
        client_is_active=True,
        staff=service.list_staff(),
        selected_staff_id="staff",
    )
    qtbot.addWidget(dialog)
    dialog.weather_edits[WeatherField.WEATHER_DAY].setText("晴")
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *_args, **_kwargs: QMessageBox.StandardButton.Save,
    )
    QTimer.singleShot(0, QApplication.closeAllWindows)

    dialog.exec()

    assert not dialog.isVisible()
    assert service.journal.revision == 2
    assert service.weather_items[WeatherField.WEATHER_DAY].source == "manual"


def test_journal_editor_dialog_keeps_open_and_inputs_when_close_save_fails(
    qtbot, monkeypatch
) -> None:
    service = Service()
    page = WorkLogPage(service)
    dialog = JournalEditorDialog(
        service,
        service.journal,
        client_name="建物",
        client_is_active=True,
        staff=service.list_staff(),
        selected_staff_id="staff",
        parent=page,
    )
    qtbot.addWidget(dialog)
    editor = dialog._value_edits["field"]
    assert isinstance(editor, QPlainTextEdit)
    editor.setPlainText("保存失敗")

    def fail_save(*_args, **_kwargs):
        raise WorkLogError("保存テスト失敗")

    monkeypatch.setattr(service, "save_journal", fail_save)
    monkeypatch.setattr(QMessageBox, "warning", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *_args, **_kwargs: QMessageBox.StandardButton.Save,
    )
    dialog.show()
    dialog.close()
    assert dialog.isVisible()
    assert dialog.has_unsaved_changes()
    assert editor.toPlainText() == "保存失敗"

    def fail_unexpectedly(*_args, **_kwargs):
        raise RuntimeError("予期しないテスト失敗")

    monkeypatch.setattr(service, "save_journal", fail_unexpectedly)
    monkeypatch.setattr(QMessageBox, "critical", lambda *_args, **_kwargs: None)
    dialog.reject()
    assert dialog.isVisible()
    assert dialog.has_unsaved_changes()
    assert editor.toPlainText() == "保存失敗"
    dialog.hide()


def test_inactive_client_is_read_only(qtbot) -> None:
    service = Service()
    page = WorkLogPage(service)
    qtbot.addWidget(page)

    page.client_combo.setCurrentIndex(1)

    assert page.client_combo.currentText() == "旧建物 (無効)"
    assert not page.template_button.isEnabled()
    assert page.open_button.isEnabled()
    dialog = JournalEditorDialog(
        service,
        service.journal,
        client_name="旧建物",
        client_is_active=False,
        staff=service.list_staff(),
        selected_staff_id="staff",
        parent=page,
    )
    qtbot.addWidget(dialog)

    assert not dialog.read_only_label.isHidden()
    assert dialog._value_edits["field"].isReadOnly()
    assert dialog._note_edits["field"].isReadOnly()
    assert not dialog.save_button.isEnabled()
    assert not dialog.add_incident_button.isEnabled()
    assert not dialog.meter_import_button.isEnabled()
    assert not dialog.meter_update_button.isEnabled()
    assert not dialog.meter_keep_button.isEnabled()
    assert not dialog.meter_remove_button.isEnabled()


def test_journal_search_defaults_to_one_month_before_business_today(qtbot) -> None:
    class MonthEndService(Service):
        def business_date_today(self) -> date:
            return date(2026, 3, 31)

    service = MonthEndService()
    journal = service.journals[0]
    service.journals = [
        replace(journal, journal_id=day.isoformat(), business_date=day)
        for day in (date(2026, 2, 27), date(2026, 2, 28), date(2026, 3, 31), date(2026, 4, 1))
    ]
    page = WorkLogPage(service)
    qtbot.addWidget(page)

    assert page.list_start_date_edit.date() == QDate(2026, 2, 28)
    assert page.list_end_date_edit.date() == QDate(2026, 3, 31)
    assert [
        page.journal_list.item(index).data(Qt.ItemDataRole.UserRole)
        for index in range(page.journal_list.count())
    ] == ["2026-02-28", "2026-03-31"]

    page.list_start_date_edit.setDate(QDate(2026, 2, 27))
    page.search_journals_button.click()

    assert page.journal_list.count() == 3


def test_journal_list_distinguishes_open_date_and_search_period(qtbot) -> None:
    page = WorkLogPage(Service())
    qtbot.addWidget(page)
    labels = {label.text(): label for label in page.findChildren(QLabel)}

    assert labels["表示・作成する業務日"].buddy() is page.business_date_edit
    assert labels["一覧・検索の期間"].buddy() is page.list_start_date_edit

    page.resize(1200, 700)
    page.show()
    qtbot.waitExposed(page)
    original_list_height = page.journal_list.height()
    page.resize(1200, 900)
    qtbot.waitUntil(lambda: page.journal_list.height() > original_list_height)
    assert page.journal_list.height() >= original_list_height + 190

    open_date = page.business_date_edit.date()
    page.all_period_checkbox.setChecked(True)
    assert not page.list_start_date_edit.isEnabled()
    assert not page.list_end_date_edit.isEnabled()
    assert page.business_date_edit.isEnabled()
    assert page.business_date_edit.date() == open_date
    page.all_period_checkbox.setChecked(False)
    assert page.list_start_date_edit.isEnabled()
    assert page.list_end_date_edit.isEnabled()


def test_journal_search_filters_selected_clients_by_business_date(qtbot) -> None:
    service = Service()
    service.journals.append(
        JournalListRecord("journal-2", date(2026, 4, 2), 3, "2026-04-02 01:00:00", "別担当")
    )
    service.other_journals.append(
        JournalListRecord(
            "other-client-journal",
            date(2026, 4, 2),
            7,
            "2026-04-02 02:00:00",
            "他の担当",
        )
    )
    page = WorkLogPage(service)
    qtbot.addWidget(page)
    page.list_start_date_edit.setDate(QDate(2026, 4, 2))
    page.list_end_date_edit.setDate(QDate(2026, 4, 2))

    page.search_journals_button.click()

    assert page.journal_list.count() == 1
    item = page.journal_list.item(0)
    assert item.text() == "2026-04-02　版 3　最終変更: 別担当"
    assert item.data(Qt.ItemDataRole.UserRole) == "journal-2"
    assert set(service.list_journal_clients) == {"client"}


def test_journal_search_rejects_reversed_period(qtbot) -> None:
    page = WorkLogPage(Service())
    qtbot.addWidget(page)
    page.list_start_date_edit.setDate(QDate(2026, 4, 3))
    page.list_end_date_edit.setDate(QDate(2026, 4, 2))

    page.search_journals_button.click()

    assert page.journal_list.count() == 0
    assert "開始日は終了日以前" in page.status_label.text()


def test_journal_search_enters_query_and_renders_highlighted_matches(qtbot) -> None:
    service = Service()
    service.search_hits = [
        JournalSearchHit(
            "journal",
            date(2026, 4, 1),
            2,
            "2026-04-01 01:00:00",
            "担当",
            (
                JournalSearchMatch(
                    "field",
                    "<作業>",
                    "前 <点検> 後",
                    ((3, 5),),
                ),
                JournalSearchMatch("incident", "個別対応事項", "確認", ()),
            ),
        )
    ]
    page = WorkLogPage(service)
    qtbot.addWidget(page)
    page.journal_search_edit.setText("点検")
    qtbot.keyClick(page.journal_search_edit, Qt.Key.Key_Return)

    assert service.search_journal_queries[-1] == JournalSearchQuery(
        "client", date(2026, 3, 1), date(2026, 4, 1), "点検"
    )
    assert page.search_journals_button.text() == "検索"
    assert page.search_result_label.text() == (
        "該当 1 件　(2026-03-01 ～ 2026-04-01・記載事項: 「点検」)"
    )
    item = page.journal_list.item(0)
    assert item.data(Qt.ItemDataRole.UserRole) == "journal"
    assert item.data(Qt.ItemDataRole.UserRole + 4) == service.search_hits[0]
    assert "最終変更日時: 2026-04-01 01:00:00" in item.toolTip()
    assert "&lt;作業&gt;" in item.toolTip()
    assert "&lt;" in item.toolTip()
    assert "点検" in item.toolTip()
    assert "&gt;" in item.toolTip()
    assert "<作業>" not in item.toolTip()
    assert _search_hit_display_line(service.search_hits[0]) == (
        "<作業>: 前 <点検> 後　ほか 1 件",
        len("<作業>: "),
        ((3, 5),),
    )
    page.show()
    qtbot.wait(20)
    rendered = page.journal_list.grab().toImage()
    assert any(
        rendered.pixelColor(x, y) == QColor("#fff2a8")
        for y in range(rendered.height())
        for x in range(rendered.width())
    )


def test_all_period_empty_search_ignores_reversed_dates_and_lists_every_journal(qtbot) -> None:
    service = Service()
    service.journals.extend(
        [
            JournalListRecord("older", date(2025, 1, 1), 1, "2025-01-01", "担当"),
            JournalListRecord("newer", date(2027, 1, 1), 1, "2027-01-01", "担当"),
        ]
    )
    page = WorkLogPage(service)
    qtbot.addWidget(page)
    page.list_start_date_edit.setDate(QDate(2026, 4, 3))
    page.list_end_date_edit.setDate(QDate(2026, 4, 2))
    page.all_period_checkbox.setChecked(True)

    assert not page.list_start_date_edit.isEnabled()
    assert not page.list_end_date_edit.isEnabled()
    page.search_journals_button.click()

    assert page.journal_list.count() == 3
    assert "開始日は終了日以前" not in page.status_label.text()
    assert page.search_result_label.text() == "表示 3 件　(全期間)"
    assert service.search_journal_queries == []


def test_search_condition_is_applied_only_on_submit_and_existing_open_refreshes_results(
    qtbot, monkeypatch
) -> None:
    service = Service()
    service.search_hits = [
        JournalSearchHit(
            "journal",
            date(2026, 4, 1),
            1,
            "2026-04-01 00:00:00",
            "担当",
            (JournalSearchMatch("field", "欄", "点検", ((0, 2),)),),
        )
    ]
    monkeypatch.setattr(
        service,
        "list_staff",
        lambda: [
            StaffRecord("staff", "担当", True),
            StaffRecord("other", "別担当", True),
        ],
    )
    page = WorkLogPage(service)
    qtbot.addWidget(page)
    page.journal_search_edit.setText("確定語")
    page.search_journals_button.click()
    applied_call_count = len(service.search_journal_queries)
    page.journal_search_edit.setText("未確定語")
    page.journal_list.setCurrentRow(0)
    selected_item = page.journal_list.currentItem()
    assert selected_item is not None
    opened: list[JournalEditorDialog] = []
    monkeypatch.setattr(
        service,
        "create_journal",
        lambda *_args, **_kwargs: pytest.fail("一覧の起動で日誌を作成してはいけません。"),
    )

    def reject_after_staff_change(dialog: JournalEditorDialog) -> int:
        opened.append(dialog)
        dialog.staff_combo.setCurrentIndex(1)
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(JournalEditorDialog, "exec", reject_after_staff_change)

    page._open_listed_journal(selected_item)

    assert len(service.search_journal_queries) == applied_call_count + 1
    assert service.search_journal_queries[-1].search_text == "確定語"
    assert len(opened) == 1
    assert opened[0]._journal == service.journal
    assert page.journal_list.currentItem() is not None
    assert page.journal_list.currentItem().data(Qt.ItemDataRole.UserRole) == "journal"
    assert page.journal_list.currentItem().data(Qt.ItemDataRole.UserRole + 2) == date(2026, 4, 1)
    assert page.staff_combo.currentData() == "other"


def test_saving_journal_reuses_applied_query_not_unsubmitted_text(qtbot, monkeypatch) -> None:
    service = Service()
    service.search_hits = [
        JournalSearchHit(
            "journal",
            date(2026, 4, 1),
            1,
            "2026-04-01 00:00:00",
            "担当",
            (JournalSearchMatch("field", "欄", "点検", ((0, 2),)),),
        )
    ]
    page = WorkLogPage(service)
    qtbot.addWidget(page)
    page.journal_search_edit.setText("適用済み")
    page.search_journals_button.click()
    page.journal_search_edit.setText("未確定")

    def save_in_dialog(dialog: JournalEditorDialog) -> int:
        editor = dialog._value_edits["field"]
        assert isinstance(editor, QPlainTextEdit)
        editor.setPlainText("保存する内容")
        assert dialog.save_changes()
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(JournalEditorDialog, "exec", save_in_dialog)
    page.journal_list.setCurrentRow(0)
    selected_item = page.journal_list.currentItem()
    assert selected_item is not None
    page._open_listed_journal(selected_item)

    assert service.search_journal_queries[-1].search_text == "適用済み"
    assert page.journal_list.count() == 1


def test_journal_search_controls_are_disabled_without_clients(qtbot) -> None:
    service = Service()
    service.clients = []
    page = WorkLogPage(service)
    qtbot.addWidget(page)

    assert not page.journal_search_edit.isEnabled()
    assert not page.all_period_checkbox.isEnabled()
    assert not page.list_start_date_edit.isEnabled()
    assert not page.list_end_date_edit.isEnabled()
    assert not page.search_journals_button.isEnabled()
    assert not page.open_button.isEnabled()
    assert not page.template_button.isEnabled()
    assert "クライアントが登録されていません" in page.status_label.text()


def test_search_tooltip_limits_matches_and_escapes_all_content(qtbot) -> None:
    service = Service()
    service.search_hits = [
        JournalSearchHit(
            "journal",
            date(2026, 4, 1),
            1,
            "2026-04-01 <script>",
            "担当",
            tuple(
                JournalSearchMatch(
                    "field",
                    f"<欄 {index}>",
                    "<script>点検</script>",
                    ((8, 10),),
                )
                for index in range(22)
            ),
        )
    ]
    page = WorkLogPage(service)
    qtbot.addWidget(page)
    page.journal_search_edit.setText("点検")
    page.search_journals_button.click()
    tooltip = page.journal_list.item(0).toolTip()

    assert tooltip.count("<b>") == 20
    assert "ほか 2 件" in tooltip
    assert "&lt;script&gt;" in tooltip
    assert "<script>" not in tooltip
    assert "ほか 21 件" in _search_hit_display_line(service.search_hits[0])[0]


def test_journal_search_shows_empty_and_invalid_query_results(qtbot) -> None:
    service = Service()
    page = WorkLogPage(service)
    qtbot.addWidget(page)
    page.journal_search_edit.setText("一致しない語")
    page.search_journals_button.click()

    assert page.journal_list.count() == 0
    assert "該当なし" in page.search_result_label.text()

    page.journal_search_edit.setText("長すぎる検索語")
    service.search_error = WorkLogError("検索語は 5 語以内で入力してください。")
    page.search_journals_button.click()

    assert page.journal_list.count() == 0
    assert "5 語以内" in page.search_result_label.text()


def test_incident_changes_keep_journal_drafts_and_refresh_metadata(qtbot, monkeypatch) -> None:
    service = Service()
    page = WorkLogPage(service)
    qtbot.addWidget(page)
    dialog = JournalEditorDialog(
        service,
        service.journal,
        client_name="建物",
        client_is_active=True,
        staff=service.list_staff(),
        selected_staff_id="staff",
        parent=page,
    )
    qtbot.addWidget(dialog)
    field_editor = dialog._value_edits["field"]
    assert isinstance(field_editor, QPlainTextEdit)
    field_editor.setPlainText("編集中の記入欄")
    meter_item = JournalMeterItemRecord(
        "meter-item",
        "client-item",
        0,
        "使用量",
        "decimal_string",
        "location",
        "location",
        "operational",
        True,
        "series",
        1,
        1,
        "2026-04-01",
        "2026-04-02",
        "2026-04-02 00:00:00",
        "{}",
        "a" * 64,
        (),
    )
    dialog._meter_items.append(meter_item)
    review = JournalMeterItemReviewInput("meter-item", "keep", "changed", "b" * 64)
    dialog._pending_meter_reviews.append(review)
    dialog._render_meter_items()
    initial_baseline = dict(dialog._baseline)
    initial_reads = service.journal_reads
    incident = IncidentInput(
        datetime(2026, 4, 1, 9),
        datetime(2026, 4, 1, 10),
        "巡回",
        ("staff",),
    )

    dialog._save_incident(incident)
    assert service.journal_reads == initial_reads + 1
    assert dialog._journal.revision == 2
    assert "版 2" in dialog.header_label.text()
    assert dialog.incident_list.count() == 1

    dialog._save_incident(
        IncidentInput(
            incident.starts_at,
            incident.ends_at,
            "巡回内容を更新",
            incident.staff_ids,
        ),
        incident_id="incident",
    )
    dialog.incident_list.setCurrentRow(0)
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *_args, **_kwargs: QMessageBox.StandardButton.Yes,
    )
    dialog._delete_incident()

    assert service.journal_reads == initial_reads + 3
    assert service.incidents == []
    assert dialog._journal.revision == 4
    assert "版 4" in dialog.header_label.text()
    assert dialog.incident_list.count() == 0
    assert field_editor.toPlainText() == "編集中の記入欄"
    assert dialog._baseline == initial_baseline
    assert meter_item in dialog._meter_items
    assert review in dialog._pending_meter_reviews
    assert "●" in dialog.tabs.tabText(0)
    assert "●" in dialog.tabs.tabText(2)


def test_new_journal_and_client_switch_refresh_applied_search(qtbot, monkeypatch) -> None:
    service = Service()
    service.search_hits = [
        JournalSearchHit(
            "journal",
            date(2026, 4, 1),
            1,
            "2026-04-01 00:00:00",
            "担当",
            (JournalSearchMatch("field", "欄", "点検", ((0, 2),)),),
        )
    ]
    page = WorkLogPage(service)
    qtbot.addWidget(page)
    page.journal_search_edit.setText("適用済み")
    page.search_journals_button.click()
    page.journal_search_edit.setText("未確定")
    previous_count = len(service.search_journal_queries)
    opened_journals: list[JournalRecord] = []

    def reject_editor(dialog: JournalEditorDialog) -> int:
        opened_journals.append(dialog._journal)
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(JournalEditorDialog, "exec", reject_editor)

    page.business_date_edit.setDate(QDate(2026, 4, 2))
    page.open_button.click()
    assert [journal.revision for journal in opened_journals] == [1]
    assert page.journal_list.currentItem() is None
    assert len(service.search_journal_queries) == previous_count + 1
    assert service.search_journal_queries[-1].search_text == "適用済み"

    page.client_combo.setCurrentIndex(1)
    assert len(service.search_journal_queries) == previous_count + 2
    assert service.search_journal_queries[-1].client_id == "inactive"
    assert service.search_journal_queries[-1].search_text == "適用済み"


def test_new_journal_refreshes_applied_search_if_editor_raises(qtbot, monkeypatch) -> None:
    service = Service()
    service.search_hits = [
        JournalSearchHit(
            "journal",
            date(2026, 4, 1),
            1,
            "2026-04-01 00:00:00",
            "担当",
            (JournalSearchMatch("field", "欄", "点検", ((0, 2),)),),
        )
    ]
    page = WorkLogPage(service)
    qtbot.addWidget(page)
    page.journal_search_edit.setText("適用済み")
    page.search_journals_button.click()
    page.journal_search_edit.setText("未確定")
    page.business_date_edit.setDate(QDate(2026, 4, 2))
    previous_count = len(service.search_journal_queries)
    created: list[date] = []
    create_journal = service.create_journal

    def create_and_track(client_id: str, business_date: date, staff_id: str) -> JournalRecord:
        created.append(business_date)
        return create_journal(client_id, business_date, staff_id)

    def fail_editor(_dialog: JournalEditorDialog) -> int:
        raise RuntimeError("テスト用ダイアログ失敗")

    monkeypatch.setattr(service, "create_journal", create_and_track)
    monkeypatch.setattr(JournalEditorDialog, "exec", fail_editor)
    monkeypatch.setattr(QMessageBox, "critical", lambda *_args, **_kwargs: None)

    page._open_selected_date()

    assert created == [date(2026, 4, 2)]
    assert len(service.search_journal_queries) == previous_count + 1
    assert service.search_journal_queries[-1].search_text == "適用済み"
    assert page.journal_list.currentItem() is None


def test_template_save_does_not_refresh_search_or_change_selection(qtbot, monkeypatch) -> None:
    service = Service()
    service.search_hits = [
        JournalSearchHit(
            "journal",
            date(2026, 4, 1),
            1,
            "2026-04-01 00:00:00",
            "担当",
            (JournalSearchMatch("field", "欄", "点検", ((0, 2),)),),
        )
    ]
    page = WorkLogPage(service)
    qtbot.addWidget(page)
    page.journal_search_edit.setText("点検")
    page.search_journals_button.click()
    page.journal_list.setCurrentRow(0)
    selected_item = page.journal_list.currentItem()
    previous_count = len(service.search_journal_queries)
    monkeypatch.setattr(
        TemplateEditorDialog,
        "exec",
        lambda _dialog: TemplateEditorDialog.DialogCode.Accepted,
    )

    page._edit_template()

    assert len(service.search_journal_queries) == previous_count
    assert page.journal_list.currentItem() is selected_item


def test_template_dialog_adds_and_reorders_fields(qtbot) -> None:
    dialog = TemplateEditorDialog(
        [
            TemplateFieldRecord("first", "先", "text", 0),
            TemplateFieldRecord("second", "後", "time", 1),
        ],
        client_name="テスト客先",
    )
    qtbot.addWidget(dialog)

    assert dialog.client_label.text() == "対象クライアント: テスト客先"
    assert not dialog.client_label.isHidden()
    dialog.table.selectRow(1)
    dialog._move_field(-1)
    dialog._add_field()
    label_item = dialog.table.item(2, 0)
    input_combo = dialog.table.cellWidget(2, 1)
    assert isinstance(label_item, QTableWidgetItem)
    assert isinstance(input_combo, QComboBox)
    label_item.setText("数値欄")
    input_combo.setCurrentIndex(input_combo.findData("number"))
    new_field_id = label_item.data(Qt.ItemDataRole.UserRole)

    assert [(field.field_id, field.label, field.input_type) for field in dialog.fields()] == [
        ("second", "後", "time"),
        ("first", "先", "text"),
        (new_field_id, "数値欄", "number"),
    ]


def test_date_change_does_not_require_resolution_of_journal_edits(qtbot, monkeypatch) -> None:
    page = WorkLogPage(Service())
    qtbot.addWidget(page)
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("一覧画面で未保存確認をしてはいけません。")
        ),
    )

    page.business_date_edit.setDate(QDate(2026, 4, 2))

    assert page.business_date_edit.date() == QDate(2026, 4, 2)


def test_weather_manual_edit_save_discard_and_read_only(qtbot, monkeypatch) -> None:
    service = Service()
    dialog = JournalEditorDialog(
        service,
        service.journal,
        client_name="建物",
        client_is_active=True,
        staff=service.list_staff(),
        selected_staff_id="staff",
    )
    qtbot.addWidget(dialog)
    edit = dialog.weather_edits[WeatherField.WEATHER_DAY]
    edit.setText("晴")
    assert dialog.has_unsaved_changes()
    assert dialog.tabs.tabText(dialog._weather_tab_index) == "天気 ●"
    assert service.weather_items == {}
    assert dialog.save_changes()
    assert not dialog.has_unsaved_changes()
    assert service.weather_items[WeatherField.WEATHER_DAY].source == "manual"

    edit.setText("雨")
    monkeypatch.setattr(QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Discard)
    dialog.reject()
    assert "晴" in service.weather_items[WeatherField.WEATHER_DAY].value_json

    read_only = JournalEditorDialog(
        service,
        service.journal,
        client_name="建物",
        client_is_active=False,
        staff=service.list_staff(),
        selected_staff_id="staff",
    )
    qtbot.addWidget(read_only)
    assert not read_only.weather_edits[WeatherField.WEATHER_DAY].isEnabled()
    assert not read_only.weather_clear_buttons[WeatherField.WEATHER_DAY].isEnabled()

    editable = JournalEditorDialog(
        service,
        service.journal,
        client_name="建物",
        client_is_active=True,
        staff=service.list_staff(),
        selected_staff_id="staff",
    )
    qtbot.addWidget(editable)
    editable.weather_clear_buttons[WeatherField.WEATHER_DAY].click()
    assert editable.has_unsaved_changes()
    assert editable.save_changes()
    assert WeatherField.WEATHER_DAY not in service.weather_items


def test_weather_recomparison_runs_after_switching_away_and_reopening_editor(
    qtbot, monkeypatch
) -> None:
    class AvailableWeatherService(Service):
        def __init__(self) -> None:
            super().__init__()
            self.weather_comparison_requests: list[str] = []
            self.weather_fetch_requests: list[tuple[str, bool]] = []
            station = WeatherStationRecord(
                "00000000-0000-4000-8000-000000000003",
                JmaStationReference(JmaStationKind.OBSERVATORY, "61", "47759"),
                "京都",
                "京都",
                frozenset({WeatherField.TEMPERATURE_MAX}),
                "2026-04-01 00:00:00",
                True,
            )
            item = JournalWeatherItemRecord(
                WeatherField.TEMPERATURE_MAX,
                "fetched",
                '{"quality":null,"raw":"20","status":"value","value":"20"}',
                station.station_id,
                station.jma_station_name,
                "s1",
                "61",
                "47759",
                "2026-04-01",
                "2026-04-02 00:00:00",
                "a" * 64,
            )
            self.weather_items = {WeatherField.TEMPERATURE_MAX: item}
            self.comparison_target = JournalWeatherFetchTarget(
                station,
                (WeatherField.TEMPERATURE_MAX,),
                (item,),
            )

        def get_journal_weather_context(self, journal_id: str) -> JournalWeatherContext:
            return replace(
                super().get_journal_weather_context(journal_id),
                available=True,
                available_in_ms=0,
            )

        def prepare_journal_weather_fetch(
            self,
            journal_id: str,
            fields: tuple[WeatherField, ...] | None = None,
            *,
            include_manual_references: bool = False,
        ) -> JournalWeatherFetchPlan:
            del fields, include_manual_references
            return JournalWeatherFetchPlan(
                journal_id,
                self.journal.business_date,
                datetime(2026, 4, 2, tzinfo=UTC),
                0,
                (),
                False,
            )

        def prepare_journal_weather_comparison(self, journal_id: str) -> JournalWeatherFetchPlan:
            self.weather_comparison_requests.append(journal_id)
            return JournalWeatherFetchPlan(
                journal_id,
                self.journal.business_date,
                datetime(2026, 4, 2, tzinfo=UTC),
                0,
                (self.comparison_target,),
                False,
                compare_existing=True,
            )

        def fetch_journal_weather(
            self,
            plan: JournalWeatherFetchPlan,
            *,
            cancel_event: Event | None = None,
            force_refresh: bool = True,
        ) -> tuple[JournalWeatherFetchResult, ...]:
            del cancel_event
            self.weather_fetch_requests.append((plan.journal_id, force_refresh))
            return ()

    service = AvailableWeatherService()
    work_log_page = WorkLogPage(service)
    pages = {"work-log": work_log_page, "meter-reading": QWidget()}
    host = ApplicationHostWindow(
        (("work-log", "業務日誌"), ("meter-reading", "検針")),
        opener=pages.__getitem__,
        on_selected=lambda _application_id: None,
        on_error=lambda error: pytest.fail(str(error)),
    )
    qtbot.addWidget(host)
    host.show()

    def show_and_wait_for_comparison(dialog: JournalEditorDialog) -> int:
        expected_requests = len(service.weather_comparison_requests) + 1
        dialog.show()
        qtbot.waitUntil(
            lambda: len(service.weather_comparison_requests) >= expected_requests,
            timeout=5000,
        )
        qtbot.waitUntil(lambda: dialog._weather_cancel_event is None, timeout=5000)
        dialog.close()
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(JournalEditorDialog, "exec", show_and_wait_for_comparison)

    assert host.open_application("work-log")
    work_log_page._show_journal_dialog(service.journal)
    assert service.weather_comparison_requests == ["journal"]

    assert host.open_application("meter-reading")
    assert host.open_application("work-log")
    assert host.current_page is work_log_page
    work_log_page._show_journal_dialog(service.journal)

    assert service.weather_comparison_requests == ["journal", "journal"]
    assert service.weather_fetch_requests == [("journal", False), ("journal", False)]


def test_weather_tab_hides_rows_hidden_by_journal_snapshot(qtbot) -> None:
    service = Service()
    service.hidden_weather_items = frozenset({WeatherField.WEATHER_NIGHT})
    dialog = JournalEditorDialog(
        service,
        service.journal,
        client_name="建物",
        client_is_active=True,
        staff=service.list_staff(),
        selected_staff_id="staff",
    )
    qtbot.addWidget(dialog)

    assert dialog.weather_rows[WeatherField.WEATHER_NIGHT].isHidden()
    assert not dialog.weather_rows[WeatherField.WEATHER_DAY].isHidden()
    dialog.close()


def test_weather_tab_shows_available_time_in_business_timezone(qtbot) -> None:
    class NonTokyoService(Service):
        def business_timezone_name(self) -> str:
            return "America/New_York"

    service = NonTokyoService()
    dialog = JournalEditorDialog(
        service,
        service.journal,
        client_name="建物",
        client_is_active=True,
        staff=service.list_staff(),
        selected_staff_id="staff",
    )
    qtbot.addWidget(dialog)

    labels = [label.text() for label in dialog.findChildren(QLabel)]
    assert any("業務タイムゾーンは America/New_York" in text for text in labels)
    assert (
        "04/01 20:00 以降に取得できます"
        in dialog.weather_status_labels[WeatherField.WEATHER_DAY].text()
    )
    dialog.close()


def test_weather_fetch_disables_conflicting_editor_actions(qtbot) -> None:
    service = Service()
    item = JournalMeterItemRecord(
        "meter-item",
        "client-item",
        0,
        "使用量",
        "decimal_string",
        "location",
        "location",
        "operational",
        True,
        "series",
        1,
        1,
        "2026-04-01",
        "2026-04-02",
        "2026-04-02 00:00:00",
        "{}",
        "a" * 64,
        (),
    )
    service.meter_items = [item]
    dialog = JournalEditorDialog(
        service,
        service.journal,
        client_name="建物",
        client_is_active=True,
        staff=service.list_staff(),
        selected_staff_id="staff",
    )
    qtbot.addWidget(dialog)
    assert dialog._weather_context is not None
    dialog._weather_context = replace(dialog._weather_context, available=True)
    dialog.weather_edits[WeatherField.WEATHER_DAY].setText("晴")
    dialog.meter_list.setCurrentRow(0)
    dialog._meter_comparisons[item.journal_meter_item_id] = JournalMeterItemComparison(
        item=item,
        state=JournalMeterComparisonState.CHANGED,
        latest_item=None,
        latest_value_json=None,
        latest_comparison_hash=None,
        detail="差分あり",
        error=None,
        permission_revoked=False,
        can_update=True,
    )
    dialog._refresh_state()

    assert dialog.save_button.isEnabled()
    assert dialog.weather_fetch_button.isEnabled()
    assert dialog.meter_recompare_button.isEnabled()
    assert dialog.meter_update_button.isEnabled()
    assert dialog.meter_keep_button.isEnabled()

    dialog._weather_cancel_event = Event()
    dialog._refresh_state()

    assert not dialog.save_button.isEnabled()
    assert not dialog.weather_fetch_button.isEnabled()
    assert dialog.weather_cancel_button.isEnabled()
    assert not dialog.meter_recompare_button.isEnabled()
    assert not dialog.meter_update_button.isEnabled()
    assert not dialog.meter_keep_button.isEnabled()

    dialog._weather_cancel_event = None
    dialog._refresh_state()
    assert dialog.meter_recompare_button.isEnabled()
    assert dialog.meter_update_button.isEnabled()
    assert dialog.meter_keep_button.isEnabled()
    dialog.weather_edits[WeatherField.WEATHER_DAY].clear()
    dialog._refresh_state()
    dialog.close()


def test_incident_tab_displays_cross_day_labels_and_saved_staff(qtbot) -> None:
    service = Service()
    service.incidents = [
        IncidentRecord(
            "incident",
            datetime(2026, 3, 31, 23),
            datetime(2026, 4, 1, 1),
            "夜間作業",
            (IncidentStaffRecord("staff", "担当", True),),
        )
    ]
    page = WorkLogPage(service)
    qtbot.addWidget(page)
    dialog = JournalEditorDialog(
        service,
        service.journal,
        client_name="建物",
        client_is_active=True,
        staff=service.list_staff(),
        selected_staff_id="staff",
        parent=page,
    )
    qtbot.addWidget(dialog)

    assert dialog.incident_list.count() == 1
    assert dialog.incident_list.item(0).text() == (
        "2026-03-31 23:00 ～ 2026-04-01 01:00 (前日から継続)　夜間作業　担当: 担当"
    )
    assert dialog.tabs.tabText(1) == "個別対応事項 (1)"
    assert dialog.add_incident_button.isEnabled()


def test_incident_tab_marks_only_periods_that_continue_past_next_midnight(qtbot) -> None:
    service = Service()
    service.incidents = [
        IncidentRecord(
            "incident",
            datetime(2026, 4, 1, 9),
            datetime(2026, 4, 2),
            "日付境界で終了",
            (IncidentStaffRecord("staff", "担当", True),),
        )
    ]
    page = WorkLogPage(service)
    qtbot.addWidget(page)
    dialog = JournalEditorDialog(
        service,
        service.journal,
        client_name="建物",
        client_is_active=True,
        staff=service.list_staff(),
        selected_staff_id="staff",
        parent=page,
    )
    qtbot.addWidget(dialog)
    assert "翌日へ継続" not in dialog.incident_list.item(0).text()

    service.incidents[0] = IncidentRecord(
        "incident",
        datetime(2026, 4, 1, 9),
        datetime(2026, 4, 3),
        "翌日も継続",
        (IncidentStaffRecord("staff", "担当", True),),
    )
    dialog._refresh_incident_list()
    assert "翌日へ継続" in dialog.incident_list.item(0).text()


def test_incident_controls_require_staff_and_active_client(qtbot) -> None:
    service = Service()
    service.last_saved_staff_id = None
    service.incidents = [
        IncidentRecord(
            "incident",
            datetime(2026, 4, 1, 9),
            datetime(2026, 4, 1, 10),
            "作業",
            (IncidentStaffRecord("staff", "担当", True),),
        )
    ]
    missing_staff = JournalEditorDialog(
        service,
        service.journal,
        client_name="建物",
        client_is_active=True,
        staff=service.list_staff(),
        selected_staff_id=None,
    )
    qtbot.addWidget(missing_staff)
    missing_staff.incident_list.setCurrentRow(0)

    assert not missing_staff.staff_reason_label.isHidden()
    assert "個別対応事項" in missing_staff.staff_reason_label.text()
    assert not missing_staff.add_incident_button.isEnabled()
    assert not missing_staff.edit_incident_button.isEnabled()
    assert not missing_staff.delete_incident_button.isEnabled()

    inactive_client = JournalEditorDialog(
        service,
        service.journal,
        client_name="旧建物",
        client_is_active=False,
        staff=service.list_staff(),
        selected_staff_id="staff",
    )
    qtbot.addWidget(inactive_client)
    inactive_client.incident_list.setCurrentRow(0)

    assert not inactive_client.add_incident_button.isEnabled()
    assert not inactive_client.edit_incident_button.isEnabled()
    assert not inactive_client.delete_incident_button.isEnabled()


def test_incident_tab_actions_use_modal_editor(qtbot, monkeypatch) -> None:
    service = Service()
    dialog = JournalEditorDialog(
        service,
        service.journal,
        client_name="建物",
        client_is_active=True,
        staff=service.list_staff(),
        selected_staff_id="staff",
    )
    qtbot.addWidget(dialog)
    incident_input = IncidentInput(
        datetime(2026, 4, 1, 9),
        datetime(2026, 4, 1, 10),
        "巡回",
        ("staff",),
    )
    parents: list[object] = []

    class AcceptedIncidentDialog:
        DialogCode = QDialog.DialogCode

        def __init__(self, _staff, **kwargs) -> None:
            parents.append(kwargs["parent"])

        def exec(self) -> int:
            return int(self.DialogCode.Accepted)

        def incident_input(self) -> IncidentInput:
            return incident_input

    monkeypatch.setattr(
        "work_log_mini.ui.journal_editor_dialog.IncidentEditorDialog",
        AcceptedIncidentDialog,
    )
    dialog.add_incident_button.click()
    assert parents[-1] is dialog
    assert service.incidents[0].content == "巡回"

    dialog.incident_list.setCurrentRow(0)
    dialog.edit_incident_button.click()
    assert parents[-1] is dialog
    assert service.incidents[0].content == "巡回"

    dialog.incident_list.itemDoubleClicked.emit(dialog.incident_list.item(0))
    assert parents[-1] is dialog
    assert service.incidents[0].content == "巡回"

    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *_args, **_kwargs: QMessageBox.StandardButton.Yes,
    )
    dialog.incident_list.setCurrentRow(0)
    dialog.delete_incident_button.click()
    assert service.incidents == []


def test_meter_items_needing_review_have_a_warning_badge(qtbot, monkeypatch) -> None:
    service = Service()
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *_args, **_kwargs: pytest.fail("保存済み項目の表示で未保存確認が出ています。"),
    )
    item = JournalMeterItemRecord(
        "meter-item",
        "client-item",
        0,
        "使用量",
        "decimal_string",
        "location",
        "location",
        "operational",
        True,
        "series",
        1,
        1,
        "2026-04-01",
        "2026-04-02",
        "2026-04-02 00:00:00",
        "{}",
        "a" * 64,
        (),
    )
    confirmed_item = replace(item, journal_meter_item_id="confirmed-item", label="確認済み")
    service.meter_items = [item, confirmed_item]
    dialog = JournalEditorDialog(
        service,
        service.journal,
        client_name="建物",
        client_is_active=True,
        staff=service.list_staff(),
        selected_staff_id="staff",
    )
    qtbot.addWidget(dialog)
    dialog._meter_comparisons = {
        item.journal_meter_item_id: JournalMeterItemComparison(
            item=item,
            state=JournalMeterComparisonState.CHANGED,
            latest_item=None,
            latest_value_json=None,
            latest_comparison_hash=None,
            detail="最新値が変更されています。",
            error=None,
            permission_revoked=False,
            can_update=True,
        ),
        confirmed_item.journal_meter_item_id: JournalMeterItemComparison(
            item=confirmed_item,
            state=JournalMeterComparisonState.MATCH,
            latest_item=None,
            latest_value_json=None,
            latest_comparison_hash=None,
            detail=None,
            error=None,
            permission_revoked=False,
            can_update=False,
            confirmed=True,
        ),
    }

    dialog._render_meter_items()

    attention_row = dialog.meter_list.item(0)
    confirmed_row = dialog.meter_list.item(1)
    assert attention_row.text().startswith("⚠ 要確認　使用量")
    assert attention_row.background().color() == QColor("#fff4ce")
    assert attention_row.foreground().color() == QColor("#5c3c00")
    assert attention_row.font().bold()
    assert not confirmed_row.text().startswith("⚠ 要確認")
    assert not dialog.has_unsaved_changes()
    assert dialog.close()


def test_long_incident_save_keeps_confirmation_prompt_in_editor(qtbot, monkeypatch) -> None:
    service = Service()
    dialog = JournalEditorDialog(
        service,
        service.journal,
        client_name="建物",
        client_is_active=True,
        staff=service.list_staff(),
        selected_staff_id="staff",
    )
    qtbot.addWidget(dialog)
    incident = IncidentInput(
        datetime(2026, 4, 1, 9),
        datetime(2026, 4, 2, 10),
        "長期間作業",
        ("staff",),
    )
    create_incident = service.create_incident
    confirmation_values: list[bool] = []

    def require_confirmation(
        client_id: str,
        value: IncidentInput,
        staff_id: str,
        *,
        confirm_long_duration: bool = False,
    ) -> IncidentRecord:
        confirmation_values.append(confirm_long_duration)
        if not confirm_long_duration:
            raise IncidentConfirmationRequired("長期間の作業です。")
        return create_incident(
            client_id,
            value,
            staff_id,
            confirm_long_duration=confirm_long_duration,
        )

    monkeypatch.setattr(service, "create_incident", require_confirmation)
    prompts: list[str] = []
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda _parent, title, *_args, **_kwargs: (
            prompts.append(title) or QMessageBox.StandardButton.Yes
        ),
    )

    dialog._save_incident(incident)

    assert confirmation_values == [False, True]
    assert prompts == ["期間の確認"]
    assert service.incidents[0].content == "長期間作業"


def test_incident_dialog_keeps_existing_inactive_staff_selected(qtbot) -> None:
    incident = IncidentRecord(
        "incident",
        datetime(2026, 4, 1, 9),
        datetime(2026, 4, 1, 10),
        "作業",
        (
            IncidentStaffRecord("staff", "担当", True),
            IncidentStaffRecord("inactive-staff", "元担当", False),
        ),
    )
    dialog = IncidentEditorDialog(
        [
            StaffRecord("staff", "担当", True),
            StaffRecord("inactive-staff", "元担当変更後", False),
        ],
        incident=incident,
        business_date=date(2026, 4, 1),
    )
    qtbot.addWidget(dialog)

    inactive_item = dialog.staff_list.item(1)
    assert inactive_item.checkState() == Qt.CheckState.Checked
    assert inactive_item.text() == "元担当 (無効)"
    assert not inactive_item.flags() & Qt.ItemFlag.ItemIsEnabled
    assert dialog.incident_input().staff_ids == ("staff", "inactive-staff")


def test_incident_dialog_stays_open_when_required_fields_are_missing(qtbot, monkeypatch) -> None:
    warnings: list[str] = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _parent, _title, text: warnings.append(text))
    dialog = IncidentEditorDialog(
        [StaffRecord("staff", "担当", True)],
        business_date=date(2026, 4, 1),
    )
    qtbot.addWidget(dialog)

    dialog.accept()
    assert dialog.result() != IncidentEditorDialog.DialogCode.Accepted
    assert "内容" in warnings[-1]

    dialog.content_edit.setPlainText("作業")
    dialog.accept()
    assert dialog.result() != IncidentEditorDialog.DialogCode.Accepted
    assert "担当者" in warnings[-1]

    dialog.staff_list.item(0).setCheckState(Qt.CheckState.Checked)
    dialog.end_time_edit.setTime(dialog.start_time_edit.time())
    dialog.accept()
    assert dialog.result() != IncidentEditorDialog.DialogCode.Accepted
    assert "終了日時" in warnings[-1]
    assert dialog.content_edit.toPlainText() == "作業"

    dialog.end_time_edit.setTime(dialog.start_time_edit.time().addSecs(3600))
    dialog.accept()
    assert dialog.result() == IncidentEditorDialog.DialogCode.Accepted


def test_work_log_settings_dialog_and_page_save_photo_limit(qtbot, monkeypatch) -> None:
    settings = WorkLogSettingsDialog(10, weather_available_time="07:15")
    qtbot.addWidget(settings)
    assert settings.photo_count_limit() == 10
    assert settings.weather_available_time() == "07:15"
    settings.weather_available_time_edit.setTime(QTime(8, 30))
    assert settings.weather_available_time() == "08:30"
    settings.max_photo_count_spin.setValue(0)
    assert settings.photo_count_limit() == 1
    settings.max_photo_count_spin.setValue(51)
    assert settings.photo_count_limit() == 50

    def accept_with_new_limit(dialog: WorkLogSettingsDialog) -> int:
        dialog.max_photo_count_spin.setValue(20)
        return int(WorkLogSettingsDialog.DialogCode.Accepted)

    monkeypatch.setattr(WorkLogSettingsDialog, "exec", accept_with_new_limit)
    service = Service()
    page = WorkLogPage(service)
    qtbot.addWidget(page)
    page.settings_button.click()

    assert service.get_max_photo_count() == 20
    assert "設定を保存しました" in page.status_label.text()


def _photo_record(
    photo_id: str,
    filename: str,
    display_order: int,
    *,
    description: str = "",
    include_in_submission: bool = False,
) -> IncidentPhotoRecord:
    output = BytesIO()
    Image.new("RGB", (1, 1), "white").save(output, format="JPEG")
    return IncidentPhotoRecord(
        photo_id,
        ProcessedPhoto(output.getvalue(), 1, 1, "a" * 64, filename, None),
        description,
        include_in_submission,
        display_order,
    )


def test_incident_dialog_edits_orders_and_confirms_photo_deletion(qtbot, monkeypatch) -> None:
    incident = IncidentRecord(
        "incident",
        datetime(2026, 4, 1, 9),
        datetime(2026, 4, 1, 10),
        "写真付き作業",
        (IncidentStaffRecord("staff", "担当", True),),
        (_photo_record("first", "one.jpg", 0), _photo_record("second", "two.jpg", 1)),
    )
    dialog = IncidentEditorDialog(
        [StaffRecord("staff", "担当", True)],
        incident=incident,
        business_date=date(2026, 4, 1),
        max_photo_count=2,
    )
    qtbot.addWidget(dialog)
    assert not dialog.add_photo_button.isEnabled()
    assert "上限 2 枚" in dialog.photo_status_label.text()

    dialog.photo_list.setCurrentRow(0)
    dialog._photo_description_changed("設備の状態")
    dialog.photo_submission_check.setChecked(True)
    dialog.move_photo_down_button.click()
    edited = dialog.incident_input().photos
    assert [photo.photo_id for photo in edited] == ["second", "first"]
    assert edited[1].description == "設備の状態"
    assert edited[1].include_in_submission

    answers = iter((QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes))
    monkeypatch.setattr(QMessageBox, "question", lambda *_args, **_kwargs: next(answers))
    dialog._remove_selected_photo()
    assert len(dialog.incident_input().photos) == 2
    dialog._remove_selected_photo()
    assert [photo.photo_id for photo in dialog.incident_input().photos] == ["second"]


def test_incident_photo_conversion_runs_in_background_and_preserves_input(
    qtbot, monkeypatch, tmp_path
) -> None:
    image_path = tmp_path / "site.png"
    Image.new("RGB", (4, 3), "white").save(image_path)
    monkeypatch.setattr(
        QFileDialog,
        "getOpenFileNames",
        lambda *_args, **_kwargs: ([str(image_path)], ""),
    )
    dialog = IncidentEditorDialog(
        [StaffRecord("staff", "担当", True)],
        business_date=date(2026, 4, 1),
        max_photo_count=1,
    )
    qtbot.addWidget(dialog)
    dialog.content_edit.setPlainText("入力内容を保持")

    dialog.add_photo_button.click()
    assert not dialog.content_edit.isEnabled()
    dialog.accept()
    assert dialog.result() != IncidentEditorDialog.DialogCode.Accepted
    qtbot.waitUntil(lambda: not dialog._processing, timeout=5000)

    photo_input = dialog.incident_input()
    assert photo_input.content == "入力内容を保持"
    assert len(photo_input.photos) == 1
    assert photo_input.photos[0].processed_photo.original_filename == "site.png"
    assert not photo_input.photos[0].include_in_submission
    assert dialog.photo_preview.pixmap() is not None
    assert not dialog.photo_preview.pixmap().isNull()
    assert not dialog.add_photo_button.isEnabled()


def _file_mime_data(*paths) -> QMimeData:
    mime_data = QMimeData()
    mime_data.setUrls([QUrl.fromLocalFile(str(path)) for path in paths])
    return mime_data


def test_incident_dialog_imports_dropped_photos_within_limit(qtbot, tmp_path) -> None:
    first = tmp_path / "first.png"
    second = tmp_path / "second.webp"
    Image.new("RGB", (4, 3), "white").save(first)
    Image.new("RGB", (4, 3), "white").save(second)
    dialog = IncidentEditorDialog(
        [StaffRecord("staff", "担当", True)],
        business_date=date(2026, 4, 1),
        max_photo_count=1,
    )
    qtbot.addWidget(dialog)

    directory_only = _file_mime_data(tmp_path)
    enter = QDragEnterEvent(
        QPointF(10, 10),
        Qt.DropAction.CopyAction,
        directory_only,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    dialog.dragEnterEvent(enter)
    assert not enter.isAccepted()

    mime_data = _file_mime_data(first, second)
    enter = QDragEnterEvent(
        QPointF(10, 10),
        Qt.DropAction.CopyAction,
        mime_data,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    dialog.dragEnterEvent(enter)
    assert enter.isAccepted()
    dialog.dropEvent(
        QDropEvent(
            QPointF(10, 10),
            Qt.DropAction.CopyAction,
            mime_data,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
    )
    qtbot.waitUntil(lambda: not dialog._processing, timeout=5000)

    photos = dialog.incident_input().photos
    assert [photo.processed_photo.original_filename for photo in photos] == ["first.png"]
    assert "上限により 1 件" in dialog.photo_status_label.text()

    over_limit = _file_mime_data(second)
    dialog.dropEvent(
        QDropEvent(
            QPointF(10, 10),
            Qt.DropAction.CopyAction,
            over_limit,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
    )
    assert not dialog._processing
    assert len(dialog.incident_input().photos) == 1
    assert "上限 1 枚" in dialog.photo_status_label.text()


def test_incident_dialog_fits_screen_and_limits_staff_list(qtbot) -> None:
    dialog = IncidentEditorDialog(
        [StaffRecord(f"staff-{index}", f"担当{index}", True) for index in range(30)],
        business_date=date(2026, 4, 1),
    )
    qtbot.addWidget(dialog)

    assert dialog.staff_list.maximumHeight() <= 120
    available = dialog.screen().availableGeometry()
    assert dialog.height() <= available.height()
    assert dialog.form_scroll_area.widgetResizable()


def test_incident_dialog_rotates_photo_from_base_image(qtbot) -> None:
    output = BytesIO()
    Image.new("RGB", (40, 20), "white").save(output, format="JPEG")
    data = output.getvalue()
    original = ProcessedPhoto(data, 40, 20, hashlib.sha256(data).hexdigest(), "wide.jpg", None)
    incident = IncidentRecord(
        "incident",
        datetime(2026, 4, 1, 9),
        datetime(2026, 4, 1, 10),
        "写真付き作業",
        (IncidentStaffRecord("staff", "担当", True),),
        (
            IncidentPhotoRecord("first", original, "", True, 0),
            _photo_record("second", "two.jpg", 1),
        ),
    )
    dialog = IncidentEditorDialog(
        [StaffRecord("staff", "担当", True)],
        incident=incident,
        business_date=date(2026, 4, 1),
    )
    qtbot.addWidget(dialog)
    dialog.photo_list.setCurrentRow(0)

    dialog.rotate_photo_right_button.click()
    rotated = dialog.incident_input().photos[0]
    assert rotated.photo_id == "first"
    assert (rotated.processed_photo.width, rotated.processed_photo.height) == (20, 40)
    assert "回転しました" in dialog.photo_status_label.text()

    dialog.move_photo_down_button.click()
    dialog.rotate_photo_left_button.click()
    restored = dialog.incident_input().photos[1]
    assert restored.photo_id == "first"
    assert restored.processed_photo == original


def test_incident_dialog_cannot_close_while_photo_conversion_is_running(
    qtbot, monkeypatch, tmp_path
) -> None:
    image_path = tmp_path / "site.png"
    Image.new("RGB", (4, 3), "white").save(image_path)
    started = Event()
    release = Event()
    monkeypatch.setattr(
        QFileDialog,
        "getOpenFileNames",
        lambda *_args, **_kwargs: ([str(image_path)], ""),
    )

    def slow_conversion(path):
        started.set()
        if not release.wait(5):
            raise WorkLogError("写真変換テストがタイムアウトしました。")
        return process_photo(path)

    monkeypatch.setattr("work_log_mini.ui.incident_dialog.process_photo", slow_conversion)
    dialog = IncidentEditorDialog(
        [StaffRecord("staff", "担当", True)],
        business_date=date(2026, 4, 1),
        max_photo_count=1,
    )
    qtbot.addWidget(dialog)
    dialog.show()

    dialog.add_photo_button.click()
    assert started.wait(2)
    assert not dialog.close()
    assert dialog.isVisible()
    release.set()
    qtbot.waitUntil(lambda: not dialog._processing, timeout=5000)
    assert len(dialog.incident_input().photos) == 1
    dialog.close()
    assert not dialog.isVisible()


def test_failed_photo_conversion_keeps_incident_edits(qtbot, monkeypatch, tmp_path) -> None:
    image_path = tmp_path / "broken.png"
    image_path.write_bytes(b"not an image")
    monkeypatch.setattr(
        QFileDialog,
        "getOpenFileNames",
        lambda *_args, **_kwargs: ([str(image_path)], ""),
    )

    def fail_conversion(_path):
        raise WorkLogError("画像が破損しています。")

    monkeypatch.setattr("work_log_mini.ui.incident_dialog.process_photo", fail_conversion)
    messages: list[str] = []
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        lambda _parent, _title, message: messages.append(message),
    )
    dialog = IncidentEditorDialog(
        [StaffRecord("staff", "担当", True)],
        business_date=date(2026, 4, 1),
    )
    qtbot.addWidget(dialog)
    dialog.content_edit.setPlainText("失敗しても保持する")

    dialog.add_photo_button.click()
    qtbot.waitUntil(lambda: not dialog._processing, timeout=5000)

    assert dialog.incident_input().content == "失敗しても保持する"
    assert dialog.incident_input().photos == ()
    assert messages == ["broken.png: 画像が破損しています。"]


def test_incident_delete_requires_confirmation(qtbot, monkeypatch) -> None:
    service = Service()
    service.incidents = [
        IncidentRecord(
            "incident",
            datetime(2026, 4, 1, 9),
            datetime(2026, 4, 1, 10),
            "作業",
            (IncidentStaffRecord("staff", "担当", True),),
            (_photo_record("photo", "room.jpg", 0),),
        )
    ]
    page = WorkLogPage(service)
    qtbot.addWidget(page)
    dialog = JournalEditorDialog(
        service,
        service.journal,
        client_name="建物",
        client_is_active=True,
        staff=service.list_staff(),
        selected_staff_id="staff",
        parent=page,
    )
    qtbot.addWidget(dialog)
    dialog.incident_list.setCurrentRow(0)
    prompt_messages: list[str] = []
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda _parent, _title, message, *_args, **_kwargs: (
            prompt_messages.append(message) or QMessageBox.StandardButton.No
        ),
    )

    dialog._delete_incident()

    assert len(service.incidents) == 1
    assert any("関連写真 1 枚" in message for message in prompt_messages)
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *_args, **_kwargs: QMessageBox.StandardButton.Yes,
    )
    dialog._delete_incident()
    assert service.incidents == []
