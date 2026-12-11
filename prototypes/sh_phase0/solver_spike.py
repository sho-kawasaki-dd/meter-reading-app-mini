"""OR-Tools CP-SAT を使う試作モデルの入口。"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal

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
AssumptionGranularity = Literal["rule", "rule_staff_day"]
ProgressConsumer = Callable[["SolveProgress"], None]


def _only_enforce_if(
    constraint: cp_model.Constraint,
    literal: cp_model.LiteralT,
) -> None:
    constraint.only_enforce_if(literal)  # pyright: ignore[reportUnknownMemberType]


def _model_counts(model: cp_model.CpModel) -> tuple[int, int]:
    variable_count = len(model.proto.variables)  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
    constraint_count = len(model.proto.constraints)  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
    return variable_count, constraint_count


@dataclass(slots=True)
class _AssumptionGroup:
    key: str
    rule: str
    scope: str
    literal: cp_model.IntVar


class _AssumptionRegistry:
    def __init__(
        self,
        granularity: AssumptionGranularity,
    ) -> None:
        self._model: cp_model.CpModel | None = None
        self._granularity = granularity
        self.groups: dict[str, _AssumptionGroup] = {}

    def bind(self, model: cp_model.CpModel) -> None:
        if self._model is not None:
            raise RuntimeError("仮定レジストリは 1 つのモデルにだけ紐付けできます")
        self._model = model

    def enforce(
        self,
        constraint: cp_model.Constraint,
        *,
        rule: str,
        staff_id: str | None = None,
        target_date: date | None = None,
        detail: str | None = None,
    ) -> cp_model.Constraint:
        if self._granularity == "rule":
            key = rule
            scope = "all"
        else:
            parts = [rule]
            if staff_id is not None:
                parts.append(f"staff={staff_id}")
            if target_date is not None:
                parts.append(f"date={target_date.isoformat()}")
            if staff_id is None and target_date is None and detail is not None:
                parts.append(detail)
            key = "|".join(parts)
            scope = "|".join(parts[1:]) if len(parts) > 1 else "all"
        group = self.groups.get(key)
        if group is None:
            if self._model is None:
                raise RuntimeError("仮定レジストリがモデルに紐付いていません")
            literal = self._model.new_bool_var(f"assumption[{key}]")
            group = _AssumptionGroup(key, rule, scope, literal)
            self.groups[key] = group
        _only_enforce_if(constraint, group.literal)
        return constraint

    def add_all_to_model(self) -> None:
        if self._model is None:
            raise RuntimeError("仮定レジストリがモデルに紐付いていません")
        self._model.add_assumptions([group.literal for group in self.groups.values()])


class FirstSolutionCallback(cp_model.CpSolverSolutionCallback):
    """最初の実行可能解が得られた時刻だけを記録する。"""

    def __init__(self) -> None:
        super().__init__()
        self.seconds: float | None = None

    def on_solution_callback(self) -> None:
        if self.seconds is None:
            self.seconds = self.wall_time


@dataclass(frozen=True, slots=True)
class SolveProgress:
    elapsed_seconds: float
    objective_value: int
    objective_bound: float


class RecordingSolutionCallback(cp_model.CpSolverSolutionCallback):
    """最良の途中案を保持し、必要なら呼出し元へ通知する。"""

    def __init__(
        self,
        variables: AssignmentVariables,
        metrics: MetricExpressions,
        weighted_objective: cp_model.LinearExpr | int,
        consumer: ProgressConsumer | None,
    ) -> None:
        super().__init__()
        self._variables = variables
        self._metrics = metrics
        self._weighted_objective = weighted_objective
        self._consumer = consumer
        self.first_solution_seconds: float | None = None
        self.assignments: tuple[Assignment, ...] = ()
        self.score_breakdown: ScoreBreakdown | None = None
        self.latest_objective_value: int | None = None

    def on_solution_callback(self) -> None:
        if self.first_solution_seconds is None:
            self.first_solution_seconds = self.wall_time
        assignments = [
            Assignment(staff_id, target_date, shift_id)
            for (staff_id, target_date, shift_id), variable in self._variables.items()
            if self.boolean_value(variable)
        ]
        assignments.sort(key=lambda item: (item.target_date, item.staff_id))
        self.assignments = tuple(assignments)
        self.score_breakdown = ScoreBreakdown(
            **{name: int(self.value(expression)) for name, expression in self._metrics.items()}
        )
        self.latest_objective_value = int(self.value(self._weighted_objective))
        if self._consumer is not None:
            self._consumer(
                SolveProgress(
                    elapsed_seconds=self.wall_time,
                    objective_value=self.latest_objective_value,
                    objective_bound=self.best_objective_bound,
                )
            )


@dataclass(frozen=True, slots=True)
class InfeasibilityCandidate:
    key: str
    rule: str
    scope: str


@dataclass(frozen=True, slots=True)
class InfeasibilityDiagnosis:
    granularity: AssumptionGranularity
    first_status: str
    first_solve_seconds: float
    first_model_build_seconds: float
    assumption_status: str
    assumption_solve_seconds: float | None
    assumption_model_build_seconds: float | None
    assumption_count: int
    variable_count: int
    constraint_count: int
    candidates: tuple[InfeasibilityCandidate, ...]
    expected_rules_found: bool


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


def _is_candidate(
    problem: ShiftProblem,
    staff_id: str,
    target_date: date,
    shift_id: str,
    *,
    filter_unavailable: bool,
) -> bool:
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
    if filter_unavailable:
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
        _only_enforce_if(model.add(work_expression == 0), expression)
        _only_enforce_if(model.add(work_expression >= 1), expression.negated())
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


def _build_model(
    problem: ShiftProblem,
    assumption_registry: _AssumptionRegistry | None = None,
) -> tuple[cp_model.CpModel, AssignmentVariables, MetricExpressions]:
    """担当者×日×勤務種類と事前定義した制約を CP-SAT モデルへ変換する。"""
    model = cp_model.CpModel()
    if assumption_registry is not None:
        assumption_registry.bind(model)
    variables: AssignmentVariables = {}
    for staff in problem.staff:
        for target_date in problem.business_dates:
            if not staff.is_active_on(target_date):
                continue
            daily_variables: list[cp_model.IntVar] = []
            for shift in problem.shift_kinds:
                if not _is_candidate(
                    problem,
                    staff.id,
                    target_date,
                    shift.id,
                    filter_unavailable=assumption_registry is None,
                ):
                    continue
                variable = model.new_bool_var(f"assign[{staff.id},{target_date},{shift.id}]")
                variables[(staff.id, target_date, shift.id)] = variable
                daily_variables.append(variable)
            if not daily_variables:
                raise ValueError(f"勤務候補がありません: {staff.id} / {target_date}")
            constraint = model.add_exactly_one(daily_variables)
            if assumption_registry is not None:
                assumption_registry.enforce(
                    constraint,
                    rule="daily_assignment",
                    staff_id=staff.id,
                    target_date=target_date,
                )

    for fixed in problem.fixed_assignments:
        constraint = model.add(
            variables.get((fixed.staff_id, fixed.target_date, fixed.shift_id), 0) == 1
        )
        if assumption_registry is not None:
            assumption_registry.enforce(
                constraint,
                rule="fixed_assignment",
                staff_id=fixed.staff_id,
                target_date=fixed.target_date,
                detail=f"shift={fixed.shift_id}",
            )
    for request in problem.requests:
        if request.kind == "required_shift" and request.shift_id is not None:
            constraint = model.add(
                variables.get(
                    (request.staff_id, request.target_date, request.shift_id),
                    0,
                )
                == 1
            )
            if assumption_registry is not None:
                assumption_registry.enforce(
                    constraint,
                    rule="required_shift",
                    staff_id=request.staff_id,
                    target_date=request.target_date,
                    detail=f"shift={request.shift_id}",
                )

    for request in problem.requests if assumption_registry is not None else ():
        if request.kind != "unavailable":
            continue
        for (staff_id, start_date, shift_id), variable in variables.items():
            if staff_id != request.staff_id:
                continue
            if request.target_date - start_date not in (timedelta(0), timedelta(days=1)):
                continue
            if not _covers_problem_slot(problem, shift_id, start_date, request):
                continue
            constraint = model.add(variable == 0)
            if assumption_registry is not None:
                assumption_registry.enforce(
                    constraint,
                    rule="unavailable",
                    staff_id=request.staff_id,
                    target_date=request.target_date,
                    detail=f"start={start_date.isoformat()}|shift={shift_id}",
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
            constraint = model.add(total_work >= staff.monthly_minimum_minutes)
            if assumption_registry is not None:
                assumption_registry.enforce(
                    constraint,
                    rule="monthly_minimum_minutes",
                    staff_id=staff.id,
                )
        if staff.monthly_maximum_minutes is not None:
            constraint = model.add(total_work <= staff.monthly_maximum_minutes)
            if assumption_registry is not None:
                assumption_registry.enforce(
                    constraint,
                    rule="monthly_maximum_minutes",
                    staff_id=staff.id,
                )
        workdays = sum(
            _workday_count(variables, problem, staff.id, target_date)
            for target_date in problem.business_dates
            if staff.is_active_on(target_date)
        )
        if staff.monthly_minimum_workdays is not None:
            constraint = model.add(workdays >= staff.monthly_minimum_workdays)
            if assumption_registry is not None:
                assumption_registry.enforce(
                    constraint,
                    rule="monthly_minimum_workdays",
                    staff_id=staff.id,
                )
        if staff.monthly_maximum_workdays is not None:
            constraint = model.add(workdays <= staff.monthly_maximum_workdays)
            if assumption_registry is not None:
                assumption_registry.enforce(
                    constraint,
                    rule="monthly_maximum_workdays",
                    staff_id=staff.id,
                )
        if staff.required_holiday_count is not None:
            constraint = model.add(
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
            if assumption_registry is not None:
                assumption_registry.enforce(
                    constraint,
                    rule="required_holiday_count",
                    staff_id=staff.id,
                )
        if staff.weekly_maximum_minutes is not None:
            week_start = problem.business_dates[0] - timedelta(
                days=problem.business_dates[0].weekday()
            )
            final_start = problem.business_dates[-1] - timedelta(
                days=problem.business_dates[-1].weekday()
            )
            while week_start <= final_start:
                constraint = model.add(
                    _credited_minutes(
                        problem,
                        variables,
                        staff.id,
                        week_start,
                        week_start + timedelta(days=6),
                    )
                    <= staff.weekly_maximum_minutes
                )
                if assumption_registry is not None:
                    assumption_registry.enforce(
                        constraint,
                        rule="weekly_maximum_minutes",
                        staff_id=staff.id,
                        target_date=week_start,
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
            constraint = model.add(
                sum(_workday_count(variables, problem, staff.id, day) for day in window)
                <= problem.max_consecutive_workdays
            )
            if assumption_registry is not None:
                assumption_registry.enforce(
                    constraint,
                    rule="max_consecutive_workdays",
                    staff_id=staff.id,
                    target_date=target_date,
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
            constraint = model.add(resident <= followup)
            if assumption_registry is not None:
                assumption_registry.enforce(
                    constraint,
                    rule="resident_followup",
                    staff_id=staff.id,
                    target_date=target_date,
                )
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
            constraint = model.add(night + day <= 1)
            if assumption_registry is not None:
                assumption_registry.enforce(
                    constraint,
                    rule="night_next_day",
                    staff_id=staff.id,
                    target_date=target_date,
                )
            for shift in problem.shift_kinds:
                if not shift.counts_as_workday:
                    continue
                same_shift_window = tuple(
                    target_date - timedelta(days=offset)
                    for offset in range(problem.max_same_shift_days + 1)
                )
                constraint = model.add(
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
                if assumption_registry is not None:
                    assumption_registry.enforce(
                        constraint,
                        rule="max_same_shift_days",
                        staff_id=staff.id,
                        target_date=target_date,
                        detail=f"shift={shift.id}",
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
            constraint = model.add(sum(newcomers) <= 1)
            if assumption_registry is not None:
                assumption_registry.enforce(
                    constraint,
                    rule="newcomers_not_together",
                    target_date=target_date,
                    detail=f"slot={slot}",
                )
            if mentors:
                constraint = model.add(sum(mentors) >= sum(newcomers))
                if assumption_registry is not None:
                    assumption_registry.enforce(
                        constraint,
                        rule="mentor_for_newcomer",
                        target_date=target_date,
                        detail=f"slot={slot}",
                    )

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
    model.minimize(_weighted_objective(problem, metrics))
    if assumption_registry is not None:
        assumption_registry.add_all_to_model()
    return model, variables, metrics


def _weighted_objective(
    problem: ShiftProblem,
    metrics: MetricExpressions,
) -> cp_model.LinearExpr | int:
    weights = problem.objective_weights
    return (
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


def _add_regeneration_controls(
    model: cp_model.CpModel,
    problem: ShiftProblem,
    variables: AssignmentVariables,
    metrics: MetricExpressions,
    baseline_assignments: Sequence[Assignment],
    change_penalty: int,
) -> cp_model.LinearExpr | int:
    if change_penalty < 0:
        raise ValueError("変更への罰則は 0 以上でなければなりません")
    baseline = {
        (assignment.staff_id, assignment.target_date): assignment.shift_id
        for assignment in baseline_assignments
    }
    for key, variable in variables.items():
        if key[:2] in baseline:
            model.add_hint(variable, int(baseline[key[:2]] == key[2]))
    changes: list[cp_model.LinearExpr] = []
    for key, variable in variables.items():
        if baseline.get(key[:2]) == key[2]:
            changes.append(1 - variable)
        else:
            changes.append(variable)
    penalty_expression = sum(changes) * change_penalty
    model.minimize(_weighted_objective(problem, metrics) + penalty_expression)
    return penalty_expression


def build_model(
    problem: ShiftProblem,
) -> tuple[cp_model.CpModel, AssignmentVariables, MetricExpressions]:
    """通常の目的関数付きモデルを構築する。"""
    return _build_model(problem)


def diagnose_infeasibility(
    problem: ShiftProblem,
    *,
    expected_rules: Sequence[str],
    granularity: AssumptionGranularity = "rule_staff_day",
    workers: int = 1,
    time_limit_seconds: float = 10.0,
    seed: int | None = None,
) -> InfeasibilityDiagnosis:
    """仮定なし・仮定付きの 2 段階で必須条件の矛盾候補を返す。"""
    if workers <= 0:
        raise ValueError("ワーカー数は 1 以上でなければなりません")
    if time_limit_seconds <= 0:
        raise ValueError("求解時間上限は 0 より大きくなければなりません")
    solver_seed = problem.seed if seed is None else seed

    first_started = time.perf_counter()
    first_model, _, _ = _build_model(problem)
    first_model_build_seconds = time.perf_counter() - first_started
    first_model.clear_objective()
    first_solver = cp_model.CpSolver()
    first_solver.parameters.num_search_workers = workers
    first_solver.parameters.max_time_in_seconds = time_limit_seconds
    first_solver.parameters.random_seed = solver_seed
    first_solver.parameters.cp_model_presolve = True
    solve_started = time.perf_counter()
    first_status_code = first_solver.solve(first_model)
    first_solve_seconds = time.perf_counter() - solve_started
    first_status = first_solver.status_name(first_status_code)

    if first_status_code != cp_model.INFEASIBLE:
        return InfeasibilityDiagnosis(
            granularity=granularity,
            first_status=first_status,
            first_solve_seconds=first_solve_seconds,
            first_model_build_seconds=first_model_build_seconds,
            assumption_status="NOT_RUN",
            assumption_solve_seconds=None,
            assumption_model_build_seconds=None,
            assumption_count=0,
            variable_count=_model_counts(first_model)[0],
            constraint_count=_model_counts(first_model)[1],
            candidates=(),
            expected_rules_found=False,
        )

    assumption_started = time.perf_counter()
    registry = _AssumptionRegistry(granularity)
    assumption_model, _, _ = _build_model(problem, registry)
    assumption_model_build_seconds = time.perf_counter() - assumption_started
    assumption_model.clear_objective()
    assumption_solver = cp_model.CpSolver()
    assumption_solver.parameters.num_search_workers = workers
    assumption_solver.parameters.max_time_in_seconds = time_limit_seconds
    assumption_solver.parameters.random_seed = solver_seed
    assumption_solver.parameters.cp_model_presolve = True
    assumption_started = time.perf_counter()
    assumption_status_code = assumption_solver.solve(assumption_model)
    assumption_solve_seconds = time.perf_counter() - assumption_started
    assumption_status = assumption_solver.status_name(assumption_status_code)
    candidates: list[InfeasibilityCandidate] = []
    if assumption_status_code == cp_model.INFEASIBLE:
        by_index = {group.literal.index: group for group in registry.groups.values()}
        for literal_index in assumption_solver.sufficient_assumptions_for_infeasibility():
            group = by_index[int(literal_index)]
            candidates.append(
                InfeasibilityCandidate(
                    key=group.key,
                    rule=group.rule,
                    scope=group.scope,
                )
            )
    candidates.sort(key=lambda candidate: candidate.key)
    candidate_rules = {candidate.rule for candidate in candidates}
    return InfeasibilityDiagnosis(
        granularity=granularity,
        first_status=first_status,
        first_solve_seconds=first_solve_seconds,
        first_model_build_seconds=first_model_build_seconds,
        assumption_status=assumption_status,
        assumption_solve_seconds=assumption_solve_seconds,
        assumption_model_build_seconds=assumption_model_build_seconds,
        assumption_count=len(registry.groups),
        variable_count=_model_counts(assumption_model)[0],
        constraint_count=_model_counts(assumption_model)[1],
        candidates=tuple(candidates),
        expected_rules_found=set(expected_rules) <= candidate_rules,
    )


def solve_direct(
    problem: ShiftProblem,
    *,
    workers: int = 4,
    time_limit_seconds: float = 10.0,
    max_deterministic_time: float | None = None,
    clear_objective: bool = False,
    feasibility_first: bool = False,
    seed: int | None = None,
    baseline_assignments: Sequence[Assignment] = (),
    change_penalty: int = 0,
    progress_consumer: ProgressConsumer | None = None,
    solve_started_consumer: Callable[[], None] | None = None,
    solver: cp_model.CpSolver | None = None,
) -> SolveSummary:
    """1 回の CP-SAT 求解を制御・計測可能な形で実行する。"""
    if workers <= 0:
        raise ValueError("ワーカー数は 1 以上でなければなりません")
    if time_limit_seconds <= 0:
        raise ValueError("求解時間上限は 0 より大きくなければなりません")
    if max_deterministic_time is not None and max_deterministic_time <= 0:
        raise ValueError("決定的な時間上限は 0 より大きくなければなりません")
    if change_penalty < 0:
        raise ValueError("変更への罰則は 0 以上でなければなりません")
    if not baseline_assignments and change_penalty:
        raise ValueError("変更への罰則には基準割当が必要です")
    if clear_objective and feasibility_first:
        raise ValueError("目的関数なしと 2 段階求解は同時に指定できません")

    wall_started = time.perf_counter()
    model, variables, metrics = build_model(problem)
    weighted_objective = _weighted_objective(problem, metrics)
    if baseline_assignments:
        weighted_objective += _add_regeneration_controls(
            model,
            problem,
            variables,
            metrics,
            baseline_assignments,
            change_penalty,
        )
    if clear_objective:
        if change_penalty:
            raise ValueError("目的関数を外す場合は変更への罰則を指定できません")
        model.clear_objective()
    model_build_seconds = time.perf_counter() - wall_started
    active_solver = solver if solver is not None else cp_model.CpSolver()
    active_solver.parameters.num_search_workers = workers
    active_solver.parameters.random_seed = problem.seed if seed is None else seed
    if max_deterministic_time is not None:
        active_solver.parameters.max_deterministic_time = max_deterministic_time
    callback = RecordingSolutionCallback(
        variables,
        metrics,
        weighted_objective,
        progress_consumer,
    )
    solve_started = time.perf_counter()
    if solve_started_consumer is not None:
        solve_started_consumer()
    if feasibility_first:
        feasibility_model = model.clone()
        feasibility_model.clear_objective()
        active_solver.parameters.max_time_in_seconds = min(
            time_limit_seconds,
            max(1.0, time_limit_seconds * 0.9),
        )
        status_code = active_solver.solve(feasibility_model, callback)
        if status_code in (cp_model.OPTIMAL, cp_model.FEASIBLE) and callback.assignments:
            selected = {
                (assignment.staff_id, assignment.target_date): assignment.shift_id
                for assignment in callback.assignments
            }
            for key, variable in variables.items():
                model.add_hint(variable, int(selected.get(key[:2]) == key[2]))
            remaining_seconds = time_limit_seconds - (time.perf_counter() - solve_started)
            if remaining_seconds > 0:
                active_solver.parameters.max_time_in_seconds = remaining_seconds
                status_code = active_solver.solve(model, callback)
    else:
        active_solver.parameters.max_time_in_seconds = time_limit_seconds
        status_code = active_solver.solve(model, callback)
    elapsed_seconds = time.perf_counter() - solve_started
    if callback.assignments and status_code not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        status_name = "FEASIBLE"
    else:
        status_name = active_solver.status_name(status_code)
    return SolveSummary(
        status=status_name,
        assignments=callback.assignments,
        objective_value=callback.latest_objective_value,
        objective_bound=(active_solver.best_objective_bound if callback.assignments else None),
        elapsed_seconds=elapsed_seconds,
        model_build_seconds=model_build_seconds,
        wall_seconds=time.perf_counter() - wall_started,
        first_solution_seconds=callback.first_solution_seconds,
        variable_count=_model_counts(model)[0],
        constraint_count=_model_counts(model)[1],
        conflicts=active_solver.num_conflicts,
        branches=active_solver.num_branches,
        score_breakdown=callback.score_breakdown,
    )


def new_solver() -> cp_model.CpSolver:
    """Qt のメインスレッドから中断操作できる求解器を作る。"""
    return cp_model.CpSolver()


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
        variable_count=_model_counts(model)[0],
        constraint_count=_model_counts(model)[1],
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
