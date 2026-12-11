"""OR-Tools CP-SAT を使う試作モデルの入口。"""

from __future__ import annotations

import time
from collections.abc import Iterable, Sequence
from datetime import date, timedelta

from ortools.sat.python import cp_model

if __package__:
    from .problem import (
        Assignment,
        ScoreBreakdown,
        ShiftProblem,
        ShiftRequest,
        SolveSummary,
    )
else:
    from problem import (
        Assignment,
        ScoreBreakdown,
        ShiftProblem,
        ShiftRequest,
        SolveSummary,
    )

AssignmentKey = tuple[str, date, str]
AssignmentVariables = dict[AssignmentKey, cp_model.IntVar]
MetricExpressions = dict[str, cp_model.LinearExpr | int]


class FirstSolutionCallback(cp_model.CpSolverSolutionCallback):
    """最初の実行可能解が得られた時刻だけを記録する。"""

    def __init__(self) -> None:
        super().__init__()
        self.seconds: float | None = None

    def on_solution_callback(self) -> None:
        if self.seconds is None:
            self.seconds = self.wall_time


def _previous_shift(problem: ShiftProblem, staff_id: str, target_date: date) -> str | None:
    for assignment in problem.previous_assignments:
        if assignment.staff_id == staff_id and assignment.target_date == target_date:
            return assignment.shift_id
    return None


def _assignment_expression(
    variables: AssignmentVariables,
    problem: ShiftProblem,
    staff_id: str,
    target_date: date,
    shift_id: str,
) -> cp_model.LinearExpr | int:
    variable = variables.get((staff_id, target_date, shift_id))
    if variable is not None:
        return variable
    return int(_previous_shift(problem, staff_id, target_date) == shift_id)


def _covers_problem_slot(
    problem: ShiftProblem,
    shift_id: str,
    start_date: date,
    request: ShiftRequest,
) -> bool:
    shift = next(item for item in problem.shift_kinds if item.id == shift_id)
    return any(
        shift.covers_slot(start_date, request.target_date, slot)
        for slot in range(request.start_slot, request.end_slot)
    )


def _is_candidate(problem: ShiftProblem, staff_id: str, target_date: date, shift_id: str) -> bool:
    staff = next(item for item in problem.staff if item.id == staff_id)
    shift = next(item for item in problem.shift_kinds if item.id == shift_id)
    if staff.allowed_shift_ids and shift_id not in staff.allowed_shift_ids:
        return False
    if (
        shift.required_qualification is not None
        and shift.required_qualification not in staff.qualifications
    ):
        return False
    if staff.part_schedule_mode == "regular" and shift.counts_as_work:
        if target_date.weekday() not in staff.regular_weekdays:
            return False
        if (
            staff.regular_start_minutes is None
            or staff.regular_end_minutes is None
            or shift.start_minutes < staff.regular_start_minutes
            or shift.end_minutes > staff.regular_end_minutes
        ):
            return False
    if staff.part_schedule_mode == "requested_only" and shift.counts_as_work:
        available_dates = {
            request.target_date
            for request in problem.requests
            if request.staff_id == staff_id and request.kind == "desired_shift"
        }
        if target_date not in available_dates:
            return False
    for request in problem.requests:
        if request.staff_id != staff_id or request.kind != "unavailable":
            continue
        day_offset = (request.target_date - target_date).days
        if day_offset not in {0, 1}:
            continue
        if _covers_problem_slot(problem, shift_id, target_date, request):
            return False
    return True


def _credited_minutes(
    problem: ShiftProblem,
    variables: AssignmentVariables,
    staff_id: str,
    period_start: date,
    period_end: date,
) -> cp_model.LinearExpr | int:
    terms: list[cp_model.LinearExpr | int] = []
    cursor = period_start - timedelta(days=1)
    while cursor <= period_end:
        for shift in problem.shift_kinds:
            expression = _assignment_expression(
                variables,
                problem,
                staff_id,
                cursor,
                shift.id,
            )
            minutes = 0
            if problem.accounting_mode == "start_day":
                if period_start <= cursor <= period_end:
                    minutes = shift.total_working_minutes
            else:
                if period_start <= cursor <= period_end:
                    minutes += shift.working_minutes
                if period_start <= cursor + timedelta(days=1) <= period_end:
                    minutes += shift.working_minutes_next_day
            if minutes:
                terms.append(expression * minutes)
        cursor += timedelta(days=1)
    return sum(terms)


