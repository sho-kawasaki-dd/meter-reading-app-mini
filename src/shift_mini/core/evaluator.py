from __future__ import annotations

import calendar
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from shift_mini.core.constraint_contracts import ConstraintRule, sequence_pattern_steps
from shift_mini.core.problem import (
    ProblemAssignment,
    ProblemAvailability,
    ProblemDay,
    ProblemRequest,
    ProblemShiftType,
    ProblemTarget,
    ShiftProblem,
)


@dataclass(frozen=True, slots=True)
class EvaluationIssue:
    category: str
    rule_id: str | None
    target_id: str | None
    date: str | None
    interval_start: int | None
    interval_end: int | None
    quantity: int
    quantity_unit: str
    priority: int | None
    message: str
    objective_term: str | None = None
    objective_quantity: int | None = None


@dataclass(frozen=True, slots=True)
class StaffingPoint:
    date: str
    interval_index: int
    attribute_id: str | None
    minimum_staff: int
    maximum_staff: int | None
    confirmed_support: int
    unconfirmed_support: int
    own_required: int
    assigned_staff: int
    shortage: int
    excess: int
    cancelled_support: int
    shortage_source: str | None


@dataclass(frozen=True, slots=True)
class IndividualSummary:
    target_id: str
    work_minutes: int
    workday_units: int
    days_off: int
    public_work_days: int
    fulfilled_preference_weight: int
    total_preference_weight: int
    preference_fulfillment_per_mille: int | None
    preferred_shift_count: int
    avoided_shift_count: int
    paid_leave_half_units: int = 0


@dataclass(frozen=True, slots=True)
class BalanceValue:
    target_id: str
    numerator: int
    denominator: int
    per_mille: int


@dataclass(frozen=True, slots=True)
class BalanceExclusion:
    target_id: str
    reason: str


@dataclass(frozen=True, slots=True)
class BalanceMetric:
    rule_id: str
    metric: str
    range_per_mille: int | None
    values: tuple[BalanceValue, ...]
    excluded: tuple[BalanceExclusion, ...]


@dataclass(frozen=True, slots=True)
class EvaluationResult:
    issues: tuple[EvaluationIssue, ...]
    staffing: tuple[StaffingPoint, ...]
    individuals: tuple[IndividualSummary, ...]
    balances: tuple[BalanceMetric, ...]

    @property
    def violations(self) -> tuple[EvaluationIssue, ...]:
        return tuple(item for item in self.issues if item.category != "warning")

    @property
    def warnings(self) -> tuple[EvaluationIssue, ...]:
        return tuple(item for item in self.issues if item.category == "warning")


def _assignment_shift(
    assignment: ProblemAssignment, shifts: dict[str, ProblemShiftType]
) -> ProblemShiftType | None:
    if assignment.is_boundary and assignment.boundary_shift_type is not None:
        return assignment.boundary_shift_type
    return shifts.get(assignment.shift_type_id)


def evaluate(problem: ShiftProblem) -> EvaluationResult:
    """問題データと割当を評価する。DB・UI・ソルバーへの依存を持たない。"""
    issues: list[EvaluationIssue] = []
    days = {item.calendar_date: item for item in problem.days}
    targets = {item.shift_target_id: item for item in problem.targets}
    shift_types = {item.shift_type_id: item for item in problem.shift_types}
    first = date.fromisoformat(problem.target_month + "-01")
    last = date(
        first.year,
        first.month,
        calendar.monthrange(first.year, first.month)[1],
    )
    month_dates = tuple(
        (first + timedelta(days=index)).isoformat() for index in range((last - first).days + 1)
    )
    month_date_set = set(month_dates)
    assignments: dict[tuple[str, str], ProblemAssignment] = {}
    all_assignments: list[ProblemAssignment] = []
    for assignment in problem.assignments:
        assignment_date = date.fromisoformat(assignment.assignment_date)
        if assignment.is_boundary:
            if assignment_date < first and not problem.previous_month_confirmed:
                continue
            if assignment_date > last and not problem.next_month_confirmed:
                continue
        else:
            _validate_assignment(assignment, targets, shift_types, month_date_set, issues)
            if (
                assignment.assignment_date not in month_date_set
                or assignment.shift_target_id not in targets
                or assignment.shift_type_id not in shift_types
            ):
                continue
        key = (assignment.shift_target_id, assignment.assignment_date)
        if key in assignments:
            issues.append(
                _issue(
                    "integrity",
                    None,
                    assignment.shift_target_id,
                    assignment.assignment_date,
                    "件",
                    1,
                    "同じ対象者・日付に複数の割当があります。",
                )
            )
            continue
        assignments[key] = assignment
        all_assignments.append(assignment)

    for target in problem.targets:
        for day_text in month_dates:
            if (
                _is_employed(target, date.fromisoformat(day_text))
                and (
                    target.shift_target_id,
                    day_text,
                )
                not in assignments
            ):
                issues.append(
                    _issue(
                        "integrity",
                        None,
                        target.shift_target_id,
                        day_text,
                        "件",
                        1,
                        "在籍期間内の割当が空欄です。",
                    )
                )
        if target.staff_is_active is False:
            issues.append(
                _issue(
                    "warning",
                    None,
                    target.shift_target_id,
                    None,
                    "件",
                    1,
                    "担当者が無効化されています。",
                )
            )

    request_index: dict[str, list[ProblemRequest]] = defaultdict(list)
    for request in problem.requests:
        request_index[request.shift_target_id].append(request)
    weights = dict(problem.preference_weights)

    _evaluate_requests(
        problem,
        assignments,
        targets,
        shift_types,
        request_index,
        weights,
        month_dates,
        issues,
    )

    work_minutes = _work_minutes_by_target(problem, all_assignments, targets, shift_types)
    month_stats = _month_stats(problem, assignments, targets, shift_types, month_dates)
    _evaluate_monthly_conditions(
        problem,
        month_stats,
        work_minutes,
        targets,
        issues,
    )
    _evaluate_sequence_rules(problem, assignments, targets, shift_types, month_dates, issues)
    staffing = _staffing(problem, assignments, shift_types, targets, days, month_dates)
    _evaluate_staffing_issues(staffing, issues)
    _evaluate_combination_rules(
        problem,
        assignments,
        targets,
        shift_types,
        month_dates,
        issues,
    )
    _evaluate_labor_warnings(
        problem,
        assignments,
        targets,
        shift_types,
        work_minutes,
        month_dates,
        issues,
    )
    _evaluate_context_warnings(problem, month_dates, issues)
    _evaluate_dst_warnings(problem, assignments, targets, shift_types, issues)
    individuals = _individual_summaries(
        problem,
        assignments,
        targets,
        shift_types,
        request_index,
        weights,
        month_dates,
        month_stats,
        work_minutes,
    )
    balances = _balance_metrics(
        problem, targets, month_stats, work_minutes, individuals, month_dates
    )
    return EvaluationResult(
        tuple(sorted(issues, key=_issue_sort_key)),
        staffing,
        individuals,
        balances,
    )


