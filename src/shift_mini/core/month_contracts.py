from __future__ import annotations

from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True, slots=True)
class ShiftMonth:
    shift_month_id: str
    target_month: str
    status: str
    snapshot_json: str
    snapshot_format_version: int
    snapshot_sha256: str
    snapshot_at: str
    created_at: str
    updated_at: str
    drafting_started_at: str | None
    revision_started_at: str | None = None


@dataclass(frozen=True, slots=True)
class ShiftMonthTarget:
    shift_month_target_id: str
    shift_month_id: str
    shift_target_id: str
    staff_id: str
    staff_name_snapshot: str
    display_order: int
    notes: str
    added_at: str


@dataclass(frozen=True, slots=True)
class ShiftRequest:
    shift_request_id: str
    shift_month_target_id: str
    request_date: str
    request_type: str
    shift_type_id: str | None
    start_time: str | None
    end_time: str | None
    ends_next_day: bool
    priority: str | None
    entered_by_staff_id: str
    entered_by_name_snapshot: str
    entered_at: str


@dataclass(frozen=True, slots=True)
class ShiftAssignment:
    shift_month_target_id: str
    assignment_date: str
    shift_type_id: str
    is_fixed: bool
    updated_at: str


class MonthRepository(Protocol):
    def transaction(self) -> AbstractContextManager[None]: ...

    def list_months(self) -> tuple[ShiftMonth, ...]: ...

    def save_month(self, month: ShiftMonth) -> None: ...

    def delete_month(self, shift_month_id: str) -> None: ...

    def list_targets(self, shift_month_id: str) -> tuple[ShiftMonthTarget, ...]: ...

    def save_target(self, target: ShiftMonthTarget) -> None: ...

    def delete_target(self, shift_month_target_id: str) -> None: ...

    def list_requests(self, shift_month_target_id: str) -> tuple[ShiftRequest, ...]: ...

    def save_request(self, request: ShiftRequest) -> None: ...

    def delete_request(self, shift_request_id: str) -> None: ...

    def list_assignments(self, shift_month_target_id: str) -> tuple[ShiftAssignment, ...]: ...

    def save_assignment(self, assignment: ShiftAssignment) -> None: ...

    def delete_assignment(self, shift_month_target_id: str, assignment_date: str) -> None: ...
