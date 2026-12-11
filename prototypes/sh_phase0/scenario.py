"""再現可能な架空試料を作る。"""

from __future__ import annotations

import calendar
import random
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import Decimal

from .problem import (
    Assignment,
    FixedAssignment,
    IncomingSupport,
    ShiftKind,
    ShiftProblem,
    ShiftRequest,
    StaffingRequirement,
    StaffMember,
    decimal_hours_to_minutes,
)

STANDARD_YEAR = 2027
STANDARD_MONTH = 1
STANDARD_SEED = 202701
FIXED_REGENERATION_RATIO = 0.3


@dataclass(frozen=True, slots=True)
class ConflictCase:
    id: str
    description: str
    problem: ShiftProblem
    expected_rules: tuple[str, ...]


def build_shift_kinds(minimum_unit_minutes: int = 30) -> tuple[ShiftKind, ...]:
    unit = Decimal(minimum_unit_minutes)

    def minutes(hours: str) -> int:
        return decimal_hours_to_minutes(hours, unit, label=f"勤務時刻 {hours}")

    definitions = (
        ("day", "日勤", "日", 8, 17, 8, 0, True, True, False, False, None),
        ("night", "夜勤", "夜", 17, 33, 3, 7, True, True, False, False, "介護資格"),
        (
            "resident",
            "宿直",
            "宿",
            17,
            41,
            7,
            9,
            True,
            True,
            False,
            False,
            "介護資格",
        ),
        ("post_rest", "明休", "明", 0, 0, 0, 0, False, False, True, False, None),
        ("post_work", "明残", "残", 8, 17, 8, 0, True, True, False, False, None),
        ("holiday", "公休", "休", 0, 0, 0, 0, False, False, True, False, None),
        (
            "public_work",
            "公出",
            "出",
            8,
            17,
            8,
            0,
            True,
            True,
            True,
            True,
            None,
        ),
        ("paid_leave", "有休", "有", 0, 0, 8, 0, False, False, True, False, None),
        ("half_am", "半休(午前)", "前", 13, 17, 4, 0, True, True, False, False, None),
        ("half_pm", "半休(午後)", "後", 8, 12, 4, 0, True, True, False, False, None),
        ("special_leave", "特休", "特", 0, 0, 8, 0, False, False, True, False, None),
        ("training", "研修", "研", 9, 17, 8, 0, False, True, False, False, None),
        ("dispatch", "派遣応援", "派", 8, 17, 8, 0, False, True, False, False, None),
    )
    return tuple(
        ShiftKind(
            id=shift_id,
            name=name,
            abbreviation=abbreviation,
            start_minutes=minutes(str(start)),
            end_minutes=minutes(str(end)),
            working_minutes=minutes(str(work)),
            working_minutes_next_day=minutes(str(next_work)),
            counts_as_work=counts_as_work,
            counts_as_workday=counts_as_workday,
            counts_as_holiday=counts_as_holiday,
            counts_as_public_work=counts_as_public_work,
            required_qualification=required_qualification,
        )
        for (
            shift_id,
            name,
            abbreviation,
            start,
            end,
            work,
            next_work,
            counts_as_work,
            counts_as_workday,
            counts_as_holiday,
            counts_as_public_work,
            required_qualification,
        ) in definitions
    )