def _validate_assignment(
    assignment: ProblemAssignment,
    targets: dict[str, ProblemTarget],
    shift_types: dict[str, ProblemShiftType],
    month_dates: set[str],
    issues: list[EvaluationIssue],
) -> None:
    target = targets.get(assignment.shift_target_id)
    shift = _assignment_shift(assignment, shift_types)
    if target is None:
        issues.append(
            _issue(
                "integrity",
                None,
                assignment.shift_target_id,
                assignment.assignment_date,
                "件",
                1,
                "割当の対象者が写しにありません。",
            )
        )
        return
    if shift is None:
        issues.append(
            _issue(
                "integrity",
                None,
                assignment.shift_target_id,
                assignment.assignment_date,
                "件",
                1,
                "割当の勤務種類が写しにありません。",
            )
        )
        return
    assignment_date = date.fromisoformat(assignment.assignment_date)
    if assignment.assignment_date not in month_dates:
        issues.append(
            _issue(
                "integrity",
                None,
                assignment.shift_target_id,
                assignment.assignment_date,
                "件",
                1,
                "対象月外の日付に割当があります。",
            )
        )
    if not _is_employed(target, assignment_date):
        issues.append(
            _issue(
                "integrity",
                None,
                assignment.shift_target_id,
                assignment.assignment_date,
                "件",
                1,
                "在籍期間外の日付に割当があります。",
            )
        )
    allowed = {identifier for identifier, _ in target.shift_type_preferences}
    if assignment.shift_type_id not in allowed:
        issues.append(
            _issue(
                "required",
                None,
                assignment.shift_target_id,
                assignment.assignment_date,
                "件",
                1,
                "割当可能な勤務種類以外が割り当てられています。",
            )
        )


def _evaluate_requests(
    problem: ShiftProblem,
    assignments: dict[tuple[str, str], ProblemAssignment],
    targets: dict[str, ProblemTarget],
    shift_types: dict[str, ProblemShiftType],
    requests: dict[str, list[ProblemRequest]],
    weights: dict[str, int],
    month_dates: tuple[str, ...],
    issues: list[EvaluationIssue],
) -> None:
    for target_id, items in requests.items():
        target = targets.get(target_id)
        if target is None:
            continue
        for request in items:
            if request.request_date not in month_dates or not _is_employed(
                target, date.fromisoformat(request.request_date)
            ):
                continue
            assigned = assignments.get((target_id, request.request_date))
            shift = None if assigned is None else _assignment_shift(assigned, shift_types)
            if request.request_type == "fixed_leave":
                if shift is None or shift.shift_type_id != request.shift_type_id:
                    issues.append(
                        _request_issue(
                            request,
                            "required",
                            "固定希望と割当が一致しません。",
                            1,
                            "件",
                        )
                    )
            elif request.request_type == "unavailable":
                _check_unavailable(
                    request,
                    target_id,
                    problem,
                    assignments,
                    shift_types,
                    issues,
                )
            elif request.request_type == "part_available":
                continue
            elif request.request_type in {"day_off", "shift_type_want", "shift_type_avoid"}:
                satisfied = _request_satisfied(request, shift)
                if not satisfied:
                    weight = weights.get(request.priority or "", 1)
                    issues.append(
                        _request_issue(
                            request,
                            "preferred",
                            "努力目標の希望が充足していません。",
                            weight,
                            "重み",
                            objective_term=_preference_objective_term(
                                request.request_type, request.priority
                            ),
                            objective_quantity=1,
                        )
                    )

    for (target_id, assignment_date), assignment in assignments.items():
        if assignment_date not in month_dates:
            continue
        target = targets.get(target_id)
        shift = _assignment_shift(assignment, shift_types)
        if target is None or shift is None or not shift.has_working_hours:
            continue
        if target.monthly_conditions.condition_type != "part":
            continue
        if target.monthly_conditions.part_method == "requested_days_only":
            day_requests = [
                request
                for request in requests.get(target_id, ())
                if request.request_date == assignment_date
                and request.request_type == "part_available"
            ]
            # 希望日のみ方式では、枠がある希望日だけが勤務可能時間となる。
            if not day_requests:
                issues.append(
                    _issue(
                        "required",
                        None,
                        target_id,
                        assignment_date,
                        "件",
                        1,
                        "希望日のみ方式の対象日に勤務可能時間帯がありません。",
                    )
                )
            elif not any(
                _fits_any_availability(
                    assignment,
                    target,
                    shift,
                    request_windows=(request,),
                )
                for request in day_requests
            ):
                issues.append(
                    _issue(
                        "required",
                        None,
                        target_id,
                        assignment_date,
                        "件",
                        1,
                        "割当の拘束時間が希望日の勤務可能時間帯に含まれません。",
                    )
                )
        elif not _fits_any_availability(
            assignment,
            target,
            shift,
            request_windows=(),
        ):
            issues.append(
                _issue(
                    "required",
                    None,
                    target_id,
                    assignment_date,
                    "件",
                    1,
                    "割当の拘束時間が常設の勤務可能時間帯に含まれません。",
                )
            )


def _check_unavailable(
    request: ProblemRequest,
    target_id: str,
    problem: ShiftProblem,
    assignments: dict[tuple[str, str], ProblemAssignment],
    shift_types: dict[str, ProblemShiftType],
    issues: list[EvaluationIssue],
) -> None:
    if request.start_minute is None or request.end_minute is None:
        return
    month_first = date.fromisoformat(problem.target_month + "-01")
    for (assignment_target_id, assignment_date), assignment in assignments.items():
        if assignment_target_id != target_id:
            continue
        shift = _assignment_shift(assignment, shift_types)
        if shift is None or not shift.has_working_hours:
            continue
        start = (date.fromisoformat(assignment_date) - month_first).days * 1440
        start += shift.start_minute or 0
        end = start + ((shift.end_minute or 0) - (shift.start_minute or 0))
        overlap = min(end, request.end_minute) - max(start, request.start_minute)
        if overlap > 0:
            issues.append(
                _request_issue(
                    request,
                    "required",
                    "勤務不可の時間帯と割当の拘束時間が重なっています。",
                    overlap,
                    "分",
                )
            )
            return


def _request_satisfied(request: ProblemRequest, shift: ProblemShiftType | None) -> bool:
    if request.request_type == "day_off":
        return shift is not None and not shift.counts_consecutive_days
    if request.request_type == "shift_type_want":
        return shift is not None and shift.shift_type_id == request.shift_type_id
    if request.request_type == "shift_type_avoid":
        return shift is not None and shift.shift_type_id != request.shift_type_id
    return True


def _fits_any_availability(
    assignment: ProblemAssignment | None,
    target: ProblemTarget,
    shift: ProblemShiftType,
    *,
    request_windows: tuple[ProblemRequest, ...],
) -> bool:
    if assignment is None:
        return True
    if request_windows:
        return any(_shift_fits_request(assignment, shift, item) for item in request_windows)
    weekday = date.fromisoformat(assignment.assignment_date).weekday()
    return _shift_fits(
        shift,
        tuple(item for item in target.availability if item.weekday == weekday),
    )


def _shift_fits(shift: ProblemShiftType, windows: tuple[ProblemAvailability, ...]) -> bool:
    if not shift.has_working_hours or shift.start_minute is None or shift.end_minute is None:
        return True
    start = shift.start_minute
    end = shift.end_minute
    return any(window.start_minute <= start and end <= window.end_minute for window in windows)


def _shift_fits_request(
    assignment: ProblemAssignment, shift: ProblemShiftType, request: ProblemRequest
) -> bool:
    if (
        shift.start_minute is None
        or shift.end_minute is None
        or request.start_minute is None
        or request.end_minute is None
    ):
        return True
    request_date = date.fromisoformat(request.request_date)
    assignment_date = date.fromisoformat(assignment.assignment_date)
    month_start = request_date.replace(day=1)
    day_offset = (assignment_date - month_start).days
    shift_start = day_offset * 1440 + shift.start_minute
    shift_end = day_offset * 1440 + shift.end_minute
    return request.start_minute <= shift_start and shift_end <= request.end_minute


