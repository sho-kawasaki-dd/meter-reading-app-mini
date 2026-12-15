from __future__ import annotations

from dataclasses import replace
from datetime import date
from pathlib import Path
from uuid import uuid4

import pytest

from shift_mini.core.calendar_contracts import StaffingAttributeRequirement
from shift_mini.core.common_settings import CommonStaff
from shift_mini.core.constraint_contracts import ConstraintRule
from shift_mini.core.evaluator import evaluate
from shift_mini.core.generation_contracts import GenerationOptions, GenerationParameters
from shift_mini.core.generation_service import _canonical
from shift_mini.core.master_contracts import (
    TargetMonthlyConditionOverrides,
    TargetShiftTypePreference,
)
from shift_mini.core.month_contracts import ShiftAssignment, ShiftRequest
from shift_mini.core.month_snapshot import parse_month_snapshot, snapshot_json, snapshot_sha256
from shift_mini.core.objective import default_objective_weights
from shift_mini.core.problem import (
    ProblemAssignment,
    ProblemAvailability,
    ProblemDay,
    ProblemMonthlyConditions,
    ProblemRequest,
    ProblemShiftType,
    ProblemSupportSlot,
    ProblemTarget,
    ProblemWarningRule,
    ShiftProblem,
    _clock_minutes,
    _conversion_unit,
    _decimal_integer,
    _optional_minutes,
    _support_end_minutes,
    _validate_iso_date,
    build_problem,
)
from shift_mini.core.service import ShiftService
from shift_mini.core.support_contracts import SupportSlot
from shift_mini.db.migrations import open_database
from shift_mini.db.month_repositories import SQLiteMonthRepository
from shift_mini.db.repositories import SQLiteShiftMasterRepository
from shift_mini.solver.cp_sat import CpSatShiftSolver


class _Common:
    def __init__(self, staff: tuple[CommonStaff, ...]) -> None:
        self.staff = staff

    def list_staff(self, *, include_inactive: bool = False) -> tuple[CommonStaff, ...]:
        return tuple(item for item in self.staff if include_inactive or item.is_active)

    def get_timezone(self) -> str:
        return "Asia/Tokyo"


def _shift(
    identifier: str,
    *,
    start: int | None = 540,
    end: int | None = 1020,
    credit: int = 480,
    next_credit: int = 0,
    consecutive: bool = True,
    day_off: bool = False,
    legal_holiday: bool = False,
    public_work: bool = False,
    staffed: bool = True,
) -> ProblemShiftType:
    intervals: list[tuple[bool, ...]] = []
    for day_offset in (0, 1):
        intervals.append(
            tuple(
                start is not None
                and end is not None
                and start <= day_offset * 1440 + index * 30
                and day_offset * 1440 + (index + 1) * 30 <= end
                for index in range(48)
            )
        )
    return ProblemShiftType(
        identifier,
        identifier,
        start is not None,
        start,
        end,
        credit,
        next_credit,
        2 if consecutive else 0,
        consecutive,
        legal_holiday,
        day_off,
        public_work,
        False,
        staffed,
        (intervals[0], intervals[1]),
        (),
    )


def _target(
    identifier: str = "target-1",
    *,
    employment_start: str | None = "2027-01-01",
    employment_end: str | None = "2027-01-02",
    attributes: frozenset[str] = frozenset(),
    preferences: tuple[tuple[str, str], ...] = (("day", "normal"), ("off", "normal")),
    availability: tuple[ProblemAvailability, ...] = (),
    conditions: ProblemMonthlyConditions | None = None,
) -> ProblemTarget:
    return ProblemTarget(
        identifier,
        f"month-target-{identifier}",
        f"staff-{identifier}",
        identifier,
        "category-regular",
        employment_start,
        employment_end,
        attributes,
        preferences,
        availability,
        conditions or _regular_conditions(),
        True,
    )


def _regular_conditions() -> ProblemMonthlyConditions:
    return ProblemMonthlyConditions(
        "regular",
        "required",
        False,
        None,
        None,
        False,
        None,
        None,
        False,
        None,
        None,
        False,
        None,
        None,
        None,
        None,
        None,
        None,
        None,
    )


def _off_shift() -> ProblemShiftType:
    return _shift(
        "off",
        start=None,
        end=None,
        credit=0,
        consecutive=False,
        day_off=True,
        staffed=False,
    )


def _problem(
    *,
    targets: tuple[ProblemTarget, ...] | None = None,
    shifts: tuple[ProblemShiftType, ...] | None = None,
    assignments: tuple[ProblemAssignment, ...] = (),
    requests: tuple[ProblemRequest, ...] = (),
    rules: tuple[ConstraintRule, ...] = (),
    supports: tuple[ProblemSupportSlot, ...] = (),
    timezone_name: str = "Asia/Tokyo",
    accounting_method: str = "split",
    staffing_minimum: int = 0,
    staffing_maximum: int | None = None,
    previous_confirmed: bool = False,
    next_confirmed: bool = False,
) -> ShiftProblem:
    month_days = []
    for day_number in range(1, 32):
        day = f"2027-01-{day_number:02}"
        minimum = [0] * 48
        maximum: list[int | None] = [None] * 48
        minimum[18] = staffing_minimum
        maximum[18] = staffing_maximum
        month_days.append(
            ProblemDay(
                day,
                "weekday",
                False,
                None,
                tuple(minimum),
                tuple(maximum),
                (),
            )
        )
    return ShiftProblem(
        "2027-01",
        timezone_name,
        accounting_method,
        1,
        (("high", 3), ("medium", 2), ("low", 1)),
        0,
        "weekly_one",
        None,
        tuple(month_days),
        shifts or (_shift("day"), _off_shift()),
        targets or (_target(),),
        rules,
        (
            ProblemWarningRule("variable_working_hours_total", False, None),
            ProblemWarningRule("weekly_legal_holiday", False, None),
            ProblemWarningRule("part_weekly_hours", False, None),
        ),
        assignments,
        requests,
        supports,
        previous_confirmed,
        next_confirmed,
    )


