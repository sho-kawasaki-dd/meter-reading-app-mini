from __future__ import annotations

from contextlib import closing
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest

from shift_mini.core.calendar_contracts import CalendarMonthValue
from shift_mini.core.common_settings import CommonStaff
from shift_mini.core.master_contracts import (
    MonthlyConditions,
    ShiftTarget,
    TargetMonthlyConditionOverrides,
)
from shift_mini.core.month_contracts import (
    ShiftAssignment,
    ShiftMonth,
    ShiftMonthTarget,
    ShiftRequest,
)
from shift_mini.core.month_service import (
    MonthPreparationError,
    ShiftMonthService,
    eligible_month_targets,
    prepare_month,
)
from shift_mini.core.month_snapshot import resolve_monthly_conditions
from shift_mini.core.service import ShiftService
from shift_mini.db.migrations import open_database
from shift_mini.db.month_repositories import SQLiteMonthRepository
from shift_mini.db.repositories import SQLiteShiftMasterRepository


class _Common:
    def __init__(self, staff: tuple[CommonStaff, ...]) -> None:
        self.staff = staff

    def list_staff(self, *, include_inactive: bool = False) -> tuple[CommonStaff, ...]:
        return tuple(item for item in self.staff if include_inactive or item.is_active)

    def get_timezone(self) -> str:
        return "Asia/Tokyo"


@pytest.mark.parametrize("status", ["preparing", "drafting"])
def test_delete_month_cascades_and_rolls_back_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    with closing(open_database(tmp_path / "shift.db")) as connection:
        category_id = connection.execute(
            "SELECT employment_category_id FROM employment_categories LIMIT 1"
        ).fetchone()[0]
        shift_type_id = connection.execute(
            "SELECT shift_type_id FROM shift_types LIMIT 1"
        ).fetchone()[0]
        target_id, staff_id = str(uuid4()), str(uuid4())
        connection.execute(
            "INSERT INTO shift_targets VALUES (?, ?, ?, ?, NULL, NULL, 0, 1)",
            (target_id, staff_id, "担当者", category_id),
        )
        month = ShiftMonth(
            str(uuid4()),
            "2027-01",
            status,
            "{}",
            1,
            "a" * 64,
            "時刻",
            "時刻",
            "時刻",
            "時刻" if status == "drafting" else None,
        )
        target = ShiftMonthTarget(
            str(uuid4()), month.shift_month_id, target_id, staff_id, "担当者", 0, "", "時刻"
        )
        request = ShiftRequest(
            str(uuid4()),
            target.shift_month_target_id,
            "2027-01-01",
            "day_off",
            None,
            None,
            None,
            False,
            "high",
            staff_id,
            "担当者",
            "時刻",
        )
        assignment = ShiftAssignment(
            target.shift_month_target_id, "2027-01-01", shift_type_id, True, "時刻"
        )
        repository = SQLiteMonthRepository(connection)
        with repository.transaction():
            repository.save_month(month)
            repository.save_target(target)
            repository.save_request(request)
            repository.save_assignment(assignment)
        service = ShiftMonthService(repository)
        preview = service.deletion_preview(month.shift_month_id)
        assert (preview.target_count, preview.request_count, preview.assignment_count) == (1, 1, 1)
        assert (
            service.inactive_staff_targets(
                month.shift_month_id, (CommonStaff(staff_id, "担当者", True),)
            )
            == ()
        )
        assert service.inactive_staff_targets(
            month.shift_month_id, (CommonStaff(staff_id, "担当者", False),)
        ) == (target,)
        with pytest.raises(ValueError, match="共通担当者"):
            service.inactive_staff_targets(month.shift_month_id, ())

        delete = repository.delete_month

        def fail_after_delete(shift_month_id: str) -> None:
            delete(shift_month_id)
            raise RuntimeError("削除後の失敗")

        with monkeypatch.context() as patch:
            patch.setattr(repository, "delete_month", fail_after_delete)
            with pytest.raises(RuntimeError, match="削除後"):
                service.delete_month(month.shift_month_id)
        assert repository.list_months() == (month,)
        assert repository.list_targets(month.shift_month_id) == (target,)
        assert repository.list_requests(target.shift_month_target_id) == (request,)
        assert repository.list_assignments(target.shift_month_target_id) == (assignment,)

        service.delete_month(month.shift_month_id)
        assert not repository.list_months()
        assert not repository.list_targets(month.shift_month_id)
        assert not repository.list_requests(target.shift_month_target_id)
        assert not repository.list_assignments(target.shift_month_target_id)
        with pytest.raises(ValueError, match="見つかりません"):
            service.delete_month(month.shift_month_id)