def _month_stats(
    problem: ShiftProblem,
    assignments: dict[tuple[str, str], ProblemAssignment],
    targets: dict[str, ProblemTarget],
    shifts: dict[str, ProblemShiftType],
    month_dates: tuple[str, ...],
) -> dict[str, tuple[int, int, int, int]]:
    """対象者ごとの就業日・公休・公出・公休数計上日を返す。"""
    stats: dict[str, list[int]] = {target_id: [0, 0, 0, 0] for target_id in targets}
    for (target_id, day), assignment in assignments.items():
        if day not in month_dates or target_id not in stats:
            continue
        target = targets[target_id]
        if not _is_employed(target, date.fromisoformat(day)):
            continue
        shift = _assignment_shift(assignment, shifts)
        if shift is None:
            continue
        row = stats[target_id]
        row[0] += shift.conversion_units
        if shift.counts_as_day_off and not shift.counts_as_public_work:
            row[1] += 1
        if shift.counts_as_public_work:
            row[2] += 1
        if shift.counts_as_day_off or shift.counts_as_public_work:
            row[3] += 1
    return {key: (value[0], value[1], value[2], value[3]) for key, value in stats.items()}


def _work_minutes_by_target(
    problem: ShiftProblem,
    assignments: list[ProblemAssignment],
    targets: dict[str, ProblemTarget],
    shifts: dict[str, ProblemShiftType],
) -> dict[str, int]:
    totals = {target_id: 0 for target_id in targets}
    first = date.fromisoformat(problem.target_month + "-01")
    month_end = date(
        first.year,
        first.month,
        calendar.monthrange(first.year, first.month)[1],
    )
    for assignment in assignments:
        shift = _assignment_shift(assignment, shifts)
        target = targets.get(assignment.shift_target_id)
        if shift is None or target is None:
            continue
        start_date = date.fromisoformat(assignment.assignment_date)
        if problem.accounting_method == "start_day":
            if first <= start_date <= month_end and _is_employed(target, start_date):
                totals[assignment.shift_target_id] += (
                    shift.credited_start_minutes + shift.credited_next_day_minutes
                )
        else:
            if first <= start_date <= month_end and _is_employed(target, start_date):
                totals[assignment.shift_target_id] += shift.credited_start_minutes
            next_date = start_date + timedelta(days=1)
            if first <= next_date <= month_end and _is_employed(target, next_date):
                totals[assignment.shift_target_id] += shift.credited_next_day_minutes
    return totals


def _evaluate_monthly_conditions(
    problem: ShiftProblem,
    stats: dict[str, tuple[int, int, int, int]],
    work_minutes: dict[str, int],
    targets: dict[str, ProblemTarget],
    issues: list[EvaluationIssue],
) -> None:
    for target_id, target in targets.items():
        days_worked, _days_off, public_days, off_or_public = stats[target_id]
        conditions = target.monthly_conditions
        strength = conditions.condition_strength
        if conditions.fixed_days_off_enabled and conditions.fixed_days_off is not None:
            actual = off_or_public
            if actual != conditions.fixed_days_off:
                _condition_issue(
                    issues,
                    "required",
                    target_id,
                    problem.target_month + "-01",
                    abs(actual - conditions.fixed_days_off),
                    "日",
                    "公休と公出の合計が所定公休数と一致しません。",
                )
        if conditions.regular_hours_range_enabled:
            minimum = conditions.regular_hours_min_minutes
            maximum = conditions.regular_hours_max_minutes
            if minimum is not None and work_minutes[target_id] < minimum:
                _condition_issue(
                    issues,
                    strength,
                    target_id,
                    problem.target_month + "-01",
                    minimum - work_minutes[target_id],
                    "分",
                    "月間就業時間が下限を下回っています。",
                )
            if maximum is not None and work_minutes[target_id] > maximum:
                _condition_issue(
                    issues,
                    strength,
                    target_id,
                    problem.target_month + "-01",
                    work_minutes[target_id] - maximum,
                    "分",
                    "月間就業時間が上限を超えています。",
                )
        if conditions.regular_days_range_enabled:
            factor = 2 // problem.conversion_unit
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
            if minimum is not None and days_worked < minimum:
                _condition_issue(
                    issues,
                    strength,
                    target_id,
                    problem.target_month + "-01",
                    minimum - days_worked,
                    "換算単位",
                    "月間就業日数が下限を下回っています。",
                )
            if maximum is not None and days_worked > maximum:
                _condition_issue(
                    issues,
                    strength,
                    target_id,
                    problem.target_month + "-01",
                    days_worked - maximum,
                    "換算単位",
                    "月間就業日数が上限を超えています。",
                )
        if (
            conditions.regular_hours_target_enabled
            and conditions.regular_hours_target_minutes is not None
            and conditions.regular_hours_tolerance_minutes is not None
        ):
            target_minutes = conditions.regular_hours_target_minutes
            tolerance = conditions.regular_hours_tolerance_minutes
            lower = max(0, target_minutes - tolerance)
            upper = target_minutes + tolerance
            actual = work_minutes[target_id]
            if actual < lower:
                _condition_issue(
                    issues,
                    "preferred",
                    target_id,
                    problem.target_month + "-01",
                    lower - actual,
                    "分",
                    "就業時間の目標を許容幅の下限より下回っています。",
                )
            elif actual > upper:
                _condition_issue(
                    issues,
                    "preferred",
                    target_id,
                    problem.target_month + "-01",
                    actual - upper,
                    "分",
                    "就業時間の目標を許容幅の上限より上回っています。",
                )
        if conditions.monthly_public_work_limit is not None and (
            public_days > conditions.monthly_public_work_limit
        ):
            issues.append(
                _issue(
                    "required",
                    None,
                    target_id,
                    problem.target_month + "-01",
                    "日",
                    public_days - conditions.monthly_public_work_limit,
                    "月間公出上限を超えています。",
                )
            )
        if conditions.condition_type == "part":
            if (
                conditions.part_monthly_hours_limit_minutes is not None
                and work_minutes[target_id] > conditions.part_monthly_hours_limit_minutes
            ):
                issues.append(
                    _issue(
                        "required",
                        None,
                        target_id,
                        problem.target_month + "-01",
                        "分",
                        work_minutes[target_id] - conditions.part_monthly_hours_limit_minutes,
                        "パートの月間就業時間上限を超えています。",
                    )
                )
            if conditions.part_weekly_hours_limit_minutes is not None:
                weekly = _weekly_minutes(
                    problem,
                    target_id,
                )
                for week_start, total in weekly.items():
                    if total > conditions.part_weekly_hours_limit_minutes:
                        issues.append(
                            _issue(
                                "required",
                                None,
                                target_id,
                                week_start.isoformat(),
                                "分",
                                total - conditions.part_weekly_hours_limit_minutes,
                                "パートの週上限時間を超えています。",
                            )
                        )


