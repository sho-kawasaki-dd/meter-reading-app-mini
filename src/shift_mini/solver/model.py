"""不変の問題データを CP-SAT モデルへ変換する。"""

from __future__ import annotations

import calendar
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta

from ortools.sat.python import cp_model

from shift_mini.core.constraint_contracts import ConstraintRule, sequence_pattern_steps
from shift_mini.core.generation_contracts import InfeasibilityCandidate, InfeasibilityScope
from shift_mini.core.objective import ObjectiveTerm
from shift_mini.core.problem import (
    ProblemAssignment,
    ProblemRequest,
    ProblemShiftType,
    ProblemTarget,
    ShiftProblem,
)
from shift_mini.solver._cp_sat import only_enforce_if

type _Expression = cp_model.LinearExpr | cp_model.IntVar | int
type _Cell = tuple[str, str]
type _VariableKey = tuple[str, str, str]
_MAX_OBJECTIVE_VALUE = 1 << 62


@dataclass(frozen=True, slots=True)
class CpSatModel:
    model: cp_model.CpModel
    variables: dict[_VariableKey, cp_model.IntVar]
    variable_cells: frozenset[_Cell]
    fixed_assignments: dict[_Cell, ProblemAssignment]
    objective_terms: dict[ObjectiveTerm, tuple[_Expression, ...]]
    objective_upper_bound: int
    assumption_candidates: dict[int, InfeasibilityCandidate]


