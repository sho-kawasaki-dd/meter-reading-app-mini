from __future__ import annotations

from datetime import date, datetime

from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import QComboBox, QMessageBox, QPlainTextEdit, QTableWidgetItem

from work_log_mini.core.contracts import (
    ClientRecord,
    IncidentInput,
    IncidentRecord,
    IncidentStaffRecord,
    JournalFieldInput,
    JournalFieldRecord,
    JournalListRecord,
    JournalRecord,
    StaffRecord,
    TemplateFieldRecord,
)
from work_log_mini.ui.incident_dialog import IncidentEditorDialog
from work_log_mini.ui.template_dialog import TemplateEditorDialog
from work_log_mini.ui.work_log_page import WorkLogPage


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
        self.incidents: list[IncidentRecord] = []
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
        )
        self.incidents.append(record)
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
        )
        self.incidents = [record]
        return record

    def delete_incident(self, incident_id: str, staff_id: str) -> None:
        assert incident_id == "incident"
        assert staff_id == "staff"
        self.incidents.clear()

    def get_last_saved_staff_id(self) -> str | None:
        return None

    def set_last_saved_staff_id(self, staff_id: str) -> None:
        assert staff_id == "staff"

    def business_date_today(self) -> date:
        return date(2026, 4, 1)

    def list_journals(self, client_id: str) -> list[JournalListRecord]:
        self.list_journal_clients.append(client_id)
        return self.journals if client_id == "client" else self.other_journals

    def list_template_fields(self, client_id: str) -> list[TemplateFieldRecord]:
        assert client_id == "client"
        return []

    def get_journal(self, client_id: str, business_date: date) -> JournalRecord | None:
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
        self, journal_id: str, fields: list[JournalFieldInput], staff_id: str
    ) -> JournalRecord:
        assert journal_id == "journal"
        assert staff_id == "staff"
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
    assert page.save_button.isEnabled()


def test_work_log_page_explains_when_no_active_clients(qtbot) -> None:
    service = Service()
    service.clients = []
    page = WorkLogPage(service)
    qtbot.addWidget(page)

    assert not page.client_combo.isEnabled()
    assert page.journal_list.count() == 0
    assert "共通設定" in page.status_label.text()


def test_work_log_page_saves_journal_field_and_clears_dirty_state(qtbot) -> None:
    service = Service()
    page = WorkLogPage(service)
    qtbot.addWidget(page)

    value_editor = page._value_edits["field"]
    assert isinstance(value_editor, QPlainTextEdit)
    value_editor.setPlainText("巡回・点検")
    page._note_edits["field"].setPlainText("備考")
    page.staff_combo.setCurrentIndex(0)
    assert page.has_unsaved_changes()

    page.save_button.click()

    assert service.journal.revision == 2
    assert service.journal.fields[0].value == "巡回・点検"
    assert service.journal.fields[0].note == "備考"
    assert not page.has_unsaved_changes()


def test_inactive_client_is_read_only(qtbot) -> None:
    service = Service()
    page = WorkLogPage(service)
    qtbot.addWidget(page)

    page.client_combo.setCurrentIndex(1)

    assert page.client_combo.currentText() == "旧建物 (無効)"
    assert not page.template_button.isEnabled()
    assert not page.save_button.isEnabled()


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


def test_template_dialog_adds_and_reorders_fields(qtbot) -> None:
    dialog = TemplateEditorDialog(
        [
            TemplateFieldRecord("first", "先", "text", 0),
            TemplateFieldRecord("second", "後", "time", 1),
        ]
    )
    qtbot.addWidget(dialog)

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


def test_date_change_requires_resolution_of_unsaved_journal(qtbot, monkeypatch) -> None:
    service = Service()
    page = WorkLogPage(service)
    qtbot.addWidget(page)
    value_editor = page._value_edits["field"]
    assert isinstance(value_editor, QPlainTextEdit)
    value_editor.setPlainText("未保存")
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *_args, **_kwargs: QMessageBox.StandardButton.Cancel,
    )

    page.business_date_edit.setDate(QDate(2026, 4, 2))

    assert page.business_date_edit.date() == QDate(2026, 4, 1)
    assert page.has_unsaved_changes()


def test_incident_list_displays_cross_day_labels_and_saved_staff(qtbot) -> None:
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

    assert page.incident_list.count() == 1
    assert page.incident_list.item(0).text() == (
        "2026-03-31 23:00 ～ 2026-04-01 01:00 (前日から継続)　夜間作業　担当: 担当"
    )
    assert page.add_incident_button.isEnabled()


def test_incident_list_marks_only_periods_that_continue_past_next_midnight(qtbot) -> None:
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
    assert "翌日へ継続" not in page.incident_list.item(0).text()

    service.incidents[0] = IncidentRecord(
        "incident",
        datetime(2026, 4, 1, 9),
        datetime(2026, 4, 3),
        "翌日も継続",
        (IncidentStaffRecord("staff", "担当", True),),
    )
    page._refresh_incident_list()
    assert "翌日へ継続" in page.incident_list.item(0).text()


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


def test_incident_delete_requires_confirmation(qtbot, monkeypatch) -> None:
    service = Service()
    service.incidents = [
        IncidentRecord(
            "incident",
            datetime(2026, 4, 1, 9),
            datetime(2026, 4, 1, 10),
            "作業",
            (IncidentStaffRecord("staff", "担当", True),),
        )
    ]
    page = WorkLogPage(service)
    qtbot.addWidget(page)
    page.staff_combo.setCurrentIndex(0)
    page.incident_list.setCurrentRow(0)
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *_args, **_kwargs: QMessageBox.StandardButton.No,
    )

    page._delete_incident()

    assert len(service.incidents) == 1
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *_args, **_kwargs: QMessageBox.StandardButton.Yes,
    )
    page._delete_incident()
    assert service.incidents == []
