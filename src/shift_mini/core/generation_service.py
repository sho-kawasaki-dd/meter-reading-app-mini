"""自動生成の入力準備・履歴・採用を扱う Service。"""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from collections.abc import Callable
from dataclasses import dataclass, fields, is_dataclass, replace
from datetime import date
from enum import StrEnum
from typing import cast

from building_manager_mini.core.timeutil import utc_now
from shift_mini.core.common_settings import CommonSettingsReader
from shift_mini.core.confirmation_contracts import VersionReference
from shift_mini.core.evaluator import EvaluationIssue, EvaluationResult, evaluate
from shift_mini.core.generation_contracts import (
    ConfirmedAssignmentsReader,
    ConfirmedBoundaryAssignments,
    GenerationOptions,
    GenerationOutcome,
    GenerationParameters,
    GenerationRepository,
    GenerationRun,
    GenerationStatus,
    PreparedGeneration,
    ShiftSolver,
    SolverSettings,
)
from shift_mini.core.master_contracts import ShiftMasterRepository
from shift_mini.core.month_contracts import (
    MonthRepository,
    ShiftAssignment,
    ShiftMonth,
    ShiftMonthTarget,
)
from shift_mini.core.objective import (
    ObjectiveTerm,
    default_objective_weights,
    effective_worker_count,
    objective_breakdown,
    validate_objective_weights,
    weighted_objective_value,
)
from shift_mini.core.problem import ProblemAssignment, ShiftProblem, build_problem


class EmptyConfirmedAssignmentsReader:
    def load(
        self, target_month: str, shift_target_ids: tuple[str, ...]
    ) -> ConfirmedBoundaryAssignments:
        del target_month, shift_target_ids
        return ConfirmedBoundaryAssignments(False, False)

    def load_reference(
        self, reference: VersionReference | None, shift_target_ids: tuple[str, ...]
    ) -> ConfirmedBoundaryAssignments:
        del reference, shift_target_ids
        return ConfirmedBoundaryAssignments(False, False)


@dataclass(frozen=True, slots=True)
class GenerationPreparation:
    prepared: PreparedGeneration
    settings: SolverSettings
    empty_before_start_count: int


@dataclass(frozen=True, slots=True)
class GenerationPreview:
    empty_before_start_count: int
    previous_month_confirmed: bool
    unconfirmed_support_count: int
    snapshot_format_version: int