def _evaluate_sequence_rules(
    problem: ShiftProblem,
    assignments: dict[tuple[str, str], ProblemAssignment],
    targets: dict[str, ProblemTarget],
    shifts: dict[str, ProblemShiftType],
    month_dates: tuple[str, ...],
    issues: list[EvaluationIssue],
) -> None:
    active_rules = tuple(item for item in problem.constraint_rules if item.is_active)
    first = date.fromisoformat(month_dates[0])
    last = date.fromisoformat(month_dates[-1])
    for rule in active_rules:
        if rule.rule_type not in {
            "max_consecutive_days",
            "sequence",
            "sequence_forbidden",
            "max_consecutive_shift_type",
        }:
            continue
        for target in problem.targets:
            if not _rule_applies(rule, target):
                continue
            if rule.rule_type in {"sequence", "sequence_forbidden"}:
                _evaluate_pattern_rule(rule, target, assignments, shifts, first, last, issues)
            else:
                _evaluate_run_rule(rule, target, assignments, shifts, first, last, issues)
    for rule in active_rules:
        if rule.rule_type == "qualification":
            _evaluate_qualification_rule(rule, assignments, targets, shifts, issues, month_dates)
        elif rule.rule_type == "preference":
            _evaluate_preference_rule(
                rule, assignments, targets, problem.requests, issues, month_dates
            )


def _evaluate_preference_rule(
    rule: ConstraintRule,
    assignments: dict[tuple[str, str], ProblemAssignment],
    targets: dict[str, ProblemTarget],
    requests: tuple[ProblemRequest, ...],
    issues: list[EvaluationIssue],
    month_dates: tuple[str, ...],
) -> None:
    requested_type_days = {
        (request.shift_target_id, request.request_date)
        for request in requests
        if request.request_type in {"shift_type_want", "shift_type_avoid"}
    }
    for (target_id, day), assignment in assignments.items():
        target = targets.get(target_id)
        if (
            day in month_dates
            and target is not None
            and _is_employed(target, date.fromisoformat(day))
            and _rule_applies(rule, target)
            and dict(target.shift_type_preferences).get(assignment.shift_type_id) == "avoid"
            and (target_id, day) not in requested_type_days
        ):
            issues.append(
                _issue(
                    "preferred",
                    rule.constraint_rule_id,
                    target_id,
                    day,
                    "件",
                    1,
                    "個人の選好で避けたい勤務種類が割り当てられています。",
                    rule.priority,
                    objective_term="shift_avoidance",
                )
            )


def _evaluate_pattern_rule(
    rule: ConstraintRule,
    target: ProblemTarget,
    assignments: dict[tuple[str, str], ProblemAssignment],
    shifts: dict[str, ProblemShiftType],
    first: date,
    last: date,
    issues: list[EvaluationIssue],
) -> None:
    pattern = tuple(set(step) for step in sequence_pattern_steps(rule))
    if len(pattern) < 2:
        return
    timeline_days = (last - first).days + 1
    for day_offset in range(-len(pattern) + 1, timeline_days):
        window = tuple(
            first + timedelta(days=day_offset + pattern_offset)
            for pattern_offset in range(len(pattern))
        )
        if window[-1] < first or window[0] > last:
            continue
        window_assignments = tuple(
            assignments.get((target.shift_target_id, day.isoformat())) for day in window
        )
        if any(assignment is None for assignment in window_assignments) or any(
            not _is_employed(target, day) for day in window
        ):
            continue
        assigned_ids = tuple(
            assignment.shift_type_id for assignment in window_assignments if assignment is not None
        )
        matches = tuple(
            identifier in step_ids
            for identifier, step_ids in zip(assigned_ids, pattern, strict=True)
        )
        if not matches[0]:
            continue
        forbidden = rule.rule_type == "sequence_forbidden"
        failed = all(matches) if forbidden else not all(matches[1:])
        if failed:
            issues.append(
                _issue(
                    _rule_category(rule),
                    rule.constraint_rule_id,
                    target.shift_target_id,
                    window[-1].isoformat(),
                    "組",
                    1,
                    "禁止された勤務パターンの並びです。"
                    if forbidden
                    else "必須の勤務パターンの続きが満たされていません。",
                    rule.priority,
                    objective_term="soft_rule_violation" if rule.strength != "required" else None,
                )
            )


def _evaluate_run_rule(
    rule: ConstraintRule,
    target: ProblemTarget,
    assignments: dict[tuple[str, str], ProblemAssignment],
    shifts: dict[str, ProblemShiftType],
    first: date,
    last: date,
    issues: list[EvaluationIssue],
) -> None:
    type_refs = {
        identifier
        for role, identifier in rule.shift_type_refs
        if role in {"shift_type", "previous", "following"}
    }
    dates = _known_timeline_dates(assignments, target.shift_target_id, first, last)
    runs: list[tuple[date, list[date]]] = []
    run: list[date] = []
    previous_day: date | None = None
    for day in dates:
        assignment = assignments.get((target.shift_target_id, day.isoformat()))
        shift = None if assignment is None else _assignment_shift(assignment, shifts)
        if rule.rule_type == "max_consecutive_shift_type":
            counting = (
                _is_employed(target, day) and shift is not None and shift.shift_type_id in type_refs
            )
        else:
            counting = (
                _is_employed(target, day) and shift is not None and shift.counts_consecutive_days
            )
        if counting and (previous_day is None or day == previous_day + timedelta(days=1)):
            run.append(day)
        else:
            if run:
                runs.append((run[0], run))
            run = [day] if counting else []
        previous_day = day
    if run:
        runs.append((run[0], run))

    maximum = rule.argument_integer
    if maximum is None:
        return
    for _start, run_days in runs:
        if len(run_days) <= maximum:
            continue
        violating_windows = [
            run_days[index : index + maximum + 1]
            for index in range(len(run_days) - maximum)
            if any(first <= day <= last for day in run_days[index : index + maximum + 1])
        ]
        if not violating_windows:
            continue
        reported_day = min(max(violating_windows[0][maximum], first), last)
        issues.append(
            _issue(
                _rule_category(rule),
                rule.constraint_rule_id,
                target.shift_target_id,
                reported_day.isoformat(),
                "日",
                len(violating_windows),
                "最大連勤日数を超えています。"
                if rule.rule_type == "max_consecutive_days"
                else "同一勤務種類の最大連続数を超えています。",
                rule.priority,
                objective_term="soft_rule_violation" if rule.strength != "required" else None,
            )
        )


def _evaluate_qualification_rule(
    rule: ConstraintRule,
    assignments: dict[tuple[str, str], ProblemAssignment],
    targets: dict[str, ProblemTarget],
    shifts: dict[str, ProblemShiftType],
    issues: list[EvaluationIssue],
    month_dates: tuple[str, ...],
) -> None:
    shift_ids = {identifier for role, identifier in rule.shift_type_refs if role == "shift_type"}
    required_attributes = {
        identifier for role, identifier in rule.attribute_refs if role == "attribute"
    }
    for (target_id, day), assignment in assignments.items():
        if day not in month_dates or assignment.shift_type_id not in shift_ids:
            continue
        target = targets.get(target_id)
        if (
            target is None
            or not _is_employed(target, date.fromisoformat(day))
            or not _rule_applies(rule, target)
        ):
            continue
        if not required_attributes <= target.attribute_ids:
            issues.append(
                _issue(
                    _rule_category(rule),
                    rule.constraint_rule_id,
                    target_id,
                    day,
                    "件",
                    1,
                    "勤務種類に必要な資格・属性を保有していません。",
                    rule.priority,
                )
            )