def build_staff(
    business_dates: tuple[date, ...],
    *,
    seed: int,
) -> tuple[StaffMember, ...]:
    rng = random.Random(seed)
    last_day = business_dates[-1]
    qualified_full_time = set(rng.sample(range(1, 23), 12))
    qualified_part_time = set(rng.sample(range(23, 31), 2))
    full_time_work = (
        "day",
        "night",
        "resident",
        "post_rest",
        "post_work",
        "holiday",
        "public_work",
        "paid_leave",
        "special_leave",
        "training",
        "dispatch",
        "half_am",
        "half_pm",
    )
    staff: list[StaffMember] = []
    for index in range(1, 23):
        start_day = date(STANDARD_YEAR, STANDARD_MONTH, 10) if index == 22 else date(2026, 12, 1)
        if index <= 14:
            condition = "holiday_count"
            minimum_minutes = maximum_minutes = None
            minimum_days = maximum_days = None
            holiday_count = 6 if index == 22 else 9
        elif index <= 18:
            condition = "work_minutes"
            minimum_minutes, maximum_minutes = 150 * 60, 180 * 60
            minimum_days = maximum_days = None
            holiday_count = None
        else:
            condition = "workdays"
            minimum_minutes = maximum_minutes = None
            minimum_days, maximum_days = 19, 24
            holiday_count = None
        labels = ("新人",) if index in {19, 22} else ()
        if index in {1, 8}:
            labels += ("指導担当",)
        target_minutes = 90 * 60 if index == 22 else 160 * 60
        staff.append(
            StaffMember(
                id=f"staff-{index:02d}",
                name=f"職員{index:02d}",
                employment_kind="正社員型",
                available_from=start_day,
                available_until=last_day,
                qualifications=("介護資格",) if index in qualified_full_time else (),
                labels=labels,
                allowed_shift_ids=full_time_work,
                monthly_target_minutes=target_minutes,
                monthly_condition=condition,
                monthly_minimum_minutes=minimum_minutes,
                monthly_maximum_minutes=maximum_minutes,
                monthly_minimum_workdays=minimum_days,
                monthly_maximum_workdays=maximum_days,
                required_holiday_count=holiday_count,
                preferred_shift_ids=("day", "post_work") if index % 3 else ("resident", "night"),
            )
        )
    for index in range(23, 31):
        desired_only = index >= 27
        staff.append(
            StaffMember(
                id=f"staff-{index:02d}",
                name=f"職員{index:02d}",
                employment_kind="パート型",
                available_from=date(2026, 12, 1),
                available_until=last_day,
                qualifications=("介護資格",) if index in qualified_part_time else (),
                allowed_shift_ids=("day", "half_am", "half_pm", "holiday"),
                monthly_target_minutes=80 * 60 if index <= 26 else 60 * 60,
                monthly_maximum_minutes=96 * 60 if index <= 26 else 72 * 60,
                weekly_maximum_minutes=24 * 60 if index <= 26 else 18 * 60,
                monthly_condition="part",
                part_schedule_mode="requested_only" if desired_only else "regular",
                regular_weekdays=(0, 1, 2, 3, 4) if not desired_only else (),
                regular_start_minutes=8 * 60,
                regular_end_minutes=17 * 60,
                preferred_shift_ids=("day",),
            )
        )
    return tuple(staff)


def build_requirements(
    business_dates: tuple[date, ...],
) -> tuple[StaffingRequirement, ...]:
    requirements: list[StaffingRequirement] = []
    overrides = {date(STANDARD_YEAR, STANDARD_MONTH, 15): {18: 8, 19: 8}}
    for target_date in business_dates:
        weekend_or_holiday = target_date.weekday() >= 5 or target_date in {
            date(STANDARD_YEAR, STANDARD_MONTH, 1),
            date(STANDARD_YEAR, STANDARD_MONTH, 11),
        }
        daylight_minimum = 5 if weekend_or_holiday else 8
        for slot in range(48):
            hour = slot // 2
            if 8 <= hour < 17:
                minimum = daylight_minimum
                qualification_minimum = 2
                maximum = minimum + 3
            elif 17 <= hour < 22:
                minimum = 4 if weekend_or_holiday else 5
                qualification_minimum = 1
                maximum = minimum + 2
            else:
                minimum = 2
                qualification_minimum = 1
                maximum = None
            minimum = overrides.get(target_date, {}).get(hour, minimum)
            if maximum is not None:
                maximum = minimum + (2 if 17 <= hour < 22 else 3)
            requirements.append(
                StaffingRequirement(
                    target_date=target_date,
                    slot=slot,
                    minimum=minimum,
                    maximum=maximum,
                )
            )
            requirements.append(
                StaffingRequirement(
                    target_date=target_date,
                    slot=slot,
                    minimum=qualification_minimum,
                    qualification="介護資格",
                )
            )
    return tuple(requirements)