def test_build_problem_converts_decimal_hours_and_checks_snapshot_digest(tmp_path: Path) -> None:
    connection = open_database(tmp_path / "shift.db")
    try:
        staff = CommonStaff(str(uuid4()), "担当者", True)
        repository = SQLiteShiftMasterRepository(connection)
        month_repository = SQLiteMonthRepository(connection)
        service = ShiftService(_Common((staff,)), repository, month_repository)
        service.save_settings(replace(service.get_settings(), accounting_method="split"))
        service.calendar.create_fiscal_year(2027)
        category = next(
            item
            for item in service.list_employment_categories()
            if item.condition_type == "regular"
        )
        day_shift = next(item for item in service.list_shift_types() if item.name == "日勤")
        service.save_shift_type(
            replace(
                day_shift,
                start_time="09:00",
                end_time="17:00",
                credited_hours_start="8.5",
                credited_hours_next_day="0",
            )
        )
        target_id = service.save_shift_target(
            target_id=None,
            staff_id=staff.staff_id,
            employment_category_id=category.employment_category_id,
            employment_start_date=None,
            employment_end_date=None,
            display_order=0,
            is_active=True,
            attribute_ids=(),
            shift_type_preferences=tuple(
                TargetShiftTypePreference(item.shift_type_id, "normal")
                for item in service.list_shift_types()
            ),
            monthly_overrides=TargetMonthlyConditionOverrides("regular"),
            availability=(),
        )
        assert service.months is not None
        month_id = service.months.create_month("2027-04", (target_id,))
        month = next(
            item for item in month_repository.list_months() if item.shift_month_id == month_id
        )
        month_targets = month_repository.list_targets(month_id)
        assignment = ShiftAssignment(
            month_targets[0].shift_month_target_id,
            "2027-04-01",
            day_shift.shift_type_id,
            False,
            "2027-04-01T00:00:00Z",
        )
        current_snapshot = parse_month_snapshot(month.snapshot_json)
        legacy_snapshot = replace(
            current_snapshot,
            format_version=1,
            shift_types=tuple(
                replace(item, paid_leave_half_units=0) for item in current_snapshot.shift_types
            ),
        )
        legacy_json = snapshot_json(legacy_snapshot)
        legacy_month = replace(
            month,
            snapshot_json=legacy_json,
            snapshot_format_version=1,
            snapshot_sha256=snapshot_sha256(legacy_json),
        )
        problem = build_problem(legacy_month, month_targets, (), (assignment,))
        for status in ("confirmed", "revising"):
            status_month = replace(
                month,
                status=status,
                revision_started_at="2027-04-15T00:00:00Z" if status == "revising" else None,
            )
            assert build_problem(status_month, month_targets, (), (assignment,)).target_month == (
                "2027-04"
            )
        assert {
            item.name
            for item in service.list_shift_types()
            if item.fixed_preference or (item.category == "work" and not item.counts_for_staffing)
        } == {"有休", "半休・午前", "半休・午後", "特休", "研修", "派遣応援"}
        legacy_flags = {
            item.shift_type_id: not (
                item.fixed_preference or (item.category == "work" and not item.counts_for_staffing)
            )
            for item in service.list_shift_types()
        }
        assert {item.shift_type_id: item.auto_assignable for item in problem.shift_types} == {
            item.shift_type_id: legacy_flags[item.shift_type_id] for item in problem.shift_types
        }
        assert (
            problem.shift_types[
                next(
                    index
                    for index, item in enumerate(problem.shift_types)
                    if item.shift_type_id == day_shift.shift_type_id
                )
            ].credited_start_minutes
            == 510
        )
        assert (
            problem.shift_types[
                next(
                    index
                    for index, item in enumerate(problem.shift_types)
                    if item.shift_type_id == day_shift.shift_type_id
                )
            ].conversion_units
            == 2
        )
        with pytest.raises(ValueError, match="SHA-256"):
            build_problem(replace(month, snapshot_sha256="0" * 64), month_targets, (), ())

        invalid_months = (
            (replace(month, target_month="2027/04"), month_targets, "YYYY-MM"),
            (replace(month, status="closed"), month_targets, "状態"),
            (replace(month, snapshot_format_version=4), month_targets, "形式版"),
            (replace(month, target_month="2027-05"), month_targets, "対象月"),
            (month, (), "対象者"),
            (month, month_targets + month_targets, "ID が重複"),
            (
                month,
                (replace(month_targets[0], shift_month_id="another-month"),),
                "別の月",
            ),
            (
                month,
                (replace(month_targets[0], shift_target_id="missing"),),
                "写しの参照",
            ),
            (
                month,
                (replace(month_targets[0], staff_id="another-staff"),),
                "担当者が一致",
            ),
        )
        for invalid_month, invalid_targets, message in invalid_months:
            with pytest.raises(ValueError, match=message):
                build_problem(invalid_month, invalid_targets, (), ())

        with pytest.raises(ValueError, match="タイムゾーン"):
            build_problem(month, month_targets, (), (), timezone_name="Invalid/Zone")
        with pytest.raises(ValueError, match="存在しない月の対象者"):
            build_problem(
                month, month_targets, (), (replace(assignment, shift_month_target_id="missing"),)
            )
        with pytest.raises(ValueError, match="写しにない勤務種類"):
            build_problem(month, month_targets, (), (replace(assignment, shift_type_id="missing"),))
        with pytest.raises(ValueError, match="割当日"):
            build_problem(
                month, month_targets, (), (replace(assignment, assignment_date="2027-4-1"),)
            )

        timed_request = ShiftRequest(
            "request-1",
            month_targets[0].shift_month_target_id,
            "2027-04-01",
            "unavailable",
            None,
            "23:00",
            "01:00",
            True,
            None,
            staff.staff_id,
            "担当者",
            "2027-04-01T00:00:00Z",
        )
        request_problem = build_problem(month, month_targets, (timed_request,), ())
        assert (
            request_problem.requests[0].start_minute,
            request_problem.requests[0].end_minute,
        ) == (
            1380,
            1500,
        )
        whole_day_request = replace(
            timed_request,
            shift_request_id="request-2",
            start_time=None,
            end_time=None,
            ends_next_day=False,
        )
        request_problem = build_problem(month, month_targets, (whole_day_request,), ())
        assert (
            request_problem.requests[0].start_minute,
            request_problem.requests[0].end_minute,
        ) == (
            0,
            1440,
        )
        with pytest.raises(ValueError, match="対象月外"):
            build_problem(
                month,
                month_targets,
                (replace(timed_request, request_date="2027-05-01"),),
                (),
            )
        with pytest.raises(ValueError, match="希望が存在しない月の対象者"):
            build_problem(
                month,
                month_targets,
                (replace(timed_request, shift_month_target_id="missing"),),
                (),
            )
        with pytest.raises(ValueError, match="希望 ID が重複"):
            build_problem(month, month_targets, (timed_request, timed_request), ())

        support = SupportSlot(
            "support-1",
            "2027-04-01",
            "23:30",
            "24:00",
            1,
            "派遣元",
            None,
            "",
            "confirmed",
            (),
            "2027-04-01T00:00:00Z",
            "2027-04-01T00:00:00Z",
        )
        support_problem = build_problem(month, month_targets, (), (), (support,))
        assert (
            support_problem.support_slots[0].start_minute,
            support_problem.support_slots[0].end_minute,
        ) == (
            1410,
            1440,
        )
        with pytest.raises(ValueError, match="状態"):
            build_problem(
                month,
                month_targets,
                (),
                (),
                (replace(support, status="unknown"),),
            )
    finally:
        connection.close()


def test_problem_integer_conversion_helpers_reject_non_plain_or_fractional_values() -> None:
    assert _conversion_unit("0.5") == 1
    assert _conversion_unit("1") == 2
    assert _optional_minutes(None) is None
    assert _optional_minutes("0.5") == 30
    assert _clock_minutes("23:30") == 1410
    assert _support_end_minutes("24:00") == 1440
    assert _validate_iso_date("2027-01-01", "日付").isoformat() == "2027-01-01"
    assert _decimal_integer("8.5", 60, "時間") == 510
    with pytest.raises(ValueError):
        _conversion_unit("0.25")
    with pytest.raises(ValueError):
        _optional_minutes("0.01")
    with pytest.raises(ValueError):
        _clock_minutes("24:00")
    with pytest.raises(ValueError):
        _decimal_integer("1e2", 60, "時間")
    with pytest.raises(ValueError, match="日付"):
        _validate_iso_date("2027-1-1", "日付")


