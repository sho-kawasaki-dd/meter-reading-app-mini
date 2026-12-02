from __future__ import annotations

from datetime import date

import pytest

from work_log_mini.core.content_hash import is_content_hash
from work_log_mini.core.contracts import ClientRecord, JournalListRecord
from work_log_mini.core.service import WorkLogService


class CommonSettings:
    def list_clients(self, *, include_inactive: bool = False) -> list[ClientRecord]:
        del include_inactive
        return [
            ClientRecord("b", "無効", 0, False),
            ClientRecord("z", "乙", 2, True),
            ClientRecord("a", "甲", 1, True),
        ]

    def get_timezone(self) -> str:
        return "Asia/Tokyo"


class Journals:
    def list_journals(self, client_id: str) -> list[JournalListRecord]:
        return (
            [JournalListRecord("journal", date(2026, 4, 1), 2, "2026-04-01 01:00:00", "担当")]
            if client_id == "a"
            else []
        )


def test_service_lists_active_clients_in_display_order() -> None:
    service = WorkLogService(CommonSettings(), Journals())

    assert [client.client_id for client in service.list_clients()] == ["a", "z"]


def test_service_requires_a_client_before_listing_journals() -> None:
    service = WorkLogService(CommonSettings(), Journals())

    with pytest.raises(ValueError, match="クライアントを選択"):
        service.list_journals("")
    assert service.list_journals("a")[0].revision == 2


def test_hash_validation_requires_exactly_64_lowercase_hex_digits() -> None:
    assert is_content_hash("a" * 64)
    assert not is_content_hash("A" * 64)
    assert not is_content_hash("a" * 62 + "  ")