def test_delete_rejects_non_editable_month(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with closing(open_database(tmp_path / "shift.db")) as connection:
        repository = SQLiteMonthRepository(connection)
        month = ShiftMonth(
            str(uuid4()), "2027-01", "preparing", "{}", 1, "a" * 64, "時刻", "時刻", "時刻", None
        )
        with repository.transaction():
            repository.save_month(month)
        monkeypatch.setattr(
            repository, "list_months", lambda: (replace(month, status="confirmed"),)
        )
        with pytest.raises(ValueError, match="準備中・作成中"):
            ShiftMonthService(repository).delete_month(month.shift_month_id)


def test_monthly_conditions_resolve_calendar_overrides_and_public_work_limit() -> None:
    defaults = MonthlyConditions(
        condition_type="regular",
        regular_hours_target_enabled=True,
        regular_hours_target="160",
        regular_hours_tolerance="2",
        fixed_days_off_enabled=True,
        fixed_days_off=8,
        monthly_public_work_limit=2,
    )
    month_value = CalendarMonthValue(4, "category", 9, "168")
    inherited = resolve_monthly_conditions(
        defaults, TargetMonthlyConditionOverrides("regular"), month_value
    )
    assert (inherited.effective_days_off, inherited.effective_work_hours) == (9, "168")
    assert inherited.conditions.regular_hours_tolerance == "2"
    assert inherited.conditions.monthly_public_work_limit == 2

    overridden = resolve_monthly_conditions(
        defaults,
        TargetMonthlyConditionOverrides(
            "regular",
            regular_hours_target_enabled=True,
            regular_hours_target="150",
            regular_hours_tolerance="1",
            fixed_days_off_enabled=True,
            fixed_days_off=10,
            days_off_source="fixed",
            hours_target_source="fixed",
            monthly_public_work_limit_mode="unlimited",
        ),
        None,
    )
    assert (overridden.effective_days_off, overridden.effective_work_hours) == (10, "150")
    assert overridden.conditions.monthly_public_work_limit is None
    assert overridden.conditions.regular_hours_tolerance == "1"

    fixed_limit = resolve_monthly_conditions(
        defaults,
        TargetMonthlyConditionOverrides(
            "regular",
            fixed_days_off_enabled=False,
            regular_hours_target_enabled=False,
            monthly_public_work_limit_mode="fixed",
            monthly_public_work_limit=0,
        ),
        None,
    )
    assert fixed_limit.conditions.monthly_public_work_limit == 0
    assert fixed_limit.conditions.regular_hours_target is None
    assert fixed_limit.conditions.fixed_days_off is None
    assert fixed_limit.effective_days_off is None
    assert fixed_limit.effective_work_hours is None


def test_monthly_conditions_require_only_referenced_monthly_values() -> None:
    base = MonthlyConditions(
        condition_type="regular",
        fixed_days_off_enabled=True,
        regular_hours_target_enabled=True,
        regular_hours_target="160",
        regular_hours_tolerance="2",
    )
    with pytest.raises(ValueError, match="所定公休数"):
        resolve_monthly_conditions(base, TargetMonthlyConditionOverrides("regular"), None)
    with pytest.raises(ValueError, match="所定労働時間"):
        resolve_monthly_conditions(
            base,
            TargetMonthlyConditionOverrides("regular", fixed_days_off_enabled=False),
            None,
        )
    part = resolve_monthly_conditions(
        MonthlyConditions(condition_type="part", part_method="regular"),
        TargetMonthlyConditionOverrides("part", part_method="requested_days_only"),
        None,
    )
    assert part.conditions.part_method == "requested_days_only"
    with pytest.raises(ValueError, match="型が一致"):
        resolve_monthly_conditions(base, TargetMonthlyConditionOverrides("part"), None)
    with pytest.raises(ValueError, match="月間公出上限"):
        resolve_monthly_conditions(
            base,
            TargetMonthlyConditionOverrides("regular", monthly_public_work_limit_mode="fixed"),
            None,
        )
    with pytest.raises(ValueError, match="分単位"):
        resolve_monthly_conditions(
            base,
            TargetMonthlyConditionOverrides("regular"),
            CalendarMonthValue(4, "category", 9, "1.01"),
        )


def test_month_candidates_require_active_staff_and_overlapping_employment() -> None:
    target = ShiftTarget("target", "staff", "担当者", "category", None, None, 0, True)
    active = CommonStaff("staff", "担当者", True)
    assert eligible_month_targets("2028-02", (target,), (active,)) == (target,)
    assert eligible_month_targets(
        "2028-02", (replace(target, employment_start_date="2028-02-29"),), (active,)
    )
    assert eligible_month_targets(
        "2028-02", (replace(target, employment_end_date="2028-02-01"),), (active,)
    )
    for excluded in (
        replace(target, employment_start_date="2028-03-01"),
        replace(target, employment_end_date="2028-01-31"),
        replace(target, is_active=False),
    ):
        assert eligible_month_targets("2028-02", (excluded,), (active,)) == ()
    assert eligible_month_targets("2028-02", (target,), (replace(active, is_active=False),)) == ()
    assert eligible_month_targets("2028-02", (target,), ()) == ()
    for invalid in ("0000-01", "2028-2", "2028-13", "2028-02-01"):
        with pytest.raises(ValueError, match="対象月"):
            eligible_month_targets(invalid, (target,), (active,))


def test_prepare_month_prerequisites_and_monthly_values(tmp_path: Path) -> None:
    with closing(open_database(tmp_path / "shift.db")) as connection:
        staff = CommonStaff(str(uuid4()), "担当者", True)
        common = _Common((staff,))
        masters = SQLiteShiftMasterRepository(connection)
        service = ShiftService(common, masters)

        def check_error(tab: str, selected: tuple[str, ...] = ()) -> None:
            with pytest.raises(MonthPreparationError) as error:
                prepare_month(masters, common, "2027-04", selected)
            assert error.value.tab == tab

        check_error("設定")
        service.save_settings(replace(service.get_settings(), accounting_method="split"))
        check_error("カレンダー")
        year = service.calendar.create_fiscal_year(2027)
        check_error("対象者")
        connection.execute("SAVEPOINT missing_calendar_day")
        connection.execute("DELETE FROM calendar_days WHERE calendar_date = '2027-04-15'")
        check_error("カレンダー")
        connection.execute("ROLLBACK TO missing_calendar_day")
        connection.execute("RELEASE missing_calendar_day")
        category = next(
            item
            for item in service.list_employment_categories()
            if item.condition_type == "regular"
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
            shift_type_preferences=(),
            monthly_overrides=TargetMonthlyConditionOverrides("regular"),
            availability=(),
        )
        check_error("対象者", (target_id, target_id))
        common.staff = (replace(staff, is_active=False),)
        check_error("対象者", (target_id,))
        common.staff = (staff,)
        preview = prepare_month(masters, common, "2027-04", (target_id,))
        assert len(preview.days) == 30
        assert preview.days[0].calendar_date == "2027-04-01"
        assert preview.days[-1].calendar_date == "2027-04-30"
        assert any(item.is_default_holiday for item in preview.shift_types)
        assert any(item.name == "日勤" for item in preview.unconfigured_shift_types)
        assert preview.targets[0].target.shift_target_id == target_id

        service.save_monthly_conditions(
            category.employment_category_id,
            replace(
                service.get_monthly_conditions(category.employment_category_id),
                fixed_days_off_enabled=True,
                fixed_days_off=8,
            ),
        )
        check_error("カレンダー", (target_id,))
        service.calendar.save_calendar_month_value(
            year.fiscal_year_id, 4, category.employment_category_id, 9, "160"
        )
        preview = prepare_month(masters, common, "2027-04", (target_id,))
        assert preview.targets[0].conditions.effective_days_off == 9

        connection.execute(
            "UPDATE shift_types SET is_default_holiday = 0 WHERE is_default_holiday = 1"
        )
        check_error("勤務種類", (target_id,))
