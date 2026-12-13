from __future__ import annotations

from contextlib import closing
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest

from shift_mini.core.month_contracts import (
    ShiftAssignment,
    ShiftMonth,
    ShiftMonthTarget,
    ShiftRequest,
)
from shift_mini.core.month_service import ShiftMonthService
from shift_mini.db.migrations import open_database
from shift_mini.db.month_repositories import SQLiteMonthRepository


@pytest.mark.parametrize("status", ["preparing", "drafting"])
def test_delete_month_cascades_and_rolls_back_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    with closing(open_database(tmp_path / "shift.db")) as connection:
        category_id = connection.execute(
            "SELECT employment_category_id FROM employment_categories LIMIT 1"
        ).fetchone()[0]
        shift_type_id = connection.execute(
            "SELECT shift_type_id FROM shift_types LIMIT 1"
        ).fetchone()[0]
        target_id, staff_id = str(uuid4()), str(uuid4())
        connection.execute(
            "INSERT INTO shift_targets VALUES (?, ?, ?, ?, NULL, NULL, 0, 1)",
            (target_id, staff_id, "担当者", category_id),
        )
        month = ShiftMonth(
            str(uuid4()),
            "2027-01",
            status,
            "{}",
            1,
            "a" * 64,
            "時刻",
            "時刻",
            "時刻",
            "時刻" if status == "drafting" else None,
        )
        target = ShiftMonthTarget(
            str(uuid4()), month.shift_month_id, target_id, staff_id, "担当者", 0, "", "時刻"
        )
        request = ShiftRequest(
            str(uuid4()),
            target.shift_month_target_id,
            "2027-01-01",
            "day_off",
            None,
            None,
            None,
            False,
            "high",
            staff_id,
            "担当者",
            "時刻",
        )
        assignment = ShiftAssignment(
            target.shift_month_target_id, "2027-01-01", shift_type_id, True, "時刻"
        )
        repository = SQLiteMonthRepository(connection)
        with repository.transaction():
            repository.save_month(month)
            repository.save_target(target)
            repository.save_request(request)
            repository.save_assignment(assignment)
        service = ShiftMonthService(repository)
        preview = service.deletion_preview(month.shift_month_id)
        assert (preview.target_count, preview.request_count, preview.assignment_count) == (1, 1, 1)

        delete = repository.delete_month

        def fail_after_delete(shift_month_id: str) -> None:
            delete(shift_month_id)
            raise RuntimeError("削除後の失敗")

        with monkeypatch.context() as patch:
            patch.setattr(repository, "delete_month", fail_after_delete)
            with pytest.raises(RuntimeError, match="削除後"):
                service.delete_month(month.shift_month_id)
        assert repository.list_months() == (month,)
        assert repository.list_targets(month.shift_month_id) == (target,)
        assert repository.list_requests(target.shift_month_target_id) == (request,)
        assert repository.list_assignments(target.shift_month_target_id) == (assignment,)

        service.delete_month(month.shift_month_id)
        assert not repository.list_months()
        assert not repository.list_targets(month.shift_month_id)
        assert not repository.list_requests(target.shift_month_target_id)
        assert not repository.list_assignments(target.shift_month_target_id)
        with pytest.raises(ValueError, match="見つかりません"):
            service.delete_month(month.shift_month_id)


def test_delete_rejects_non_editable_month(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with closing(open_database(tmp_path / "shift.db")) as connection:
        repository = SQLiteMonthRepository(connection)
        month = ShiftMonth(
            str(uuid4()), "2027-01", "preparing", "{}", 1, "a" * 64, "時刻", "時刻", "時刻", None
        )
        with repository.transaction():
            repository.save_month(month)
        monkeypatch.setattr(
            repository, "list_months", lambda: (replace(month, status="confirmed"),)
        )
        with pytest.raises(ValueError, match="準備中・作成中"):
            ShiftMonthService(repository).delete_month(month.shift_month_id)
