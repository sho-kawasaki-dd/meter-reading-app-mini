"""自動生成モデルの架空試料を作る。"""

from __future__ import annotations

import random
from dataclasses import replace
from datetime import date, timedelta

from shift_mini.core.calendar_contracts import StaffingAttributeRequirement
from shift_mini.core.constraint_contracts import ConstraintRule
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
)

STANDARD_SEED = 202701

_SHIFT_DEFINITIONS = (
    ("day", "日勤", 480, 1020, 480, 0, True, False, False, False, True, True),
    ("night", "夜勤", 1020, 1980, 180, 420, True, False, False, False, True, True),
    ("resident", "宿直", 1020, 2460, 420, 540, True, False, False, False, True, True),
    ("post_rest", "明休", None, None, 0, 0, False, True, True, False, False, True),
    ("post_work", "明残", 480, 1020, 480, 0, True, False, False, False, True, True),
    ("holiday", "公休", None, None, 0, 0, False, True, True, False, False, True),
    ("public", "公出", 480, 1020, 480, 0, True, True, True, True, False, True),
    ("paid", "有休", None, None, 480, 0, False, True, False, False, False, False),
    ("half_am", "半休・午前", 780, 1020, 240, 0, True, False, False, False, False, False),
    ("half_pm", "半休・午後", 480, 720, 240, 0, True, False, False, False, False, False),
    ("special", "特休", None, None, 480, 0, False, True, False, False, False, False),
    ("training", "研修", 540, 1020, 480, 0, False, False, False, False, True, False),
    ("dispatch", "派遣応援", 480, 1020, 480, 0, False, False, False, False, True, False),
)


def build_shift_types() -> tuple[ProblemShiftType, ...]:
    output: list[ProblemShiftType] = []
    for (
        identifier,
        name,
        start,
        end,
        credited_start,
        credited_next_day,
        consecutive,
        legal_holiday,
        day_off,
        public_work,
        staffed,
        auto_assignable,
    ) in _SHIFT_DEFINITIONS:
        intervals = tuple(
            tuple(
                start is not None
                and end is not None
                and start <= offset * 1440 + index * 30
                and offset * 1440 + (index + 1) * 30 <= end
                for index in range(48)
            )
            for offset in (0, 1)
        )
        output.append(
            ProblemShiftType(
                identifier,
                name,
                start is not None,
                start,
                end,
                credited_start,
                credited_next_day,
                2 if consecutive else 0,
                consecutive,
                legal_holiday,
                day_off,
                public_work,
                identifier in {"paid", "half_am", "half_pm", "special"},
                staffed,
                (intervals[0], intervals[1]),
                (),
                identifier == "holiday",
                auto_assignable,
            )
        )
    return tuple(output)