def _workday_count(
    variables: AssignmentVariables,
    problem: ShiftProblem,
    staff_id: str,
    target_date: date,
) -> cp_model.LinearExpr | int:
    return sum(
        _assignment_expression(variables, problem, staff_id, target_date, shift.id)
        for shift in problem.shift_kinds
        if shift.counts_as_workday
    )


def _request_satisfied_expression(
    model: cp_model.CpModel,
    variables: AssignmentVariables,
    problem: ShiftProblem,
    request: ShiftRequest,
    satisfaction_variables: dict[tuple[str, date, str, str | None], cp_model.IntVar],
) -> cp_model.LinearExpr | int:
    key = (request.staff_id, request.target_date, request.kind, request.shift_id)
    if key in satisfaction_variables:
        return satisfaction_variables[key]
    if request.kind == "desired_shift" and request.shift_id is not None:
        expression = _assignment_expression(
            variables,
            problem,
            request.staff_id,
            request.target_date,
            request.shift_id,
        )
    elif request.kind == "avoid_shift" and request.shift_id is not None:
        expression = 1 - _assignment_expression(
            variables,
            problem,
            request.staff_id,
            request.target_date,
            request.shift_id,
        )
    elif request.kind == "rest":
        work_expression = _workday_count(
            variables,
            problem,
            request.staff_id,
            request.target_date,
        )
        expression = model.new_bool_var(
            f"request_satisfied[{request.staff_id},{request.target_date},{request.kind}]"
        )
        model.add(work_expression == 0).only_enforce_if(expression)
        model.add(work_expression >= 1).only_enforce_if(expression.negated())
    else:
        return 1
    if not isinstance(expression, cp_model.IntVar):
        variable = model.new_bool_var(
            f"request_satisfied[{request.staff_id},{request.target_date},{request.kind}]"
        )
        model.add(variable == expression)
        expression = variable
    satisfaction_variables[key] = expression
    return expression