def test_evaluate_separates_integrity_required_preferred_and_staffing() -> None:
    requests = (
        ProblemRequest(
            "target-1", "request-off", "2027-01-01", "day_off", None, None, None, "high"
        ),
        ProblemRequest(
            "target-1", "request-want", "2027-01-01", "shift_type_want", "day", None, None, "medium"
        ),
    )
    result = evaluate(
        _problem(
            assignments=(
                ProblemAssignment("target-1", "2027-01-01", "day"),
                ProblemAssignment("target-1", "2027-01-02", "off"),
            ),
            requests=requests,
            staffing_minimum=2,
            staffing_maximum=2,
        )
    )
    preferred = [
        item for item in result.issues if item.message == "努力目標の希望が充足していません。"
    ]
    assert len(preferred) == 1
    assert (preferred[0].category, preferred[0].priority, preferred[0].quantity) == (
        "preferred",
        1,
        3,
    )
    shortage = next(
        item for item in result.staffing if item.date == "2027-01-01" and item.interval_index == 18
    )
    assert (shortage.assigned_staff, shortage.shortage, shortage.shortage_source) == (
        1,
        1,
        "shortage",
    )
    assert len(result.staffing) == 31 * 48
    assert result.individuals[0].total_preference_weight == 5
    assert result.individuals[0].fulfilled_preference_weight == 2
    assert all(item.category != "integrity" for item in result.issues)


def test_known_but_unavailable_shift_type_is_a_required_violation() -> None:
    target = _target(
        employment_end="2027-01-01",
        preferences=(("off", "normal"),),
    )
    result = evaluate(
        _problem(
            targets=(target,),
            assignments=(ProblemAssignment("target-1", "2027-01-01", "day"),),
        )
    )
    issue = next(item for item in result.issues if "割当可能な勤務種類以外" in item.message)
    assert issue.category == "required"


def test_previous_overnight_assignment_affects_unavailability_and_coverage() -> None:
    overnight = _shift(
        "night",
        start=1320,
        end=1800,
        credit=240,
        next_credit=240,
    )
    target = _target(employment_start="2026-12-01", employment_end="2027-01-01")
    request = ProblemRequest(
        target.shift_target_id,
        "unavailable",
        "2027-01-01",
        "unavailable",
        None,
        0,
        60,
        None,
    )
    problem = _problem(
        targets=(target,),
        shifts=(
            overnight,
            _shift(
                "off",
                start=None,
                end=None,
                credit=0,
                consecutive=False,
                day_off=True,
                staffed=False,
            ),
        ),
        assignments=(ProblemAssignment("target-1", "2026-12-31", "night", is_boundary=True),),
        requests=(request,),
        staffing_minimum=1,
        previous_confirmed=True,
    )
    result = evaluate(problem)
    overlap = next(
        item
        for item in result.issues
        if item.message == "勤務不可の時間帯と割当の拘束時間が重なっています。"
    )
    assert overlap.quantity == 60
    carry = next(
        item for item in result.staffing if item.date == "2027-01-01" and item.interval_index == 0
    )
    assert carry.assigned_staff == 1


def test_split_accounting_includes_previous_month_carry_on_first_day() -> None:
    overnight = _shift("night", start=1320, end=1800, credit=120, next_credit=360)
    target = _target(employment_start="2026-12-01", employment_end="2027-01-01")
    result = evaluate(
        _problem(
            targets=(target,),
            shifts=(overnight,),
            assignments=(ProblemAssignment("target-1", "2026-12-31", "night", is_boundary=True),),
            previous_confirmed=True,
        )
    )
    assert result.individuals[0].work_minutes == 360


def test_individual_summary_counts_full_and_half_paid_leave() -> None:
    target = replace(_target(), employment_end_date=None)
    full_day = replace(_off_shift(), shift_type_id="paid-full", paid_leave_half_units=2)
    half_day = replace(_off_shift(), shift_type_id="paid-half", paid_leave_half_units=1)
    special_leave = replace(_off_shift(), shift_type_id="special")
    result = evaluate(
        _problem(
            targets=(target,),
            shifts=(full_day, half_day, special_leave),
            assignments=(
                ProblemAssignment("target-1", "2027-01-01", "paid-full"),
                ProblemAssignment("target-1", "2027-01-02", "paid-half"),
                ProblemAssignment("target-1", "2027-01-03", "special"),
            ),
        )
    )

    assert result.individuals[0].paid_leave_half_units == 3


def test_start_day_and_split_accounting_handle_both_month_edges() -> None:
    target = _target(employment_start=None, employment_end=None)
    previous = _shift("previous", start=1320, end=1800, credit=0, next_credit=360)
    month_end = _shift("month-end", credit=120, next_credit=60)
    assignments = (
        ProblemAssignment("target-1", "2026-12-31", "previous", is_boundary=True),
        ProblemAssignment("target-1", "2027-01-31", "month-end"),
    )
    split = evaluate(
        _problem(
            targets=(target,),
            shifts=(previous, month_end),
            assignments=assignments,
            previous_confirmed=True,
        )
    )
    start_day = evaluate(
        _problem(
            targets=(target,),
            shifts=(previous, month_end),
            assignments=assignments,
            accounting_method="start_day",
            previous_confirmed=True,
        )
    )
    assert split.individuals[0].work_minutes == 480
    assert start_day.individuals[0].work_minutes == 180


def test_combination_exclude_counts_unique_people_with_attribute_union() -> None:
    first = _target("target-1", attributes=frozenset({"a", "b"}))
    second = _target("target-2", attributes=frozenset({"a"}))
    rule = ConstraintRule(
        "exclude",
        "combination_exclude",
        "all",
        None,
        "required",
        None,
        True,
        0,
        1,
        attribute_refs=(("member", "a"), ("member", "b")),
    )
    result = evaluate(
        _problem(
            targets=(first, second),
            assignments=(
                ProblemAssignment("target-1", "2027-01-01", "day"),
                ProblemAssignment("target-2", "2027-01-01", "day"),
            ),
            rules=(rule,),
        )
    )
    violation = next(item for item in result.issues if item.rule_id == "exclude")
    assert (violation.category, violation.interval_start, violation.interval_end) == (
        "required",
        540,
        1020,
    )
    assert violation.quantity == 1


def test_max_consecutive_rule_resets_on_blank_and_outside_employment() -> None:
    target = _target(employment_start="2027-01-01", employment_end="2027-01-04")
    rule = ConstraintRule(
        "max-days",
        "max_consecutive_days",
        "all",
        None,
        "required",
        None,
        True,
        0,
        1,
    )
    result = evaluate(
        _problem(
            targets=(target,),
            assignments=(
                ProblemAssignment("target-1", "2027-01-01", "day"),
                ProblemAssignment("target-1", "2027-01-03", "day"),
                ProblemAssignment("target-1", "2027-01-04", "day"),
            ),
            rules=(rule,),
        )
    )
    overages = [item for item in result.issues if item.rule_id == "max-days"]
    assert [item.date for item in overages] == ["2027-01-04"]


def test_confirmed_next_month_assignment_extends_consecutive_window() -> None:
    target = _target(employment_start=None, employment_end=None)
    rule = ConstraintRule(
        "max-same",
        "max_consecutive_shift_type",
        "all",
        None,
        "required",
        None,
        True,
        0,
        1,
        (("shift_type", "day"),),
    )
    assignments = (
        ProblemAssignment("target-1", "2027-01-30", "day"),
        ProblemAssignment("target-1", "2027-01-31", "day"),
        ProblemAssignment("target-1", "2027-02-01", "day", is_boundary=True),
    )
    unknown_next = evaluate(_problem(targets=(target,), assignments=assignments, rules=(rule,)))
    known_next = evaluate(
        _problem(
            targets=(target,),
            assignments=assignments,
            rules=(rule,),
            next_confirmed=True,
        )
    )
    unknown_issue = next(item for item in unknown_next.issues if item.rule_id == "max-same")
    known_issue = next(item for item in known_next.issues if item.rule_id == "max-same")
    assert (unknown_issue.date, unknown_issue.quantity) == ("2027-01-31", 1)
    assert (known_issue.date, known_issue.quantity) == ("2027-01-31", 2)