class GenerationService:
    def __init__(
        self,
        month_repository: MonthRepository,
        master_repository: ShiftMasterRepository,
        common_settings: CommonSettingsReader,
        generation_repository: GenerationRepository,
        *,
        boundary_reader: ConfirmedAssignmentsReader | None = None,
        logical_cpu_count: int | None = None,
        solver_factory: Callable[[], ShiftSolver] | None = None,
    ) -> None:
        self._months = month_repository
        self._masters = master_repository
        self._common = common_settings
        self._repository = generation_repository
        self._boundary_reader = boundary_reader or EmptyConfirmedAssignmentsReader()
        self._logical_cpu_count = os.cpu_count() if logical_cpu_count is None else logical_cpu_count
        self._solver_factory = solver_factory

    def create_solver(self) -> ShiftSolver:
        if self._solver_factory is None:
            raise RuntimeError("CP-SAT ソルバー工場関数が設定されていません。")
        return self._solver_factory()

    def get_settings(self) -> SolverSettings:
        return self._repository.get_settings()

    def save_settings(self, settings: SolverSettings) -> None:
        if type(settings.time_limit_seconds) is not int or settings.time_limit_seconds < 1:
            raise ValueError("生成時間上限は 1 秒以上にしてください。")
        if type(settings.worker_limit) is not int or settings.worker_limit < 1:
            raise ValueError("ワーカー数上限は 1 以上にしてください。")
        validate_objective_weights(settings.objective_weights)
        with self._repository.transaction():
            self._repository.save_settings(settings)

    def restore_default_weights(self) -> SolverSettings:
        current = self.get_settings()
        restored = replace(current, objective_weights=default_objective_weights())
        self.save_settings(restored)
        return restored

    def preview(self, shift_month_id: str, start_date: date) -> GenerationPreview:
        month, problem, _targets = self._build_problem(shift_month_id, start_date)
        return GenerationPreview(
            _empty_before_start_count(problem, start_date),
            problem.previous_month_confirmed,
            sum(slot.status == "unconfirmed" for slot in problem.support_slots),
            month.snapshot_format_version,
        )

    def prepare(self, shift_month_id: str, options: GenerationOptions) -> GenerationPreparation:
        with self._repository.transaction():
            month, problem, _targets = self._build_problem(shift_month_id, options.start_date)
            settings = self.get_settings()
            validate_objective_weights(settings.objective_weights)
            parameters = GenerationParameters(
                settings.time_limit_seconds,
                settings.worker_limit,
                effective_worker_count(settings.worker_limit, self._logical_cpu_count),
                0,
                settings.objective_weights,
            )
            input_sha256 = _input_sha256(month, problem, options)
            now = _timestamp()
            run = GenerationRun(
                str(uuid.uuid4()),
                month.shift_month_id,
                now,
                None,
                input_sha256,
                1,
                month.snapshot_sha256,
                options,
                parameters,
                "running",
                None,
                None,
                None,
                None,
                None,
                None,
                problem.previous_month_confirmed,
                None,
                None,
                "pending",
                None,
                snapshot_json=month.snapshot_json,
            )
            self._repository.save_run(run)
            empty_before_start = _empty_before_start_count(problem, options.start_date)
        return GenerationPreparation(
            PreparedGeneration(
                run.generation_run_id,
                problem,
                options,
                parameters,
                input_sha256,
                problem.previous_month_confirmed,
            ),
            settings,
            empty_before_start,
        )

    def complete(self, prepared: PreparedGeneration, outcome: GenerationOutcome) -> GenerationRun:
        with self._repository.transaction():
            run = self._require_running(prepared.generation_run_id)
            if outcome.status in {GenerationStatus.OPTIMAL, GenerationStatus.FEASIBLE}:
                breakdown, objective_value, changed_cells, mismatch = self._evaluate_outcome(
                    prepared, outcome
                )
                updated = replace(
                    run,
                    finished_at=_timestamp(),
                    status=outcome.status.value.lower(),
                    stop_reason=outcome.stop_reason.value,
                    objective_value=objective_value,
                    objective_breakdown=breakdown,
                    build_ms=outcome.model_build_ms,
                    solve_ms=outcome.solve_ms,
                    changed_cells=changed_cells,
                    evaluator_mismatch=mismatch,
                    infeasibility_candidates=outcome.infeasibility_candidates,
                    assignments=outcome.assignments,
                )
            elif outcome.status == GenerationStatus.MODEL_INVALID:
                updated = self._error_run(
                    run,
                    stop_reason=outcome.stop_reason.value
                    if outcome.stop_reason.value in {"completed", "user_stop"}
                    else None,
                    build_ms=outcome.model_build_ms,
                    solve_ms=outcome.solve_ms,
                )
            else:
                updated = replace(
                    run,
                    finished_at=_timestamp(),
                    status=outcome.status.value.lower(),
                    stop_reason=outcome.stop_reason.value,
                    objective_value=None,
                    objective_breakdown=None,
                    assignments=(),
                    build_ms=outcome.model_build_ms,
                    solve_ms=outcome.solve_ms,
                    changed_cells=None,
                    evaluator_mismatch=None,
                    infeasibility_candidates=(
                        outcome.infeasibility_candidates
                        if outcome.status == GenerationStatus.INFEASIBLE
                        else None
                    ),
                    adoption_status="no_solution",
                )
            self._repository.save_run(updated)
            return updated

    def record_error(
        self,
        generation_run_id: str,
        *,
        stop_reason: str | None = None,
        build_ms: int | None = None,
        solve_ms: int | None = None,
    ) -> GenerationRun:
        if stop_reason not in {None, "completed", "user_stop"}:
            raise ValueError("異常終了の終了理由が不正です。")
        if any(
            value is not None and (type(value) is not int or value < 0)
            for value in (build_ms, solve_ms)
        ):
            raise ValueError("異常終了の計測時間が不正です。")
        with self._repository.transaction():
            run = self._require_running(generation_run_id)
            updated = self._error_run(
                run,
                stop_reason=stop_reason,
                build_ms=build_ms,
                solve_ms=solve_ms,
            )
            self._repository.save_run(updated)
            return updated

    def adopt(self, generation_run_id: str) -> int:
        with self._repository.transaction():
            run = self._repository.get_run(generation_run_id)
            if run is None or run.status not in {"optimal", "feasible"}:
                raise ValueError("採用できる生成結果がありません。")
            if run.adoption_status != "pending":
                raise ValueError("この生成結果は既に採否が決まっています。")
            month, problem, targets = self._build_problem(
                run.shift_month_id, run.options.start_date
            )
            if (
                _input_sha256(month, problem, run.options) != run.input_sha256
                or month.snapshot_sha256 != run.snapshot_sha256
            ):
                raise ValueError(
                    "生成開始後に入力が変更されたため採用できません。再生成してください。"
                )
            assignments = {
                (item.shift_target_id, item.assignment_date): item.shift_type_id
                for item in run.assignments
            }
            target_rows = {item.shift_target_id: item for item in targets}
            current = {
                (item.shift_target_id, item.assignment_date): item
                for item in problem.assignments
                if not item.is_boundary
            }
            changed = 0
            now = _timestamp()
            for target in problem.targets:
                row = target_rows[target.shift_target_id]
                for day in problem.days:
                    assignment_date = day.calendar_date
                    if assignment_date < run.options.start_date.isoformat() or not _is_employed(
                        target.employment_start_date,
                        target.employment_end_date,
                        day.calendar_date,
                    ):
                        continue
                    key = target.shift_target_id, assignment_date
                    existing = current.get(key)
                    if existing is not None and existing.is_fixed:
                        continue
                    shift_type_id = assignments.get(key)
                    if shift_type_id is None:
                        raise ValueError("生成結果に採用対象セルがありません。")
                    if existing is not None and existing.shift_type_id == shift_type_id:
                        continue
                    self._months.save_assignment(
                        ShiftAssignment(
                            row.shift_month_target_id,
                            assignment_date,
                            shift_type_id,
                            False,
                            now,
                        )
                    )
                    changed += 1
            self._repository.save_run(
                replace(run, adoption_status="adopted", adoption_decided_at=now)
            )
            return changed

    def discard(self, generation_run_id: str) -> None:
        with self._repository.transaction():
            run = self._repository.get_run(generation_run_id)
            if run is None or run.status not in {"optimal", "feasible"}:
                raise ValueError("破棄できる生成結果がありません。")
            if run.adoption_status != "pending":
                raise ValueError("この生成結果は既に採否が決まっています。")
            self._repository.save_run(
                replace(run, adoption_status="discarded", adoption_decided_at=_timestamp())
            )

    def list_runs(self, shift_month_id: str) -> tuple[GenerationRun, ...]:
        return self._repository.list_runs(shift_month_id)

    def _build_problem(
        self, shift_month_id: str, start_date: date
    ) -> tuple[ShiftMonth, ShiftProblem, tuple[ShiftMonthTarget, ...]]:
        month = next(
            (item for item in self._months.list_months() if item.shift_month_id == shift_month_id),
            None,
        )
        if month is None:
            raise ValueError("対象月が見つかりません。")
        if month.status not in {"drafting", "revising"}:
            raise ValueError("自動生成できるのは作成中または変更編集中の月だけです。")
        targets = self._months.list_targets(shift_month_id)
        if not targets:
            raise ValueError("対象者が 0 人のため自動生成できません。")
        days = {item.calendar_date for item in self._snapshot_days(month)}
        if start_date.isoformat() not in days:
            raise ValueError("対象開始日は対象月内の日付にしてください。")
        requests = tuple(
            request
            for target in targets
            for request in self._months.list_requests(target.shift_month_target_id)
        )
        assignments = tuple(
            assignment
            for target in targets
            for assignment in self._months.list_assignments(target.shift_month_target_id)
        )
        first = date.fromisoformat(month.target_month + "-01")
        next_month = (
            date(first.year + 1, 1, 1)
            if first.month == 12
            else date(first.year, first.month + 1, 1)
        )
        support = self._masters.list_support_slots(first.isoformat(), next_month.isoformat())
        boundary = self._boundary_reader.load(
            month.target_month, tuple(item.shift_target_id for item in targets)
        )
        inactive_staff = frozenset(
            item.staff_id
            for item in self._common.list_staff(include_inactive=True)
            if not item.is_active
        )
        problem = build_problem(
            month,
            targets,
            requests,
            assignments,
            support,
            boundary.previous_assignments,
            boundary.next_assignments,
            timezone_name=self._common.get_timezone(),
            inactive_staff_ids=inactive_staff,
            previous_month_confirmed=boundary.previous_month_confirmed,
            next_month_confirmed=boundary.next_month_confirmed,
            boundary_shift_types=boundary.boundary_shift_types,
        )
        return month, problem, targets

    def _snapshot_days(self, month: ShiftMonth):
        from shift_mini.core.month_snapshot import parse_month_snapshot

        return parse_month_snapshot(month.snapshot_json).calendar_days

    def _evaluate_outcome(
        self, prepared: PreparedGeneration, outcome: GenerationOutcome
    ) -> tuple[tuple[tuple[ObjectiveTerm, int], ...], int, int, bool]:
        problem = prepared.problem
        evaluated_problem = replace(problem, assignments=outcome.assignments)
        result = evaluate(evaluated_problem)
        current = {
            (item.shift_target_id, item.assignment_date): item for item in problem.assignments
        }
        returned = {
            (item.shift_target_id, item.assignment_date): item for item in outcome.assignments
        }
        mutable_cells: set[tuple[str, str]] = set()
        for target in problem.targets:
            for day in problem.days:
                key = target.shift_target_id, day.calendar_date
                existing = current.get(key)
                if (
                    day.calendar_date >= prepared.options.start_date.isoformat()
                    and _is_employed(
                        target.employment_start_date,
                        target.employment_end_date,
                        day.calendar_date,
                    )
                    and (existing is None or not existing.is_fixed)
                ):
                    mutable_cells.add(key)
        changed = sum(
            returned.get(key) is None
            or current.get(key) is None
            or returned[key].shift_type_id != current[key].shift_type_id
            for key in mutable_cells
        )
        assignments = tuple(
            (item.shift_target_id, item.assignment_date, item.shift_type_id)
            for item in outcome.assignments
        )
        breakdown = objective_breakdown(
            problem,
            result,
            assignments,
            minimize_changes=prepared.options.minimize_changes,
            changed_cells=changed,
        )
        objective_value = weighted_objective_value(breakdown, prepared.parameters.objective_weights)
        mismatch = (
            outcome.objective_value != objective_value
            or outcome.objective_breakdown != breakdown
            or _has_unexpected_hard_issues(problem, result, prepared.options.start_date)
        )
        if outcome.objective_value is None:
            mismatch = True
        return breakdown, objective_value, changed, mismatch

    def _require_running(self, generation_run_id: str) -> GenerationRun:
        run = self._repository.get_run(generation_run_id)
        if run is None or run.status != "running":
            raise ValueError("実行中の生成履歴が見つかりません。")
        return run

    def _error_run(
        self,
        run: GenerationRun,
        *,
        stop_reason: str | None,
        build_ms: int | None,
        solve_ms: int | None,
    ) -> GenerationRun:
        return replace(
            run,
            finished_at=_timestamp(),
            status="error",
            stop_reason=stop_reason,
            objective_value=None,
            objective_breakdown=None,
            assignments=(),
            build_ms=build_ms,
            solve_ms=solve_ms,
            changed_cells=None,
            evaluator_mismatch=None,
            infeasibility_candidates=None,
            adoption_status="no_solution",
        )


