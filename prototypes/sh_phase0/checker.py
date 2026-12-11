"""OR-Tools に依存しない割当結果の評価器。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from .problem import Assignment, ShiftProblem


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
    shortfall_intervals: int
    overage_total: int
    working_minutes: tuple[tuple[str, int], ...]


def evaluate(problem: ShiftProblem, assignments: tuple[Assignment, ...]) -> CheckReport:
    """制約をソルバーの変数と独立に再評価する。"""
    errors: list[str] = []
    staff_by_id = {staff.id: staff for staff in problem.staff}
    shift_by_id = {shift.id: shift for shift in problem.shift_kinds}
    assignment_map: dict[tuple[str, date], Assignment] = {}
    for assignment in assignments:
        staff = staff_by_id.get(assignment.staff_id)
        shift = shift_by_id.get(assignment.shift_id)
        if staff is None:
            errors.append(f"不明な担当者: {assignment.staff_id}")
        elif not staff.is_active_on(assignment.target_date):
            errors.append(f"在籍期間外の割当: {assignment.staff_id} / {assignment.target_date}")
        elif staff.allowed_shift_ids and assignment.shift_id not in staff.allowed_shift_ids:
            errors.append(f"割当不可の勤務種類: {assignment.staff_id} / {assignment.shift_id}")
        if shift is None:
            errors.append(f"不明な勤務種類: {assignment.shift_id}")
        key = (assignment.staff_id, assignment.target_date)
        if key in assignment_map:
            errors.append(f"複数割当: {assignment.staff_id} / {assignment.target_date}")
        else:
            assignment_map[key] = assignment

    expected = {
        (staff.id, target_date)
        for staff in problem.staff
        for target_date in problem.business_dates
        if staff.is_active_on(target_date)
    }
    missing = expected - assignment_map.keys()
    for staff_id, target_date in sorted(missing):
        errors.append(f"割当なし: {staff_id} / {target_date}")
    for fixed in problem.fixed_assignments:
        found = assignment_map.get((fixed.staff_id, fixed.target_date))
        if found is None or found.shift_id != fixed.shift_id:
            errors.append(f"固定割当違反: {fixed.staff_id} / {fixed.target_date}")

    shortfalls: list[StaffingViolation] = []
    shortfall_total = 0
    overage_total = 0
    previous_supply = problem.previous_assignments
    for requirement in problem.requirements:
        actual = 0
        for staff in problem.staff:
            for start_date in (
                requirement.target_date - timedelta(days=1),
                requirement.target_date,
            ):
                assignment = assignment_map.get((staff.id, start_date))
                if assignment is None:
                    continue
                shift = shift_by_id.get(assignment.shift_id)
                if shift is None or not shift.covers_slot(
                    start_date,
                    requirement.target_date,
                    requirement.slot,
                ):
                    continue
                if (
                    requirement.qualification is None
                    or requirement.qualification in staff.qualifications
                ):
                    actual += 1
        for previous in previous_supply:
            staff = staff_by_id[previous.staff_id]
            shift = shift_by_id[previous.shift_id]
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
                actual += 1
        missing_count = max(requirement.minimum - actual, 0)
        overage = max(actual - requirement.maximum, 0) if requirement.maximum is not None else 0
        shortfall_total += missing_count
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

    working_minutes = tuple(
        (
            staff.id,
            sum(
                shift_by_id[assignment.shift_id].working_minutes
                for (staff_id, _), assignment in assignment_map.items()
                if staff_id == staff.id and assignment.shift_id in shift_by_id
            ),
        )
        for staff in problem.staff
    )
    return CheckReport(
        is_valid=not errors,
        errors=tuple(errors),
        staffing_shortfalls=tuple(shortfalls),
        shortfall_total=shortfall_total,
        shortfall_intervals=len(shortfalls),
        overage_total=overage_total,
        working_minutes=working_minutes,
    )
