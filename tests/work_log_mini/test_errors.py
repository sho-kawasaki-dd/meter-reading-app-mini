from __future__ import annotations

from work_log_mini.core.errors import WorkLogError, WorkLogIntegrityError


def test_work_log_errors_preserve_messages_and_inheritance() -> None:
    error = WorkLogError("業務日誌エラー")
    integrity_error = WorkLogIntegrityError("整合性エラー")

    assert error.message == "業務日誌エラー"
    assert str(error) == "業務日誌エラー"
    assert isinstance(integrity_error, WorkLogError)
    assert integrity_error.message == "整合性エラー"
