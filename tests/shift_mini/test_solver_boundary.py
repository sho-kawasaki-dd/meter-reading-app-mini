from __future__ import annotations

from shift_mini.solver._cp_sat import create_model, create_solver, solve, status_name


def test_cp_sat_boundary_solves_a_minimal_model() -> None:
    model = create_model()
    assigned = model.new_bool_var("assigned")
    model.add(assigned == 1)

    solver = create_solver()
    status = solve(model, solver)

    assert status_name(solver, status) == "OPTIMAL"
    assert solver.value(assigned) == 1
