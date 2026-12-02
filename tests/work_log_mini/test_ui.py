from __future__ import annotations

from datetime import date

from PySide6.QtCore import Qt

from work_log_mini.core.contracts import ClientRecord, JournalListRecord
from work_log_mini.ui.work_log_page import WorkLogPage


class Service:
    def __init__(self) -> None:
        self.clients = [ClientRecord("client", "建物", 0, True)]
        self.journals = [
            JournalListRecord("journal", date(2026, 4, 1), 1, "2026-04-01 00:00:00", "担当")
        ]

    def list_clients(self) -> list[ClientRecord]:
        return self.clients

    def list_journals(self, client_id: str) -> list[JournalListRecord]:
        assert client_id == "client"
        return self.journals


def test_work_log_page_shows_clients_and_journal_dates(qtbot) -> None:
    service = Service()
    page = WorkLogPage(service)
    qtbot.addWidget(page)

    assert page.client_combo.currentText() == "建物"
    assert page.journal_list.count() == 1
    item = page.journal_list.item(0)
    assert item.text() == "2026-04-01　版 1"
    assert item.data(Qt.ItemDataRole.UserRole) == "journal"


def test_work_log_page_explains_when_no_active_clients(qtbot) -> None:
    service = Service()
    service.clients = []
    page = WorkLogPage(service)
    qtbot.addWidget(page)

    assert not page.client_combo.isEnabled()
    assert page.journal_list.count() == 0
    assert "共通設定" in page.status_label.text()
