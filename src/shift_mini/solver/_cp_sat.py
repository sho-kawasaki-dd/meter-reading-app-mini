"""OR-Tools CP-SAT API の型境界。"""

from __future__ import annotations

from ortools.sat.python import cp_model


def create_model() -> cp_model.CpModel:
    return cp_model.CpModel()


def create_solver() -> cp_model.CpSolver:
    return cp_model.CpSolver()


def solve(
    model: cp_model.CpModel,
    solver: cp_model.CpSolver,
    callback: cp_model.CpSolverSolutionCallback | None = None,
) -> cp_model.CpSolverStatus:
    return solver.solve(model, callback)


def status_name(solver: cp_model.CpSolver, status: cp_model.CpSolverStatus) -> str:
    return solver.status_name(status)


def stop_search(solver: cp_model.CpSolver) -> None:
    solver.stop_search()


def only_enforce_if(constraint: cp_model.Constraint, literal: cp_model.IntVar) -> None:
    constraint.only_enforce_if(literal)  # pyright: ignore[reportUnknownMemberType]  # OR-Tools の型情報不足