@pytest.mark.parametrize("previous_id", ["day", "legacy"])
def test_boundary_definitions_are_independent_for_evaluation_and_solver(previous_id: str) -> None:
    current = _shift("day", credit=480)
    previous = _shift(previous_id, credit=0, next_credit=120, consecutive=False)
    following = _shift("day", credit=240, consecutive=True)
    rule = ConstraintRule(
        "max-days", "max_consecutive_days", "all", None, "required", None, True, 0, 1
    )
    target = _target(employment_start=None, employment_end=None, preferences=(("day", "normal"),))
    assignments = (
        ProblemAssignment(
            "target-1", "2026-12-31", previous_id, is_boundary=True, boundary_shift_type=previous
        ),
        ProblemAssignment("target-1", "2027-01-01", "day"),
        ProblemAssignment("target-1", "2027-01-31", "day"),
        ProblemAssignment(
            "target-1", "2027-02-01", "day", is_boundary=True, boundary_shift_type=following
        ),
    )
    problem = _problem(
        targets=(target,),
        shifts=(current,),
        assignments=assignments,
        rules=(rule,),
        previous_confirmed=True,
        next_confirmed=True,
    )
    result = evaluate(problem)
    assert result.individuals[0].work_minutes == 1080
    assert [issue.date for issue in result.issues if issue.rule_id == "max-days"] == ["2027-01-31"]

    limited_target = replace(
        target, employment_start_date="2026-12-31", employment_end_date="2027-01-01"
    )
    candidate = replace(problem, targets=(limited_target,), assignments=assignments[:1])

    class NeverStop:
        def is_stop_requested(self) -> bool:
            return False

    def solve(candidate_problem: ShiftProblem) -> str:
        return (
            CpSatShiftSolver()
            .solve(
                candidate_problem,
                GenerationOptions(date(2027, 1, 1), False),
                GenerationParameters(2, 1, 1, 0, default_objective_weights()),
                lambda _: None,
                NeverStop(),
            )
            .status
        )

    assert solve(candidate) in {"OPTIMAL", "FEASIBLE"}
    counted_previous = replace(previous, counts_consecutive_days=True)
    assert (
        solve(
            replace(
                candidate,
                assignments=(replace(assignments[0], boundary_shift_type=counted_previous),),
            )
        )
        == "INFEASIBLE"
    )
    ordinary = _canonical(assignments[1])
    boundary = _canonical(assignments[0])
    assert isinstance(ordinary, dict) and "boundary_shift_type" not in ordinary
    assert isinstance(boundary, dict) and "boundary_shift_type" in boundary


def test_sequence_forbidden_is_reported_but_missing_required_following_is_not() -> None:
    target = _target(employment_end="2027-01-02")
    forbidden = ConstraintRule(
        "forbidden",
        "sequence_forbidden",
        "all",
        None,
        "required",
        None,
        True,
        0,
        None,
        (("previous", "day"), ("following", "off")),
    )
    forbidden_result = evaluate(
        _problem(
            targets=(target,),
            assignments=(
                ProblemAssignment("target-1", "2027-01-01", "day"),
                ProblemAssignment("target-1", "2027-01-02", "off"),
            ),
            rules=(forbidden,),
        )
    )
    assert any(item.rule_id == "forbidden" for item in forbidden_result.issues)

    required = replace(forbidden, constraint_rule_id="required", rule_type="sequence")
    required_result = evaluate(
        _problem(
            targets=(target,),
            assignments=(ProblemAssignment("target-1", "2027-01-01", "day"),),
            rules=(required,),
        )
    )
    assert not any(item.rule_id == "required" for item in required_result.issues)


def test_multi_day_sequence_pattern_supports_multiple_shift_types_per_step() -> None:
    target = _target(employment_end="2027-01-05")
    rule = ConstraintRule(
        "harsh-pattern",
        "sequence_forbidden",
        "all",
        None,
        "preferred",
        3,
        True,
        0,
        None,
        (
            ("step_0", "night"),
            ("step_1", "off"),
            ("step_2", "night"),
            ("step_3", "off"),
            ("step_4", "day"),
            ("step_4", "night"),
        ),
    )
    result = evaluate(
        _problem(
            targets=(target,),
            shifts=(_shift("night"), _shift("day"), _off_shift()),
            assignments=(
                ProblemAssignment("target-1", "2027-01-01", "night"),
                ProblemAssignment("target-1", "2027-01-02", "off"),
                ProblemAssignment("target-1", "2027-01-03", "night"),
                ProblemAssignment("target-1", "2027-01-04", "off"),
                ProblemAssignment("target-1", "2027-01-05", "day"),
            ),
            rules=(rule,),
        )
    )

    issue = next(item for item in result.issues if item.rule_id == "harsh-pattern")
    assert (issue.date, issue.quantity, issue.priority) == ("2027-01-05", 1, 3)


def test_unconfirmed_previous_boundary_does_not_extend_consecutive_run() -> None:
    target = _target(employment_start="2026-12-01", employment_end="2027-01-02")
    rule = ConstraintRule(
        "max-days",
        "max_consecutive_days",
        "all",
        None,
        "required",
        None,
        True,
        0,
        2,
    )
    result = evaluate(
        _problem(
            targets=(target,),
            assignments=(
                ProblemAssignment("target-1", "2026-12-31", "day", is_boundary=True),
                ProblemAssignment("target-1", "2027-01-01", "day"),
                ProblemAssignment("target-1", "2027-01-02", "day"),
            ),
            rules=(rule,),
        )
    )
    assert not any(item.rule_id == "max-days" for item in result.issues)


def test_dst_transition_is_reported_for_injected_timezone() -> None:
    spring_shift = _shift("spring", start=90, end=210, credit=120)
    target = _target(employment_start="2027-03-14", employment_end="2027-03-14")
    problem = replace(
        _problem(
            targets=(target,),
            shifts=(spring_shift,),
            assignments=(ProblemAssignment("target-1", "2027-01-01", "spring"),),
        ),
        target_month="2027-03",
        days=tuple(
            replace(item, calendar_date=f"2027-03-{index:02}")
            for index, item in enumerate(
                _problem().days[:31],
                start=1,
            )
        ),
        timezone_name="America/New_York",
        assignments=(ProblemAssignment("target-1", "2027-03-14", "spring"),),
    )
    result = evaluate(problem)
    assert any("サマータイム" in item.message for item in result.warnings)


def test_nonexistent_dst_wall_time_is_reported() -> None:
    gap_shift = _shift("gap", start=150, end=210, credit=60)
    target = _target(employment_start="2027-03-14", employment_end="2027-03-14")
    base = _problem(
        targets=(target,),
        shifts=(gap_shift,),
        timezone_name="America/New_York",
        assignments=(ProblemAssignment("target-1", "2027-03-14", "gap"),),
    )
    problem = replace(
        base,
        target_month="2027-03",
        days=tuple(
            replace(item, calendar_date=f"2027-03-{index:02}")
            for index, item in enumerate(base.days, start=1)
        ),
    )
    result = evaluate(problem)
    assert any("存在しない / 重複する時刻" in item.message for item in result.warnings)