def default_generation_start_date(target_month: str, today: date) -> date:
    try:
        year, month = (int(value) for value in target_month.split("-"))
        first = date(year, month, 1)
    except (ValueError, TypeError) as error:
        raise ValueError("対象月は YYYY-MM 形式で指定してください。") from error
    if first.strftime("%Y-%m") != target_month:
        raise ValueError("対象月は YYYY-MM 形式で指定してください。")
    return today if (today.year, today.month) == (year, month) else first


def _input_sha256(month: ShiftMonth, problem: ShiftProblem, options: GenerationOptions) -> str:
    payload = {
        "format_version": 1,
        "snapshot_sha256": month.snapshot_sha256,
        "problem": _canonical(problem),
        "options": {
            "start_date": options.start_date.isoformat(),
            "minimize_changes": options.minimize_changes,
        },
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _empty_before_start_count(problem: ShiftProblem, start_date: date) -> int:
    assignments = {(item.shift_target_id, item.assignment_date) for item in problem.assignments}
    return sum(
        1
        for target in problem.targets
        for day in problem.days
        if day.calendar_date < start_date.isoformat()
        and _is_employed(
            target.employment_start_date,
            target.employment_end_date,
            day.calendar_date,
        )
        and (target.shift_target_id, day.calendar_date) not in assignments
    )


def _canonical(value: object) -> object:
    if isinstance(value, StrEnum):
        return value.value
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, ProblemAssignment) and value.boundary_shift_type is None:
        return {
            item.name: _canonical(getattr(value, item.name))
            for item in fields(value)
            if item.name != "boundary_shift_type"
        }
    if is_dataclass(value) and not isinstance(value, type):
        return {item.name: _canonical(getattr(value, item.name)) for item in fields(value)}
    if isinstance(value, dict):
        items = cast(dict[object, object], value)
        return {
            str(key): _canonical(item)
            for key, item in sorted(items.items(), key=lambda pair: str(pair[0]))
        }
    if isinstance(value, (tuple, list)):
        items = cast(tuple[object, ...] | list[object], value)
        return [_canonical(item) for item in items]
    if isinstance(value, (set, frozenset)):
        items = cast(set[object] | frozenset[object], value)
        canonical = [_canonical(item) for item in items]
        return sorted(
            canonical,
            key=lambda item: json.dumps(item, ensure_ascii=False, sort_keys=True),
        )
    return value