def build_model(
    problem: ShiftProblem,
) -> tuple[cp_model.CpModel, AssignmentVariables, MetricExpressions]:
    """担当者×日×勤務種類と事前定義した制約を CP-SAT モデルへ変換する。"""
    model = cp_model.CpModel()
    variables: AssignmentVariables = {}
    for staff in problem.staff:
        for target_date in problem.business_dates:
            if not staff.is_active_on(target_date):
                continue
            daily_variables = []
            for shift in problem.shift_kinds:
                if not _is_candidate(problem, staff.id, target_date, shift.id):
                    continue
                variable = model.new_bool_var(f"assign[{staff.id},{target_date},{shift.id}]")
                variables[(staff.id, target_date, shift.id)] = variable
                daily_variables.append(variable)
            if not daily_variables:
                raise ValueError(f"勤務候補がありません: {staff.id} / {target_date}")
            model.add_exactly_one(daily_variables)

    for fixed in problem.fixed_assignments:
        model.add(variables.get((fixed.staff_id, fixed.target_date, fixed.shift_id), 0) == 1)
    for request in problem.requests:
        if request.kind == "required_shift" and request.shift_id is not None:
            model.add(
                variables.get(
                    (request.staff_id, request.target_date, request.shift_id),
                    0,
                )
                == 1
            )

    shift_by_id = {shift.id: shift for shift in problem.shift_kinds}
    general_shortfalls: list[cp_model.IntVar] = []
    qualification_shortfalls: list[cp_model.IntVar] = []
    overages: list[cp_model.IntVar] = []
    maximum_supply = len(problem.staff) + sum(support.count for support in problem.incoming_support)
    for index, requirement in enumerate(problem.requirements):
        supply_terms: list[cp_model.LinearExpr | int] = []
        for staff in problem.staff:
            if (
                requirement.qualification is not None
                and requirement.qualification not in staff.qualifications
            ):
                continue
            for start_date in (
                requirement.target_date - timedelta(days=1),
                requirement.target_date,
            ):
                for shift in problem.shift_kinds:
                    if not shift.covers_slot(
                        start_date,
                        requirement.target_date,
                        requirement.slot,
                    ):
                        continue
                    supply_terms.append(
                        _assignment_expression(
                            variables,
                            problem,
                            staff.id,
                            start_date,
                            shift.id,
                        )
                    )
        supply_terms.extend(
            support.count
            for support in problem.incoming_support
            if support.covers(requirement.target_date, requirement.slot)
            and (
                requirement.qualification is None
                or support.qualification == requirement.qualification
            )
        )
        shortfall = model.new_int_var(0, requirement.minimum, f"shortfall[{index}]")
        model.add_max_equality(shortfall, [0, requirement.minimum - sum(supply_terms)])
        if requirement.qualification is None:
            general_shortfalls.append(shortfall)
        else:
            qualification_shortfalls.append(shortfall)
        if requirement.maximum is not None:
            overage = model.new_int_var(0, maximum_supply, f"overage[{index}]")
            model.add_max_equality(overage, [0, sum(supply_terms) - requirement.maximum])
            overages.append(overage)

    monthly_deviation_terms: list[cp_model.IntVar] = []
    work_ratio_variables: list[tuple[str, cp_model.IntVar]] = []
    for staff in problem.staff:
        total_work = _credited_minutes(
            problem,
            variables,
            staff.id,
            problem.business_dates[0],
            problem.business_dates[-1],
        )
        maximum_monthly_minutes = max(
            staff.monthly_maximum_minutes or 0,
            staff.monthly_minimum_minutes or 0,
            staff.monthly_target_minutes or 0,
            len(problem.business_dates) * 24 * 60,
        )
        if staff.monthly_minimum_minutes is not None:
            model.add(total_work >= staff.monthly_minimum_minutes)
        if staff.monthly_maximum_minutes is not None:
            model.add(total_work <= staff.monthly_maximum_minutes)
        workdays = sum(
            _workday_count(variables, problem, staff.id, target_date)
            for target_date in problem.business_dates
            if staff.is_active_on(target_date)
        )
        if staff.monthly_minimum_workdays is not None:
            model.add(workdays >= staff.monthly_minimum_workdays)
        if staff.monthly_maximum_workdays is not None:
            model.add(workdays <= staff.monthly_maximum_workdays)
        if staff.required_holiday_count is not None:
            model.add(
                sum(
                    _assignment_expression(
                        variables,
                        problem,
                        staff.id,
                        target_date,
                        shift.id,
                    )
                    for target_date in problem.business_dates
                    if staff.is_active_on(target_date)
                    for shift in problem.shift_kinds
                    if shift.counts_as_holiday
                )
                == staff.required_holiday_count
            )
        if staff.weekly_maximum_minutes is not None:
            week_start = problem.business_dates[0] - timedelta(
                days=problem.business_dates[0].weekday()
            )
            final_start = problem.business_dates[-1] - timedelta(
                days=problem.business_dates[-1].weekday()
            )
            while week_start <= final_start:
                model.add(
                    _credited_minutes(
                        problem,
                        variables,
                        staff.id,
                        week_start,
                        week_start + timedelta(days=6),
                    )
                    <= staff.weekly_maximum_minutes
                )
                week_start += timedelta(days=7)
        if staff.monthly_target_minutes:
            deviation = model.new_int_var(
                0,
                maximum_monthly_minutes,
                f"monthly_deviation[{staff.id}]",
            )
            model.add_abs_equality(deviation, total_work - staff.monthly_target_minutes)
            monthly_deviation_terms.append(deviation)
            if staff.employment_kind == "正社員型":
                ratio = model.new_int_var(0, 10_000, f"work_ratio[{staff.id}]")
                model.add_division_equality(
                    ratio,
                    total_work * 1000,
                    staff.monthly_target_minutes,
                )
                work_ratio_variables.append((staff.id, ratio))

    for staff in problem.staff:
        for target_date in problem.business_dates:
            window = tuple(
                target_date - timedelta(days=offset)
                for offset in range(problem.max_consecutive_workdays + 1)
            )
            model.add(
                sum(_workday_count(variables, problem, staff.id, day) for day in window)
                <= problem.max_consecutive_workdays
            )
            previous_day = target_date - timedelta(days=1)
            resident = _assignment_expression(
                variables,
                problem,
                staff.id,
                previous_day,
                "resident",
            )
            followup = sum(
                _assignment_expression(
                    variables,
                    problem,
                    staff.id,
                    target_date,
                    shift_id,
                )
                for shift_id in ("post_rest", "post_work")
            )
            model.add(resident <= followup)
            night = _assignment_expression(
                variables,
                problem,
                staff.id,
                previous_day,
                "night",
            )
            day = _assignment_expression(
                variables,
                problem,
                staff.id,
                target_date,
                "day",
            )
            model.add(night + day <= 1)
            for shift in problem.shift_kinds:
                if not shift.counts_as_workday:
                    continue
                same_shift_window = tuple(
                    target_date - timedelta(days=offset)
                    for offset in range(problem.max_same_shift_days + 1)
                )
                model.add(
                    sum(
                        _assignment_expression(
                            variables,
                            problem,
                            staff.id,
                            day_in_window,
                            shift.id,
                        )
                        for day_in_window in same_shift_window
                    )
                    <= problem.max_same_shift_days
                )
    relevant_label_staff = [
        staff for staff in problem.staff if "新人" in staff.labels or "指導担当" in staff.labels
    ]
    for target_date in problem.business_dates:
        for slot in range(48):
            presence: dict[str, cp_model.IntVar] = {}
            for staff in relevant_label_staff:
                terms: list[cp_model.LinearExpr | int] = []
                for start_date in (target_date - timedelta(days=1), target_date):
                    for shift in problem.shift_kinds:
                        if shift.covers_slot(start_date, target_date, slot):
                            terms.append(
                                _assignment_expression(
                                    variables,
                                    problem,
                                    staff.id,
                                    start_date,
                                    shift.id,
                                )
                            )
                present = model.new_bool_var(f"present[{staff.id},{target_date},{slot}]")
                if terms:
                    model.add_max_equality(present, terms)
                else:
                    model.add(present == 0)
                presence[staff.id] = present
            newcomers = [
                presence[staff.id] for staff in relevant_label_staff if "新人" in staff.labels
            ]
            mentors = [
                presence[staff.id] for staff in relevant_label_staff if "指導担当" in staff.labels
            ]
            model.add(sum(newcomers) <= 1)
            if mentors:
                model.add(sum(mentors) >= sum(newcomers))

    satisfaction_variables: dict[tuple[str, date, str, str | None], cp_model.IntVar] = {}
    rest_metrics: dict[int, list[cp_model.LinearExpr | int]] = {1: [], 2: [], 3: []}
    shift_wish_metrics: list[cp_model.LinearExpr | int] = []
    soft_requests: dict[str, list[tuple[ShiftRequest, cp_model.LinearExpr | int]]] = {}
    for request in problem.requests:
        if request.kind in {"required_shift", "unavailable"}:
            continue
        satisfied = _request_satisfied_expression(
            model,
            variables,
            problem,
            request,
            satisfaction_variables,
        )
        missed = 1 - satisfied
        if request.kind == "rest":
            rest_metrics[request.priority].append(missed)
        else:
            shift_wish_metrics.append(missed)
        soft_requests.setdefault(request.staff_id, []).append((request, satisfied))

    preference_terms: list[cp_model.IntVar] = []
    request_dates = {(item.staff_id, item.target_date) for item in problem.requests}
    for staff in problem.staff:
        for target_date in problem.business_dates:
            if (staff.id, target_date) in request_dates:
                continue
            for shift in problem.shift_kinds:
                variable = variables.get((staff.id, target_date, shift.id))
                if (
                    variable is not None
                    and shift.counts_as_workday
                    and staff.preferred_shift_ids
                    and shift.id not in staff.preferred_shift_ids
                ):
                    preference_terms.append(variable)

    hope_ratio_variables: list[cp_model.IntVar] = []
    for staff in problem.staff:
        if staff.employment_kind != "正社員型":
            continue
        request_pairs = soft_requests.get(staff.id, ())
        total_weight = sum(request.priority for request, _ in request_pairs)
        if not total_weight:
            continue
        satisfied_weight = sum(
            expression * request.priority for request, expression in request_pairs
        )
        ratio = model.new_int_var(0, 1000, f"hope_ratio[{staff.id}]")
        model.add_division_equality(ratio, satisfied_weight * 1000, total_weight)
        hope_ratio_variables.append(ratio)

    def ratio_range(
        ratios: Sequence[tuple[str, cp_model.IntVar]] | Sequence[cp_model.IntVar],
        name: str,
    ) -> cp_model.IntVar:
        values = [value[1] if isinstance(value, tuple) else value for value in ratios]
        result = model.new_int_var(0, 10_000, f"{name}_ratio_range")
        if values:
            maximum = model.new_int_var(0, 10_000, f"{name}_ratio_max")
            minimum = model.new_int_var(0, 10_000, f"{name}_ratio_min")
            model.add_max_equality(maximum, values)
            model.add_min_equality(minimum, values)
            model.add(result == maximum - minimum)
        else:
            model.add(result == 0)
        return result

    metrics: MetricExpressions = {
        "shortfall_total": sum(general_shortfalls),
        "qualification_shortfall": sum(qualification_shortfalls),
        "public_work_assignments": sum(
            variable
            for (_, _, shift_id), variable in variables.items()
            if shift_by_id[shift_id].counts_as_public_work
        ),
        "monthly_deviation_minutes": sum(monthly_deviation_terms),
        "rest_high_misses": sum(rest_metrics[3]),
        "work_ratio_range": ratio_range(work_ratio_variables, "work"),
        "hope_ratio_range": ratio_range(hope_ratio_variables, "hope"),
        "rest_medium_misses": sum(rest_metrics[2]),
        "rest_low_misses": sum(rest_metrics[1]),
        "shift_wish_misses": sum(shift_wish_metrics),
        "preference_misses": sum(preference_terms),
        "overage_total": sum(overages),
    }
    weights = problem.objective_weights
    model.minimize(
        metrics["shortfall_total"] * weights.shortfall
        + metrics["qualification_shortfall"] * weights.qualification_shortfall
        + metrics["public_work_assignments"] * weights.public_work
        + metrics["monthly_deviation_minutes"] * weights.monthly_deviation
        + metrics["rest_high_misses"] * weights.rest_high
        + metrics["work_ratio_range"] * weights.work_ratio_range
        + metrics["hope_ratio_range"] * weights.hope_ratio_range
        + metrics["rest_medium_misses"] * weights.rest_medium
        + metrics["rest_low_misses"] * weights.rest_low
        + metrics["shift_wish_misses"] * weights.shift_wish
        + metrics["preference_misses"] * weights.preference
        + metrics["overage_total"] * weights.overage
    )
    return model, variables, metrics