def test_dst_fall_back_and_boundary_overnight_shift_are_reported() -> None:
    target = _target(employment_start=None, employment_end=None)
    ambiguous = _shift("ambiguous", start=90, end=150, credit=60)
    base = _problem(
        targets=(target,),
        shifts=(ambiguous,),
        assignments=(ProblemAssignment("target-1", "2027-11-07", "ambiguous"),),
        timezone_name="America/New_York",
    )
    problem = replace(
        base,
        target_month="2027-11",
        days=tuple(
            replace(item, calendar_date=f"2027-11-{index:02}")
            for index, item in enumerate(base.days[:30], start=1)
        ),
    )
    result = evaluate(problem)
    dst_dates = {item.date for item in result.warnings if "サマータイム" in item.message}
    assert "2027-11-07" in dst_dates

    boundary_shift = _shift("boundary-night", start=1380, end=1560, credit=180)
    boundary_base = _problem(
        targets=(target,),
        shifts=(boundary_shift,),
        assignments=(
            ProblemAssignment("target-1", "2008-05-31", "boundary-night", is_boundary=True),
        ),
        previous_confirmed=True,
        timezone_name="Africa/Casablanca",
    )
    boundary_problem = replace(
        boundary_base,
        target_month="2008-06",
        days=tuple(
            replace(item, calendar_date=f"2008-06-{index:02}")
            for index, item in enumerate(boundary_base.days[:30], start=1)
        ),
    )
    boundary_result = evaluate(boundary_problem)
    assert any(
        item.date == "2008-05-31" and "サマータイム" in item.message
        for item in boundary_result.warnings
    )


def test_evaluator_reports_assignment_integrity_and_inactive_staff() -> None:
    target = replace(_target(), staff_is_active=False)
    result = evaluate(
        _problem(
            targets=(target,),
            assignments=(
                ProblemAssignment("target-1", "2027-01-01", "day"),
                ProblemAssignment("target-1", "2027-01-01", "off"),
                ProblemAssignment("target-1", "2027-01-02", "missing"),
                ProblemAssignment("target-1", "2027-01-03", "day"),
                ProblemAssignment("unknown", "2027-01-01", "day"),
                ProblemAssignment("target-1", "2027-02-01", "day"),
            ),
        )
    )
    messages = {item.message for item in result.issues}
    assert "同じ対象者・日付に複数の割当があります。" in messages
    assert "割当の勤務種類が写しにありません。" in messages
    assert "在籍期間外の日付に割当があります。" in messages
    assert "対象月外の日付に割当があります。" in messages
    assert "割当の対象者が写しにありません。" in messages
    assert "担当者が無効化されています。" in messages
    assert any(item.message == "在籍期間内の割当が空欄です。" for item in result.issues)


def test_fixed_leave_unavailability_and_personal_preference_rules() -> None:
    target = _target(
        employment_start="2026-12-01",
        employment_end="2027-01-02",
        preferences=(("day", "avoid"), ("off", "normal")),
    )
    unavailable = ProblemRequest(
        "target-1", "unavailable", "2027-01-01", "unavailable", None, 600, 660, None
    )
    overnight_unavailable = ProblemRequest(
        "target-1", "overnight", "2027-01-01", "unavailable", None, 1380, 1500, None
    )
    fixed_leave = ProblemRequest(
        "target-1", "fixed", "2027-01-02", "fixed_leave", "off", None, None, None
    )
    preference_rule = ConstraintRule(
        "preference",
        "preference",
        "all",
        None,
        "preferred",
        2,
        True,
        0,
        None,
    )
    result = evaluate(
        _problem(
            targets=(target,),
            assignments=(
                ProblemAssignment("target-1", "2026-12-31", "day", is_boundary=True),
                ProblemAssignment("target-1", "2027-01-01", "day"),
                ProblemAssignment("target-1", "2027-01-02", "midnight"),
            ),
            shifts=(_shift("day"), _off_shift(), _shift("midnight", start=0, end=60, credit=60)),
            requests=(unavailable, overnight_unavailable, fixed_leave),
            rules=(preference_rule,),
            previous_confirmed=True,
        )
    )
    assert any(item.message == "固定希望と割当が一致しません。" for item in result.issues)
    overlaps = [
        item
        for item in result.issues
        if item.message == "勤務不可の時間帯と割当の拘束時間が重なっています。"
        and item.quantity == 60
    ]
    assert len(overlaps) == 2
    assert any(item.rule_id == "preference" for item in result.issues)
    matched_fixed_leave = evaluate(
        _problem(
            targets=(target,),
            assignments=(ProblemAssignment("target-1", "2027-01-02", "off"),),
            requests=(fixed_leave,),
        )
    )
    assert not any(
        item.message == "固定希望と割当が一致しません。" for item in matched_fixed_leave.issues
    )

    daily_preference = ProblemRequest(
        "target-1", "want-day", "2027-01-01", "shift_type_want", "day", None, None, "high"
    )
    preference_result = evaluate(
        _problem(
            targets=(replace(target, employment_end_date="2027-01-01"),),
            assignments=(ProblemAssignment("target-1", "2027-01-01", "day"),),
            requests=(daily_preference,),
        )
    )
    assert preference_result.individuals[0].avoided_shift_count == 0


def test_part_availability_requires_full_containment_and_allows_nonworking_types() -> None:
    conditions = replace(
        _regular_conditions(),
        condition_type="part",
        part_method="regular",
    )
    target = _target(
        employment_start="2027-01-01",
        employment_end="2027-01-01",
        conditions=conditions,
        availability=(ProblemAvailability(4, 600, 960),),
    )
    result = evaluate(
        _problem(
            targets=(target,),
            assignments=(ProblemAssignment("target-1", "2027-01-01", "day"),),
        )
    )
    assert any(
        item.message == "割当の拘束時間が常設の勤務可能時間帯に含まれません。"
        for item in result.issues
    )

    containing_target = replace(target, availability=(ProblemAvailability(4, 500, 1100),))
    contained = evaluate(
        _problem(
            targets=(containing_target,),
            assignments=(ProblemAssignment("target-1", "2027-01-01", "day"),),
        )
    )
    assert not any(
        item.message == "割当の拘束時間が常設の勤務可能時間帯に含まれません。"
        for item in contained.issues
    )

    nonworking = evaluate(
        _problem(
            targets=(target,),
            assignments=(ProblemAssignment("target-1", "2027-01-01", "off"),),
        )
    )
    assert not any(
        item.message == "割当の拘束時間が常設の勤務可能時間帯に含まれません。"
        for item in nonworking.issues
    )


def test_requested_day_only_part_requires_a_matching_availability_request() -> None:
    target = _target(
        employment_start="2027-01-01",
        employment_end="2027-01-01",
        conditions=replace(
            _regular_conditions(),
            condition_type="part",
            part_method="requested_days_only",
        ),
    )
    assignment = ProblemAssignment("target-1", "2027-01-01", "day")
    no_request = evaluate(_problem(targets=(target,), assignments=(assignment,)))
    assert any(
        item.message == "希望日のみ方式の対象日に勤務可能時間帯がありません。"
        for item in no_request.issues
    )
    request = ProblemRequest(
        "target-1", "available", "2027-01-01", "part_available", None, 600, 960, None
    )
    with_request = evaluate(
        _problem(targets=(target,), assignments=(assignment,), requests=(request,))
    )
    assert any(
        item.message == "割当の拘束時間が希望日の勤務可能時間帯に含まれません。"
        for item in with_request.issues
    )
    containing_request = replace(request, start_minute=500, end_minute=1100)
    contained = evaluate(
        _problem(
            targets=(target,),
            assignments=(assignment,),
            requests=(containing_request,),
        )
    )
    assert not any(
        item.message == "割当の拘束時間が希望日の勤務可能時間帯に含まれません。"
        for item in contained.issues
    )
    later_date = "2027-01-19"
    later_evaluation = evaluate(
        _problem(
            targets=(replace(target, employment_end_date=later_date),),
            assignments=(replace(assignment, assignment_date=later_date),),
            requests=(
                replace(
                    request,
                    request_date=later_date,
                    start_minute=18 * 1440 + 480,
                    end_minute=18 * 1440 + 1020,
                ),
            ),
        )
    )
    assert not any(
        item.message == "割当の拘束時間が希望日の勤務可能時間帯に含まれません。"
        for item in later_evaluation.issues
    )