def build_previous_assignments(
    staff: tuple[StaffMember, ...],
    shift_kinds: tuple[ShiftKind, ...],
) -> tuple[FixedAssignment, ...]:
    _ = shift_kinds
    assignments: list[FixedAssignment] = []
    for target_date in (date(2026, 12, day) for day in range(1, 32)):
        for index, member in enumerate(staff, start=1):
            if member.available_from > target_date:
                continue
            if member.employment_kind == "パート型":
                weekdays = (0,) if member.part_schedule_mode == "requested_only" else (0, 1, 2)
                shift_id = "day" if target_date.weekday() in weekdays else "holiday"
            else:
                shift_id = (
                    "resident"
                    if target_date.day % 7 == index % 7
                    else "night"
                    if target_date.day % 11 == index % 11
                    else "holiday"
                    if target_date.day % 7 in {index % 7 - 1, (index + 2) % 7}
                    else "day"
                )
                if shift_id == "holiday" and index % 9 == 0:
                    shift_id = "day"
            assignments.append(FixedAssignment(member.id, target_date, shift_id))
    by_staff_date = {(item.staff_id, item.target_date): item for item in assignments}
    for member in staff:
        if member.employment_kind != "正社員型" or member.available_from > date(2026, 12, 31):
            continue
        by_staff_date[(member.id, date(2026, 12, 31))] = FixedAssignment(
            member.id,
            date(2026, 12, 31),
            "resident" if member.id == "staff-01" else "holiday",
        )
        by_staff_date[(member.id, date(2026, 12, 30))] = FixedAssignment(
            member.id,
            date(2026, 12, 30),
            "holiday",
        )
    return tuple(sorted(by_staff_date.values(), key=lambda item: (item.target_date, item.staff_id)))


def build_requests(staff: tuple[StaffMember, ...]) -> tuple[ShiftRequest, ...]:
    requests: list[ShiftRequest] = [
        ShiftRequest("staff-01", date(2027, 1, 1), "required_shift", "post_rest"),
        ShiftRequest("staff-03", date(2027, 1, 4), "required_shift", "paid_leave", priority=3),
        ShiftRequest("staff-08", date(2027, 1, 8), "required_shift", "special_leave", priority=3),
        ShiftRequest("staff-12", date(2027, 1, 19), "required_shift", "half_pm", priority=3),
        ShiftRequest(
            "staff-06",
            date(2027, 1, 13),
            "unavailable",
            start_slot=0,
            end_slot=48,
            priority=3,
        ),
        ShiftRequest(
            "staff-15",
            date(2027, 1, 23),
            "unavailable",
            start_slot=0,
            end_slot=16,
            priority=3,
        ),
    ]
    for index, member in enumerate(staff):
        target_date = date(2027, 1, 2 + (index * 3) % 25)
        requests.append(
            ShiftRequest(
                member.id,
                target_date,
                "rest",
                priority=3 if index % 4 == 0 else 2 if index % 2 == 0 else 1,
            )
        )
        desired = member.preferred_shift_ids[0] if member.preferred_shift_ids else "day"
        requests.append(
            ShiftRequest(
                member.id,
                target_date + timedelta(days=1),
                "desired_shift",
                desired,
                priority=2,
            )
        )
        if member.employment_kind == "正社員型" and index % 3 == 0:
            requests.append(
                ShiftRequest(
                    member.id,
                    target_date + timedelta(days=2),
                    "avoid_shift",
                    "night",
                    priority=1,
                )
            )
        if member.part_schedule_mode == "requested_only":
            for day in (5, 7, 12, 14, 19, 21, 26, 28):
                requests.append(
                    ShiftRequest(
                        member.id,
                        date(2027, 1, day),
                        "desired_shift",
                        "day",
                        priority=3,
                    )
                )
    return tuple(requests)


