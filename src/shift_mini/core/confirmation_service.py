from __future__ import annotations

import hashlib
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass

from building_manager_mini.core.timeutil import utc_now
from shift_mini.core.common_settings import CommonSettingsReader
from shift_mini.core.confirmation_contracts import (
    ConfirmationPreview,
    ConfirmationRepository,
    VersionDraft,
    VersionEvaluationInputs,
    VersionHistoryEntry,
    VersionReference,
    VersionSupportSlot,
    VersionTarget,
)
from shift_mini.core.evaluator import EvaluationResult
from shift_mini.core.month_contracts import (
    MonthRepository,
    ShiftAssignment,
    ShiftMonth,
    ShiftRequest,
)
from shift_mini.core.problem import ShiftProblem
from shift_mini.core.version_content import (
    assignment_changes,
    canonical_json,
    evaluation_json,
    support_slot_changes,
    version_content_sha256,
)

_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")


@dataclass(frozen=True, slots=True)
class _ConfirmationInputs:
    month: ShiftMonth
    targets: tuple[VersionTarget, ...]
    assignments: tuple[ShiftAssignment, ...]
    requests: tuple[ShiftRequest, ...]
    support_slots: tuple[VersionSupportSlot, ...]
    previous_reference: VersionReference | None
    next_reference: VersionReference | None
    evaluation: EvaluationResult
    input_sha256: str
    content_sha256: str