def _staffing(
    problem: ShiftProblem,
    assignments: dict[tuple[str, str], ProblemAssignment],
    shifts: dict[str, ProblemShiftType],
    targets: dict[str, ProblemTarget],
    days: dict[str, ProblemDay],
    month_dates: tuple[str, ...],
) -> tuple[StaffingPoint, ...]:
    target_attributes = {identifier: target.attribute_ids for identifier, target in targets.items()}
    known_attributes = {
        item.attribute_id for day in problem.days for item in day.attribute_requirements
    }
    output: list[StaffingPoint] = []
    for day_text in month_dates:
        day = days[day_text]
        current_date = date.fromisoformat(day_text)
        relevant: list[tuple[ProblemAssignment, ProblemShiftType, int]] = []
        for (target_id, assigned_day), assignment in assignments.items():
            shift = _assignment_shift(assignment, shifts)
            target = targets.get(target_id)
            if (
                shift is None
                or target is None
                or not _is_employed(target, current_date)
                or not shift.counts_for_staffing
            ):
                continue
            offset = (current_date - date.fromisoformat(assigned_day)).days
            if offset in {0, 1}:
                relevant.append((assignment, shift, offset))
        day_support = tuple(item for item in problem.support_slots if item.slot_date == day_text)
        attributes = sorted(
            {item.attribute_id for item in day.attribute_requirements}
            | {
                identifier
                for slot in day_support
                for identifier in slot.attribute_ids
                if identifier in known_attributes
            }
        )
        for interval in range(48):
            starts = interval * 30
            ends = starts + 30
            assigned = 0
            assigned_by_attribute = {identifier: 0 for identifier in attributes}
            counted_targets: set[str] = set()
            for assignment, shift, offset in relevant:
                day_index = 0 if offset == 0 else 1
                if (
                    shift.staffing_intervals[day_index][interval]
                    and assignment.shift_target_id not in counted_targets
                ):
                    counted_targets.add(assignment.shift_target_id)
                    assigned += 1
                    for attribute_id in target_attributes.get(assignment.shift_target_id, ()):
                        if attribute_id in assigned_by_attribute:
                            assigned_by_attribute[attribute_id] += 1

            covering = tuple(
                slot
                for slot in day_support
                if slot.start_minute <= starts and slot.end_minute >= ends
            )
            confirmed = sum(item.staff_count for item in covering if item.status == "confirmed")
            unconfirmed = sum(item.staff_count for item in covering if item.status == "unconfirmed")
            cancelled = sum(item.staff_count for item in covering if item.status == "cancelled")
            output.append(
                _staffing_point(
                    day_text,
                    interval,
                    None,
                    day.minimum_staff[interval],
                    day.maximum_staff[interval],
                    confirmed,
                    unconfirmed,
                    assigned,
                    cancelled,
                )
            )
            required_by_attribute = {
                item.attribute_id: item.minimum_staff
                for item in day.attribute_requirements
                if item.interval_index == interval
            }
            for attribute_id in attributes:
                attr_confirmed = sum(
                    item.staff_count
                    for item in covering
                    if item.status == "confirmed" and attribute_id in item.attribute_ids
                )
                attr_unconfirmed = sum(
                    item.staff_count
                    for item in covering
                    if item.status == "unconfirmed" and attribute_id in item.attribute_ids
                )
                attr_cancelled = sum(
                    item.staff_count
                    for item in covering
                    if item.status == "cancelled" and attribute_id in item.attribute_ids
                )
                output.append(
                    _staffing_point(
                        day_text,
                        interval,
                        attribute_id,
                        required_by_attribute.get(attribute_id, 0),
                        None,
                        attr_confirmed,
                        attr_unconfirmed,
                        assigned_by_attribute[attribute_id],
                        attr_cancelled,
                    )
                )
    return tuple(output)


def _staffing_point(
    day: str,
    interval: int,
    attribute_id: str | None,
    minimum: int,
    maximum: int | None,
    confirmed: int,
    unconfirmed: int,
    assigned: int,
    cancelled: int,
) -> StaffingPoint:
    own_required = max(0, minimum - confirmed - unconfirmed)
    shortage = max(0, minimum - assigned - confirmed - unconfirmed)
    excess = 0 if maximum is None else max(0, assigned + confirmed + unconfirmed - maximum)
    without_unconfirmed = max(0, minimum - assigned - confirmed)
    source: str | None = None
    if without_unconfirmed > 0 and unconfirmed:
        source = "unconfirmed_support"
    elif shortage and cancelled:
        source = "cancelled_support"
    elif shortage:
        source = "shortage"
    return StaffingPoint(
        day,
        interval,
        attribute_id,
        minimum,
        maximum,
        confirmed,
        unconfirmed,
        own_required,
        assigned,
        shortage,
        excess,
        cancelled,
        source,
    )


def _evaluate_staffing_issues(
    staffing: tuple[StaffingPoint, ...], issues: list[EvaluationIssue]
) -> None:
    for item in staffing:
        if item.shortage:
            label = "属性別必要人員" if item.attribute_id else "必要人員"
            source = {
                "unconfirmed_support": " (未確定応援を含めても不足)",
                "cancelled_support": " (中止された応援枠があります)",
            }.get(item.shortage_source or "", "")
            issues.append(
                _issue(
                    "preferred",
                    None,
                    None,
                    item.date,
                    "人",
                    item.shortage,
                    f"{label}が不足しています{source}。",
                    interval_start=item.interval_index * 30,
                    interval_end=(item.interval_index + 1) * 30,
                )
            )
        if item.excess:
            label = "属性別上限" if item.attribute_id else "必要人員の上限"
            issues.append(
                _issue(
                    "preferred",
                    None,
                    None,
                    item.date,
                    "人",
                    item.excess,
                    f"{label}を超過しています。",
                    interval_start=item.interval_index * 30,
                    interval_end=(item.interval_index + 1) * 30,
                )
            )


def _evaluate_combination_rules(
    problem: ShiftProblem,
    assignments: dict[tuple[str, str], ProblemAssignment],
    targets: dict[str, ProblemTarget],
    shifts: dict[str, ProblemShiftType],
    month_dates: tuple[str, ...],
    issues: list[EvaluationIssue],
) -> None:
    for rule in problem.constraint_rules:
        if not rule.is_active or rule.rule_type not in {
            "combination_exclude",
            "combination_include",
        }:
            continue
        for day in month_dates:
            bad_intervals: list[tuple[int, int]] = []
            for index in range(48):
                active: list[ProblemTarget] = []
                for target in problem.targets:
                    if _is_employed(target, date.fromisoformat(day)) and (
                        _target_staffing_interval_present(
                            target.shift_target_id,
                            day,
                            index,
                            assignments,
                            shifts,
                        )
                    ):
                        active.append(target)
                if rule.rule_type == "combination_exclude":
                    member_ids = {
                        identifier for role, identifier in rule.attribute_refs if role == "member"
                    }
                    members = [
                        target
                        for target in active
                        if _rule_applies(rule, target) and target.attribute_ids & member_ids
                    ]
                    if rule.argument_integer is not None and len(members) > rule.argument_integer:
                        bad_intervals.append((index, len(members) - rule.argument_integer))
                else:
                    source_ids = {
                        identifier for role, identifier in rule.attribute_refs if role == "source"
                    }
                    required_ids = {
                        identifier for role, identifier in rule.attribute_refs if role == "required"
                    }
                    source_present = any(
                        _rule_applies(rule, target) and target.attribute_ids & source_ids
                        for target in active
                    )
                    required_present = any(
                        target.attribute_ids & required_ids
                        for target in problem.targets
                        if _is_employed(target, date.fromisoformat(day))
                        and _target_staffing_interval_present(
                            target.shift_target_id,
                            day,
                            index,
                            assignments,
                            shifts,
                        )
                    )
                    if source_present and not required_present:
                        bad_intervals.append((index, 1))
            _append_interval_runs(rule, day, bad_intervals, issues)


