"""OR-Tools CP-SAT を使う試作モデルの入口。"""

from __future__ import annotations

import time
from collections.abc import Iterable

from ortools.sat.python import cp_model

if __package__:
    from .problem import Assignment, ShiftProblem, SolveSummary
else:
    from problem import Assignment, ShiftProblem, SolveSummary


class FirstSolutionCallback(cp_model.CpSolverSolutionCallback):
    """最初の実行可能解が得られた時刻だけを記録する。"""

    def __init__(self) -> None:
        super().__init__()
        self.seconds: float | None = None

    def on_solution_callback(self) -> None:
        if self.seconds is None:
            self.seconds = self.wall_time


def build_model(
    problem: ShiftProblem,
) -> tuple[cp_model.CpModel, dict[tuple[str, object], cp_model.IntVar], int]:
    """担当者×日×勤務種類の CP-SAT モデルを構築する。"""
    model = cp_model.CpModel()
    assignment_variables: dict[tuple[str, object], cp_model.IntVar] = {}
    shift_by_id = {shift.id: shift for shift in problem.shift_kinds}
    staff_by_id = {staff.id: staff for staff in problem.staff}
    for staff in problem.staff:
        for target_date in problem.business_dates:
            if not staff.is_active_on(target_date):
                continue
            candidates = [
                shift
                for shift in problem.shift_kinds
                if not staff.allowed_shift_ids or shift.id in staff.allowed_shift_ids
            ]
            daily_variables = []
            for shift in candidates:
                if (
                    shift.required_qualification is not None
                    and shift.required_qualification not in staff.qualifications
                ):
                    continue
                variable = model.new_bool_var(
                    f"assign[{staff.id},{target_date.isoformat()},{shift.id}]"
                )
                assignment_variables[(staff.id, target_date, shift.id)] = variable
                daily_variables.append(variable)
            model.add_exactly_one(daily_variables)

    for fixed in problem.fixed_assignments:
        variable = assignment_variables.get((fixed.staff_id, fixed.target_date, fixed.shift_id))
        if variable is None:
            raise ValueError(
                f"固定割当が候補にありません: {fixed.staff_id} / {fixed.target_date} / "
                f"{fixed.shift_id}"
            )
        model.add(variable == 1)

    objective_terms: list[cp_model.LinearExpr] = []
    maximum_shortfall = len(problem.staff)
    for index, requirement in enumerate(problem.requirements):
        supplying_variables = []
        for assignment_key, variable in assignment_variables.items():
            staff_id, start_date, shift_id = assignment_key
            shift = shift_by_id[shift_id]
            staff = staff_by_id[staff_id]
            if not isinstance(start_date, type(requirement.target_date)):
                continue
            if not shift.covers_slot(start_date, requirement.target_date, requirement.slot):
                continue
            if (
                requirement.qualification is not None
                and requirement.qualification not in staff.qualifications
            ):
                continue
            supplying_variables.append(variable)
        for previous in problem.previous_assignments:
            shift = shift_by_id[previous.shift_id]
            staff = staff_by_id[previous.staff_id]
            if not shift.covers_slot(
                previous.target_date,
                requirement.target_date,
                requirement.slot,
            ):
                continue
            if (
                requirement.qualification is None
                or requirement.qualification in staff.qualifications
            ):
                supplying_variables.append(1)
        shortfall = model.new_int_var(0, maximum_shortfall, f"shortfall[{index}]")
        model.add(sum(supplying_variables) + shortfall >= requirement.minimum)
        objective_terms.append(shortfall * 10000)
        if requirement.maximum is not None:
            overage = model.new_int_var(0, maximum_shortfall, f"overage[{index}]")
            model.add(sum(supplying_variables) <= requirement.maximum + overage)
            objective_terms.append(overage * 100)

    for staff in problem.staff:
        if staff.monthly_target_minutes is None:
            continue
        target_difference = model.new_int_var(
            0,
            max(staff.monthly_target_minutes, len(problem.business_dates) * 24 * 60),
            f"monthly_difference[{staff.id}]",
        )
        total_work = sum(
            variable * shift_by_id[shift_id].working_minutes
            for (staff_id, _, shift_id), variable in assignment_variables.items()
            if staff_id == staff.id
        )
        model.add_abs_equality(target_difference, total_work - staff.monthly_target_minutes)
        objective_terms.append(target_difference)

    model.minimize(sum(objective_terms))
    return model, assignment_variables, len(objective_terms)


def solve(
    problem: ShiftProblem,
    *,
    workers: int = 4,
    time_limit_seconds: float = 10.0,
    seed: int | None = None,
) -> SolveSummary:
    """問題を求解し、結果を不変の契約へ変換する。"""
    wall_started = time.perf_counter()
    model, variables, _ = build_model(problem)
    model_build_seconds = time.perf_counter() - wall_started
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = max(1, workers)
    solver.parameters.max_time_in_seconds = max(0.0, time_limit_seconds)
    solver.parameters.random_seed = problem.seed if seed is None else seed
    callback = FirstSolutionCallback()
    solve_started = time.perf_counter()
    status = solver.solve(model, callback)
    elapsed_seconds = time.perf_counter() - solve_started
    status_name = solver.status_name(status)
    assignments: list[Assignment] = []
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        for (staff_id, target_date, shift_id), variable in variables.items():
            if solver.boolean_value(variable):
                assignments.append(
                    Assignment(
                        staff_id=staff_id,
                        target_date=target_date,
                        shift_id=shift_id,
                    )
                )
    assignments.sort(key=lambda item: (item.target_date, item.staff_id))
    return SolveSummary(
        status=status_name,
        assignments=tuple(assignments),
        objective_value=round(solver.objective_value) if assignments else None,
        objective_bound=solver.best_objective_bound if assignments else None,
        elapsed_seconds=elapsed_seconds,
        model_build_seconds=model_build_seconds,
        wall_seconds=time.perf_counter() - wall_started,
        first_solution_seconds=callback.seconds,
        variable_count=len(model.proto.variables),
        constraint_count=len(model.proto.constraints),
        conflicts=solver.num_conflicts,
        branches=solver.num_branches,
    )


def assignment_rows(summary: SolveSummary) -> Iterable[dict[str, str]]:
    for assignment in summary.assignments:
        yield {
            "staff_id": assignment.staff_id,
            "date": assignment.target_date.isoformat(),
            "shift_id": assignment.shift_id,
        }
