from __future__ import annotations

from dataclasses import dataclass

from shift_mini.core.month_contracts import MonthRepository, ShiftMonth


@dataclass(frozen=True, slots=True)
class MonthDeletionPreview:
    month: ShiftMonth
    target_count: int
    request_count: int
    assignment_count: int


class ShiftMonthService:
    def __init__(self, repository: MonthRepository) -> None:
        self._repository = repository

    def deletion_preview(self, shift_month_id: str) -> MonthDeletionPreview:
        month = self._require_editable_month(shift_month_id)
        targets = self._repository.list_targets(shift_month_id)
        return MonthDeletionPreview(
            month=month,
            target_count=len(targets),
            request_count=sum(
                len(self._repository.list_requests(target.shift_month_target_id))
                for target in targets
            ),
            assignment_count=sum(
                len(self._repository.list_assignments(target.shift_month_target_id))
                for target in targets
            ),
        )

    def delete_month(self, shift_month_id: str) -> None:
        with self._repository.transaction():
            self._require_editable_month(shift_month_id)
            self._repository.delete_month(shift_month_id)

    def _require_editable_month(self, shift_month_id: str) -> ShiftMonth:
        month = next(
            (
                item
                for item in self._repository.list_months()
                if item.shift_month_id == shift_month_id
            ),
            None,
        )
        if month is None:
            raise ValueError("対象月が見つかりません。")
        if month.status not in {"preparing", "drafting"}:
            raise ValueError("準備中・作成中の対象月だけを削除できます。")
        return month
