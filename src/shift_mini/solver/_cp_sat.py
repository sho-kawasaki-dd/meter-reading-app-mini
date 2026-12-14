"""OR-Tools CP-SAT API の型境界。"""

from __future__ import annotations

from ortools.sat.python import cp_model


def create_model() -> cp_model.CpModel:
    return cp_model.CpModel()


def create_solver() -> cp_model.CpSolver:
    return cp_model.CpSolver()


def solve(model: cp_model.CpModel, solver: cp_model.CpSolver) -> cp_model.CpSolverStatus:
    return solver.solve(model)


def status_name(solver: cp_model.CpSolver, status: cp_model.CpSolverStatus) -> str:
    return solver.status_name(status)