def build_problem(
    *,
    target_count: int = 3,
    employed_days: int = 7,
    assignments: tuple[ProblemAssignment, ...] = (),
    requests: tuple[ProblemRequest, ...] = (),
    rules: tuple[ConstraintRule, ...] = (),
    supports: tuple[ProblemSupportSlot, ...] = (),
    public_work_auto_assignment: bool = True,
    monthly_conditions: ProblemMonthlyConditions | None = None,
    attributes: tuple[frozenset[str], ...] | None = None,
    availability: tuple[ProblemAvailability, ...] = (),
) -> ShiftProblem:
    shift_types = build_shift_types()
    rng = random.Random(STANDARD_SEED)
    qualified_targets = set(rng.sample(range(target_count), max(1, target_count // 3)))
    target_attributes = attributes or tuple(
        frozenset({"qualification"}) if index in qualified_targets else frozenset()
        for index in range(target_count)
    )
    targets = tuple(
        ProblemTarget(
            f"target-{index + 1}",
            f"month-target-{index + 1}",
            f"staff-{index + 1}",
            f"staff-{index + 1}",
            "regular",
            "2027-01-01",
            f"2027-01-{employed_days:02}",
            target_attributes[index],
            tuple((item.shift_type_id, "normal") for item in shift_types),
            availability,
            monthly_conditions or _regular_conditions(),
            True,
            public_work_auto_assignment,
        )
        for index in range(target_count)
    )
    days: list[ProblemDay] = []
    for day_index in range(1, 32):
        minimum = [0] * 48
        maximum: list[int | None] = [None] * 48
        if day_index <= employed_days:
            minimum[18:34] = [1] * 16
            maximum[18:34] = [target_count] * 16
        days.append(
            ProblemDay(
                f"2027-01-{day_index:02}",
                "weekday",
                False,
                None,
                tuple(minimum),
                tuple(maximum),
                tuple(
                    StaffingAttributeRequirement(
                        attribute,
                        interval,
                        int(
                            attribute == "qualification"
                            and day_index <= employed_days
                            and 18 <= interval < 34
                        ),
                    )
                    for attribute in sorted(
                        {identifier for item in targets for identifier in item.attribute_ids}
                    )
                    for interval in range(48)
                ),
            )
        )
    return ShiftProblem(
        "2027-01",
        "Asia/Tokyo",
        "split",
        1,
        (("high", 3), ("medium", 2), ("low", 1)),
        0,
        "weekly_one",
        None,
        tuple(days),
        shift_types,
        targets,
        rules,
        (
            ProblemWarningRule("variable_working_hours_total", False, None),
            ProblemWarningRule("weekly_legal_holiday", False, None),
            ProblemWarningRule("part_weekly_hours", False, None),
        ),
        assignments,
        requests,
        supports,
        False,
        False,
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


def with_conditions(
    problem: ShiftProblem, target_index: int, conditions: ProblemMonthlyConditions
) -> ShiftProblem:
    targets = list(problem.targets)
    targets[target_index] = replace(targets[target_index], monthly_conditions=conditions)
    return replace(problem, targets=tuple(targets))


def build_small_problem() -> ShiftProblem:
    return build_problem(target_count=3, employed_days=7)


def build_standard_problem() -> ShiftProblem:
    problem = build_problem(target_count=30, employed_days=31)
    rng = random.Random(STANDARD_SEED)
    qualified_regular = set(rng.sample(range(22), 12))
    qualified_part = set(rng.sample(range(22, 30), 2))
    all_shift_ids = tuple(item.shift_type_id for item in problem.shift_types)
    requests = [
        ProblemRequest(
            "target-1",
            "fixed-post-rest",
            "2027-01-01",
            "fixed_leave",
            "post_rest",
            None,
            None,
            None,
        ),
        ProblemRequest(
            "target-3", "fixed-paid-3", "2027-01-04", "fixed_leave", "paid", None, None, None
        ),
        ProblemRequest(
            "target-8", "fixed-special", "2027-01-08", "fixed_leave", "special", None, None, None
        ),
        ProblemRequest(
            "target-12", "fixed-half-pm", "2027-01-19", "fixed_leave", "half_pm", None, None, None
        ),
    ]
    targets: list[ProblemTarget] = []
    part_available_days = (5, 7, 12, 14, 19, 21, 26, 28)
    for index, base_target in enumerate(problem.targets):
        number = index + 1
        is_part = number >= 23
        requested_only = number >= 27
        allowed_shifts = ("day", "half_am", "half_pm", "holiday") if is_part else all_shift_ids
        preferred = (
            ("day",) if is_part else ("day", "post_work") if number % 3 else ("resident", "night")
        )
        preferences = tuple(
            (shift_id, "normal" if shift_id in preferred else "avoid")
            for shift_id in allowed_shifts
        )
        attributes: set[str] = set()
        if index in qualified_regular if not is_part else index in qualified_part:
            attributes.add("qualification")
        if number in {19, 22}:
            attributes.add("newcomer")
        if number in {1, 8}:
            attributes.add("mentor")

        conditions = _regular_conditions()
        if is_part:
            conditions = replace(
                conditions,
                condition_type="part",
                part_method="requested_days_only" if requested_only else "regular",
                part_monthly_hours_limit_minutes=(96 if number <= 26 else 72) * 60,
                part_weekly_hours_limit_minutes=(24 if number <= 26 else 18) * 60,
                prescribed_work_minutes=(80 if number <= 26 else 60) * 60,
            )
            availability = (
                ()
                if requested_only
                else tuple(ProblemAvailability(weekday, 480, 1020) for weekday in range(5))
            )
        else:
            target_minutes = (90 if number == 22 else 160) * 60
            conditions = replace(
                conditions,
                prescribed_work_minutes=target_minutes,
                regular_hours_target_enabled=True,
                regular_hours_target_minutes=target_minutes,
                regular_hours_tolerance_minutes=0,
            )
            if number <= 14 or number == 22:
                fixed_days_off = 6 if number == 22 else 9
                conditions = replace(
                    conditions,
                    fixed_days_off_enabled=True,
                    fixed_days_off=fixed_days_off,
                    prescribed_days_off=fixed_days_off,
                )
            elif number <= 18:
                conditions = replace(
                    conditions,
                    regular_hours_range_enabled=True,
                    regular_hours_min_minutes=150 * 60,
                    regular_hours_max_minutes=180 * 60,
                )
            else:
                conditions = replace(
                    conditions,
                    regular_days_range_enabled=True,
                    regular_days_min=19,
                    regular_days_max=24,
                )
            availability = ()

        targets.append(
            replace(
                base_target,
                employment_category_id="part" if is_part else "regular",
                employment_start_date="2027-01-10" if number == 22 else "2026-12-01",
                employment_end_date="2027-01-31",
                attribute_ids=frozenset(attributes),
                shift_type_preferences=preferences,
                availability=availability,
                monthly_conditions=conditions,
                public_work_auto_assignment=True,
            )
        )

        request_day = date(2027, 1, 2 + (index * 3) % 25)
        priority = "low" if index % 4 == 0 else "medium" if index % 2 == 0 else "high"
        requests.append(
            ProblemRequest(
                base_target.shift_target_id,
                f"day-off-{number}",
                request_day.isoformat(),
                "day_off",
                None,
                None,
                None,
                priority,
            )
        )
        requests.append(
            ProblemRequest(
                base_target.shift_target_id,
                f"shift-want-{number}",
                (request_day + timedelta(days=1)).isoformat(),
                "shift_type_want",
                preferred[0],
                None,
                None,
                "medium",
            )
        )
        if not is_part and index % 3 == 0:
            requests.append(
                ProblemRequest(
                    base_target.shift_target_id,
                    f"shift-avoid-{number}",
                    (request_day + timedelta(days=2)).isoformat(),
                    "shift_type_avoid",
                    "night",
                    None,
                    None,
                    "high",
                )
            )
        if requested_only:
            for day_number in part_available_days:
                target_date = date(2027, 1, day_number)
                start = (day_number - 1) * 1440 + 480
                requests.append(
                    ProblemRequest(
                        base_target.shift_target_id,
                        f"part-available-{number}-{day_number}",
                        target_date.isoformat(),
                        "part_available",
                        None,
                        start,
                        start + 540,
                        None,
                    )
                )
                requests.append(
                    ProblemRequest(
                        base_target.shift_target_id,
                        f"part-want-{number}-{day_number}",
                        target_date.isoformat(),
                        "shift_type_want",
                        "day",
                        None,
                        None,
                        "low",
                    )
                )

    days: list[ProblemDay] = []
    for day_number in range(1, 32):
        day = date(2027, 1, day_number)
        holiday = day.weekday() >= 5 or day_number in {1, 11}
        minimum: list[int] = []
        maximum: list[int | None] = []
        attribute_requirements: list[StaffingAttributeRequirement] = []
        for interval in range(48):
            hour = interval // 2
            if 8 <= hour < 17:
                required = 5 if holiday else 8
                qualified_required = 2
                maximum.append(required + 3)
            elif 17 <= hour < 22:
                required = 4 if holiday else 5
                qualified_required = 1
                maximum.append(required + 2)
            else:
                required = 2
                qualified_required = 1
                maximum.append(None)
            if day_number == 15 and hour in {18, 19}:
                required = 8
                if maximum[-1] is not None:
                    maximum[-1] = required + 2
            minimum.append(required)
            attribute_requirements.append(
                StaffingAttributeRequirement("qualification", interval, qualified_required)
            )
        days.append(
            ProblemDay(
                day.isoformat(),
                "holiday" if holiday else "weekday",
                holiday,
                None,
                tuple(minimum),
                tuple(maximum),
                tuple(attribute_requirements),
            )
        )

    previous_assignments: list[ProblemAssignment] = []
    for day_number in range(1, 32):
        day = date(2026, 12, day_number)
        for number, target in enumerate(targets, start=1):
            if target.employment_start_date == "2027-01-10":
                continue
            if target.monthly_conditions.condition_type == "part":
                weekdays = (
                    (0,)
                    if target.monthly_conditions.part_method == "requested_days_only"
                    else (0, 1, 2)
                )
                shift_id = "day" if day.weekday() in weekdays else "holiday"
            else:
                shift_id = (
                    "resident"
                    if day.day % 7 == number % 7
                    else "night"
                    if day.day % 11 == number % 11
                    else "holiday"
                    if day.day % 7 in {number % 7 - 1, (number + 2) % 7}
                    else "day"
                )
                if shift_id == "holiday" and number % 9 == 0:
                    shift_id = "day"
            if day_number == 31:
                shift_id = "resident" if number == 1 else "holiday"
            previous_assignments.append(
                ProblemAssignment(
                    target.shift_target_id, day.isoformat(), shift_id, is_boundary=True
                )
            )

    requests.extend(
        (
            ProblemRequest(
                "target-6",
                "unavailable-full-day",
                "2027-01-13",
                "unavailable",
                None,
                12 * 1440,
                13 * 1440,
                "low",
            ),
            ProblemRequest(
                "target-15",
                "unavailable-morning",
                "2027-01-23",
                "unavailable",
                None,
                22 * 1440,
                22 * 1440 + 480,
                "low",
            ),
        )
    )
    rules = (
        ConstraintRule(
            "qualification-night",
            "qualification",
            "all",
            None,
            "required",
            None,
            True,
            0,
            None,
            (("shift_type", "night"), ("shift_type", "resident")),
            (("attribute", "qualification"),),
        ),
        ConstraintRule(
            "required-next-rest",
            "sequence",
            "all",
            None,
            "required",
            None,
            True,
            1,
            None,
            (("previous", "night"), ("previous", "resident"), ("following", "post_rest")),
        ),
        ConstraintRule(
            "max-consecutive-days",
            "max_consecutive_days",
            "all",
            None,
            "required",
            None,
            True,
            2,
            6,
        ),
        ConstraintRule(
            "max-consecutive-day-shift",
            "max_consecutive_shift_type",
            "all",
            None,
            "preferred",
            2,
            True,
            3,
            5,
            (("shift_type", "day"),),
        ),
        ConstraintRule(
            "newcomer-overlap",
            "combination_exclude",
            "all",
            None,
            "required",
            None,
            True,
            4,
            1,
            (),
            (("member", "newcomer"),),
        ),
        ConstraintRule(
            "newcomer-mentor",
            "combination_include",
            "all",
            None,
            "required",
            None,
            True,
            5,
            None,
            (),
            (("source", "newcomer"), ("required", "mentor")),
        ),
        ConstraintRule(
            "work-hours-balance", "work_hours_balance", "all", None, "preferred", 2, True, 6, None
        ),
        ConstraintRule(
            "preference-balance",
            "preference_fulfillment_balance",
            "all",
            None,
            "preferred",
            2,
            True,
            7,
            None,
        ),
        ConstraintRule(
            "shift-preference", "preference", "all", None, "preferred", 1, True, 8, None
        ),
    )
    support_slots = (
        ProblemSupportSlot("support-01", "2027-01-05", 480, 1020, 2, "confirmed", frozenset()),
        ProblemSupportSlot(
            "support-02", "2027-01-12", 1020, 1320, 1, "unconfirmed", frozenset({"qualification"})
        ),
        ProblemSupportSlot(
            "support-03", "2027-01-20", 480, 720, 1, "confirmed", frozenset({"qualification"})
        ),
    )
    return replace(
        problem,
        days=tuple(days),
        targets=tuple(targets),
        constraint_rules=rules,
        assignments=tuple(previous_assignments),
        requests=tuple(requests),
        support_slots=support_slots,
        previous_month_confirmed=True,
    )