class ConfirmationService:
    def __init__(
        self,
        month_repository: MonthRepository,
        confirmation_repository: ConfirmationRepository,
        common_settings: CommonSettingsReader,
        evaluate_month: Callable[[str], tuple[ShiftProblem, EvaluationResult]],
    ) -> None:
        self._months = month_repository
        self._repository = confirmation_repository
        self._common = common_settings
        self._evaluate_month = evaluate_month

    def preview(self, shift_month_id: str) -> ConfirmationPreview:
        inputs = self._inputs(shift_month_id)
        integrity = tuple(
            item.message for item in inputs.evaluation.issues if item.category == "integrity"
        )
        assignment_diff: tuple[dict[str, object], ...] = ()
        support_diff: tuple[dict[str, object], ...] = ()
        if inputs.month.status == "revising":
            latest_version = self._repository.latest_version(shift_month_id)
            if latest_version < 1:
                raise ValueError("変更元の確定版がありません。")
            previous = self._repository.version_evaluation_inputs(shift_month_id, latest_version)
            assignment_diff = assignment_changes(previous.assignments, inputs.assignments)
            support_diff = support_slot_changes(
                self._repository.version_support_slots(shift_month_id, latest_version),
                inputs.support_slots,
            )
        return ConfirmationPreview(
            shift_month_id,
            inputs.input_sha256,
            inputs.evaluation,
            integrity,
            sum(issue.category == "required" for issue in inputs.evaluation.issues),
            len(inputs.evaluation.warnings),
            _shortage_interval_count(inputs.evaluation),
            sum(slot.slot.status == "unconfirmed" for slot in inputs.support_slots),
            inputs.previous_reference is None,
            assignment_diff,
            support_diff,
        )

    def latest_version(self, shift_month_id: str) -> int:
        self._month(shift_month_id)
        return self._repository.latest_version(shift_month_id)

    def version_history(self, shift_month_id: str) -> tuple[VersionHistoryEntry, ...]:
        self._month(shift_month_id)
        return self._repository.version_history(shift_month_id)

    def version_evaluation_inputs(
        self, shift_month_id: str, version: int
    ) -> VersionEvaluationInputs:
        self._month(shift_month_id)
        return self._repository.version_evaluation_inputs(shift_month_id, version)

    def version_support_slots(
        self, shift_month_id: str, version: int
    ) -> tuple[VersionSupportSlot, ...]:
        self._month(shift_month_id)
        return self._repository.version_support_slots(shift_month_id, version)

    def version_targets(self, shift_month_id: str, version: int) -> tuple[VersionTarget, ...]:
        self._month(shift_month_id)
        return self._repository.version_targets(shift_month_id, version)

    def version_references(
        self, shift_month_id: str, version: int
    ) -> tuple[VersionReference | None, VersionReference | None]:
        self._month(shift_month_id)
        return self._repository.version_references(shift_month_id, version)

    def adjacent_references(
        self, target_month: str
    ) -> tuple[VersionReference | None, VersionReference | None]:
        return self._repository.adjacent_references(target_month)

    def revision_discard_counts(self, shift_month_id: str) -> tuple[int, int]:
        month = self._month(shift_month_id)
        if month.status != "revising":
            raise ValueError("変更の破棄内容を確認できるのは変更編集中の月だけです。")
        latest_version = self._repository.latest_version(shift_month_id)
        if latest_version < 1:
            raise ValueError("破棄する変更元の確定版がありません。")
        previous = self._repository.version_evaluation_inputs(shift_month_id, latest_version)
        targets = self._months.list_targets(shift_month_id)
        current_assignments = tuple(
            assignment
            for target in targets
            for assignment in self._months.list_assignments(target.shift_month_target_id)
        )
        previous_assignments_by_cell = {
            (item.shift_month_target_id, item.assignment_date): (
                item.shift_type_id,
                item.is_fixed,
            )
            for item in previous.assignments
        }
        current_assignments_by_cell = {
            (item.shift_month_target_id, item.assignment_date): (
                item.shift_type_id,
                item.is_fixed,
            )
            for item in current_assignments
        }
        assignment_count = sum(
            previous_assignments_by_cell.get(key) != current_assignments_by_cell.get(key)
            for key in previous_assignments_by_cell.keys() | current_assignments_by_cell.keys()
        )
        current_support_slots = tuple(
            VersionSupportSlot(
                slot,
                self._repository.list_support_attribute_names(slot.support_slot_id),
            )
            for slot in self._repository.list_support_slots(month.target_month)
        )
        previous_support_slots = self._repository.version_support_slots(
            shift_month_id, latest_version
        )
        previous_by_id = {item.slot.support_slot_id: item for item in previous_support_slots}
        current_by_id = {item.slot.support_slot_id: item for item in current_support_slots}
        support_count = sum(
            canonical_json(previous_by_id.get(identifier))
            != canonical_json(current_by_id.get(identifier))
            for identifier in previous_by_id.keys() | current_by_id.keys()
        )
        return assignment_count, support_count

    def confirm(
        self,
        shift_month_id: str,
        *,
        expected_input_sha256: str,
        confirmed_by_staff_id: str,
        required_violation_reason: str | None = None,
        unconfirmed_support_reason: str | None = None,
    ) -> int:
        _validate_uuid(confirmed_by_staff_id)
        staff = next(
            (
                item
                for item in self._common.list_staff(include_inactive=True)
                if item.staff_id == confirmed_by_staff_id and item.is_active
            ),
            None,
        )
        if staff is None:
            raise ValueError("確定操作者には有効な担当者を選択してください。")
        with self._repository.transaction():
            inputs = self._inputs(shift_month_id)
            if inputs.month.status != "drafting":
                raise ValueError("初回確定できるのは作成中の月だけです。")
            if inputs.input_sha256 != expected_input_sha256:
                raise ValueError("確定前に入力が変更されました。評価をやり直してください。")
            integrity_issues = tuple(
                item for item in inputs.evaluation.issues if item.category == "integrity"
            )
            if integrity_issues:
                raise ValueError("データ整合性の違反があるため確定できません。")
            required_count = sum(item.category == "required" for item in inputs.evaluation.issues)
            required_reason = (
                _validated_reason(required_violation_reason, "必須条件違反の理由")
                if required_count
                else None
            )
            unconfirmed_count = sum(
                item.slot.status == "unconfirmed" for item in inputs.support_slots
            )
            unconfirmed_reason = (
                _validated_reason(unconfirmed_support_reason, "未確定応援の理由")
                if unconfirmed_count
                else None
            )
            version_number = self._repository.latest_version(shift_month_id) + 1
            if version_number != 1:
                raise ValueError("初回確定の対象月に既存の版があります。")
            now = _timestamp()
            self._repository.save_version(
                VersionDraft(
                    shift_month_id,
                    version_number,
                    now,
                    staff.staff_id,
                    staff.display_name,
                    None,
                    required_reason,
                    unconfirmed_reason,
                    inputs.month.snapshot_sha256,
                    inputs.content_sha256,
                    evaluation_json(inputs.evaluation),
                    required_count,
                    len(inputs.evaluation.warnings),
                    _shortage_interval_count(inputs.evaluation),
                    inputs.previous_reference,
                    inputs.next_reference,
                    inputs.targets,
                    inputs.assignments,
                    inputs.requests,
                    inputs.support_slots,
                )
            )
            self._repository.set_month_status(shift_month_id, "confirmed", now)
        return version_number

    def start_revision(self, shift_month_id: str) -> None:
        with self._repository.transaction():
            month = self._month(shift_month_id)
            if month.status != "confirmed":
                raise ValueError("変更編集を開始できるのは確定済みの月だけです。")
            if self._repository.latest_version(shift_month_id) < 1:
                raise ValueError("確定版がありません。")
            self._repository.start_revision(shift_month_id, _timestamp())

    def confirm_revision(
        self,
        shift_month_id: str,
        *,
        expected_input_sha256: str,
        confirmed_by_staff_id: str,
        change_reason: str,
        required_violation_reason: str | None = None,
        unconfirmed_support_reason: str | None = None,
    ) -> int:
        _validate_uuid(confirmed_by_staff_id)
        staff = next(
            (
                item
                for item in self._common.list_staff(include_inactive=True)
                if item.staff_id == confirmed_by_staff_id and item.is_active
            ),
            None,
        )
        if staff is None:
            raise ValueError("確定操作者には有効な担当者を選択してください。")
        normalized_change_reason = _validated_reason(change_reason, "変更理由")
        with self._repository.transaction():
            inputs = self._inputs(shift_month_id)
            if inputs.month.status != "revising":
                raise ValueError("変更を確定できるのは変更編集中の月だけです。")
            if inputs.input_sha256 != expected_input_sha256:
                raise ValueError("確定前に入力が変更されました。評価をやり直してください。")
            if any(item.category == "integrity" for item in inputs.evaluation.issues):
                raise ValueError("データ整合性の違反があるため変更を確定できません。")

            previous_version = self._repository.latest_version(shift_month_id)
            if previous_version < 1:
                raise ValueError("変更元の確定版がありません。")
            previous = self._repository.version_evaluation_inputs(shift_month_id, previous_version)
            assignment_diff = assignment_changes(previous.assignments, inputs.assignments)
            support_diff = support_slot_changes(
                self._repository.version_support_slots(shift_month_id, previous_version),
                inputs.support_slots,
            )
            if not assignment_diff and not support_diff:
                raise ValueError("確定版からの変更がありません。")

            required_count = sum(item.category == "required" for item in inputs.evaluation.issues)
            required_reason = (
                _validated_reason(required_violation_reason, "必須条件違反の理由")
                if required_count
                else None
            )
            unconfirmed_count = sum(
                item.slot.status == "unconfirmed" for item in inputs.support_slots
            )
            unconfirmed_reason = (
                _validated_reason(unconfirmed_support_reason, "未確定応援の理由")
                if unconfirmed_count
                else None
            )

            version_number = previous_version + 1
            now = _timestamp()
            self._repository.save_version(
                VersionDraft(
                    shift_month_id,
                    version_number,
                    now,
                    staff.staff_id,
                    staff.display_name,
                    normalized_change_reason,
                    required_reason,
                    unconfirmed_reason,
                    inputs.month.snapshot_sha256,
                    inputs.content_sha256,
                    evaluation_json(inputs.evaluation),
                    required_count,
                    len(inputs.evaluation.warnings),
                    _shortage_interval_count(inputs.evaluation),
                    inputs.previous_reference,
                    inputs.next_reference,
                    inputs.targets,
                    inputs.assignments,
                    inputs.requests,
                    inputs.support_slots,
                )
            )
            self._repository.save_revision_changes(
                shift_month_id,
                version_number,
                assignment_diff,
                support_diff,
            )
            self._repository.set_month_status(shift_month_id, "confirmed", now)
        return version_number

    def discard_revision(self, shift_month_id: str) -> None:
        with self._repository.transaction():
            month = self._month(shift_month_id)
            if month.status != "revising":
                raise ValueError("変更を破棄できるのは変更編集中の月だけです。")
            version = self._repository.latest_version(shift_month_id)
            if version < 1:
                raise ValueError("破棄する変更元の確定版がありません。")
            inputs = self._repository.version_evaluation_inputs(shift_month_id, version)
            self._repository.restore_revision(
                shift_month_id,
                inputs.assignments,
                inputs.support_slots,
                _timestamp(),
            )

    def _inputs(self, shift_month_id: str) -> _ConfirmationInputs:
        month = self._month(shift_month_id)
        if month.status not in {"drafting", "revising"}:
            raise ValueError("初回確定は作成中の月だけ、変更確定は変更編集中の月だけです。")
        targets = self._months.list_targets(shift_month_id)
        staff_by_id = {
            item.staff_id: item for item in self._common.list_staff(include_inactive=True)
        }
        version_targets = tuple(
            VersionTarget(
                target.shift_month_target_id,
                target.shift_target_id,
                target.staff_id,
                staff_by_id[target.staff_id].display_name,
                target.display_order,
            )
            for target in targets
            if target.staff_id in staff_by_id
        )
        if len(version_targets) != len(targets):
            raise ValueError("月の対象者に対応する共通担当者が見つかりません。")
        assignments = tuple(
            assignment
            for target in targets
            for assignment in self._months.list_assignments(target.shift_month_target_id)
        )
        requests = tuple(
            request
            for target in targets
            for request in self._months.list_requests(target.shift_month_target_id)
        )
        slots = tuple(
            VersionSupportSlot(
                slot,
                self._repository.list_support_attribute_names(slot.support_slot_id),
            )
            for slot in self._repository.list_support_slots(month.target_month)
        )
        previous, following = self._repository.adjacent_references(month.target_month)
        problem, evaluation = self._evaluate_month(shift_month_id)
        content_hash = version_content_sha256(
            snapshot_sha256=month.snapshot_sha256,
            targets=version_targets,
            assignments=assignments,
            requests=requests,
            support_slots=slots,
            previous_reference=_reference_tuple(previous),
            next_reference=_reference_tuple(following),
        )
        input_hash = hashlib.sha256(
            canonical_json(
                {"format_version": 1, "content_sha256": content_hash, "problem": problem}
            ).encode("utf-8")
        ).hexdigest()
        return _ConfirmationInputs(
            month,
            version_targets,
            assignments,
            requests,
            slots,
            previous,
            following,
            evaluation,
            input_hash,
            content_hash,
        )

    def _month(self, shift_month_id: str) -> ShiftMonth:
        month = next(
            (item for item in self._months.list_months() if item.shift_month_id == shift_month_id),
            None,
        )
        if month is None:
            raise ValueError("対象月が見つかりません。")
        return month


def _shortage_interval_count(evaluation: EvaluationResult) -> int:
    return len(
        {
            (item.date, item.interval_index, item.attribute_id)
            for item in evaluation.staffing
            if item.shortage > 0
        }
    )


def _reference_tuple(reference: VersionReference | None) -> tuple[str, int] | None:
    if reference is None:
        return None
    return reference.shift_month_id, reference.version


def _validated_reason(value: str | None, label: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{label}を入力してください。")
    reason = value.strip()
    if not 1 <= len(reason) <= 2000:
        raise ValueError(f"{label}は 1 文字以上 2,000 文字以下で入力してください。")
    return reason


def _validate_uuid(value: str) -> None:
    try:
        parsed = uuid.UUID(value)
    except (AttributeError, ValueError) as error:
        raise ValueError("確定操作者の担当者 UUID が不正です。") from error
    if str(parsed) != value or _UUID.fullmatch(value) is None:
        raise ValueError("確定操作者の担当者 UUID が不正です。")


def _timestamp() -> str:
    return utc_now().isoformat(timespec="microseconds").replace("+00:00", "Z")