def _append_interval_runs(
    rule: ConstraintRule,
    day: str,
    bad_intervals: list[tuple[int, int]],
    issues: list[EvaluationIssue],
) -> None:
    if not bad_intervals:
        return
    start, prior, quantity = bad_intervals[0][0], bad_intervals[0][0], bad_intervals[0][1]
    objective_quantity = bad_intervals[0][1]
    for interval, count in bad_intervals[1:]:
        if interval == prior + 1:
            prior = interval
            quantity = max(quantity, count)
            objective_quantity += count
            continue
        _append_interval_issue(rule, day, start, prior, quantity, objective_quantity, issues)
        start = prior = interval
        quantity = count
        objective_quantity = count
    _append_interval_issue(rule, day, start, prior, quantity, objective_quantity, issues)


def _append_interval_issue(
    rule: ConstraintRule,
    day: str,
    start: int,
    end: int,
    quantity: int,
    objective_quantity: int,
    issues: list[EvaluationIssue],
) -> None:
    issues.append(
        _issue(
            _rule_category(rule),
            rule.constraint_rule_id,
            None,
            day,
            "人" if rule.rule_type == "combination_exclude" else "区間",
            quantity,
            "同席禁止の最大人数を超えています。"
            if rule.rule_type == "combination_exclude"
            else "同席必須の属性が同じ時間帯にいません。",
            rule.priority,
            interval_start=start * 30,
            interval_end=(end + 1) * 30,
            objective_term="soft_rule_violation" if rule.strength != "required" else None,
            objective_quantity=objective_quantity,
        )
    )