def test_monthly_limits_and_fixed_days_off_keep_required_strength() -> None:
    conditions = replace(
        _regular_conditions(),
        condition_strength="preferred",
        regular_hours_range_enabled=True,
        regular_hours_min_minutes=1080,
        regular_hours_max_minutes=1200,
        regular_hours_target_enabled=True,
        regular_hours_target_minutes=600,
        regular_hours_tolerance_minutes=60,
        regular_days_range_enabled=True,
        regular_days_min=3,
        regular_days_max=3,
        fixed_days_off_enabled=True,
        fixed_days_off=2,
        monthly_public_work_limit=0,
    )
    target = _target(
        employment_start="2027-01-01",
        employment_end="2027-01-02",
        conditions=conditions,
        preferences=(("day", "normal"), ("public", "normal"), ("off", "normal")),
    )
    public = replace(_shift("public"), counts_as_public_work=True)
    result = evaluate(
        _problem(
            targets=(target,),
            shifts=(_shift("day"), _off_shift(), public),
            assignments=(
                ProblemAssignment("target-1", "2027-01-01", "day"),
                ProblemAssignment("target-1", "2027-01-02", "public"),
            ),
        )
    )
    assert (
        result.individuals[0].workday_units,
        result.individuals[0].days_off,
        result.individuals[0].public_work_days,
    ) == (4, 0, 1)
    fixed_days = next(item for item in result.issues if "所定公休数" in item.message)
    assert fixed_days.category == "required"
    assert any("月間公出上限" in item.message for item in result.issues)
    assert any(
        "月間就業時間が下限" in item.message and item.category == "preferred"
        for item in result.issues
    )
    assert any(
        "就業時間の目標を許容幅の上限" in item.message and item.quantity == 300
        for item in result.issues
    )
    assert any("月間就業日数が下限" in item.message for item in result.issues)


def test_monthly_range_upper_bounds_obey_required_strength() -> None:
    conditions = replace(
        _regular_conditions(),
        condition_strength="required",
        regular_hours_range_enabled=True,
        regular_hours_min_minutes=0,
        regular_hours_max_minutes=300,
        regular_days_range_enabled=True,
        regular_days_min=0,
        regular_days_max=0,
    )
    target = _target(
        employment_end="2027-01-01",
        conditions=conditions,
    )
    result = evaluate(
        _problem(
            targets=(target,),
            assignments=(ProblemAssignment("target-1", "2027-01-01", "day"),),
        )
    )
    assert any(
        "月間就業時間が上限" in item.message and item.category == "required"
        for item in result.issues
    )
    assert any(
        "月間就業日数が上限" in item.message and item.category == "required"
        for item in result.issues
    )


def test_part_monthly_and_weekly_hour_limits_use_integer_minutes() -> None:
    conditions = replace(
        _regular_conditions(),
        condition_type="part",
        part_method="regular",
        part_monthly_hours_limit_minutes=600,
        part_weekly_hours_limit_minutes=600,
    )
    target = _target(
        employment_start="2027-01-01",
        employment_end="2027-01-02",
        conditions=conditions,
    )
    result = evaluate(
        _problem(
            targets=(target,),
            assignments=(
                ProblemAssignment("target-1", "2027-01-01", "day"),
                ProblemAssignment("target-1", "2027-01-02", "day"),
            ),
        )
    )
    assert any("パートの月間就業時間上限" in item.message for item in result.issues)
    assert any("パートの週上限時間" in item.message for item in result.issues)


def test_part_weekly_hours_include_confirmed_previous_month_carry() -> None:
    target = _target(
        employment_start=None,
        employment_end=None,
        conditions=replace(
            _regular_conditions(),
            condition_type="part",
            part_method="regular",
            part_weekly_hours_limit_minutes=600,
        ),
    )
    previous = _shift("previous", start=1320, end=1800, credit=0, next_credit=360)
    current = _shift("current", credit=300, next_credit=0)
    result = evaluate(
        _problem(
            targets=(target,),
            shifts=(previous, current),
            assignments=(
                ProblemAssignment("target-1", "2026-12-31", "previous", is_boundary=True),
                ProblemAssignment("target-1", "2027-01-01", "current"),
            ),
            previous_confirmed=True,
        )
    )
    weekly_limit = next(item for item in result.issues if "パートの週上限時間" in item.message)
    assert weekly_limit.quantity == 60


def test_sequence_qualification_and_same_type_rules_include_previous_month() -> None:
    target = _target(
        employment_start="2026-12-01",
        employment_end="2027-01-02",
        preferences=(("day", "avoid"), ("off", "normal")),
    )
    rules = (
        ConstraintRule(
            "sequence",
            "sequence",
            "all",
            None,
            "required",
            None,
            True,
            0,
            None,
            (("previous", "day"), ("following", "off")),
        ),
        ConstraintRule(
            "max-same",
            "max_consecutive_shift_type",
            "all",
            None,
            "required",
            None,
            True,
            1,
            1,
            (("shift_type", "day"),),
        ),
        ConstraintRule(
            "qualification",
            "qualification",
            "all",
            None,
            "required",
            None,
            True,
            2,
            None,
            (("shift_type", "day"),),
            (("attribute", "license"),),
        ),
        ConstraintRule(
            "preference",
            "preference",
            "all",
            None,
            "preferred",
            1,
            True,
            3,
            None,
        ),
    )
    result = evaluate(
        _problem(
            targets=(target,),
            assignments=(
                ProblemAssignment("target-1", "2026-12-31", "day", is_boundary=True),
                ProblemAssignment("target-1", "2027-01-01", "day"),
                ProblemAssignment("target-1", "2027-01-02", "day"),
            ),
            rules=rules,
            previous_confirmed=True,
        )
    )
    assert any(item.rule_id == "sequence" and item.date == "2027-01-01" for item in result.issues)
    assert any(item.rule_id == "max-same" and item.date == "2027-01-01" for item in result.issues)
    assert any(item.rule_id == "qualification" for item in result.issues)
    assert any(item.rule_id == "preference" for item in result.issues)


def test_combination_include_requires_both_attributes_in_same_work_interval() -> None:
    target = _target(attributes=frozenset({"source"}))
    rule = ConstraintRule(
        "include",
        "combination_include",
        "all",
        None,
        "required",
        None,
        True,
        0,
        None,
        attribute_refs=(("source", "source"), ("required", "required")),
    )
    result = evaluate(
        _problem(
            targets=(target,),
            assignments=(ProblemAssignment("target-1", "2027-01-01", "day"),),
            rules=(rule,),
        )
    )
    issue = next(item for item in result.issues if item.rule_id == "include")
    assert issue.interval_start == 540
    assert issue.interval_end == 1020
    scoped_rule = replace(
        rule,
        constraint_rule_id="scoped-include",
        target_scope="employment_category",
        target_id="another-category",
    )
    scoped = evaluate(
        _problem(
            targets=(target,),
            assignments=(ProblemAssignment("target-1", "2027-01-01", "day"),),
            rules=(scoped_rule,),
        )
    )
    assert not any(item.rule_id == "scoped-include" for item in scoped.issues)


