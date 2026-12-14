"""自動生成の入出力・進捗・中断に関する独立契約。"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from typing import Protocol

from shift_mini.core.confirmation_contracts import VersionReference
from shift_mini.core.objective import ObjectiveTerm
from shift_mini.core.problem import ProblemAssignment, ProblemShiftType, ShiftProblem


class GenerationStatus(StrEnum):
    OPTIMAL = "OPTIMAL"
    FEASIBLE = "FEASIBLE"
    INFEASIBLE = "INFEASIBLE"
    UNKNOWN = "UNKNOWN"
    MODEL_INVALID = "MODEL_INVALID"


class GenerationStopReason(StrEnum):
    COMPLETED = "completed"
    TIME_LIMIT = "time_limit"
    USER_STOP = "user_stop"


class GenerationStage(StrEnum):
    MODEL_BUILDING = "model_building"
    FEASIBILITY_SEARCH = "feasibility_search"
    IMPROVING = "improving"
    INFEASIBILITY_SEARCH = "infeasibility_search"


class InfeasibilityScope(StrEnum):
    RULE_TARGET_DATE = "rule_target_date"
    RULE_TARGET = "rule_target"
    RULE_DATE = "rule_date"
    TARGET_DATE = "target_date"


@dataclass(frozen=True, slots=True)
class GenerationOptions:
    start_date: date
    minimize_changes: bool


@dataclass(frozen=True, slots=True)
class GenerationParameters:
    time_limit_seconds: int
    configured_worker_count: int
    worker_count: int
    random_seed: int
    objective_weights: tuple[tuple[ObjectiveTerm, int], ...]


@dataclass(frozen=True, slots=True)
class GenerationProgress:
    stage: GenerationStage
    elapsed_seconds: float
    objective_value: int | None


@dataclass(frozen=True, slots=True)
class InfeasibilityCandidate:
    rule_type: str
    rule_id: str | None
    scope: InfeasibilityScope
    shift_target_id: str | None = None
    assignment_date: date | None = None


@dataclass(frozen=True, slots=True)
class GenerationOutcome:
    status: GenerationStatus
    stop_reason: GenerationStopReason
    assignments: tuple[ProblemAssignment, ...]
    objective_value: int | None
    objective_breakdown: tuple[tuple[ObjectiveTerm, int], ...]
    model_build_ms: int
    solve_ms: int
    infeasibility_candidates: tuple[InfeasibilityCandidate, ...] = ()


@dataclass(frozen=True, slots=True)
class SolverSettings:
    time_limit_seconds: int
    worker_limit: int
    objective_weights: tuple[tuple[ObjectiveTerm, int], ...]


@dataclass(frozen=True, slots=True)
class ConfirmedBoundaryAssignments:
    previous_month_confirmed: bool
    next_month_confirmed: bool
    previous_assignments: tuple[ProblemAssignment, ...] = ()
    next_assignments: tuple[ProblemAssignment, ...] = ()
    boundary_shift_types: tuple[ProblemShiftType, ...] = ()


@dataclass(frozen=True, slots=True)
class PreparedGeneration:
    generation_run_id: str
    problem: ShiftProblem
    options: GenerationOptions
    parameters: GenerationParameters
    input_sha256: str
    previous_month_confirmed: bool


@dataclass(frozen=True, slots=True)
class GenerationRun:
    generation_run_id: str
    shift_month_id: str
    started_at: str
    finished_at: str | None
    input_sha256: str
    input_format_version: int
    snapshot_sha256: str
    options: GenerationOptions
    parameters: GenerationParameters
    status: str
    stop_reason: str | None
    objective_value: int | None
    objective_breakdown: tuple[tuple[ObjectiveTerm, int], ...] | None
    build_ms: int | None
    solve_ms: int | None
    changed_cells: int | None
    previous_month_confirmed: bool
    evaluator_mismatch: bool | None
    infeasibility_candidates: tuple[InfeasibilityCandidate, ...] | None
    adoption_status: str
    adoption_decided_at: str | None
    assignments: tuple[ProblemAssignment, ...] = ()
    snapshot_json: str | None = None

    @property
    def display_status(self) -> str:
        return "error" if self.status == "running" else self.status


class StopToken(Protocol):
    def is_stop_requested(self) -> bool: ...


ProgressCallback = Callable[[GenerationProgress], None]


class ShiftSolver(Protocol):
    def solve(
        self,
        problem: ShiftProblem,
        options: GenerationOptions,
        parameters: GenerationParameters,
        on_progress: ProgressCallback,
        stop_token: StopToken,
    ) -> GenerationOutcome: ...


class ConfirmedAssignmentsReader(Protocol):
    def load(
        self, target_month: str, shift_target_ids: tuple[str, ...]
    ) -> ConfirmedBoundaryAssignments: ...

    def load_reference(
        self, reference: VersionReference | None, shift_target_ids: tuple[str, ...]
    ) -> ConfirmedBoundaryAssignments: ...


class GenerationRepository(Protocol):
    def transaction(self) -> AbstractContextManager[None]: ...

    def get_settings(self) -> SolverSettings: ...

    def save_settings(self, settings: SolverSettings) -> None: ...

    def save_run(self, run: GenerationRun) -> None: ...

    def get_run(self, generation_run_id: str) -> GenerationRun | None: ...

    def list_runs(self, shift_month_id: str) -> tuple[GenerationRun, ...]: ...
