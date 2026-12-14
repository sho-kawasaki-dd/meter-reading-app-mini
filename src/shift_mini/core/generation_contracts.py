"""自動生成の入出力・進捗・中断に関する独立契約。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from typing import Protocol

from shift_mini.core.objective import ObjectiveTerm
from shift_mini.core.problem import ProblemAssignment, ShiftProblem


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
