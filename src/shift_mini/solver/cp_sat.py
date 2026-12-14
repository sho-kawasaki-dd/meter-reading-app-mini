"""CP-SAT を使った二段階シフト生成。"""

from __future__ import annotations

import threading
import time
from dataclasses import replace

from ortools.sat.python import cp_model

from shift_mini.core.evaluator import evaluate
from shift_mini.core.generation_contracts import (
    GenerationOptions,
    GenerationOutcome,
    GenerationParameters,
    GenerationProgress,
    GenerationStage,
    GenerationStatus,
    GenerationStopReason,
    InfeasibilityCandidate,
    ProgressCallback,
    StopToken,
)
from shift_mini.core.objective import objective_breakdown, weighted_objective_value
from shift_mini.core.problem import ProblemAssignment, ShiftProblem
from shift_mini.solver._cp_sat import create_solver, solve, stop_search
from shift_mini.solver.model import CpSatModel, build_cp_sat_model

_PROGRESS_INTERVAL_SECONDS = 0.2


class CpSatShiftSolver:
    def solve(
        self,
        problem: ShiftProblem,
        options: GenerationOptions,
        parameters: GenerationParameters,
        on_progress: ProgressCallback,
        stop_token: StopToken,
    ) -> GenerationOutcome:
        if parameters.time_limit_seconds < 1:
            raise ValueError("求解時間上限は 1 秒以上にしてください。")
        if parameters.worker_count < 1:
            raise ValueError("実際のワーカー数は 1 以上にしてください。")
        solve_started = time.monotonic()
        on_progress(GenerationProgress(GenerationStage.MODEL_BUILDING, 0.0, None))
        builder, built = build_cp_sat_model(
            problem,
            start_date=options.start_date,
            minimize_changes=options.minimize_changes,
            objective_weights=parameters.objective_weights,
        )
        build_ms = round((time.monotonic() - solve_started) * 1000)
        if stop_token.is_stop_requested():
            return self._empty_outcome(
                GenerationStatus.UNKNOWN,
                GenerationStopReason.USER_STOP,
                build_ms,
                0,
            )

        solve_started = time.monotonic()
        feasibility_solver = create_solver()
        feasibility_callback = _ProgressCallback(
            feasibility_solver,
            on_progress,
            stop_token,
            GenerationStage.FEASIBILITY_SEARCH,
            solve_started,
            has_objective=False,
        )
        feasibility_status = self._solve_stage(
            built.model,
            feasibility_solver,
            feasibility_callback,
            stop_token,
            max(0.001, float(parameters.time_limit_seconds)),
            parameters.worker_count,
            parameters.random_seed,
        )
        if feasibility_status == cp_model.MODEL_INVALID:
            return self._empty_outcome(
                GenerationStatus.MODEL_INVALID,
                self._stop_reason(stop_token, solve_started, parameters.time_limit_seconds),
                build_ms,
                self._elapsed_ms(solve_started),
            )
        if feasibility_status == cp_model.INFEASIBLE:
            initial_solve_ms = self._elapsed_ms(solve_started)
            candidates: tuple[InfeasibilityCandidate, ...] = ()
            candidate_build_ms = 0
            candidate_solve_ms = 0
            if not stop_token.is_stop_requested():
                (
                    candidates,
                    candidate_build_ms,
                    candidate_solve_ms,
                ) = self._find_infeasibility_candidates(
                    problem,
                    options,
                    parameters,
                    on_progress,
                    stop_token,
                )
            return self._empty_outcome(
                GenerationStatus.INFEASIBLE,
                self._stop_reason(stop_token, solve_started, parameters.time_limit_seconds),
                build_ms + candidate_build_ms,
                initial_solve_ms + candidate_solve_ms,
                candidates,
            )
        if feasibility_status not in {cp_model.OPTIMAL, cp_model.FEASIBLE}:
            return self._empty_outcome(
                GenerationStatus.UNKNOWN,
                self._stop_reason(stop_token, solve_started, parameters.time_limit_seconds),
                build_ms,
                self._elapsed_ms(solve_started),
            )

        feasible_values = {
            key: feasibility_solver.value(variable) for key, variable in built.variables.items()
        }
        objective = builder.objective_expression(built)
        if not isinstance(objective, int):
            built.model.minimize(objective)
        for key, variable in built.variables.items():
            built.model.add_hint(variable, feasible_values[key])

        elapsed = time.monotonic() - solve_started
        remaining = parameters.time_limit_seconds - elapsed
        if stop_token.is_stop_requested():
            chosen = feasible_values
            final_status = GenerationStatus.FEASIBLE
            stop_reason = GenerationStopReason.USER_STOP
        elif remaining <= 0:
            chosen = feasible_values
            final_status = GenerationStatus.FEASIBLE
            stop_reason = GenerationStopReason.TIME_LIMIT
        else:
            on_progress(
                GenerationProgress(
                    GenerationStage.IMPROVING, time.monotonic() - solve_started, None
                )
            )
            improving_solver = create_solver()
            improving_callback = _ProgressCallback(
                improving_solver,
                on_progress,
                stop_token,
                GenerationStage.IMPROVING,
                solve_started,
                has_objective=True,
            )
            improving_status = self._solve_stage(
                built.model,
                improving_solver,
                improving_callback,
                stop_token,
                remaining,
                parameters.worker_count,
                parameters.random_seed,
            )
            if improving_status == cp_model.MODEL_INVALID:
                return self._empty_outcome(
                    GenerationStatus.MODEL_INVALID,
                    self._stop_reason(stop_token, solve_started, parameters.time_limit_seconds),
                    build_ms,
                    self._elapsed_ms(solve_started),
                )
            if improving_status in {cp_model.OPTIMAL, cp_model.FEASIBLE}:
                chosen = {
                    key: improving_solver.value(variable)
                    for key, variable in built.variables.items()
                }
                final_status = (
                    GenerationStatus.OPTIMAL
                    if improving_status == cp_model.OPTIMAL
                    else GenerationStatus.FEASIBLE
                )
            else:
                chosen = feasible_values
                final_status = GenerationStatus.FEASIBLE
            stop_reason = self._stop_reason(
                stop_token, solve_started, parameters.time_limit_seconds
            )
        solve_ms = self._elapsed_ms(solve_started)
        result_assignments, changed_cells = self._make_assignments(built, chosen)
        evaluated_problem = replace(problem, assignments=result_assignments)
        evaluation = evaluate(evaluated_problem)
        assignment_tuples = tuple(
            (item.shift_target_id, item.assignment_date, item.shift_type_id)
            for item in result_assignments
        )
        breakdown = objective_breakdown(
            problem,
            evaluation,
            assignment_tuples,
            minimize_changes=options.minimize_changes,
            changed_cells=changed_cells,
        )
        objective_value = weighted_objective_value(breakdown, parameters.objective_weights)
        on_progress(
            GenerationProgress(
                GenerationStage.IMPROVING,
                time.monotonic() - solve_started,
                objective_value,
            )
        )
        return GenerationOutcome(
            final_status,
            stop_reason,
            result_assignments,
            objective_value,
            breakdown,
            build_ms,
            solve_ms,
        )

    def _solve_stage(
        self,
        model: cp_model.CpModel,
        solver: cp_model.CpSolver,
        callback: _ProgressCallback,
        stop_token: StopToken,
        max_time_seconds: float,
        worker_count: int,
        random_seed: int,
    ) -> cp_model.CpSolverStatus:
        solver.parameters.max_time_in_seconds = max_time_seconds
        solver.parameters.max_deterministic_time = max_time_seconds
        solver.parameters.num_search_workers = worker_count
        solver.parameters.random_seed = random_seed
        finished = threading.Event()
        monitor_error: list[Exception] = []

        def watch_stop() -> None:
            try:
                while not finished.wait(0.05):
                    if stop_token.is_stop_requested():
                        stop_search(solver)
                        return
            except Exception as error:
                monitor_error.append(error)
                stop_search(solver)

        monitor = threading.Thread(target=watch_stop, daemon=True)
        monitor.start()
        try:
            result = solve(model, solver, callback)
        finally:
            finished.set()
            monitor.join()
        if monitor_error:
            raise monitor_error[0]
        return result

    def _find_infeasibility_candidates(
        self,
        problem: ShiftProblem,
        options: GenerationOptions,
        parameters: GenerationParameters,
        on_progress: ProgressCallback,
        stop_token: StopToken,
    ) -> tuple[tuple[InfeasibilityCandidate, ...], int, int]:
        on_progress(GenerationProgress(GenerationStage.INFEASIBILITY_SEARCH, 0.0, None))
        build_started = time.monotonic()
        _builder, built = build_cp_sat_model(
            problem,
            start_date=options.start_date,
            minimize_changes=options.minimize_changes,
            objective_weights=parameters.objective_weights,
            with_assumptions=True,
        )
        build_ms = self._elapsed_ms(build_started)
        if stop_token.is_stop_requested():
            return (), build_ms, 0

        solve_started = time.monotonic()
        solver = create_solver()
        solver.parameters.cp_model_presolve = True
        callback = _ProgressCallback(
            solver,
            on_progress,
            stop_token,
            GenerationStage.INFEASIBILITY_SEARCH,
            solve_started,
            has_objective=False,
        )
        status = self._solve_stage(
            built.model,
            solver,
            callback,
            stop_token,
            max(0.001, float(parameters.time_limit_seconds)),
            1,
            parameters.random_seed,
        )
        if status != cp_model.INFEASIBLE:
            return (), build_ms, self._elapsed_ms(solve_started)
        candidates = tuple(
            built.assumption_candidates[index]
            for index in solver.sufficient_assumptions_for_infeasibility()
            if index in built.assumption_candidates
        )
        return candidates, build_ms, self._elapsed_ms(solve_started)

    def _make_assignments(
        self,
        built: CpSatModel,
        values: dict[tuple[str, str, str], int],
    ) -> tuple[tuple[ProblemAssignment, ...], int]:
        assignments = dict(built.fixed_assignments)
        for key, assignment in built.fixed_assignments.items():
            if assignment.is_boundary:
                continue
            assignments[key] = assignment
        for (target_id, day), _current in tuple(assignments.items()):
            if (target_id, day) in built.variable_cells:
                del assignments[(target_id, day)]
        selected_by_cell: dict[tuple[str, str], str] = {}
        for (target_id, day, shift_id), value in values.items():
            if value:
                selected_by_cell[(target_id, day)] = shift_id
        for key in built.variable_cells:
            target_id, day = key
            selected = selected_by_cell.get(key)
            if selected is None:
                raise RuntimeError("CP-SAT の解に割当セルがありません。")
            assignments[key] = ProblemAssignment(target_id, day, selected)
        changed = sum(
            1
            for key in built.variable_cells
            if (current := built.fixed_assignments.get(key)) is None
            or assignments[key].shift_type_id != current.shift_type_id
        )
        return tuple(
            sorted(
                assignments.values(), key=lambda item: (item.assignment_date, item.shift_target_id)
            )
        ), changed

    def _empty_outcome(
        self,
        status: GenerationStatus,
        stop_reason: GenerationStopReason,
        build_ms: int,
        solve_ms: int,
        infeasibility_candidates: tuple[InfeasibilityCandidate, ...] = (),
    ) -> GenerationOutcome:
        return GenerationOutcome(
            status,
            stop_reason,
            (),
            None,
            (),
            build_ms,
            solve_ms,
            infeasibility_candidates,
        )

    def _stop_reason(
        self,
        stop_token: StopToken,
        started: float,
        time_limit_seconds: int,
    ) -> GenerationStopReason:
        if stop_token.is_stop_requested():
            return GenerationStopReason.USER_STOP
        if time.monotonic() - started >= time_limit_seconds:
            return GenerationStopReason.TIME_LIMIT
        return GenerationStopReason.COMPLETED

    def _elapsed_ms(self, started: float) -> int:
        return round((time.monotonic() - started) * 1000)


class _ProgressCallback(cp_model.CpSolverSolutionCallback):
    def __init__(
        self,
        solver: cp_model.CpSolver,
        callback: ProgressCallback,
        stop_token: StopToken,
        stage: GenerationStage,
        started: float,
        *,
        has_objective: bool,
    ) -> None:
        super().__init__()
        self._solver = solver
        self._callback = callback
        self._stop_token = stop_token
        self._stage = stage
        self._started = started
        self._has_objective = has_objective
        self._last_progress = 0.0

    def on_solution_callback(self) -> None:
        if self._stop_token.is_stop_requested():
            self._solver.stop_search()
            return
        now = time.monotonic()
        if now - self._last_progress < _PROGRESS_INTERVAL_SECONDS:
            return
        value = round(self.objective_value) if self._has_objective else None
        self._callback(GenerationProgress(self._stage, now - self._started, value))
        self._last_progress = now