def build_incoming_support() -> tuple[IncomingSupport, ...]:
    return (
        IncomingSupport(
            "support-01",
            date(2027, 1, 5),
            16,
            34,
            2,
            "応援元01",
            status="confirmed",
        ),
        IncomingSupport(
            "support-02",
            date(2027, 1, 12),
            34,
            44,
            1,
            "応援元02",
            qualification="介護資格",
            status="tentative",
        ),
        IncomingSupport(
            "support-03",
            date(2027, 1, 20),
            16,
            24,
            1,
            "応援元03",
            qualification="介護資格",
            status="confirmed",
        ),
    )


def build_standard_scenario(seed: int = STANDARD_SEED) -> ShiftProblem:
    """30 人・2027 年 1 月の再現可能な架空試料を作る。"""
    days = calendar.monthrange(STANDARD_YEAR, STANDARD_MONTH)[1]
    business_dates = tuple(date(STANDARD_YEAR, STANDARD_MONTH, day) for day in range(1, days + 1))
    shift_kinds = build_shift_kinds()
    staff = build_staff(business_dates, seed=seed)
    return ShiftProblem(
        month=f"{STANDARD_YEAR:04d}-{STANDARD_MONTH:02d}",
        staff=staff,
        shift_kinds=shift_kinds,
        business_dates=business_dates,
        requirements=build_requirements(business_dates),
        previous_assignments=build_previous_assignments(staff, shift_kinds),
        requests=build_requests(staff),
        incoming_support=build_incoming_support(),
        seed=seed,
    )


def build_calendar_split_scenario(seed: int = STANDARD_SEED) -> ShiftProblem:
    """日付またぎ勤務を暦日按分する標準試料を作る。"""
    return replace(build_standard_scenario(seed), accounting_mode="calendar_split")


def build_overstaffed_scenario(seed: int = STANDARD_SEED) -> ShiftProblem:
    """供給能力を確実に超える必要人員を一部へ設定する。"""
    problem = build_standard_scenario(seed)
    target_date = date(STANDARD_YEAR, STANDARD_MONTH, 15)
    impossible_minimum = len(problem.staff) + sum(
        support.count for support in problem.incoming_support
    )
    requirements = tuple(
        replace(
            requirement,
            minimum=impossible_minimum,
            maximum=None,
        )
        if requirement.qualification is None
        and requirement.target_date == target_date
        and 36 <= requirement.slot < 38
        else requirement
        for requirement in problem.requirements
    )
    return replace(problem, requirements=requirements)


def build_unconfirmed_previous_scenario(seed: int = STANDARD_SEED) -> ShiftProblem:
    """前月の固定割当が未確定の標準試料を作る。"""
    return replace(build_standard_scenario(seed), previous_assignments=())


def build_fixed_regeneration_scenario(
    source: ShiftProblem,
    assignments: Sequence[Assignment],
    *,
    ratio: float = FIXED_REGENERATION_RATIO,
    selection_seed: int | None = None,
) -> ShiftProblem:
    """基準割当から指定割合のセルだけを固定した再生成試料を作る。"""
    if not 0 < ratio < 1:
        raise ValueError("固定割合は 0 より大きく 1 未満でなければなりません")
    active_cells = {
        (staff.id, target_date)
        for staff in source.staff
        for target_date in source.business_dates
        if staff.is_active_on(target_date)
    }
    if len(assignments) != len(active_cells):
        raise ValueError("固定元の割当は試料の在籍セルと完全一致する必要があります")
    assignment_by_cell = {
        (assignment.staff_id, assignment.target_date): assignment for assignment in assignments
    }
    missing_cells = active_cells - assignment_by_cell.keys()
    unexpected_cells = assignment_by_cell.keys() - active_cells
    if missing_cells or unexpected_cells:
        raise ValueError("固定元の割当は試料の在籍セルと完全一致する必要があります")
    ordered = [assignment_by_cell[cell] for cell in sorted(active_cells)]
    count = round(len(ordered) * ratio)
    rng = random.Random(source.seed if selection_seed is None else selection_seed)
    selected = rng.sample(ordered, count)
    fixed_assignments = tuple(
        sorted(
            (FixedAssignment(item.staff_id, item.target_date, item.shift_id) for item in selected),
            key=lambda item: (item.target_date, item.staff_id),
        )
    )
    return replace(source, fixed_assignments=fixed_assignments)