def solve(
    problem: ShiftProblem,
    *,
    workers: int = 4,
    time_limit_seconds: float = 10.0,
    seed: int | None = None,
) -> SolveSummary:
    """問題を求解し、結果を不変の契約へ変換する。"""
    wall_started = time.perf_counter()
    model, variables, metrics = build_model(problem)
    model_build_seconds = time.perf_counter() - wall_started
    solve_started = time.perf_counter()
    solver_seed = problem.seed if seed is None else seed
    time_limit_seconds = max(0.0, time_limit_seconds)
    feasibility_model = model.clone()
    feasibility_model.clear_objective()
    feasibility_solver = cp_model.CpSolver()
    feasibility_solver.parameters.num_search_workers = max(1, workers)
    feasibility_solver.parameters.max_time_in_seconds = min(
        time_limit_seconds,
        max(1.0, time_limit_seconds * 0.9),
    )
    feasibility_solver.parameters.random_seed = solver_seed
    callback = FirstSolutionCallback()
    feasibility_status = feasibility_solver.solve(feasibility_model, callback)
    if feasibility_status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        for variable in variables.values():
            model.add_hint(variable, feasibility_solver.value(variable))

    remaining_seconds = max(0.0, time_limit_seconds - (time.perf_counter() - solve_started))
    solver = feasibility_solver
    status = feasibility_status
    objective_bound: float | None = None
    if feasibility_status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        if feasibility_status != cp_model.INFEASIBLE and remaining_seconds > 0:
            solver = cp_model.CpSolver()
            solver.parameters.num_search_workers = max(1, workers)
            solver.parameters.max_time_in_seconds = remaining_seconds
            solver.parameters.random_seed = solver_seed
            status = solver.solve(model, callback)
    elif remaining_seconds > 0:
        optimization_solver = cp_model.CpSolver()
        optimization_solver.parameters.num_search_workers = max(1, workers)
        optimization_solver.parameters.max_time_in_seconds = remaining_seconds
        optimization_solver.parameters.random_seed = solver_seed
        optimization_status = optimization_solver.solve(model, callback)
        if optimization_status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            solver = optimization_solver
            status = optimization_status
            objective_bound = optimization_solver.best_objective_bound
    elapsed_seconds = time.perf_counter() - solve_started
    status_name = solver.status_name(status)
    assignments: list[Assignment] = []
    score_breakdown: ScoreBreakdown | None = None
    objective_value: int | None = None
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
        score_breakdown = ScoreBreakdown(
            **{name: int(solver.value(expression)) for name, expression in metrics.items()}
        )
        weighted_objective = (
            metrics["shortfall_total"] * problem.objective_weights.shortfall
            + metrics["qualification_shortfall"] * problem.objective_weights.qualification_shortfall
            + metrics["public_work_assignments"] * problem.objective_weights.public_work
            + metrics["monthly_deviation_minutes"] * problem.objective_weights.monthly_deviation
            + metrics["rest_high_misses"] * problem.objective_weights.rest_high
            + metrics["work_ratio_range"] * problem.objective_weights.work_ratio_range
            + metrics["hope_ratio_range"] * problem.objective_weights.hope_ratio_range
            + metrics["rest_medium_misses"] * problem.objective_weights.rest_medium
            + metrics["rest_low_misses"] * problem.objective_weights.rest_low
            + metrics["shift_wish_misses"] * problem.objective_weights.shift_wish
            + metrics["preference_misses"] * problem.objective_weights.preference
            + metrics["overage_total"] * problem.objective_weights.overage
        )
        objective_value = int(solver.value(weighted_objective))
        if solver is feasibility_solver:
            status_name = "FEASIBLE"
    assignments.sort(key=lambda item: (item.target_date, item.staff_id))
    return SolveSummary(
        status=status_name,
        assignments=tuple(assignments),
        objective_value=objective_value,
        objective_bound=objective_bound if assignments else None,
        elapsed_seconds=elapsed_seconds,
        model_build_seconds=model_build_seconds,
        wall_seconds=time.perf_counter() - wall_started,
        first_solution_seconds=callback.seconds,
        variable_count=len(model.proto.variables),
        constraint_count=len(model.proto.constraints),
        conflicts=solver.num_conflicts,
        branches=solver.num_branches,
        score_breakdown=score_breakdown,
    )


def assignment_rows(summary: SolveSummary) -> Iterable[dict[str, str]]:
    for assignment in summary.assignments:
        yield {
            "staff_id": assignment.staff_id,
            "date": assignment.target_date.isoformat(),
            "shift_id": assignment.shift_id,
        }