def test_support_does_not_satisfy_combination_include_and_counts_attribute_staffing() -> None:
    target = _target(
        employment_end="2027-01-01",
        attributes=frozenset({"source"}),
    )
    include = ConstraintRule(
        "include",
        "combination_include",
        "all",
        None,
        "required",
        None,
        True,
        0,
        None,
        attribute_refs=(("source", "source"), ("required", "required")),
    )
    support = ProblemSupportSlot(
        "support",
        "2027-01-01",
        540,
        1020,
        1,
        "confirmed",
        frozenset({"required", "license"}),
    )
    base = _problem(
        targets=(target,),
        assignments=(ProblemAssignment("target-1", "2027-01-01", "day"),),
        supports=(support,),
        staffing_minimum=1,
        rules=(include,),
    )
    days = (
        replace(
            base.days[0],
            attribute_requirements=(StaffingAttributeRequirement("license", 18, 1),),
        ),
        *base.days[1:],
    )
    result = evaluate(replace(base, days=days))
    point = next(
        item
        for item in result.staffing
        if item.date == "2027-01-01"
        and item.interval_index == 18
        and item.attribute_id == "license"
    )
    assert (point.confirmed_support, point.shortage) == (1, 0)
    assert any(item.rule_id == "include" for item in result.issues)

    exclude = ConstraintRule(
        "exclude",
        "combination_exclude",
        "all",
        None,
        "required",
        None,
        True,
        0,
        0,
        attribute_refs=(("member", "source"),),
    )
    support_only = evaluate(_problem(targets=(target,), rules=(exclude,), supports=(support,)))
    assert not any(item.rule_id == "exclude" for item in support_only.issues)


def test_unknown_support_attribute_counts_only_toward_general_staffing() -> None:
    target = _target(employment_end="2027-01-01")
    support = ProblemSupportSlot(
        "support",
        "2027-01-01",
        540,
        570,
        1,
        "confirmed",
        frozenset({"not-in-snapshot"}),
    )
    base = _problem(
        targets=(target,),
        staffing_minimum=1,
        supports=(support,),
    )
    days = (
        replace(
            base.days[0],
            attribute_requirements=(StaffingAttributeRequirement("license", 18, 1),),
        ),
        *base.days[1:],
    )
    result = evaluate(replace(base, days=days))
    general = next(
        item
        for item in result.staffing
        if item.date == "2027-01-01" and item.interval_index == 18 and item.attribute_id is None
    )
    attribute = next(
        item
        for item in result.staffing
        if item.date == "2027-01-01"
        and item.interval_index == 18
        and item.attribute_id == "license"
    )
    assert general.confirmed_support == 1
    assert attribute.confirmed_support == 0
    assert attribute.shortage == 1


def test_constraint_scope_and_inactive_flag_filter_rules() -> None:
    target = _target(
        employment_end="2027-01-02",
        attributes=frozenset({"license"}),
    )
    common = ("max_consecutive_shift_type", "required", None, True)
    rules = (
        ConstraintRule(
            "all",
            common[0],
            "all",
            None,
            common[1],
            common[2],
            common[3],
            0,
            1,
            (("shift_type", "day"),),
        ),
        ConstraintRule(
            "category",
            common[0],
            "employment_category",
            "category-regular",
            common[1],
            common[2],
            common[3],
            1,
            1,
            (("shift_type", "day"),),
        ),
        ConstraintRule(
            "attribute",
            common[0],
            "attribute",
            "license",
            common[1],
            common[2],
            common[3],
            2,
            1,
            (("shift_type", "day"),),
        ),
        ConstraintRule(
            "other-person",
            common[0],
            "individual",
            "another-target",
            common[1],
            common[2],
            common[3],
            3,
            1,
            (("shift_type", "day"),),
        ),
        ConstraintRule(
            "inactive",
            common[0],
            "all",
            None,
            common[1],
            common[2],
            False,
            4,
            1,
            (("shift_type", "day"),),
        ),
    )
    result = evaluate(
        _problem(
            targets=(target,),
            assignments=(
                ProblemAssignment("target-1", "2027-01-01", "day"),
                ProblemAssignment("target-1", "2027-01-02", "day"),
            ),
            rules=rules,
        )
    )
    rule_ids = {item.rule_id for item in result.issues}
    assert {"all", "category", "attribute"} <= rule_ids
    assert "other-person" not in rule_ids
    assert "inactive" not in rule_ids


def test_staffing_support_distinguishes_confirmed_unconfirmed_and_cancelled() -> None:
    def support(status: str) -> ProblemSupportSlot:
        return ProblemSupportSlot(
            status,
            "2027-01-01",
            540,
            570,
            1,
            status,
            frozenset(),
        )

    target = _target(employment_end="2027-01-01")
    for status, expected_source, shortage in (
        ("confirmed", None, 0),
        ("unconfirmed", "unconfirmed_support", 0),
        ("cancelled", "cancelled_support", 1),
    ):
        result = evaluate(
            _problem(
                targets=(target,),
                staffing_minimum=1,
                supports=(support(status),),
            )
        )
        point = next(
            item
            for item in result.staffing
            if item.date == "2027-01-01" and item.interval_index == 18
        )
        assert (point.shortage_source, point.shortage) == (expected_source, shortage)
        if status == "unconfirmed":
            assert any("未確定の受入応援" in item.message for item in result.warnings)
        if status == "cancelled":
            assert any("中止された応援枠" in item.message for item in result.issues)


def test_staffing_reports_excess_without_reducing_base_requirement() -> None:
    target_a = _target("target-a", employment_end="2027-01-01")
    target_b = _target("target-b", employment_end="2027-01-01")
    support = ProblemSupportSlot(
        "support",
        "2027-01-01",
        540,
        570,
        1,
        "confirmed",
        frozenset(),
    )
    result = evaluate(
        _problem(
            targets=(target_a, target_b),
            assignments=(
                ProblemAssignment("target-a", "2027-01-01", "day"),
                ProblemAssignment("target-b", "2027-01-01", "day"),
            ),
            staffing_minimum=2,
            staffing_maximum=1,
            supports=(support,),
        )
    )
    point = next(
        item for item in result.staffing if item.date == "2027-01-01" and item.interval_index == 18
    )
    assert (point.minimum_staff, point.own_required, point.assigned_staff) == (2, 1, 2)
    assert (point.shortage, point.excess) == (0, 2)


def test_labor_warnings_apply_to_full_windows_and_skip_unconfirmed_edges() -> None:
    target = _target(
        employment_start=None,
        employment_end=None,
        conditions=replace(_regular_conditions(), condition_type="part", part_method="regular"),
    )
    warnings = (
        ProblemWarningRule("variable_working_hours_total", True, 60),
        ProblemWarningRule("weekly_legal_holiday", True, None),
        ProblemWarningRule("part_weekly_hours", True, 600),
    )
    assignments = tuple(ProblemAssignment("target-1", f"2027-01-{day:02}", "day") for day in (1, 2))
    problem = replace(
        _problem(targets=(target,), assignments=assignments),
        labor_law_warning_rules=warnings,
    )
    result = evaluate(problem)
    messages = {item.message for item in result.warnings}
    assert "変形労働時間制の月間総枠の基準を超えています。" in messages
    assert "週の法定休日が不足しています。" in messages
    assert "パートの週労働時間の警告基準を超えています。" in messages
    assert not any(
        item.message == "週の法定休日が不足しています。" and item.date == "2026-12-28"
        for item in result.warnings
    )