def _evaluate_labor_warnings(
    problem: ShiftProblem,
    assignments: dict[tuple[str, str], ProblemAssignment],
    targets: dict[str, ProblemTarget],
    shifts: dict[str, ProblemShiftType],
    work_minutes: dict[str, int],
    month_dates: tuple[str, ...],
    issues: list[EvaluationIssue],
) -> None:
    rules = {item.rule_type: item for item in problem.labor_law_warning_rules}
    month_day_count = len(month_dates)
    variable = rules.get("variable_working_hours_total")
    if variable is not None and variable.is_active and variable.threshold_minutes is not None:
        for target_id, total in work_minutes.items():
            if total * 7 > variable.threshold_minutes * month_day_count:
                excess = total - (variable.threshold_minutes * month_day_count // 7)
                issues.append(
                    _issue(
                        "warning",
                        None,
                        target_id,
                        problem.target_month + "-01",
                        "分",
                        excess,
                        "変形労働時間制の月間総枠の基準を超えています。",
                    )
                )

    holiday_rule = rules.get("weekly_legal_holiday")
    if holiday_rule is not None and holiday_rule.is_active:
        windows = _holiday_windows(problem, month_dates)
        required = 1 if problem.legal_holiday_mode == "weekly_one" else 4
        period_name = "週" if required == 1 else "4週"
        for target in problem.targets:
            for window in windows:
                if not _window_is_known(problem, window):
                    continue
                if any(not _is_employed(target, day) for day in window):
                    continue
                legal_days = sum(
                    1
                    for day in window
                    if (assignment := assignments.get((target.shift_target_id, day.isoformat())))
                    is not None
                    and (shift := _assignment_shift(assignment, shifts)) is not None
                    and shift.counts_as_legal_holiday
                )
                if legal_days < required:
                    issues.append(
                        _issue(
                            "warning",
                            None,
                            target.shift_target_id,
                            window[0].isoformat(),
                            "日",
                            required - legal_days,
                            f"{period_name}の法定休日が不足しています。",
                        )
                    )

    part_rule = rules.get("part_weekly_hours")
    if part_rule is not None and part_rule.is_active and part_rule.threshold_minutes is not None:
        for target in problem.targets:
            if target.monthly_conditions.condition_type != "part":
                continue
            for week_start, total in _weekly_minutes(problem, target.shift_target_id).items():
                if total > part_rule.threshold_minutes:
                    issues.append(
                        _issue(
                            "warning",
                            None,
                            target.shift_target_id,
                            week_start.isoformat(),
                            "分",
                            total - part_rule.threshold_minutes,
                            "パートの週労働時間の警告基準を超えています。",
                        )
                    )


def _holiday_windows(
    problem: ShiftProblem, month_dates: tuple[str, ...]
) -> tuple[tuple[date, ...], ...]:
    first = date.fromisoformat(month_dates[0])
    last = date.fromisoformat(month_dates[-1])
    if problem.legal_holiday_mode == "weekly_one":
        start = _week_start(first, problem.week_start_day)
        output: list[tuple[date, ...]] = []
        while start <= last:
            output.append(tuple(start + timedelta(days=index) for index in range(7)))
            start += timedelta(days=7)
        return tuple(output)

    if problem.four_week_start_date is None:
        return ()
    anchor = date.fromisoformat(problem.four_week_start_date)
    offset = (first - anchor).days // 28
    start = anchor + timedelta(days=offset * 28)
    while start + timedelta(days=27) < first:
        start += timedelta(days=28)
    output = []
    while start <= last:
        output.append(tuple(start + timedelta(days=index) for index in range(28)))
        start += timedelta(days=28)
    return tuple(output)


def _window_is_known(problem: ShiftProblem, window: tuple[date, ...]) -> bool:
    first = date.fromisoformat(problem.target_month + "-01")
    last = date(first.year, first.month, calendar.monthrange(first.year, first.month)[1])
    return not (
        window[0] < first
        and not problem.previous_month_confirmed
        or window[-1] > last
        and not problem.next_month_confirmed
    )


def _weekly_minutes(
    problem: ShiftProblem,
    target_id: str,
) -> dict[date, int]:
    first = date.fromisoformat(problem.target_month + "-01")
    last = date(first.year, first.month, calendar.monthrange(first.year, first.month)[1])
    start = _week_start(first, problem.week_start_day)
    totals: dict[date, int] = {}
    shifts = {item.shift_type_id: item for item in problem.shift_types}
    target = next((item for item in problem.targets if item.shift_target_id == target_id), None)
    if target is None:
        return totals
    minutes_by_date: dict[date, int] = defaultdict(int)
    for assignment in problem.assignments:
        if assignment.shift_target_id != target_id:
            continue
        assignment_date = date.fromisoformat(assignment.assignment_date)
        if (
            assignment.is_boundary
            and assignment_date < first
            and not problem.previous_month_confirmed
        ):
            continue
        if assignment.is_boundary and assignment_date > last and not problem.next_month_confirmed:
            continue
        shift = _assignment_shift(assignment, shifts)
        if shift is None:
            continue
        if problem.accounting_method == "start_day":
            minutes_by_date[assignment_date] += (
                shift.credited_start_minutes + shift.credited_next_day_minutes
            )
        else:
            minutes_by_date[assignment_date] += shift.credited_start_minutes
            minutes_by_date[assignment_date + timedelta(days=1)] += shift.credited_next_day_minutes
    while start <= last:
        total = 0
        for offset in range(7):
            day = start + timedelta(days=offset)
            if (
                day < first
                and not problem.previous_month_confirmed
                and minutes_by_date.get(day, 0) == 0
            ):
                continue
            if day > last and not problem.next_month_confirmed and minutes_by_date.get(day, 0) == 0:
                continue
            if not _is_employed(target, day):
                continue
            total += minutes_by_date.get(day, 0)
        totals[start] = total
        start += timedelta(days=7)
    return totals


def _evaluate_context_warnings(
    problem: ShiftProblem,
    month_dates: tuple[str, ...],
    issues: list[EvaluationIssue],
) -> None:
    if not problem.previous_month_confirmed:
        issues.append(
            _issue(
                "warning",
                None,
                None,
                month_dates[0],
                "件",
                1,
                "前月の確定シフトがないため、月境界の連続条件を完全に評価できません。",
            )
        )
        issues.append(
            _issue(
                "warning",
                None,
                None,
                month_dates[0],
                "件",
                1,
                "前月末日からの勤務の翌日分は算入されていません。",
            )
        )
    for slot in problem.support_slots:
        if slot.status == "unconfirmed" and slot.slot_date in month_dates:
            issues.append(
                _issue(
                    "warning",
                    None,
                    None,
                    slot.slot_date,
                    "人",
                    slot.staff_count,
                    "未確定の受入応援を必要人員に算入しています。",
                )
            )


def _evaluate_dst_warnings(
    problem: ShiftProblem,
    assignments: dict[tuple[str, str], ProblemAssignment],
    targets: dict[str, ProblemTarget],
    shifts: dict[str, ProblemShiftType],
    issues: list[EvaluationIssue],
) -> None:
    zone = ZoneInfo(problem.timezone_name)
    month_first = date.fromisoformat(problem.target_month + "-01")
    month_last = date(
        month_first.year,
        month_first.month,
        calendar.monthrange(month_first.year, month_first.month)[1],
    )
    for assignment in assignments.values():
        target = targets.get(assignment.shift_target_id)
        shift = _assignment_shift(assignment, shifts)
        start_date = date.fromisoformat(assignment.assignment_date)
        if (
            target is None
            or shift is None
            or not shift.has_working_hours
            or shift.start_minute is None
            or shift.end_minute is None
            or start_date > month_last
            or start_date + timedelta(days=1) < month_first
        ):
            continue
        start_wall = datetime.combine(
            start_date + timedelta(days=shift.start_minute // 1440),
            time(shift.start_minute % 1440 // 60, shift.start_minute % 60),
        )
        end_absolute = shift.start_minute + (shift.end_minute - shift.start_minute)
        end_wall = datetime.combine(
            start_date + timedelta(days=end_absolute // 1440),
            time(end_absolute % 1440 // 60, end_absolute % 60),
        )
        invalid = _wall_time_problem(start_wall, zone) or _wall_time_problem(end_wall, zone)
        start_aware = start_wall.replace(tzinfo=zone, fold=0)
        end_aware = end_wall.replace(tzinfo=zone, fold=1)
        changed = _offset_changes(start_aware, end_aware)
        if invalid or changed:
            reason = "存在しない / 重複する時刻" if invalid else "UTC オフセットの変化"
            issues.append(
                _issue(
                    "warning",
                    None,
                    assignment.shift_target_id,
                    assignment.assignment_date,
                    "件",
                    1,
                    f"勤務時間帯にサマータイムの影響 ({reason}) があります。",
                )
            )


def _wall_time_problem(value: datetime, zone: ZoneInfo) -> bool:
    candidates = tuple(value.replace(tzinfo=zone, fold=fold) for fold in (0, 1))
    round_trips = tuple(
        item.astimezone(UTC).astimezone(zone).replace(tzinfo=None) for item in candidates
    )
    if any(item != value for item in round_trips):
        return True
    return candidates[0].utcoffset() != candidates[1].utcoffset()


def _offset_changes(start: datetime, end: datetime) -> bool:
    start_utc = start.astimezone(UTC)
    end_utc = end.astimezone(UTC)
    if end_utc <= start_utc:
        return False
    zone = start.tzinfo
    if not isinstance(zone, ZoneInfo):
        return False
    prior_offset = start_utc.astimezone(zone).utcoffset()
    cursor = start_utc
    while cursor < end_utc:
        cursor = min(cursor + timedelta(minutes=15), end_utc)
        offset = cursor.astimezone(zone).utcoffset()
        if offset != prior_offset:
            return True
        prior_offset = offset
    return False


def _individual_summaries(
    problem: ShiftProblem,
    assignments: dict[tuple[str, str], ProblemAssignment],
    targets: dict[str, ProblemTarget],
    shifts: dict[str, ProblemShiftType],
    requests: dict[str, list[ProblemRequest]],
    weights: dict[str, int],
    month_dates: tuple[str, ...],
    stats: dict[str, tuple[int, int, int, int]],
    work_minutes: dict[str, int],
) -> tuple[IndividualSummary, ...]:
    output: list[IndividualSummary] = []
    for target_id, target in targets.items():
        fulfilled = total = preferred_count = avoided_count = 0
        paid_leave_half_units = 0
        for day in month_dates:
            if not _is_employed(target, date.fromisoformat(day)):
                continue
            assignment = assignments.get((target_id, day))
            shift = None if assignment is None else _assignment_shift(assignment, shifts)
            if shift is not None:
                paid_leave_half_units += shift.paid_leave_half_units
        day_requests = requests.get(target_id, ())
        for request in day_requests:
            if (
                request.request_type
                not in {
                    "day_off",
                    "shift_type_want",
                    "shift_type_avoid",
                }
                or request.request_date not in month_dates
                or not _is_employed(target, date.fromisoformat(request.request_date))
            ):
                continue
            weight = weights.get(request.priority or "", 1)
            total += weight
            assigned = assignments.get((target_id, request.request_date))
            shift = None if assigned is None else _assignment_shift(assigned, shifts)
            if _request_satisfied(request, shift):
                fulfilled += weight
        requested_type_days = {
            (item.request_date, item.request_type)
            for item in day_requests
            if item.request_type in {"shift_type_want", "shift_type_avoid"}
            and item.request_date in month_dates
        }
        specific_request_days = {day for day, _kind in requested_type_days}
        for day in month_dates:
            if day in specific_request_days or not _is_employed(target, date.fromisoformat(day)):
                continue
            assignment = assignments.get((target_id, day))
            if assignment is None:
                continue
            pref = dict(target.shift_type_preferences).get(assignment.shift_type_id)
            if pref == "preferred":
                preferred_count += 1
            elif pref == "avoid":
                avoided_count += 1
        output.append(
            IndividualSummary(
                target_id,
                work_minutes[target_id],
                stats[target_id][0],
                stats[target_id][1],
                stats[target_id][2],
                fulfilled,
                total,
                None if total == 0 else fulfilled * 1000 // total,
                preferred_count,
                avoided_count,
                paid_leave_half_units,
            )
        )
    return tuple(output)


def _balance_metrics(
    problem: ShiftProblem,
    targets: dict[str, ProblemTarget],
    stats: dict[str, tuple[int, int, int, int]],
    work_minutes: dict[str, int],
    individuals: tuple[IndividualSummary, ...],
    month_dates: tuple[str, ...],
) -> tuple[BalanceMetric, ...]:
    summary_by_id = {item.target_id: item for item in individuals}
    output: list[BalanceMetric] = []
    first = date.fromisoformat(month_dates[0])
    last = date.fromisoformat(month_dates[-1])
    for rule in problem.constraint_rules:
        if not rule.is_active or rule.rule_type not in {
            "work_hours_balance",
            "preference_fulfillment_balance",
        }:
            continue
        values: list[BalanceValue] = []
        excluded: list[BalanceExclusion] = []
        for target in targets.values():
            if not _rule_applies(rule, target):
                continue
            if target.monthly_conditions.condition_type != "regular":
                excluded.append(BalanceExclusion(target.shift_target_id, "正社員型の対象外"))
                continue
            if (
                target.employment_start_date is not None
                and date.fromisoformat(target.employment_start_date) > first
            ) or (
                target.employment_end_date is not None
                and date.fromisoformat(target.employment_end_date) < last
            ):
                excluded.append(BalanceExclusion(target.shift_target_id, "対象月の一部のみ在籍"))
                continue
            if rule.rule_type == "work_hours_balance":
                denominator = _work_hours_goal(target)
                if denominator is None:
                    excluded.append(
                        BalanceExclusion(target.shift_target_id, "就業時間の目標値がありません")
                    )
                    continue
                if denominator == 0:
                    excluded.append(
                        BalanceExclusion(target.shift_target_id, "就業時間の目標値が 0 分です")
                    )
                    continue
                actual = work_minutes[target.shift_target_id]
                values.append(
                    BalanceValue(
                        target.shift_target_id,
                        actual,
                        denominator,
                        actual * 1000 // denominator,
                    )
                )
            else:
                item = summary_by_id[target.shift_target_id]
                if item.total_preference_weight == 0:
                    excluded.append(
                        BalanceExclusion(target.shift_target_id, "努力目標の希望がありません")
                    )
                    continue
                values.append(
                    BalanceValue(
                        target.shift_target_id,
                        item.fulfilled_preference_weight,
                        item.total_preference_weight,
                        item.fulfilled_preference_weight * 1000 // item.total_preference_weight,
                    )
                )
        values.sort(key=lambda item: item.target_id)
        excluded.sort(key=lambda item: item.target_id)
        per_mille_values = [item.per_mille for item in values]
        output.append(
            BalanceMetric(
                rule.constraint_rule_id,
                rule.rule_type,
                max(per_mille_values) - min(per_mille_values) if per_mille_values else None,
                tuple(values),
                tuple(excluded),
            )
        )
    return tuple(output)


def _work_hours_goal(target: ProblemTarget) -> int | None:
    conditions = target.monthly_conditions
    if (
        conditions.regular_hours_target_enabled
        and conditions.regular_hours_target_minutes is not None
    ):
        return conditions.regular_hours_target_minutes
    if (
        conditions.regular_hours_range_enabled
        and conditions.regular_hours_min_minutes is not None
        and conditions.regular_hours_max_minutes is not None
    ):
        return (conditions.regular_hours_min_minutes + conditions.regular_hours_max_minutes) // 2
    return conditions.prescribed_work_minutes


def _rule_applies(rule: ConstraintRule, target: ProblemTarget) -> bool:
    if rule.target_scope == "all":
        return True
    if rule.target_scope == "individual":
        return rule.target_id == target.shift_target_id
    if rule.target_scope == "employment_category":
        if rule.target_id is None:
            return target.monthly_conditions.condition_type == "regular"
        return rule.target_id == target.employment_category_id
    if rule.target_scope == "attribute":
        return rule.target_id in target.attribute_ids
    return False


def _rule_category(rule: ConstraintRule) -> str:
    return "required" if rule.strength == "required" else "preferred"


def _condition_issue(
    issues: list[EvaluationIssue],
    strength: str,
    target_id: str,
    day: str,
    quantity: int,
    unit: str,
    message: str,
) -> None:
    issues.append(
        _issue(
            "required" if strength == "required" else "preferred",
            None,
            target_id,
            day,
            unit,
            quantity,
            message,
            objective_term="monthly_condition_deviation" if strength == "preferred" else None,
        )
    )


def _request_issue(
    request: ProblemRequest,
    category: str,
    message: str,
    quantity: int,
    unit: str,
    *,
    objective_term: str | None = None,
    objective_quantity: int | None = None,
) -> EvaluationIssue:
    priority = {"high": 1, "medium": 2, "low": 3}.get(request.priority or "")
    return _issue(
        category,
        None,
        request.shift_target_id,
        request.request_date,
        unit,
        quantity,
        message,
        priority,
        objective_term=objective_term,
        objective_quantity=objective_quantity,
    )


def _issue(
    category: str,
    rule_id: str | None,
    target_id: str | None,
    day: str | None,
    unit: str,
    quantity: int,
    message: str,
    priority: int | None = None,
    *,
    interval_start: int | None = None,
    interval_end: int | None = None,
    objective_term: str | None = None,
    objective_quantity: int | None = None,
) -> EvaluationIssue:
    return EvaluationIssue(
        category,
        rule_id,
        target_id,
        day,
        interval_start,
        interval_end,
        quantity,
        unit,
        priority,
        message,
        objective_term,
        objective_quantity,
    )


def _preference_objective_term(request_type: str, priority: str | None) -> str:
    suffix = priority or "low"
    prefix = {
        "day_off": "day_off_preference",
        "shift_type_want": "shift_type_want",
        "shift_type_avoid": "shift_type_avoid",
    }[request_type]
    return f"{prefix}_{suffix}"


def _is_employed(target: ProblemTarget, day: date) -> bool:
    return (
        target.employment_start_date is None
        or day >= date.fromisoformat(target.employment_start_date)
    ) and (
        target.employment_end_date is None or day <= date.fromisoformat(target.employment_end_date)
    )


def _known_timeline_dates(
    assignments: dict[tuple[str, str], ProblemAssignment],
    target_id: str,
    first: date,
    last: date,
) -> tuple[date, ...]:
    observed = [
        date.fromisoformat(day)
        for (identifier, day) in assignments
        if identifier == target_id
        and first - timedelta(days=28) <= date.fromisoformat(day) <= last + timedelta(days=28)
    ]
    start = min([first, *observed])
    end = max([last, *observed])
    return tuple(start + timedelta(days=index) for index in range((end - start).days + 1))


def _target_staffing_interval_present(
    target_id: str,
    day: str,
    interval_index: int,
    assignments: dict[tuple[str, str], ProblemAssignment],
    shifts: dict[str, ProblemShiftType],
) -> bool:
    current_day = date.fromisoformat(day)
    for offset in (0, 1):
        assigned_day = (current_day - timedelta(days=offset)).isoformat()
        assignment = assignments.get((target_id, assigned_day))
        shift = None if assignment is None else _assignment_shift(assignment, shifts)
        if (
            shift is not None
            and shift.counts_for_staffing
            and shift.staffing_intervals[offset][interval_index]
        ):
            return True
    return False


def _week_start(day: date, week_start_day: int) -> date:
    return day - timedelta(days=(day.weekday() - week_start_day) % 7)


def _issue_sort_key(issue: EvaluationIssue) -> tuple[str, str, str, int, str]:
    return (
        issue.date or "",
        issue.target_id or "",
        issue.category,
        -1 if issue.interval_start is None else issue.interval_start,
        issue.message,
    )