class ModelBuilder:
    def __init__(
        self,
        problem: ShiftProblem,
        *,
        start_date: date,
        minimize_changes: bool,
        objective_weights: tuple[tuple[ObjectiveTerm, int], ...],
        with_assumptions: bool = False,
    ) -> None:
        self.problem = problem
        self.start_date = start_date
        self.minimize_changes = minimize_changes
        self.with_assumptions = with_assumptions
        self.weights = dict(objective_weights)
        if set(self.weights) != set(ObjectiveTerm) or any(
            type(weight) is not int or weight <= 0 for weight in self.weights.values()
        ):
            raise ValueError("評価項目の重みは全項目に正の整数で指定してください。")
        first = date.fromisoformat(problem.target_month + "-01")
        self.first = first
        self.last = date(
            first.year,
            first.month,
            calendar.monthrange(first.year, first.month)[1],
        )
        if not first <= start_date <= self.last:
            raise ValueError("対象開始日は対象月内の日付にしてください。")
        self.month_dates = tuple(
            first + timedelta(days=index) for index in range((self.last - first).days + 1)
        )
        self.days = {item.calendar_date: item for item in problem.days}
        self.targets = {item.shift_target_id: item for item in problem.targets}
        self.shifts = {item.shift_type_id: item for item in problem.shift_types}
        self.model = cp_model.CpModel()
        self.variables: dict[_VariableKey, cp_model.IntVar] = {}
        self.variable_cells: set[_Cell] = set()
        self.assignments: dict[_Cell, ProblemAssignment] = {}
        self.costs: dict[ObjectiveTerm, list[_Expression]] = {term: [] for term in ObjectiveTerm}
        self.cost_upper_bounds: dict[ObjectiveTerm, int] = {term: 0 for term in ObjectiveTerm}
        self._presence_cache: dict[tuple[str, date, int], _Expression] = {}
        self._consecutive_cache: dict[tuple[str, date, tuple[str, ...] | None], _Expression] = {}
        self._assumption_literals: dict[InfeasibilityCandidate, cp_model.IntVar] = {}
        self.assumption_candidates: dict[int, InfeasibilityCandidate] = {}
        self._prepare_assignments()

    def build(self) -> CpSatModel:
        self._create_decision_variables()
        self._add_unavailability()
        self._add_part_availability()
        self._add_qualification_rules()
        self._add_sequence_rules()
        self._add_combination_rules()
        self._add_monthly_conditions()
        self._add_staffing_objective()
        self._add_request_objectives()
        self._add_preference_objective()
        self._add_balance_objective()
        if self.minimize_changes:
            self._add_change_objective()
        upper_bound = sum(
            self.weights[term] * self.cost_upper_bounds[term] for term in ObjectiveTerm
        )
        if upper_bound >= _MAX_OBJECTIVE_VALUE:
            raise ValueError("目的関数の実問題上界が 2^62 以上です。")
        return CpSatModel(
            self.model,
            self.variables,
            frozenset(self.variable_cells),
            self.assignments,
            {term: tuple(items) for term, items in self.costs.items()},
            upper_bound,
            self.assumption_candidates,
        )

    def _add_required(
        self,
        expression: cp_model.BoundedLinearExpression | bool,
        candidate: InfeasibilityCandidate,
    ) -> None:
        constraint = self.model.add(expression)
        if self.with_assumptions:
            literal = self._assumption_literals.get(candidate)
            if literal is None:
                literal = self.model.new_bool_var(f"assumption_{len(self._assumption_literals)}")
                self._assumption_literals[candidate] = literal
                self.assumption_candidates[literal.index] = candidate
                self.model.add_assumption(literal)
            only_enforce_if(constraint, literal)

    def objective_expression(self, built: CpSatModel) -> _Expression:
        return sum(
            self.weights[term] * expression
            for term, expressions in built.objective_terms.items()
            for expression in expressions
        )

    def _prepare_assignments(self) -> None:
        for assignment in self.problem.assignments:
            assignment_date = date.fromisoformat(assignment.assignment_date)
            if assignment.is_boundary and (
                assignment_date < self.first
                and not self.problem.previous_month_confirmed
                or assignment_date > self.last
                and not self.problem.next_month_confirmed
            ):
                continue
            key = (assignment.shift_target_id, assignment.assignment_date)
            if key in self.assignments:
                raise ValueError("同じ対象者・日付の割当が複数あります。")
            self.assignments[key] = assignment

    def _create_decision_variables(self) -> None:
        requests = self._fixed_leave_requests()
        for target in self.problem.targets:
            allowed = {identifier for identifier, _preference in target.shift_type_preferences}
            for day in self.month_dates:
                if not self._employed(target, day) or day < self.start_date:
                    continue
                key = (target.shift_target_id, day.isoformat())
                current = self.assignments.get(key)
                if current is not None and current.is_fixed:
                    continue
                fixed_request = requests.get(key)
                part_availability = self._part_day_has_availability(target, day.isoformat())
                restricted_to_default_holiday = (
                    target.monthly_conditions.condition_type == "part"
                    and target.monthly_conditions.part_method == "requested_days_only"
                    and not part_availability
                    and fixed_request is None
                )
                variables: list[cp_model.IntVar] = []
                for shift in self.problem.shift_types:
                    if shift.shift_type_id not in allowed:
                        continue
                    if not shift.auto_assignable and (
                        fixed_request is None or fixed_request.shift_type_id != shift.shift_type_id
                    ):
                        continue
                    if (
                        shift.counts_as_public_work
                        and not target.public_work_auto_assignment
                        and (
                            fixed_request is None
                            or fixed_request.shift_type_id != shift.shift_type_id
                        )
                    ):
                        continue
                    if restricted_to_default_holiday and not shift.is_default_holiday:
                        continue
                    variable = self.model.new_bool_var(
                        f"x_{target.shift_target_id}_{day:%Y%m%d}_{shift.shift_type_id}"
                    )
                    self.variables[
                        (target.shift_target_id, day.isoformat(), shift.shift_type_id)
                    ] = variable
                    variables.append(variable)
                self._add_required(
                    sum(variables) == 1,
                    InfeasibilityCandidate(
                        "assignment",
                        None,
                        InfeasibilityScope.TARGET_DATE,
                        key[0],
                        date.fromisoformat(key[1]),
                    ),
                )
                if fixed_request is not None:
                    matching = (
                        []
                        if fixed_request.shift_type_id is None
                        else self._cell_shift_variables(key, fixed_request.shift_type_id)
                    )
                    self._add_required(
                        sum(matching) == 1,
                        InfeasibilityCandidate(
                            "fixed_leave",
                            None,
                            InfeasibilityScope.TARGET_DATE,
                            key[0],
                            date.fromisoformat(key[1]),
                        ),
                    )
                self.variable_cells.add(key)

    def _add_unavailability(self) -> None:
        first = self.first
        for request in self.problem.requests:
            if request.request_type != "unavailable":
                continue
            if request.start_minute is None or request.end_minute is None:
                continue
            target = self.targets.get(request.shift_target_id)
            if target is None:
                continue
            for day in (first - timedelta(days=1), *self.month_dates):
                if not self._known_assignment_day(day) or not self._employed(target, day):
                    continue
                for shift in self.problem.shift_types:
                    if not shift.has_working_hours or shift.start_minute is None:
                        continue
                    shift_start = (day - first).days * 1440 + shift.start_minute
                    shift_end = shift_start + (shift.end_minute or 0) - shift.start_minute
                    if min(shift_end, request.end_minute) <= max(shift_start, request.start_minute):
                        continue
                    variable = self._variable(
                        target.shift_target_id, day.isoformat(), shift.shift_type_id
                    )
                    if variable is not None:
                        self._add_required(
                            variable == 0,
                            InfeasibilityCandidate(
                                "unavailable",
                                None,
                                InfeasibilityScope.TARGET_DATE,
                                target.shift_target_id,
                                day,
                            ),
                        )

    def _add_part_availability(self) -> None:
        part_requests: dict[_Cell, list[ProblemRequest]] = defaultdict(list)
        for request in self.problem.requests:
            if request.request_type == "part_available":
                part_requests[(request.shift_target_id, request.request_date)].append(request)
        for target in self.problem.targets:
            if target.monthly_conditions.condition_type != "part":
                continue
            for day in self.month_dates:
                if not self._employed(target, day):
                    continue
                day_text = day.isoformat()
                has_windows = part_requests.get((target.shift_target_id, day_text), [])
                for shift in self.problem.shift_types:
                    if not shift.has_working_hours or shift.start_minute is None:
                        continue
                    if target.monthly_conditions.part_method == "requested_days_only":
                        if has_windows:
                            fits = any(
                                request.start_minute is not None
                                and request.end_minute is not None
                                and self._shift_fits_request(day, shift, request)
                                for request in has_windows
                            )
                        else:
                            fits = False
                    else:
                        weekday = day.weekday()
                        fits = any(
                            item.weekday == weekday
                            and item.start_minute <= shift.start_minute
                            and shift.end_minute is not None
                            and shift.end_minute <= item.end_minute
                            for item in target.availability
                        )
                    if not fits:
                        variable = self._variable(
                            target.shift_target_id, day_text, shift.shift_type_id
                        )
                        if variable is not None:
                            self._add_required(
                                variable == 0,
                                InfeasibilityCandidate(
                                    "part_availability",
                                    None,
                                    InfeasibilityScope.TARGET_DATE,
                                    target.shift_target_id,
                                    day,
                                ),
                            )

    def _add_qualification_rules(self) -> None:
        for rule in self.problem.constraint_rules:
            if not rule.is_active or rule.rule_type != "qualification":
                continue
            shift_ids = {
                identifier for role, identifier in rule.shift_type_refs if role == "shift_type"
            }
            required_attributes = {
                identifier for role, identifier in rule.attribute_refs if role == "attribute"
            }
            for target in self.problem.targets:
                if not self._rule_applies(rule, target):
                    continue
                if required_attributes <= target.attribute_ids:
                    continue
                for day in self.month_dates:
                    if not self._employed(target, day):
                        continue
                    for shift_id in shift_ids:
                        variable = self._variable(target.shift_target_id, day.isoformat(), shift_id)
                        if variable is not None:
                            self._add_required(
                                variable == 0,
                                InfeasibilityCandidate(
                                    "qualification",
                                    rule.constraint_rule_id,
                                    InfeasibilityScope.RULE_DATE,
                                    assignment_date=day,
                                ),
                            )

    def _add_sequence_rules(self) -> None:
        for rule in self.problem.constraint_rules:
            if not rule.is_active or rule.rule_type not in {
                "sequence",
                "sequence_forbidden",
                "max_consecutive_days",
                "max_consecutive_shift_type",
            }:
                continue
            for target in self.problem.targets:
                if not self._rule_applies(rule, target):
                    continue
                if rule.rule_type in {"sequence", "sequence_forbidden"}:
                    self._add_pattern_rule(rule, target)
                else:
                    self._add_run_rule(rule, target)

    def _add_pattern_rule(self, rule: ConstraintRule, target: ProblemTarget) -> None:
        pattern = sequence_pattern_steps(rule)
        if len(pattern) < 2:
            return
        timeline = self._timeline_dates(target)
        for start_index in range(max(0, len(timeline) - len(pattern) + 1)):
            window = timeline[start_index : start_index + len(pattern)]
            if len(window) != len(pattern) or window[-1] < self.first or window[0] > self.last:
                continue
            if any(not self._employed(target, day) for day in window):
                continue
            if any(not self._cell_known(target, day) for day in window):
                continue
            involved = self._has_variables(target, window)
            if not involved and rule.strength == "required":
                continue
            matches = tuple(
                self._or_expression(
                    [
                        self._assignment_value(target.shift_target_id, day.isoformat(), shift_id)
                        for shift_id in step
                    ],
                    f"sequence_step_{rule.constraint_rule_id}_{window[0]:%Y%m%d}_{step_index}",
                )
                for step_index, (day, step) in enumerate(zip(window, pattern, strict=True))
            )
            if rule.strength == "required":
                if rule.rule_type == "sequence_forbidden":
                    expression = sum(matches) <= len(matches) - 1
                else:
                    expression = matches[0] * (len(matches) - 1) <= sum(matches[1:])
                self._add_required(
                    expression,
                    InfeasibilityCandidate(
                        rule.rule_type,
                        rule.constraint_rule_id,
                        InfeasibilityScope.RULE_TARGET_DATE,
                        target.shift_target_id,
                        window[0],
                    ),
                )
                continue
            if rule.rule_type == "sequence_forbidden":
                violation = self._and_expressions(
                    matches,
                    f"sequence_forbidden_{rule.constraint_rule_id}_{window[0]:%Y%m%d}",
                )
            else:
                all_following = self._and_expressions(
                    matches[1:],
                    f"sequence_following_{rule.constraint_rule_id}_{window[0]:%Y%m%d}",
                )
                violation = self._and_expressions(
                    (matches[0], self._not_expression(all_following)),
                    f"sequence_soft_{rule.constraint_rule_id}_{window[0]:%Y%m%d}",
                )
            self._add_cost(ObjectiveTerm.SOFT_RULE_VIOLATION, violation, rule.priority or 1, 1)

    def _add_run_rule(self, rule: ConstraintRule, target: ProblemTarget) -> None:
        maximum = rule.argument_integer
        if maximum is None:
            return
        dates = self._timeline_dates(target)
        selected_ids = (
            {
                identifier
                for role, identifier in rule.shift_type_refs
                if role in {"shift_type", "previous", "following"}
            }
            if rule.rule_type == "max_consecutive_shift_type"
            else None
        )
        counted = [self._consecutive_expression(target, day, selected_ids) for day in dates]
        for index in range(max(0, len(dates) - maximum)):
            window_dates = dates[index : index + maximum + 1]
            if len(window_dates) != maximum + 1:
                continue
            if rule.strength != "required" and not first_month_or_boundary(self, window_dates):
                continue
            if any(not self._employed(target, day) for day in window_dates):
                continue
            if any(not self._cell_known(target, day) for day in window_dates):
                continue
            if not any(self._cell_has_variable(target, day) for day in window_dates):
                continue
            total = sum(counted[index : index + maximum + 1])
            if rule.strength == "required":
                self._add_required(
                    total <= maximum,
                    InfeasibilityCandidate(
                        rule.rule_type,
                        rule.constraint_rule_id,
                        InfeasibilityScope.RULE_TARGET_DATE,
                        target.shift_target_id,
                        window_dates[0],
                    ),
                )
            else:
                violation = self.model.new_int_var(
                    0, 1, f"run_soft_{rule.constraint_rule_id}_{index}"
                )
                self.model.add_max_equality(violation, [0, total - maximum])
                self._add_cost(ObjectiveTerm.SOFT_RULE_VIOLATION, violation, rule.priority or 1, 1)
        if rule.strength != "required":
            self._add_fixed_run_cost(rule, target, dates, counted, maximum)

    def _add_fixed_run_cost(
        self,
        rule: ConstraintRule,
        target: ProblemTarget,
        dates: tuple[date, ...],
        counted: list[_Expression],
        maximum: int,
    ) -> None:
        for index in range(max(0, len(dates) - maximum)):
            window_dates = dates[index : index + maximum + 1]
            if (
                len(window_dates) != maximum + 1
                or not first_month_or_boundary(self, window_dates)
                or any(not self._employed(target, day) for day in window_dates)
            ):
                continue
            if any(not self._cell_known(target, day) for day in window_dates):
                continue
            if any(self._cell_has_variable(target, day) for day in window_dates):
                continue
            window_values = counted[index : index + maximum + 1]
            violation = max(
                0,
                sum(self._constant_int(item) for item in window_values) - maximum,
            )
            if violation:
                self._add_cost(
                    ObjectiveTerm.SOFT_RULE_VIOLATION, violation, rule.priority or 1, violation
                )

    def _add_combination_rules(self) -> None:
        for rule in self.problem.constraint_rules:
            if not rule.is_active or rule.rule_type not in {
                "combination_exclude",
                "combination_include",
            }:
                continue
            for day in self.month_dates:
                for interval in range(48):
                    target_presence = {
                        target.shift_target_id: self._staffing_presence(target, day, interval)
                        for target in self.problem.targets
                        if self._employed(target, day)
                    }
                    if rule.rule_type == "combination_exclude":
                        member_ids = {
                            identifier
                            for role, identifier in rule.attribute_refs
                            if role == "member"
                        }
                        members = [
                            target_presence[target.shift_target_id]
                            for target in self.problem.targets
                            if target.shift_target_id in target_presence
                            and self._rule_applies(rule, target)
                            and bool(target.attribute_ids & member_ids)
                        ]
                        limit = rule.argument_integer
                        if limit is None:
                            continue
                        total = sum(members)
                        if rule.strength == "required":
                            if any(self._expression_has_variable(item) for item in members):
                                self._add_required(
                                    total <= limit,
                                    InfeasibilityCandidate(
                                        rule.rule_type,
                                        rule.constraint_rule_id,
                                        InfeasibilityScope.RULE_DATE,
                                        assignment_date=day,
                                    ),
                                )
                        else:
                            violation = self.model.new_int_var(
                                0,
                                max(0, len(members) - limit),
                                f"combination_exclude_{rule.constraint_rule_id}_{day:%Y%m%d}_{interval}",
                            )
                            self.model.add_max_equality(violation, [0, total - limit])
                            self._add_cost(
                                ObjectiveTerm.SOFT_RULE_VIOLATION,
                                violation,
                                rule.priority or 1,
                                max(0, len(members) - limit),
                            )
                    else:
                        source_ids = {
                            identifier
                            for role, identifier in rule.attribute_refs
                            if role == "source"
                        }
                        required_ids = {
                            identifier
                            for role, identifier in rule.attribute_refs
                            if role == "required"
                        }
                        source = self._or_expression(
                            [
                                target_presence[target.shift_target_id]
                                for target in self.problem.targets
                                if target.shift_target_id in target_presence
                                and self._rule_applies(rule, target)
                                and bool(target.attribute_ids & source_ids)
                            ],
                            f"combination_source_{rule.constraint_rule_id}_{day:%Y%m%d}_{interval}",
                        )
                        required = self._or_expression(
                            [
                                target_presence[target.shift_target_id]
                                for target in self.problem.targets
                                if target.shift_target_id in target_presence
                                and bool(target.attribute_ids & required_ids)
                            ],
                            f"combination_required_{rule.constraint_rule_id}_{day:%Y%m%d}_{interval}",
                        )
                        if rule.strength == "required":
                            if self._expression_has_variable(
                                source
                            ) or self._expression_has_variable(required):
                                self._add_required(
                                    source <= required,
                                    InfeasibilityCandidate(
                                        rule.rule_type,
                                        rule.constraint_rule_id,
                                        InfeasibilityScope.RULE_DATE,
                                        assignment_date=day,
                                    ),
                                )
                        else:
                            violation = self._and_expression(
                                source,
                                self._not_expression(required),
                                f"combination_include_{rule.constraint_rule_id}_{day:%Y%m%d}_{interval}",
                            )
                            self._add_cost(
                                ObjectiveTerm.SOFT_RULE_VIOLATION,
                                violation,
                                rule.priority or 1,
                                1,
                            )

    def _add_monthly_conditions(self) -> None:
        for target in self.problem.targets:
            target_dates = tuple(day for day in self.month_dates if self._employed(target, day))
            if not target_dates:
                continue
            conditions = target.monthly_conditions
            work_minutes = self._work_minutes_expression(target, target_dates)
            work_days = sum(
                self._sum_shifts(target, day, lambda shift: shift.conversion_units)
                for day in target_dates
            )
            public_days = sum(
                self._sum_shifts(target, day, lambda shift: int(shift.counts_as_public_work))
                for day in target_dates
            )
            for day in target_dates:
                for shift in self.problem.shift_types:
                    if not shift.counts_as_public_work:
                        continue
                    public_assignment = self._assignment_value(
                        target.shift_target_id, day.isoformat(), shift.shift_type_id
                    )
                    self._add_cost(
                        ObjectiveTerm.PUBLIC_WORK,
                        public_assignment,
                        1,
                        1
                        if self._cell_has_variable(target, day)
                        else self._constant_int(public_assignment),
                    )
            days_off = sum(
                self._sum_shifts(
                    target,
                    day,
                    lambda shift: int(shift.counts_as_day_off or shift.counts_as_public_work),
                )
                for day in target_dates
            )
            if (
                conditions.fixed_days_off_enabled
                and conditions.fixed_days_off is not None
                and self._has_variables(target, target_dates)
            ):
                self._add_required(
                    days_off == conditions.fixed_days_off,
                    InfeasibilityCandidate(
                        "monthly_condition",
                        "fixed_days_off",
                        InfeasibilityScope.RULE_TARGET,
                        target.shift_target_id,
                    ),
                )

            if conditions.regular_hours_range_enabled:
                minimum = conditions.regular_hours_min_minutes
                maximum = conditions.regular_hours_max_minutes
                self._apply_range(
                    target,
                    target_dates,
                    work_minutes,
                    minimum,
                    maximum,
                    conditions.condition_strength,
                    self._max_work_minutes(target, target_dates),
                    rule_id="regular_hours_range",
                )
            if conditions.regular_days_range_enabled:
                factor = 2 // self.problem.conversion_unit
                minimum = (
                    None
                    if conditions.regular_days_min is None
                    else conditions.regular_days_min * factor
                )
                maximum = (
                    None
                    if conditions.regular_days_max is None
                    else conditions.regular_days_max * factor
                )
                self._apply_range(
                    target,
                    target_dates,
                    work_days,
                    minimum,
                    maximum,
                    conditions.condition_strength,
                    max(
                        (shift.conversion_units for shift in self.problem.shift_types),
                        default=0,
                    )
                    * len(target_dates),
                    rule_id="regular_days_range",
                )
            if (
                conditions.regular_hours_target_enabled
                and conditions.regular_hours_target_minutes is not None
                and conditions.regular_hours_tolerance_minutes is not None
            ):
                target_minutes = conditions.regular_hours_target_minutes
                tolerance = conditions.regular_hours_tolerance_minutes
                self._add_soft_deviation(
                    work_minutes,
                    max(0, target_minutes - tolerance),
                    target_minutes + tolerance,
                    self._max_work_minutes(target, target_dates),
                    ObjectiveTerm.MONTHLY_CONDITION_DEVIATION,
                    f"hours_target_{target.shift_target_id}",
                    True,
                )
            if conditions.monthly_public_work_limit is not None and self._has_variables(
                target, target_dates
            ):
                self._add_required(
                    public_days <= conditions.monthly_public_work_limit,
                    InfeasibilityCandidate(
                        "monthly_condition",
                        "monthly_public_work_limit",
                        InfeasibilityScope.RULE_TARGET,
                        target.shift_target_id,
                    ),
                )
            if (
                conditions.condition_type == "part"
                and conditions.part_monthly_hours_limit_minutes is not None
                and self._has_variables(target, target_dates)
            ):
                self._add_required(
                    work_minutes <= conditions.part_monthly_hours_limit_minutes,
                    InfeasibilityCandidate(
                        "monthly_condition",
                        "part_monthly_hours_limit",
                        InfeasibilityScope.RULE_TARGET,
                        target.shift_target_id,
                    ),
                )
            if (
                conditions.condition_type == "part"
                and conditions.part_weekly_hours_limit_minutes is not None
            ):
                self._add_weekly_limits(target, conditions.part_weekly_hours_limit_minutes)

    def _apply_range(
        self,
        target: ProblemTarget,
        dates: tuple[date, ...],
        expression: _Expression,
        minimum: int | None,
        maximum: int | None,
        strength: str,
        upper_bound: int,
        *,
        rule_id: str,
    ) -> None:
        if strength == "required":
            if not self._has_variables(target, dates):
                return
            if minimum is not None:
                self._add_required(
                    expression >= minimum,
                    InfeasibilityCandidate(
                        "monthly_condition",
                        rule_id,
                        InfeasibilityScope.RULE_TARGET,
                        target.shift_target_id,
                    ),
                )
            if maximum is not None:
                self._add_required(
                    expression <= maximum,
                    InfeasibilityCandidate(
                        "monthly_condition",
                        rule_id,
                        InfeasibilityScope.RULE_TARGET,
                        target.shift_target_id,
                    ),
                )
            return
        self._add_soft_deviation(
            expression,
            minimum,
            maximum,
            upper_bound,
            ObjectiveTerm.MONTHLY_CONDITION_DEVIATION,
            f"range_{target.shift_target_id}_{len(self.costs[ObjectiveTerm.MONTHLY_CONDITION_DEVIATION])}",
            True,
        )

    def _add_soft_deviation(
        self,
        expression: _Expression,
        minimum: int | None,
        maximum: int | None,
        upper_bound: int,
        term: ObjectiveTerm,
        prefix: str,
        enabled: bool,
    ) -> None:
        if not enabled:
            return
        if minimum is not None:
            shortfall = self.model.new_int_var(0, max(0, minimum), prefix + "_low")
            self.model.add_max_equality(shortfall, [0, minimum - expression])
            self._add_cost(term, shortfall, 1, max(0, minimum))
        if maximum is not None:
            excess = self.model.new_int_var(0, max(0, upper_bound - maximum), prefix + "_high")
            self.model.add_max_equality(excess, [0, expression - maximum])
            self._add_cost(term, excess, 1, max(0, upper_bound - maximum))

    def _add_weekly_limits(self, target: ProblemTarget, limit: int) -> None:
        start = self.first - timedelta(
            days=(self.first.weekday() - self.problem.week_start_day) % 7
        )
        while start <= self.last:
            days = tuple(start + timedelta(days=index) for index in range(7))
            exprs: list[_Expression] = []
            for credited_day in days:
                if not self._employed(target, credited_day):
                    continue
                if self.problem.accounting_method == "start_day":
                    assignment_day = credited_day
                    exprs.extend(
                        self._assignment_value(
                            target.shift_target_id,
                            assignment_day.isoformat(),
                            shift.shift_type_id,
                        )
                        * (shift.credited_start_minutes + shift.credited_next_day_minutes)
                        for shift in self._shifts_for_day(target, assignment_day)
                        if self._known_assignment_day(assignment_day)
                    )
                else:
                    exprs.extend(
                        self._assignment_value(
                            target.shift_target_id,
                            credited_day.isoformat(),
                            shift.shift_type_id,
                        )
                        * shift.credited_start_minutes
                        for shift in self._shifts_for_day(target, credited_day)
                        if self._known_assignment_day(credited_day)
                    )
                    prior = credited_day - timedelta(days=1)
                    if self._employed(target, credited_day) and self._known_assignment_day(prior):
                        exprs.extend(
                            self._assignment_value(
                                target.shift_target_id, prior.isoformat(), shift.shift_type_id
                            )
                            * shift.credited_next_day_minutes
                            for shift in self._shifts_for_day(target, prior)
                        )
            total = sum(exprs)
            involved_days = tuple(
                day
                for day in days
                if self.first <= day <= self.last and self._employed(target, day)
            )
            if involved_days and self._has_variables(target, involved_days):
                self._add_required(
                    total <= limit,
                    InfeasibilityCandidate(
                        "monthly_condition",
                        "part_weekly_hours_limit",
                        InfeasibilityScope.RULE_TARGET,
                        target.shift_target_id,
                    ),
                )
            start += timedelta(days=7)

    def _work_minutes_expression(
        self, target: ProblemTarget, dates: tuple[date, ...]
    ) -> _Expression:
        terms: list[_Expression] = []
        for day in dates:
            for shift in self._shifts_for_day(target, day):
                credit = shift.credited_start_minutes
                if self.problem.accounting_method == "start_day":
                    credit += shift.credited_next_day_minutes
                variable = self._assignment_value(
                    target.shift_target_id, day.isoformat(), shift.shift_type_id
                )
                terms.append(variable * credit)
        if self.problem.accounting_method == "split":
            for day in dates:
                prior = day - timedelta(days=1)
                if not self._known_assignment_day(prior):
                    continue
                for shift in self._shifts_for_day(target, prior):
                    terms.append(
                        self._assignment_value(
                            target.shift_target_id, prior.isoformat(), shift.shift_type_id
                        )
                        * shift.credited_next_day_minutes
                    )
        return sum(terms)

    def _max_work_minutes(self, target: ProblemTarget, dates: tuple[date, ...]) -> int:
        total = 0
        for day in dates:
            fixed = self.assignments.get((target.shift_target_id, day.isoformat()))
            if fixed is not None and (fixed.is_fixed or day < self.start_date):
                shift = fixed.boundary_shift_type or self.shifts[fixed.shift_type_id]
                total += shift.credited_start_minutes
                if self.problem.accounting_method == "start_day":
                    total += shift.credited_next_day_minutes
            else:
                total += max(
                    (
                        shift.credited_start_minutes
                        + (
                            shift.credited_next_day_minutes
                            if self.problem.accounting_method == "start_day"
                            else 0
                        )
                        for shift in self.problem.shift_types
                    ),
                    default=0,
                )
        if self.problem.accounting_method == "split":
            for day in dates:
                prior = day - timedelta(days=1)
                if not self._known_assignment_day(prior):
                    continue
                fixed = self.assignments.get((target.shift_target_id, prior.isoformat()))
                if fixed is not None and (fixed.is_fixed or prior < self.start_date):
                    shift = fixed.boundary_shift_type or self.shifts[fixed.shift_type_id]
                    total += shift.credited_next_day_minutes
                else:
                    total += max(
                        (shift.credited_next_day_minutes for shift in self.problem.shift_types),
                        default=0,
                    )
        return total

    def _add_staffing_objective(self) -> None:
        for day in self.month_dates:
            day_data = self.days.get(day.isoformat())
            if day_data is None:
                continue
            attribute_requirements = {
                (item.attribute_id, item.interval_index): item.minimum_staff
                for item in day_data.attribute_requirements
            }
            support = tuple(
                item for item in self.problem.support_slots if item.slot_date == day.isoformat()
            )
            attributes = {item.attribute_id for item in day_data.attribute_requirements} | {
                attribute for item in support for attribute in item.attribute_ids
            }
            for interval in range(48):
                if (
                    day_data.minimum_staff[interval] == 0
                    and day_data.maximum_staff[interval] is None
                    and not any(
                        item.interval_index == interval and item.minimum_staff > 0
                        for item in day_data.attribute_requirements
                    )
                ):
                    continue
                covering = tuple(
                    slot
                    for slot in support
                    if slot.start_minute <= interval * 30 and slot.end_minute >= (interval + 1) * 30
                )
                confirmed = sum(item.staff_count for item in covering if item.status == "confirmed")
                unconfirmed = sum(
                    item.staff_count for item in covering if item.status == "unconfirmed"
                )
                general = [
                    self._staffing_presence(target, day, interval)
                    for target in self.problem.targets
                    if self._employed(target, day)
                ]
                self._add_shortage_and_excess(
                    sum(general),
                    day_data.minimum_staff[interval],
                    day_data.maximum_staff[interval],
                    confirmed,
                    unconfirmed,
                    f"staffing_{day:%Y%m%d}_{interval}",
                )
                for attribute in attributes:
                    required = attribute_requirements.get((attribute, interval), 0)
                    if required == 0:
                        continue
                    assigned = [
                        self._staffing_presence(target, day, interval)
                        for target in self.problem.targets
                        if self._employed(target, day) and attribute in target.attribute_ids
                    ]
                    attr_confirmed = sum(
                        item.staff_count
                        for item in covering
                        if item.status == "confirmed" and attribute in item.attribute_ids
                    )
                    attr_unconfirmed = sum(
                        item.staff_count
                        for item in covering
                        if item.status == "unconfirmed" and attribute in item.attribute_ids
                    )
                    self._add_shortage_and_excess(
                        sum(assigned),
                        required,
                        None,
                        attr_confirmed,
                        attr_unconfirmed,
                        f"staffing_{attribute}_{day:%Y%m%d}_{interval}",
                    )

    def _add_shortage_and_excess(
        self,
        assigned: _Expression,
        minimum: int,
        maximum: int | None,
        confirmed_support: int,
        unconfirmed_support: int,
        prefix: str,
    ) -> None:
        shortage = self.model.new_int_var(0, minimum, prefix + "_short")
        self.model.add_max_equality(
            shortage,
            [0, minimum - confirmed_support - unconfirmed_support - assigned],
        )
        self._add_cost(ObjectiveTerm.STAFFING_SHORTAGE, shortage, 1, minimum)
        if maximum is not None:
            excess_bound = max(
                0, len(self.problem.targets) + confirmed_support + unconfirmed_support - maximum
            )
            excess = self.model.new_int_var(0, excess_bound, prefix + "_excess")
            self.model.add_max_equality(
                excess, [0, assigned + confirmed_support + unconfirmed_support - maximum]
            )
            self._add_cost(ObjectiveTerm.STAFFING_EXCESS, excess, 1, excess_bound)

    def _add_request_objectives(self) -> None:
        request_terms = {
            ("day_off", "high"): ObjectiveTerm.DAY_OFF_PREFERENCE_HIGH,
            ("day_off", "medium"): ObjectiveTerm.DAY_OFF_PREFERENCE_MEDIUM,
            ("day_off", "low"): ObjectiveTerm.DAY_OFF_PREFERENCE_LOW,
            ("shift_type_want", "high"): ObjectiveTerm.SHIFT_TYPE_WANT_HIGH,
            ("shift_type_want", "medium"): ObjectiveTerm.SHIFT_TYPE_WANT_MEDIUM,
            ("shift_type_want", "low"): ObjectiveTerm.SHIFT_TYPE_WANT_LOW,
            ("shift_type_avoid", "high"): ObjectiveTerm.SHIFT_TYPE_AVOID_HIGH,
            ("shift_type_avoid", "medium"): ObjectiveTerm.SHIFT_TYPE_AVOID_MEDIUM,
            ("shift_type_avoid", "low"): ObjectiveTerm.SHIFT_TYPE_AVOID_LOW,
        }
        for request in self.problem.requests:
            term = request_terms.get((request.request_type, request.priority or "low"))
            if term is None:
                continue
            target = self.targets.get(request.shift_target_id)
            day = date.fromisoformat(request.request_date)
            if target is None or not self._employed(target, day):
                continue
            if request.request_date not in {item.isoformat() for item in self.month_dates}:
                continue
            satisfied = self._request_satisfaction(request)
            missed = self._not_expression(satisfied)
            bound = 1 if self._cell_has_variable(target, day) else self._constant_int(missed)
            self._add_cost(term, missed, 1, bound)

    def _add_preference_objective(self) -> None:
        for rule in self.problem.constraint_rules:
            if not rule.is_active or rule.rule_type != "preference":
                continue
            request_days = {
                (request.shift_target_id, request.request_date)
                for request in self.problem.requests
                if request.request_type in {"shift_type_want", "shift_type_avoid"}
            }
            for target in self.problem.targets:
                if not self._rule_applies(rule, target):
                    continue
                avoided = {
                    shift_id
                    for shift_id, preference in target.shift_type_preferences
                    if preference == "avoid"
                }
                for day in self.month_dates:
                    day_text = day.isoformat()
                    if (
                        not self._employed(target, day)
                        or (target.shift_target_id, day_text) in request_days
                    ):
                        continue
                    expression = sum(
                        self._assignment_value(target.shift_target_id, day_text, shift_id)
                        for shift_id in avoided
                    )
                    bound = (
                        1
                        if self._cell_has_variable(target, day)
                        else self._constant_int(expression)
                    )
                    self._add_cost(
                        ObjectiveTerm.SHIFT_AVOIDANCE,
                        expression,
                        rule.priority or 1,
                        bound,
                    )

    def _add_balance_objective(self) -> None:
        for rule in self.problem.constraint_rules:
            if not rule.is_active or rule.rule_type not in {
                "work_hours_balance",
                "preference_fulfillment_balance",
            }:
                continue
            values: list[tuple[ProblemTarget, _Expression, int, int]] = []
            for target in self.problem.targets:
                if not self._rule_applies(rule, target):
                    continue
                if target.monthly_conditions.condition_type != "regular":
                    continue
                if not self._employed_entire_month(target):
                    continue
                if rule.rule_type == "work_hours_balance":
                    denominator = self._work_hours_goal(target)
                    if denominator is None or denominator == 0:
                        continue
                    dates = tuple(day for day in self.month_dates if self._employed(target, day))
                    actual = self._work_minutes_expression(target, dates)
                    upper = self._max_work_minutes(target, dates)
                    total = denominator
                else:
                    requests = tuple(
                        item
                        for item in self.problem.requests
                        if item.shift_target_id == target.shift_target_id
                        and item.request_type in {"day_off", "shift_type_want", "shift_type_avoid"}
                        and item.request_date.startswith(self.problem.target_month + "-")
                    )
                    preference_weights = dict(self.problem.preference_weights)
                    total = sum(preference_weights.get(item.priority or "", 1) for item in requests)
                    if total == 0:
                        continue
                    actual = sum(
                        preference_weights.get(request.priority or "", 1)
                        * self._request_satisfaction(request)
                        for request in requests
                    )
                    upper = total
                per_mille_max = max(0, upper * 1000 // total)
                per_mille = self.model.new_int_var(
                    0, per_mille_max, f"balance_{rule.constraint_rule_id}_{target.shift_target_id}"
                )
                self.model.add(total * per_mille <= 1000 * actual)
                self.model.add(1000 * actual <= total * (per_mille + 1) - 1)
                values.append((target, per_mille, per_mille_max, total))
            if not values:
                continue
            if len(values) == 1:
                continue
            max_bound = max(item[2] for item in values)
            minimum = self.model.new_int_var(0, max_bound, f"balance_min_{rule.constraint_rule_id}")
            maximum = self.model.new_int_var(0, max_bound, f"balance_max_{rule.constraint_rule_id}")
            self.model.add_min_equality(minimum, [item[1] for item in values])
            self.model.add_max_equality(maximum, [item[1] for item in values])
            spread = self.model.new_int_var(
                0, max_bound, f"balance_range_{rule.constraint_rule_id}"
            )
            self.model.add(spread == maximum - minimum)
            self._add_cost(
                ObjectiveTerm.WORK_HOUR_BALANCE_RANGE,
                spread,
                rule.priority or 1,
                max_bound,
            )

    def _add_change_objective(self) -> None:
        for key in self.variable_cells:
            current = self.assignments.get(key)
            current_type = None if current is None else current.shift_type_id
            if current_type is None:
                change: _Expression = 1
            else:
                current_var = self._variable(*key, current_type)
                change = 1 if current_var is None else 1 - current_var
            self._add_cost(ObjectiveTerm.CHANGED_CELLS, change, 1, 1)

    def _add_cost(
        self,
        term: ObjectiveTerm,
        expression: _Expression,
        factor: int,
        upper_bound: int,
    ) -> None:
        if factor <= 0 or upper_bound < 0:
            raise ValueError("目的関数の項目が不正です。")
        if factor != 1:
            expression = expression * factor
            upper_bound *= factor
        self.costs[term].append(expression)
        self.cost_upper_bounds[term] += upper_bound

    def _assignment_value(self, target_id: str, day: str, shift_id: str) -> _Expression:
        variable = self._variable(target_id, day, shift_id)
        if variable is not None:
            return variable
        assignment = self.assignments.get((target_id, day))
        return int(assignment is not None and assignment.shift_type_id == shift_id)

    def _variable(self, target_id: str, day: str, shift_id: str) -> cp_model.IntVar | None:
        return self.variables.get((target_id, day, shift_id))

    def _cell_shift_variables(self, key: _Cell, shift_id: str) -> list[cp_model.IntVar]:
        variable = self._variable(key[0], key[1], shift_id)
        return [] if variable is None else [variable]

    def _shifts_for_day(self, target: ProblemTarget, day: date) -> tuple[ProblemShiftType, ...]:
        if self.first <= day <= self.last:
            return self.problem.shift_types
        assignment = self.assignments.get((target.shift_target_id, day.isoformat()))
        if assignment is None:
            return ()
        definition = assignment.boundary_shift_type or self.shifts.get(assignment.shift_type_id)
        if definition is None:
            raise ValueError("境界割当の勤務種類定義が見つかりません。")
        return (definition,)

    def _sum_shifts(
        self,
        target: ProblemTarget,
        day: date,
        multiplier: Callable[[ProblemShiftType], int],
    ) -> _Expression:
        return sum(
            self._assignment_value(target.shift_target_id, day.isoformat(), shift.shift_type_id)
            * multiplier(shift)
            for shift in self.problem.shift_types
            if multiplier(shift) > 0
        )

    def _staffing_presence(self, target: ProblemTarget, day: date, interval: int) -> _Expression:
        cache_key = (target.shift_target_id, day, interval)
        if cache_key in self._presence_cache:
            return self._presence_cache[cache_key]
        choices: list[_Expression] = []
        for offset in (0, 1):
            assignment_day = day - timedelta(days=offset)
            if not self._employed(target, day):
                continue
            for shift in self._shifts_for_day(target, assignment_day):
                if (
                    shift.counts_for_staffing
                    and shift.staffing_intervals[offset][interval]
                    and self._known_assignment_day(assignment_day)
                ):
                    choices.append(
                        self._assignment_value(
                            target.shift_target_id, assignment_day.isoformat(), shift.shift_type_id
                        )
                    )
        result = self._or_expression(
            choices, f"presence_{target.shift_target_id}_{day:%Y%m%d}_{interval}"
        )
        self._presence_cache[cache_key] = result
        return result

    def _or_expression(self, expressions: list[_Expression], name: str) -> _Expression:
        variables = [item for item in expressions if isinstance(item, cp_model.IntVar)]
        if any(item == 1 for item in expressions if isinstance(item, int)):
            return 1
        if not variables:
            return 0
        if len(variables) == 1:
            return variables[0]
        result = self.model.new_bool_var(name)
        for item in variables:
            self.model.add(result >= item)
        self.model.add(result <= sum(variables))
        return result

    def _and_expression(self, left: _Expression, right: _Expression, name: str) -> _Expression:
        if isinstance(left, int):
            return right if left else 0
        if isinstance(right, int):
            return left if right else 0
        result = self.model.new_bool_var(name)
        self.model.add(result <= left)
        self.model.add(result <= right)
        self.model.add(result >= left + right - 1)
        return result

    def _and_expressions(self, expressions: tuple[_Expression, ...], name: str) -> _Expression:
        result = expressions[0]
        for index, expression in enumerate(expressions[1:]):
            result = self._and_expression(result, expression, f"{name}_{index}")
        return result

    def _not_expression(self, expression: _Expression) -> _Expression:
        if isinstance(expression, int):
            return 1 - expression
        return 1 - expression

    def _request_satisfaction(self, request: ProblemRequest) -> _Expression:
        target = self.targets.get(request.shift_target_id)
        if target is None:
            return 0
        day = date.fromisoformat(request.request_date)
        if not self._employed(target, day):
            return 0
        if request.request_type == "day_off":
            return self._or_expression(
                [
                    self._assignment_value(
                        target.shift_target_id, request.request_date, shift.shift_type_id
                    )
                    for shift in self._shifts_for_day(target, day)
                    if not shift.counts_consecutive_days
                ],
                f"dayoff_{request.request_id}",
            )
        if request.request_type == "shift_type_want":
            if request.shift_type_id is None:
                return 0
            return self._assignment_value(
                target.shift_target_id, request.request_date, request.shift_type_id
            )
        if request.request_type == "shift_type_avoid":
            if request.shift_type_id is None:
                return 1
            return 1 - self._assignment_value(
                target.shift_target_id, request.request_date, request.shift_type_id
            )
        return 1

    def _consecutive_expression(
        self,
        target: ProblemTarget,
        day: date,
        selected_ids: set[str] | None,
    ) -> _Expression:
        cache_key = (
            target.shift_target_id,
            day,
            None if selected_ids is None else tuple(sorted(selected_ids)),
        )
        if cache_key in self._consecutive_cache:
            return self._consecutive_cache[cache_key]
        result = self._or_expression(
            [
                self._assignment_value(target.shift_target_id, day.isoformat(), shift.shift_type_id)
                for shift in self._shifts_for_day(target, day)
                if (
                    shift.shift_type_id in selected_ids
                    if selected_ids is not None
                    else shift.counts_consecutive_days
                )
            ],
            f"consecutive_{target.shift_target_id}_{day:%Y%m%d}",
        )
        self._consecutive_cache[cache_key] = result
        return result

    def _timeline_dates(self, target: ProblemTarget) -> tuple[date, ...]:
        observed = [
            date.fromisoformat(day)
            for (target_id, day) in (*self.assignments, *self.variable_cells)
            if target_id == target.shift_target_id
            and self.first - timedelta(days=28)
            <= date.fromisoformat(day)
            <= self.last + timedelta(days=28)
        ]
        start = min([self.first, *observed])
        end = max([self.last, *observed])
        return tuple(start + timedelta(days=index) for index in range((end - start).days + 1))

    def _cell_known(self, target: ProblemTarget, day: date) -> bool:
        key = (target.shift_target_id, day.isoformat())
        return key in self.assignments or key in self.variable_cells

    def _cell_has_variable(self, target: ProblemTarget, day: date) -> bool:
        return (target.shift_target_id, day.isoformat()) in self.variable_cells

    def _has_variables(self, target: ProblemTarget, days: tuple[date, ...]) -> bool:
        return any(self._cell_has_variable(target, day) for day in days)

    def _expression_has_variable(self, expression: _Expression) -> bool:
        return isinstance(expression, cp_model.IntVar)

    def _constant_int(self, expression: _Expression) -> int:
        if not isinstance(expression, int):
            raise ValueError("固定値の目的関数項目に変数が含まれています。")
        return expression

    def _employed(self, target: ProblemTarget, day: date) -> bool:
        return (
            target.employment_start_date is None
            or day >= date.fromisoformat(target.employment_start_date)
        ) and (
            target.employment_end_date is None
            or day <= date.fromisoformat(target.employment_end_date)
        )

    def _known_assignment_day(self, day: date) -> bool:
        if self.first <= day <= self.last:
            return True
        if day < self.first:
            return self.problem.previous_month_confirmed
        return self.problem.next_month_confirmed

    def _fixed_leave_requests(self) -> dict[_Cell, ProblemRequest]:
        return {
            (request.shift_target_id, request.request_date): request
            for request in self.problem.requests
            if request.request_type == "fixed_leave"
        }

    def _part_day_has_availability(self, target: ProblemTarget, day: str) -> bool:
        return any(
            request.shift_target_id == target.shift_target_id
            and request.request_date == day
            and request.request_type == "part_available"
            for request in self.problem.requests
        )

    def _shift_fits_request(
        self, day: date, shift: ProblemShiftType, request: ProblemRequest
    ) -> bool:
        if (
            shift.start_minute is None
            or shift.end_minute is None
            or request.start_minute is None
            or request.end_minute is None
        ):
            return True
        shift_start = (day - self.first).days * 1440 + shift.start_minute
        shift_end = (day - self.first).days * 1440 + shift.end_minute
        return request.start_minute <= shift_start and shift_end <= request.end_minute

    def _rule_applies(self, rule: ConstraintRule, target: ProblemTarget) -> bool:
        if rule.target_scope == "all":
            return True
        if rule.target_scope == "individual":
            return rule.target_id == target.shift_target_id
        if rule.target_scope == "employment_category":
            return (
                target.monthly_conditions.condition_type == "regular"
                if rule.target_id is None
                else target.employment_category_id == rule.target_id
            )
        if rule.target_scope == "attribute":
            return rule.target_id in target.attribute_ids
        return False

    def _employed_entire_month(self, target: ProblemTarget) -> bool:
        return (
            target.employment_start_date is None
            or date.fromisoformat(target.employment_start_date) <= self.first
        ) and (
            target.employment_end_date is None
            or date.fromisoformat(target.employment_end_date) >= self.last
        )

    def _work_hours_goal(self, target: ProblemTarget) -> int | None:
        conditions = target.monthly_conditions
        if conditions.regular_hours_target_enabled:
            return conditions.regular_hours_target_minutes
        if (
            conditions.regular_hours_range_enabled
            and conditions.regular_hours_min_minutes is not None
            and conditions.regular_hours_max_minutes is not None
        ):
            return (
                conditions.regular_hours_min_minutes + conditions.regular_hours_max_minutes
            ) // 2
        return conditions.prescribed_work_minutes


def build_cp_sat_model(
    problem: ShiftProblem,
    *,
    start_date: date,
    minimize_changes: bool,
    objective_weights: tuple[tuple[ObjectiveTerm, int], ...],
    with_assumptions: bool = False,
) -> tuple[ModelBuilder, CpSatModel]:
    """モデルとその構築情報を返す。"""
    builder = ModelBuilder(
        problem,
        start_date=start_date,
        minimize_changes=minimize_changes,
        objective_weights=objective_weights,
        with_assumptions=with_assumptions,
    )
    return builder, builder.build()


def first_month_or_boundary(builder: ModelBuilder, window: tuple[date, ...]) -> bool:
    return not (window[-1] < builder.first or window[0] > builder.last)