def build_small_scenario(seed: int = 0) -> ShiftProblem:
    """smoke test と型・カバレッジ検証向けの小規模試料を作る。"""
    standard = build_standard_scenario(seed=STANDARD_SEED)
    people = tuple(
        replace(
            staff,
            monthly_condition="work_minutes",
            monthly_minimum_minutes=0,
            monthly_maximum_minutes=2 * 24 * 60,
            required_holiday_count=None,
            monthly_minimum_workdays=None,
            monthly_maximum_workdays=None,
            weekly_maximum_minutes=None,
        )
        for staff in standard.staff[:3]
    )
    dates = standard.business_dates[:2]
    requirements = tuple(
        StaffingRequirement(
            target_date=target_date,
            slot=slot,
            minimum=1 if 16 <= slot < 34 else 0,
        )
        for target_date in dates
        for slot in range(48)
    )
    return ShiftProblem(
        month="2027-01-small",
        staff=people,
        shift_kinds=standard.shift_kinds,
        business_dates=dates,
        requirements=requirements,
        seed=seed,
        max_consecutive_workdays=10,
        max_same_shift_days=10,
    )


def build_conflict_cases() -> tuple[ConflictCase, ...]:
    """2 段階方式を検証するための小規模な必須条件矛盾を作る。"""
    base = build_small_scenario()
    staff = base.staff[0]
    qualified_staff = replace(staff, qualifications=("介護資格",))

    first_case = replace(
        base,
        staff=(
            replace(staff, required_holiday_count=0),
            *base.staff[1:],
        ),
        requests=(
            ShiftRequest(
                staff.id,
                base.business_dates[0],
                "required_shift",
                "paid_leave",
                priority=3,
            ),
        ),
    )
    second_case = replace(
        base,
        staff=(qualified_staff, *base.staff[1:]),
        requests=(
            ShiftRequest(
                qualified_staff.id,
                base.business_dates[0],
                "required_shift",
                "resident",
                priority=3,
            ),
            ShiftRequest(
                qualified_staff.id,
                base.business_dates[0],
                "unavailable",
                priority=3,
            ),
        ),
    )
    third_case = replace(
        base,
        staff=(qualified_staff, *base.staff[1:]),
        fixed_assignments=(
            FixedAssignment(
                qualified_staff.id,
                base.business_dates[0],
                "resident",
            ),
            FixedAssignment(
                qualified_staff.id,
                base.business_dates[1],
                "paid_leave",
            ),
        ),
    )
    return (
        ConflictCase(
            "holiday-count-vs-leave",
            "公休日数 0 と同日の必須有休が両立しない",
            first_case,
            ("required_holiday_count", "required_shift"),
        ),
        ConflictCase(
            "qualified-shift-vs-unavailable",
            "資格勤務の必須割当と当日終日の勤務不可が両立しない",
            second_case,
            ("required_shift", "unavailable"),
        ),
        ConflictCase(
            "resident-followup-vs-leave",
            "宿直翌日の明休・明残必須と有休固定が両立しない",
            third_case,
            ("resident_followup", "fixed_assignment"),
        ),
    )
