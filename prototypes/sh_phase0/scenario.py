"""架空の標準構成を固定シードで作る。"""

from __future__ import annotations

import calendar
import random
from datetime import date
from decimal import Decimal

from .problem import (
    FixedAssignment,
    ShiftKind,
    ShiftProblem,
    StaffingRequirement,
    StaffMember,
    decimal_hours_to_minutes,
    decimal_to_units,
)

STANDARD_YEAR = 2027
STANDARD_MONTH = 1
STANDARD_SEED = 202701


def build_shift_kinds(minimum_unit_minutes: int = 30) -> tuple[ShiftKind, ...]:
    unit = Decimal(minimum_unit_minutes)

    def minutes(hours: str) -> int:
        return decimal_hours_to_minutes(
            hours,
            unit,
            label=f"勤務時刻 {hours}",
        )

    definitions = (
        ("day", "日勤", "日", "8.0", "17.0", "8.0", False, None),
        ("night", "夜勤", "夜", "17.0", "33.0", "10.0", False, None),
        ("resident", "宿直", "宿", "17.0", "33.0", "16.0", False, None),
        ("post_rest", "明休", "明", "0.0", "0.0", "0.0", False, None),
        ("post_work", "明残", "残", "8.0", "17.0", "8.0", False, None),
        ("holiday", "公休", "休", "0.0", "0.0", "0.0", False, None),
        ("public_work", "公出", "出", "8.0", "17.0", "8.0", False, None),
        ("paid_leave", "有休", "有", "0.0", "0.0", "8.0", False, None),
        ("half_am", "半休(午前)", "前", "13.0", "17.0", "4.0", False, None),
        ("half_pm", "半休(午後)", "後", "8.0", "12.0", "4.0", False, None),
        ("special_leave", "特休", "特", "0.0", "0.0", "8.0", False, None),
        ("training", "研修", "研", "9.0", "17.0", "7.0", False, None),
        ("dispatch", "派遣応援", "派", "8.0", "17.0", "8.0", False, None),
    )
    shifts: list[ShiftKind] = []
    for (
        shift_id,
        name,
        abbreviation,
        start,
        end,
        working,
        requires_license,
        required_qualification,
    ) in definitions:
        qualification = "介護資格" if requires_license else required_qualification
        shifts.append(
            ShiftKind(
                id=shift_id,
                name=name,
                abbreviation=abbreviation,
                start_minutes=minutes(start),
                end_minutes=minutes(end),
                working_minutes=minutes(working),
                working_minutes_next_day=decimal_to_units(
                    Decimal("0.0"),
                    unit,
                    label=f"{name} 翌日分",
                ),
                counts_as_work=shift_id
                in {"day", "night", "resident", "post_work", "public_work", "half_am", "half_pm"},
                required_qualification=qualification,
            )
        )
    return tuple(shifts)


def build_staff(
    business_dates: tuple[date, ...],
    *,
    seed: int,
) -> tuple[StaffMember, ...]:
    rng = random.Random(seed)
    last_day = business_dates[-1]
    work_ids = ("day", "night", "resident", "post_work", "holiday", "public_work", "paid_leave")
    full_time_qualification_ids = set(rng.sample(range(1, 23), 10))
    part_time_qualification_ids = set(rng.sample(range(23, 31), 2))
    staff: list[StaffMember] = []
    for index in range(1, 23):
        qualifications = ("介護資格",) if index in full_time_qualification_ids else ()
        staff.append(
            StaffMember(
                id=f"staff-{index:02d}",
                name=f"職員{index:02d}",
                employment_kind="正社員型",
                available_from=date(2026, 12, 1)
                if index != 22
                else date(STANDARD_YEAR, STANDARD_MONTH, 10),
                available_until=last_day,
                qualifications=qualifications,
                allowed_shift_ids=work_ids,
                monthly_target_minutes=int(Decimal("160") * Decimal(60)),
            )
        )
    for index in range(23, 31):
        staff.append(
            StaffMember(
                id=f"staff-{index:02d}",
                name=f"職員{index:02d}",
                employment_kind="パート型",
                available_from=date(2026, 12, 1),
                available_until=last_day,
                qualifications=("介護資格",) if index in part_time_qualification_ids else (),
                allowed_shift_ids=("day", "half_am", "half_pm", "holiday"),
                monthly_target_minutes=80 * 60 if index <= 26 else 60 * 60,
            )
        )
    return tuple(staff)


def build_requirements(
    business_dates: tuple[date, ...],
) -> tuple[StaffingRequirement, ...]:
    requirements: list[StaffingRequirement] = []
    for target_date in business_dates:
        is_weekend = target_date.weekday() >= 5
        holiday = target_date in {
            date(STANDARD_YEAR, STANDARD_MONTH, 1),
            date(STANDARD_YEAR, STANDARD_MONTH, 11),
        }
        daylight_minimum = 5 if is_weekend or holiday else 8
        for slot in range(48):
            hour = slot // 2
            if 8 <= hour < 17:
                minimum = daylight_minimum
            elif 17 <= hour < 22:
                minimum = 5 if not is_weekend else 4
            else:
                minimum = 2
            requirements.append(
                StaffingRequirement(
                    target_date=target_date,
                    slot=slot,
                    minimum=minimum,
                    maximum=minimum + 3 if 8 <= hour < 22 else None,
                )
            )
        requirements.append(
            StaffingRequirement(
                target_date=target_date,
                slot=0,
                minimum=1,
                qualification="介護資格",
            )
        )
    return tuple(requirements)


def build_standard_scenario(seed: int = STANDARD_SEED) -> ShiftProblem:
    """30 人・2027 年 1 月の再現可能な架空試料を作る。"""
    days = calendar.monthrange(STANDARD_YEAR, STANDARD_MONTH)[1]
    business_dates = tuple(date(STANDARD_YEAR, STANDARD_MONTH, day) for day in range(1, days + 1))
    staff = build_staff(business_dates, seed=seed)
    return ShiftProblem(
        month=f"{STANDARD_YEAR:04d}-{STANDARD_MONTH:02d}",
        staff=staff,
        shift_kinds=build_shift_kinds(),
        business_dates=business_dates,
        requirements=build_requirements(business_dates),
        previous_assignments=(FixedAssignment("staff-01", date(2026, 12, 31), "resident"),),
        seed=seed,
    )


def build_small_scenario(seed: int = 0) -> ShiftProblem:
    """smoke test と型・カバレッジ検証向けの小規模試料を作る。"""
    standard = build_standard_scenario()
    people = standard.staff[:3]
    dates = standard.business_dates[:2]
    requirements = tuple(
        StaffingRequirement(
            target_date=target_date,
            slot=slot,
            minimum=1 if 8 <= slot < 17 else 0,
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
    )
