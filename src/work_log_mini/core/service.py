from __future__ import annotations

from work_log_mini.core.contracts import (
    ClientRecord,
    CommonSettingsReader,
    JournalListRecord,
    JournalReader,
)


class WorkLogService:
    def __init__(self, common_settings: CommonSettingsReader, journals: JournalReader) -> None:
        self._common_settings = common_settings
        self._journals = journals

    def list_clients(self) -> list[ClientRecord]:
        clients = self._common_settings.list_clients()
        return sorted(
            (client for client in clients if client.is_active),
            key=lambda client: (client.display_order, client.display_name, client.client_id),
        )

    def list_journals(self, client_id: str) -> list[JournalListRecord]:
        if not client_id:
            raise ValueError("クライアントを選択してください。")
        return self._journals.list_journals(client_id)