def _timestamp() -> str:
    return utc_now().isoformat(timespec="seconds").replace("+00:00", "Z")


def _is_employed(start: str | None, end: str | None, day: str) -> bool:
    assigned = date.fromisoformat(day)
    return (start is None or assigned >= date.fromisoformat(start)) and (
        end is None or assigned <= date.fromisoformat(end)
    )


def _has_unexpected_hard_issues(
    problem: ShiftProblem, result: EvaluationResult, start_date: date
) -> bool:
    fixed_or_before = {
        (target.shift_target_id, day.calendar_date)
        for target in problem.targets
        for day in problem.days
        if day.calendar_date < start_date.isoformat()
    } | {
        (item.shift_target_id, item.assignment_date)
        for item in problem.assignments
        if item.is_fixed
    }
    allowed_existing = {
        _issue_signature(item)
        for item in evaluate(problem).issues
        if item.category in {"integrity", "required"}
        and item.target_id is not None
        and item.date is not None
        and (item.target_id, item.date) in fixed_or_before
    }
    return any(
        item.category in {"integrity", "required"}
        and _issue_signature(item) not in allowed_existing
        for item in result.issues
    )


def _issue_signature(issue: EvaluationIssue) -> tuple[object, ...]:
    return (
        issue.category,
        issue.rule_id,
        issue.target_id,
        issue.date,
        issue.interval_start,
        issue.interval_end,
        issue.quantity,
        issue.quantity_unit,
    )
