"""OR-Tools に依存しない割当結果の評価器。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from .problem import Assignment, ScoreBreakdown, ShiftKind, ShiftProblem, ShiftRequest


@dataclass(frozen=True, slots=True)
class StaffingViolation:
    target_date: date
    slot: int
    qualification: str | None
    required: int
    actual: int


@dataclass(frozen=True, slots=True)
class CheckReport:
    is_valid: bool
    errors: tuple[str, ...]
    staffing_shortfalls: tuple[StaffingViolation, ...]
    shortfall_total: int
    qualification_shortfall: int
    shortfall_intervals: int
    overage_total: int
    working_minutes: tuple[tuple[str, int], ...]
    work_ratios: tuple[tuple[str, int], ...]
    hope_ratios: tuple[tuple[str, int], ...]
    score: ScoreBreakdown
    objective_value: int


def _assignment_map(
    problem: ShiftProblem,
    assignments: tuple[Assignment, ...],
) -> dict[tuple[str, date], str]:
    result = {
        (assignment.staff_id, assignment.target_date): assignment.shift_id
        for assignment in assignments
    }
    result.update(
        {
            (assignment.staff_id, assignment.target_date): assignment.shift_id
            for assignment in problem.previous_assignments
        }
    )
    return result


def _credited_minutes(
    shift: ShiftKind,
    start_date: date,
    period_start: date,
    period_end: date,
    *,
    accounting_mode: str,
) -> int:
    if accounting_mode == "start_day":
        return shift.total_working_minutes if period_start <= start_date <= period_end else 0
    total = 0
    if period_start <= start_date <= period_end:
        total += shift.working_minutes
    if (
        shift.working_minutes_next_day
        and period_start <= start_date + timedelta(days=1) <= period_end
    ):
        total += shift.working_minutes_next_day
    return total


def _assigned_shift(
    assignment_map: dict[tuple[str, date], str],
    staff_id: str,
    target_date: date,
) -> str | None:
    return assignment_map.get((staff_id, target_date))


def _request_is_satisfied(
    request: ShiftRequest,
    assignment_map: dict[tuple[str, date], str],
    shift_by_id: dict[str, ShiftKind],
) -> bool:
    shift_id = _assigned_shift(assignment_map, request.staff_id, request.target_date)
    if request.kind == "rest":
        return shift_id is not None and not shift_by_id[shift_id].counts_as_workday
    if request.kind == "desired_shift":
        return shift_id == request.shift_id
    if request.kind == "avoid_shift":
        return shift_id != request.shift_id
    return True


def evaluate(problem: ShiftProblem, assignments: tuple[Assignment, ...]) -> CheckReport:
    """制約をソルバーの変数と独立に再評価する。"""
    errors: list[str] = []
    staff_by_id = {staff.id: staff for staff in problem.staff}
    shift_by_id = {shift.id: shift for shift in problem.shift_kinds}
    assignment_map: dict[tuple[str, date], str] = {}
    for assignment in assignments:
        staff = staff_by_id.get(assignment.staff_id)
        shift = shift_by_id.get(assignment.shift_id)
        if staff is None:
            errors.append(f"不明な担当者: {assignment.staff_id}")
            continue
        if not staff.is_active_on(assignment.target_date):
            errors.append(f"在籍期間外の割当: {assignment.staff_id} / {assignment.target_date}")
        elif staff.allowed_shift_ids and assignment.shift_id not in staff.allowed_shift_ids:
            errors.append(f"割当不可の勤務種類: {assignment.staff_id} / {assignment.shift_id}")
        if shift is None:
            errors.append(f"不明な勤務種類: {assignment.shift_id}")
        elif (
            shift.required_qualification is not None
            and shift.required_qualification not in staff.qualifications
        ):
            errors.append(
                f"資格不足: {assignment.staff_id} / {assignment.target_date} / "
                f"{assignment.shift_id}"
            )
        key = (assignment.staff_id, assignment.target_date)
        if key in assignment_map:
            errors.append(f"複数割当: {assignment.staff_id} / {assignment.target_date}")
        else:
            assignment_map[key] = assignment.shift_id

    expected = {
        (staff.id, target_date)
        for staff in problem.staff
        for target_date in problem.business_dates
        if staff.is_active_on(target_date)
    }
    for staff_id, target_date in sorted(expected - assignment_map.keys()):
        errors.append(f"割当なし: {staff_id} / {target_date}")
    unexpected = set(assignment_map) - expected
    for staff_id, target_date in sorted(unexpected):
        errors.append(f"対象外日の割当: {staff_id} / {target_date}")

    for fixed in problem.fixed_assignments:
        if assignment_map.get((fixed.staff_id, fixed.target_date)) != fixed.shift_id:
            errors.append(f"固定割当違反: {fixed.staff_id} / {fixed.target_date}")

    combined = _assignment_map(problem, assignments)
    for request in problem.requests:
        shift_id = assignment_map.get((request.staff_id, request.target_date))
        if request.kind == "required_shift" and shift_id != request.shift_id:
            errors.append(
                f"必須希望違反: {request.staff_id} / {request.target_date} / {request.shift_id}"
            )
        elif request.kind == "unavailable":
            overlap = False
            for start_date in (
                request.target_date - timedelta(days=1),
                request.target_date,
            ):
                assigned_id = combined.get((request.staff_id, start_date))
                assigned_shift = shift_by_id.get(assigned_id) if assigned_id is not None else None
                if assigned_shift is None:
                    continue
                overlap = any(
                    assigned_shift.covers_slot(start_date, request.target_date, slot)
                    for slot in range(request.start_slot, request.end_slot)
                )
                if overlap:
                    break
            if overlap:
                errors.append(f"勤務不可違反: {request.staff_id} / {request.target_date}")

    period_start = problem.business_dates[0]
    period_end = problem.business_dates[-1]
    working_minutes_by_staff: dict[str, int] = {}
    workdays_by_staff: dict[str, int] = {}
    holiday_days_by_staff: dict[str, int] = {}
    for staff in problem.staff:
        active_dates = [
            target_date for target_date in problem.business_dates if staff.is_active_on(target_date)
        ]
        assigned_for_staff = [
            (start_date, shift_by_id[shift_id])
            for start_date in problem.business_dates
            if (shift_id := assignment_map.get((staff.id, start_date))) is not None
        ]
        work_minutes = sum(
            _credited_minutes(
                shift,
                start_date,
                period_start,
                period_end,
                accounting_mode=problem.accounting_mode,
            )
            for start_date, shift in assigned_for_staff
        )
        if problem.accounting_mode == "calendar_split":
            previous = combined.get((staff.id, period_start - timedelta(days=1)))
            if previous is not None:
                work_minutes += shift_by_id[previous].working_minutes_next_day
        working_minutes_by_staff[staff.id] = work_minutes
        workdays_by_staff[staff.id] = sum(
            shift_by_id[shift_id].counts_as_workday
            for target_date in active_dates
            if (shift_id := assignment_map.get((staff.id, target_date))) is not None
        )
        holiday_days_by_staff[staff.id] = sum(
            shift_by_id[shift_id].counts_as_holiday
            for target_date in active_dates
            if (shift_id := assignment_map.get((staff.id, target_date))) is not None
        )
        if (
            staff.monthly_maximum_minutes is not None
            and work_minutes > staff.monthly_maximum_minutes
        ):
            errors.append(f"月間上限時間違反: {staff.id} / {work_minutes}")
        if (
            staff.monthly_minimum_minutes is not None
            and work_minutes < staff.monthly_minimum_minutes
        ):
            errors.append(f"月間下限時間違反: {staff.id} / {work_minutes}")
        if staff.monthly_minimum_workdays is not None and (
            workdays_by_staff[staff.id] < staff.monthly_minimum_workdays
        ):
            errors.append(f"月間下限勤務日数違反: {staff.id}")
        if staff.monthly_maximum_workdays is not None and (
            workdays_by_staff[staff.id] > staff.monthly_maximum_workdays
        ):
            errors.append(f"月間上限勤務日数違反: {staff.id}")
        if staff.required_holiday_count is not None and (
            holiday_days_by_staff[staff.id] != staff.required_holiday_count
        ):
            errors.append(
                f"公休数違反: {staff.id} / "
                f"{holiday_days_by_staff[staff.id]} != {staff.required_holiday_count}"
            )

        if staff.part_schedule_mode is not None:
            for target_date in active_dates:
                shift_id = assignment_map.get((staff.id, target_date))
                if shift_id is None:
                    continue
                shift = shift_by_id[shift_id]
                if not shift.counts_as_work:
                    continue
                if staff.part_schedule_mode == "regular":
                    if target_date.weekday() not in staff.regular_weekdays:
                        errors.append(f"パート勤務可能曜日違反: {staff.id} / {target_date}")
                    elif (
                        staff.regular_start_minutes is None
                        or staff.regular_end_minutes is None
                        or shift.start_minutes < staff.regular_start_minutes
                        or shift.end_minutes > staff.regular_end_minutes
                    ):
                        errors.append(f"パート勤務可能時間違反: {staff.id} / {target_date}")
                elif staff.part_schedule_mode == "requested_only":
                    available_dates = {
                        request.target_date
                        for request in problem.requests
                        if request.staff_id == staff.id and request.kind == "desired_shift"
                    }
                    if target_date not in available_dates:
                        errors.append(f"希望日のみ勤務違反: {staff.id} / {target_date}")

        if staff.weekly_maximum_minutes is not None:
            week_start = period_start - timedelta(days=period_start.weekday())
            week_end = period_end + timedelta(days=6 - period_end.weekday())
            while week_start <= week_end:
                week_last = week_start + timedelta(days=6)
                total = sum(
                    _credited_minutes(
                        shift_by_id[shift_id],
                        start_date,
                        week_start,
                        week_last,
                        accounting_mode=problem.accounting_mode,
                    )
                    for (assigned_staff_id, start_date), shift_id in combined.items()
                    if assigned_staff_id == staff.id
                )
                if total > staff.weekly_maximum_minutes:
                    errors.append(f"週上限時間違反: {staff.id} / {week_start.isoformat()}")
                week_start += timedelta(days=7)

    for staff in problem.staff:
        for target_date in problem.business_dates:
            start_dates = [
                target_date - timedelta(days=offset)
                for offset in reversed(range(problem.max_consecutive_workdays + 1))
            ]
            workday_count = sum(
                shift_by_id[shift_id].counts_as_workday
                for start_date in start_dates
                if (shift_id := combined.get((staff.id, start_date))) is not None
            )
            if workday_count > problem.max_consecutive_workdays:
                errors.append(f"最大連勤違反: {staff.id} / {target_date}")
            for shift in problem.shift_kinds:
                if not shift.counts_as_workday:
                    continue
                same_shift_dates = (
                    target_date - timedelta(days=offset)
                    for offset in range(problem.max_same_shift_days + 1)
                )
                same_shift_count = sum(
                    combined.get((staff.id, start_date)) == shift.id
                    for start_date in same_shift_dates
                )
                if same_shift_count > problem.max_same_shift_days:
                    errors.append(f"同一勤務最大連続違反: {staff.id} / {target_date} / {shift.id}")

            previous_day = target_date - timedelta(days=1)
            previous_shift = combined.get((staff.id, previous_day))
            current_shift = combined.get((staff.id, target_date))
            if previous_shift == "resident" and current_shift not in {"post_rest", "post_work"}:
                errors.append(f"宿直翌日違反: {staff.id} / {target_date}")
            if previous_shift == "night" and current_shift == "day":
                errors.append(f"夜勤翌日日勤禁止違反: {staff.id} / {target_date}")

    shortfalls: list[StaffingViolation] = []
    shortfall_total = 0
    qualification_shortfall = 0
    overage_total = 0
    for requirement in problem.requirements:
        actual = sum(
            support.count
            for support in problem.incoming_support
            if support.covers(requirement.target_date, requirement.slot)
            and (
                requirement.qualification is None
                or support.qualification == requirement.qualification
            )
        )
        for staff in problem.staff:
            for start_date in (
                requirement.target_date - timedelta(days=1),
                requirement.target_date,
            ):
                shift_id = combined.get((staff.id, start_date))
                if shift_id is None:
                    continue
                shift = shift_by_id[shift_id]
                if not shift.covers_slot(start_date, requirement.target_date, requirement.slot):
                    continue
                if (
                    requirement.qualification is None
                    or requirement.qualification in staff.qualifications
                ):
                    actual += 1
        missing_count = max(requirement.minimum - actual, 0)
        overage = max(actual - requirement.maximum, 0) if requirement.maximum is not None else 0
        if requirement.qualification is None:
            shortfall_total += missing_count
        else:
            qualification_shortfall += missing_count
        overage_total += overage
        if missing_count:
            shortfalls.append(
                StaffingViolation(
                    target_date=requirement.target_date,
                    slot=requirement.slot,
                    qualification=requirement.qualification,
                    required=requirement.minimum,
                    actual=actual,
                )
            )

    for target_date in problem.business_dates:
        for slot in range(48):
            present: list[str] = []
            for staff in problem.staff:
                for start_date in (target_date - timedelta(days=1), target_date):
                    shift_id = combined.get((staff.id, start_date))
                    if shift_id is None:
                        continue
                    if shift_by_id[shift_id].covers_slot(start_date, target_date, slot):
                        present.append(staff.id)
                        break
            if sum("新人" in staff_by_id[staff_id].labels for staff_id in present) > 1:
                errors.append(f"新人同士の同時勤務違反: {target_date} / {slot}")
            if any("新人" in staff_by_id[staff_id].labels for staff_id in present) and not any(
                "指導担当" in staff_by_id[staff_id].labels for staff_id in present
            ):
                errors.append(f"新人指導担当不足: {target_date} / {slot}")

    public_work_assignments = sum(
        shift_by_id[assignment.shift_id].counts_as_public_work for assignment in assignments
    )
    monthly_deviation_minutes = sum(
        abs(working_minutes_by_staff[staff.id] - staff.monthly_target_minutes)
        for staff in problem.staff
        if staff.monthly_target_minutes is not None
    )
    rest_misses = {1: 0, 2: 0, 3: 0}
    shift_wish_misses = 0
    soft_requests: dict[str, list[ShiftRequest]] = {}
    for request in problem.requests:
        if request.kind in {"required_shift", "unavailable"}:
            continue
        soft_requests.setdefault(request.staff_id, []).append(request)
        if _request_is_satisfied(request, combined, shift_by_id):
            continue
        if request.kind == "rest":
            rest_misses[request.priority] += 1
        else:
            shift_wish_misses += 1

    work_ratios: list[tuple[str, int]] = []
    hope_ratios: list[tuple[str, int]] = []
    for staff in problem.staff:
        if staff.employment_kind != "正社員型" or not staff.monthly_target_minutes:
            continue
        work_ratios.append(
            (
                staff.id,
                working_minutes_by_staff[staff.id] * 1000 // staff.monthly_target_minutes,
            )
        )
        requests = soft_requests.get(staff.id, ())
        total_weight = sum(request.priority for request in requests)
        if total_weight:
            satisfied_weight = sum(
                request.priority
                for request in requests
                if _request_is_satisfied(request, combined, shift_by_id)
            )
            hope_ratios.append((staff.id, satisfied_weight * 1000 // total_weight))

    daily_shift_wish_dates = {(item.staff_id, item.target_date) for item in problem.requests}
    preference_misses = sum(
        1
        for assignment in assignments
        if (staff := staff_by_id.get(assignment.staff_id)) is not None
        and (staff.id, assignment.target_date) not in daily_shift_wish_dates
        and shift_by_id[assignment.shift_id].counts_as_workday
        and staff.preferred_shift_ids
        and assignment.shift_id not in staff.preferred_shift_ids
    )
    work_ratio_range = (
        max(value for _, value in work_ratios) - min(value for _, value in work_ratios)
        if work_ratios
        else 0
    )
    hope_ratio_range = (
        max(value for _, value in hope_ratios) - min(value for _, value in hope_ratios)
        if hope_ratios
        else 0
    )
    score = ScoreBreakdown(
        shortfall_total=shortfall_total,
        qualification_shortfall=qualification_shortfall,
        public_work_assignments=public_work_assignments,
        monthly_deviation_minutes=monthly_deviation_minutes,
        rest_high_misses=rest_misses[3],
        work_ratio_range=work_ratio_range,
        hope_ratio_range=hope_ratio_range,
        rest_medium_misses=rest_misses[2],
        rest_low_misses=rest_misses[1],
        shift_wish_misses=shift_wish_misses,
        preference_misses=preference_misses,
        overage_total=overage_total,
    )
    return CheckReport(
        is_valid=not errors,
        errors=tuple(errors),
        staffing_shortfalls=tuple(shortfalls),
        shortfall_total=shortfall_total,
        qualification_shortfall=qualification_shortfall,
        shortfall_intervals=len(shortfalls),
        overage_total=overage_total,
        working_minutes=tuple(sorted(working_minutes_by_staff.items())),
        work_ratios=tuple(work_ratios),
        hope_ratios=tuple(hope_ratios),
        score=score,
        objective_value=problem.objective_weights.weighted_total(score),
    )
