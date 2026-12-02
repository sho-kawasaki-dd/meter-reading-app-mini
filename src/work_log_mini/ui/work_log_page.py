from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QVBoxLayout,
    QWidget,
)

from work_log_mini.core.contracts import WorkLogPageService


class WorkLogPage(QWidget):
    def __init__(self, service: WorkLogPageService) -> None:
        super().__init__()
        self._service = service
        self.setWindowTitle("業務日誌")
        self.client_combo = QComboBox(self)
        self.journal_list = QListWidget(self)
        self.status_label = QLabel(self)
        self.status_label.setWordWrap(True)
        self.client_combo.currentIndexChanged.connect(self._reload_journals)

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("クライアント", self))
        layout.addWidget(self.client_combo)
        layout.addWidget(QLabel("業務日誌", self))
        layout.addWidget(self.journal_list)
        layout.addWidget(self.status_label)
        self.reload()

    def reload(self) -> None:
        clients = self._service.list_clients()
        selected_id = self.client_combo.currentData()
        self.client_combo.blockSignals(True)
        self.client_combo.clear()
        for client in clients:
            self.client_combo.addItem(client.display_name, client.client_id)
        selected_index = self.client_combo.findData(selected_id)
        if selected_index >= 0:
            self.client_combo.setCurrentIndex(selected_index)
        self.client_combo.blockSignals(False)
        if not clients:
            self.client_combo.setEnabled(False)
            self.journal_list.clear()
            self.status_label.setText(
                "クライアントが登録されていません。共通設定から登録してください。"
            )
            return
        self.client_combo.setEnabled(True)
        self._reload_journals()

    def _reload_journals(self, _index: int = -1) -> None:
        client_id = self.client_combo.currentData()
        self.journal_list.clear()
        if not isinstance(client_id, str):
            self.status_label.setText("クライアントを選択してください。")
            return
        journals = self._service.list_journals(client_id)
        for journal in journals:
            list_item = QListWidgetItem(
                f"{journal.business_date.isoformat()}　版 {journal.revision}"
            )
            list_item.setData(Qt.ItemDataRole.UserRole, journal.journal_id)
            self.journal_list.addItem(list_item)
        self.status_label.setText(
            "日誌はありません。" if not journals else f"{len(journals)} 件の日誌があります。"
        )