def test_disabled_labor_warning_and_windows_outside_employment_are_ignored() -> None:
    target = _target(
        employment_start="2027-01-02",
        employment_end="2027-01-05",
    )
    warnings = (
        ProblemWarningRule("variable_working_hours_total", False, 60),
        ProblemWarningRule("weekly_legal_holiday", True, None),
        ProblemWarningRule("part_weekly_hours", True, 60),
    )
    long_shift = _shift("long", start=0, end=1440, credit=4800)
    problem = replace(
        _problem(
            targets=(target,),
            shifts=(long_shift,),
            assignments=(ProblemAssignment("target-1", "2027-01-02", "long"),),
        ),
        labor_law_warning_rules=warnings,
    )
    result = evaluate(problem)
    assert not any(
        "変形労働時間制" in item.message
        or "法定休日" in item.message
        or "パートの週労働時間" in item.message
        for item in result.warnings
    )


def test_four_week_holiday_windows_follow_anchor_and_confirmation_boundaries() -> None:
    target = _target(employment_start=None, employment_end=None)
    warnings = (ProblemWarningRule("weekly_legal_holiday", True, None),)
    problem = replace(
        _problem(targets=(target,)),
        legal_holiday_mode="four_weeks",
        four_week_start_date="2026-12-01",
        labor_law_warning_rules=warnings,
        previous_month_confirmed=True,
        next_month_confirmed=True,
    )
    result = evaluate(problem)
    holiday_warnings = [
        item for item in result.warnings if item.message == "4週の法定休日が不足しています。"
    ]
    assert [item.date for item in holiday_warnings] == ["2026-12-29", "2027-01-26"]


def test_weekly_holiday_window_waits_for_next_month_confirmation() -> None:
    target = _target(employment_start=None, employment_end=None)
    base = _problem(
        targets=(target,),
        assignments=(
            ProblemAssignment("target-1", "2027-04-01", "day"),
            ProblemAssignment("target-1", "2027-04-02", "day"),
        ),
    )
    warnings = (ProblemWarningRule("weekly_legal_holiday", True, None),)
    problem = replace(
        base,
        target_month="2027-04",
        days=tuple(
            replace(item, calendar_date=f"2027-04-{index:02}")
            for index, item in enumerate(base.days[:30], start=1)
        ),
        labor_law_warning_rules=warnings,
        previous_month_confirmed=True,
    )
    unknown_next = evaluate(problem)
    assert not any(
        item.message == "週の法定休日が不足しています。" and item.date == "2027-04-26"
        for item in unknown_next.warnings
    )
    known_next = evaluate(replace(problem, next_month_confirmed=True))
    assert any(
        item.message == "週の法定休日が不足しています。" and item.date == "2027-04-26"
        for item in known_next.warnings
    )


def test_preference_balance_uses_request_weights_and_explains_exclusions() -> None:
    first = _target("target-1", employment_start=None, employment_end=None)
    second = _target("target-2", employment_start=None, employment_end=None)
    no_requests = _target("target-3", employment_start=None, employment_end=None)
    part = _target(
        "target-4",
        employment_start=None,
        employment_end=None,
        conditions=replace(_regular_conditions(), condition_type="part"),
    )
    rule = ConstraintRule(
        "preference-balance",
        "preference_fulfillment_balance",
        "all",
        None,
        "preferred",
        1,
        True,
        0,
        None,
    )
    requests = (
        ProblemRequest(
            "target-1", "want", "2027-01-01", "shift_type_want", "day", None, None, "high"
        ),
        ProblemRequest(
            "target-2", "avoid", "2027-01-01", "shift_type_avoid", "day", None, None, "high"
        ),
    )
    result = evaluate(
        _problem(
            targets=(first, second, no_requests, part),
            assignments=(
                ProblemAssignment("target-1", "2027-01-01", "day"),
                ProblemAssignment("target-2", "2027-01-01", "day"),
            ),
            requests=requests,
            rules=(rule,),
        )
    )
    balance = next(item for item in result.balances if item.rule_id == "preference-balance")
    assert balance.range_per_mille == 1000
    assert {item.per_mille for item in balance.values} == {0, 1000}
    exclusions = {item.target_id: item.reason for item in balance.excluded}
    assert exclusions["target-3"] == "努力目標の希望がありません"
    assert exclusions["target-4"] == "正社員型の対象外"


def test_balance_metrics_use_integer_per_mille_and_explain_exclusions() -> None:
    first_conditions = replace(
        _regular_conditions(),
        regular_hours_target_enabled=True,
        regular_hours_target_minutes=600,
    )
    second_conditions = replace(
        _regular_conditions(),
        regular_hours_target_enabled=True,
        regular_hours_target_minutes=480,
    )
    midpoint_conditions = replace(
        _regular_conditions(),
        regular_hours_range_enabled=True,
        regular_hours_min_minutes=300,
        regular_hours_max_minutes=900,
    )
    prescribed_conditions = replace(
        _regular_conditions(),
        prescribed_work_minutes=480,
    )
    zero_goal_conditions = replace(
        _regular_conditions(),
        regular_hours_target_enabled=True,
        regular_hours_target_minutes=0,
    )
    first = _target(
        "target-1",
        employment_start=None,
        employment_end=None,
        conditions=first_conditions,
    )
    second = _target(
        "target-2",
        employment_start=None,
        employment_end=None,
        conditions=second_conditions,
    )
    partial = _target(
        "target-3",
        employment_start="2027-01-02",
        employment_end=None,
        conditions=first_conditions,
    )
    no_goal = _target("target-4", employment_start=None, employment_end=None)
    midpoint = _target(
        "target-5",
        employment_start=None,
        employment_end=None,
        conditions=midpoint_conditions,
    )
    prescribed = _target(
        "target-6",
        employment_start=None,
        employment_end=None,
        conditions=prescribed_conditions,
    )
    zero_goal = _target(
        "target-7",
        employment_start=None,
        employment_end=None,
        conditions=zero_goal_conditions,
    )
    rule = ConstraintRule(
        "hours-balance",
        "work_hours_balance",
        "employment_category",
        "category-regular",
        "preferred",
        2,
        True,
        0,
        None,
    )
    result = evaluate(
        _problem(
            targets=(first, second, partial, no_goal, midpoint, prescribed, zero_goal),
            assignments=(ProblemAssignment("target-1", "2027-01-01", "day"),),
            rules=(rule,),
        )
    )
    balance = next(item for item in result.balances if item.rule_id == "hours-balance")
    assert balance.range_per_mille == 800
    assert {item.per_mille for item in balance.values} == {0, 800}
    denominators = {item.target_id: item.denominator for item in balance.values}
    assert denominators["target-5"] == 600
    assert denominators["target-6"] == 480
    exclusions = {item.target_id: item.reason for item in balance.excluded}
    assert exclusions["target-3"] == "対象月の一部のみ在籍"
    assert exclusions["target-4"] == "就業時間の目標値がありません"
    assert exclusions["target-7"] == "就業時間の目標値が 0 分です"
