from __future__ import annotations

from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Protocol

from shift_mini.core.evaluator import EvaluationIssue, EvaluationResult
from shift_mini.core.month_contracts import (
    ShiftAssignment,
    ShiftRequest,
)
from shift_mini.core.support_contracts import SupportSlot


@dataclass(frozen=True, slots=True)
class VersionReference:
    shift_month_id: str
    version: int


@dataclass(frozen=True, slots=True)
class VersionTarget:
    shift_month_target_id: str
    shift_target_id: str
    staff_id: str
    staff_name_snapshot: str
    display_order: int


@dataclass(frozen=True, slots=True)
class VersionSupportSlot:
    slot: SupportSlot
    attributes: tuple[tuple[str, str], ...]


@dataclass(frozen=True, slots=True)
class VersionEvaluationInputs:
    assignments: tuple[ShiftAssignment, ...]
    requests: tuple[ShiftRequest, ...]
    support_slots: tuple[SupportSlot, ...]


@dataclass(frozen=True, slots=True)
class VersionDraft:
    shift_month_id: str
    version: int
    confirmed_at: str
    confirmed_by_staff_id: str
    confirmed_by_name_snapshot: str
    change_reason: str | None
    required_violation_reason: str | None
    unconfirmed_support_reason: str | None
    snapshot_sha256: str
    content_sha256: str
    evaluation_json: str
    required_violation_count: int
    warning_count: int
    shortage_interval_count: int
    previous_reference: VersionReference | None
    next_reference: VersionReference | None
    targets: tuple[VersionTarget, ...]
    assignments: tuple[ShiftAssignment, ...]
    requests: tuple[ShiftRequest, ...]
    support_slots: tuple[VersionSupportSlot, ...]


@dataclass(frozen=True, slots=True)
class ConfirmationPreview:
    shift_month_id: str
    input_sha256: str
    evaluation: EvaluationResult
    integrity_issues: tuple[str, ...]
    required_violation_count: int
    warning_count: int
    shortage_interval_count: int
    unconfirmed_support_count: int
    previous_month_unconfirmed: bool
    assignment_changes: tuple[dict[str, object], ...]
    support_changes: tuple[dict[str, object], ...]


@dataclass(frozen=True, slots=True)
class VersionAssignmentChange:
    shift_month_target_id: str
    staff_name_snapshot: str
    assignment_date: str
    before_shift_type_id: str | None
    after_shift_type_id: str | None


@dataclass(frozen=True, slots=True)
class VersionSupportChange:
    support_slot_id: str
    change_type: str
    before_json: str | None
    after_json: str | None


@dataclass(frozen=True, slots=True)
class VersionHistoryEntry:
    shift_month_id: str
    version: int
    confirmed_at: str
    confirmed_by_staff_id: str
    confirmed_by_name_snapshot: str
    change_reason: str | None
    required_violation_reason: str | None
    unconfirmed_support_reason: str | None
    snapshot_sha256: str
    content_sha256: str
    evaluation_json: str
    required_violation_count: int
    warning_count: int
    shortage_interval_count: int
    previous_reference: VersionReference | None
    next_reference: VersionReference | None
    assignment_changes: tuple[VersionAssignmentChange, ...]
    support_changes: tuple[VersionSupportChange, ...]


@dataclass(frozen=True, slots=True)
class BoundaryImpact:
    side: str
    recorded_reference: VersionReference | None
    latest_reference: VersionReference | None
    introduced_issues: tuple[EvaluationIssue, ...]
    resolved_issues: tuple[EvaluationIssue, ...]


class ConfirmationRepository(Protocol):
    def transaction(self) -> AbstractContextManager[None]: ...

    def list_support_slots(self, target_month: str) -> tuple[SupportSlot, ...]: ...

    def list_support_attribute_names(self, support_slot_id: str) -> tuple[tuple[str, str], ...]: ...

    def adjacent_references(
        self, target_month: str
    ) -> tuple[VersionReference | None, VersionReference | None]: ...

    def save_version(self, version: VersionDraft) -> None: ...

    def set_month_status(self, shift_month_id: str, status: str, updated_at: str) -> None: ...

    def start_revision(self, shift_month_id: str, started_at: str) -> None: ...

    def latest_version(self, shift_month_id: str) -> int: ...

    def version_history(self, shift_month_id: str) -> tuple[VersionHistoryEntry, ...]: ...

    def version_references(
        self, shift_month_id: str, version: int
    ) -> tuple[VersionReference | None, VersionReference | None]: ...

    def version_targets(self, shift_month_id: str, version: int) -> tuple[VersionTarget, ...]: ...

    def version_evaluation_inputs(
        self, shift_month_id: str, version: int
    ) -> VersionEvaluationInputs: ...

    def version_support_slots(
        self, shift_month_id: str, version: int
    ) -> tuple[VersionSupportSlot, ...]: ...

    def save_revision_changes(
        self,
        shift_month_id: str,
        version: int,
        assignment_changes: tuple[dict[str, object], ...],
        support_changes: tuple[dict[str, object], ...],
    ) -> None: ...

    def restore_revision(
        self,
        shift_month_id: str,
        assignments: tuple[ShiftAssignment, ...],
        support_slots: tuple[SupportSlot, ...],
        updated_at: str,
    ) -> None: ...

    def support_slot_in_any_version(self, support_slot_id: str) -> bool: ...
