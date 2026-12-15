from __future__ import annotations

import json
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest

from shift_mini.core.calendar_contracts import (
    CalendarMonthValue,
    StaffingAttributeRequirement,
    StaffingRequirement,
)
from shift_mini.core.common_settings import CommonStaff
from shift_mini.core.constraint_contracts import ConstraintRule
from shift_mini.core.master_contracts import (
    MonthlyConditions,
    ShiftTarget,
    TargetMonthlyConditionOverrides,
    TargetShiftTypePreference,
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
from shift_mini.core.month_snapshot import (
    build_month_snapshot,
    parse_month_snapshot,
    resolve_monthly_conditions,
    snapshot_json,
    snapshot_sha256,
)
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


def test_delete_month_cascades_and_rolls_back_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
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
            "drafting",
            "{}",
            1,
            "a" * 64,
            "時刻",
            "時刻",
            "時刻",
            "時刻",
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
        for confirmed_status in ("confirmed", "revising"):
            confirmed_month = replace(
                month,
                status=confirmed_status,
                revision_started_at=(
                    "2027-01-15T00:00:00Z" if confirmed_status == "revising" else None
                ),
            )
            with repository.transaction():
                repository.save_month(confirmed_month)
            assert service.inactive_staff_targets(
                month.shift_month_id, (CommonStaff(staff_id, "担当者", False),)
            ) == (target,)
        with repository.transaction():
            repository.save_month(month)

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
        with pytest.raises(ValueError, match="作成中"):
            ShiftMonthService(repository).delete_month(month.shift_month_id)
        monkeypatch.setattr(
            repository, "list_months", lambda: (replace(month, status="confirmed"),)
        )
        with pytest.raises(ValueError, match="準備中・作成中"):
            ShiftMonthService(repository).delete_month(month.shift_month_id)
        with pytest.raises(ValueError, match="準備中・作成中"):
            ShiftMonthService(repository).preview_refresh(month.shift_month_id)


@pytest.mark.parametrize("status", ["confirmed", "revising"])
def test_confirmed_month_rejects_snapshot_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    with closing(open_database(tmp_path / "shift.db")) as connection:
        repository = SQLiteMonthRepository(connection)
        month = ShiftMonth(
            str(uuid4()), "2027-01", status, "{}", 1, "a" * 64, "時刻", "時刻", "時刻", "時刻"
        )
        monkeypatch.setattr(repository, "list_months", lambda: (month,))
        service = ShiftMonthService(
            repository, SQLiteShiftMasterRepository(connection), _Common(())
        )
        operations = (
            lambda: service.delete_month(month.shift_month_id),
            lambda: service.preview_refresh(month.shift_month_id),
            lambda: service.add_target(month.shift_month_id, str(uuid4())),
            lambda: service.remove_target(month.shift_month_id, str(uuid4())),
            lambda: service.save_target_monthly_conditions(
                month.shift_month_id, str(uuid4()), MonthlyConditions("regular")
            ),
        )
        for operation in operations:
            with pytest.raises(ValueError, match="準備中・作成中"):
                operation()


def test_manual_assignment_lifecycle_and_atomic_batch_edits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with closing(open_database(tmp_path / "shift.db")) as connection:
        staff = (
            CommonStaff(str(uuid4()), "在籍途中", True),
            CommonStaff(str(uuid4()), "全月", True),
        )
        common = _Common(staff)
        masters = SQLiteShiftMasterRepository(connection)
        repository = SQLiteMonthRepository(connection)
        service = ShiftService(common, masters, repository)
        service.save_settings(replace(service.get_settings(), accounting_method="split"))
        fiscal_year = service.calendar.create_fiscal_year(2027)
        category = next(
            item
            for item in service.list_employment_categories()
            if item.condition_type == "regular"
        )
        service.calendar.save_calendar_month_value(
            fiscal_year.fiscal_year_id, 4, category.employment_category_id, 8, "160"
        )
        target_ids = tuple(
            service.save_shift_target(
                target_id=None,
                staff_id=staff[index].staff_id,
                employment_category_id=category.employment_category_id,
                employment_start_date="2027-04-02" if index == 0 else None,
                employment_end_date="2027-04-30",
                display_order=index,
                is_active=True,
                attribute_ids=(),
                shift_type_preferences=(),
                monthly_overrides=TargetMonthlyConditionOverrides("regular"),
                availability=(),
            )
            for index in range(2)
        )
        month_service = service.months
        assert month_service is not None
        month_id = month_service.create_month("2027-04", target_ids)
        targets = month_service.list_targets(month_id)
        snapshot = month_service.get_snapshot(month_id)
        holiday_type = next(item for item in snapshot.shift_types if item.is_default_holiday)
        other_type = next(
            item
            for item in snapshot.shift_types
            if item.shift_type_id != holiday_type.shift_type_id
        )
        cells = ((targets[0].shift_month_target_id, "2027-04-02"),)

        with pytest.raises(ValueError, match="作成中"):
            month_service.save_assignments(month_id, cells, other_type.shift_type_id)
        month_service.start_drafting(month_id)
        assert month_service.list_months()[0].status == "drafting"
        assert month_service.list_months()[0].drafting_started_at is not None
        assert all(
            not month_service.list_assignments(target.shift_month_target_id) for target in targets
        )
        with pytest.raises(ValueError, match="作成中"):
            month_service.start_drafting(month_id)
        with pytest.raises(ValueError, match="写し"):
            month_service.save_assignments(month_id, cells, str(uuid4()))
        with pytest.raises(ValueError, match="在籍期間内"):
            month_service.save_assignments(
                month_id,
                ((targets[0].shift_month_target_id, "2027-04-01"),),
                other_type.shift_type_id,
            )
        with pytest.raises(ValueError, match="対象月内"):
            month_service.save_assignments(
                month_id,
                ((targets[0].shift_month_target_id, "2027-05-01"),),
                other_type.shift_type_id,
            )

        changed = month_service.save_assignments(
            month_id,
            (
                (targets[0].shift_month_target_id, "2027-04-01"),
                (targets[0].shift_month_target_id, "2027-04-02"),
            ),
            other_type.shift_type_id,
            skip_outside_employment=True,
        )
        assert changed == 1
        assert month_service.list_assignments(targets[0].shift_month_target_id)[
            0
        ].assignment_date == ("2027-04-02")
        with pytest.raises(ValueError, match="割当のないセル"):
            month_service.save_assignments(
                month_id, ((targets[0].shift_month_target_id, "2027-04-03"),), None, is_fixed=True
            )

        existing_cell = (targets[1].shift_month_target_id, "2027-04-01")
        month_service.save_assignments(month_id, (existing_cell,), other_type.shift_type_id)
        month_service.save_assignments(month_id, (existing_cell,), None, is_fixed=True)
        assert month_service.list_assignments(targets[1].shift_month_target_id)[0].is_fixed
        month_service.save_assignments(month_id, (existing_cell,), holiday_type.shift_type_id)
        assert month_service.list_assignments(targets[1].shift_month_target_id)[0].is_fixed
        assert month_service.list_assignments(targets[1].shift_month_target_id)[
            0
        ].shift_type_id == (holiday_type.shift_type_id)

        clear_cell = (targets[1].shift_month_target_id, "2027-04-02")
        month_service.save_assignments(month_id, (clear_cell,), other_type.shift_type_id)
        month_service.save_assignments(month_id, (clear_cell,), None, is_fixed=True)
        month_service.save_assignments(month_id, (clear_cell,), None, is_fixed=False)
        assert not month_service.list_assignments(targets[1].shift_month_target_id)[1].is_fixed
        month_service.save_assignments(month_id, (clear_cell,), None)
        assert all(
            item.assignment_date != clear_cell[1]
            for item in month_service.list_assignments(targets[1].shift_month_target_id)
        )

        assert month_service.fill_default_holiday(month_id) == 57
        assignments = month_service.list_assignments(targets[1].shift_month_target_id)
        assert len(assignments) == 30
        assert assignments[0].assignment_date == "2027-04-01"
        assert assignments[0].shift_type_id == holiday_type.shift_type_id
        assert assignments[0].is_fixed

        save_assignment = repository.save_assignment
        writes = 0

        def fail_second_write(assignment: ShiftAssignment) -> None:
            nonlocal writes
            writes += 1
            save_assignment(assignment)
            if writes == 2:
                raise RuntimeError("割当一括保存失敗")

        before = tuple(
            month_service.list_assignments(target.shift_month_target_id) for target in targets
        )
        with monkeypatch.context() as patch:
            patch.setattr(repository, "save_assignment", fail_second_write)
            with pytest.raises(RuntimeError, match="一括保存"):
                month_service.save_assignments(
                    month_id,
                    (
                        (targets[0].shift_month_target_id, "2027-04-03"),
                        (targets[1].shift_month_target_id, "2027-04-02"),
                    ),
                    other_type.shift_type_id,
                )
        assert (
            tuple(
                month_service.list_assignments(target.shift_month_target_id) for target in targets
            )
            == before
        )


def test_refresh_previews_and_atomically_clears_affected_cells(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with closing(open_database(tmp_path / "shift.db")) as connection:
        staff_regular = CommonStaff(str(uuid4()), "正社員", True)
        staff_part = CommonStaff(str(uuid4()), "パート", True)
        common = _Common((staff_regular, staff_part))
        masters = SQLiteShiftMasterRepository(connection)
        service = ShiftService(common, masters)
        service.save_settings(replace(service.get_settings(), accounting_method="split"))
        fiscal_year = service.calendar.create_fiscal_year(2027)
        categories = service.list_employment_categories()
        regular_category = next(item for item in categories if item.condition_type == "regular")
        part_category = next(item for item in categories if item.condition_type == "part")
        service.calendar.save_calendar_month_value(
            fiscal_year.fiscal_year_id,
            4,
            regular_category.employment_category_id,
            8,
            "160",
        )
        regular_target_id = service.save_shift_target(
            target_id=None,
            staff_id=staff_regular.staff_id,
            employment_category_id=regular_category.employment_category_id,
            employment_start_date=None,
            employment_end_date=None,
            display_order=0,
            is_active=True,
            attribute_ids=(),
            shift_type_preferences=(),
            monthly_overrides=TargetMonthlyConditionOverrides("regular"),
            availability=(),
        )
        part_target_id = service.save_shift_target(
            target_id=None,
            staff_id=staff_part.staff_id,
            employment_category_id=part_category.employment_category_id,
            employment_start_date=None,
            employment_end_date=None,
            display_order=1,
            is_active=True,
            attribute_ids=(),
            shift_type_preferences=(),
            monthly_overrides=TargetMonthlyConditionOverrides(
                "part", part_method="requested_days_only"
            ),
            availability=(),
        )
        staff_new = CommonStaff(str(uuid4()), "新規担当者", True)
        connection.execute("UPDATE shift_types SET fixed_preference = 1 WHERE name = '公休'")
        connection.execute(
            "UPDATE shift_types SET start_time = '09:00', end_time = '17:00', "
            "credited_hours_start = '8' WHERE name = '日勤'"
        )
        connection.execute("UPDATE shift_types SET credited_hours_start = '0' WHERE name = '有休'")
        connection.execute(
            "UPDATE shift_types SET start_time = '13:00', end_time = '17:00', "
            "credited_hours_start = '4' WHERE name = '半休・午前'"
        )
        connection.execute(
            "UPDATE shift_types SET start_time = '09:00', end_time = '13:00', "
            "credited_hours_start = '4' WHERE name = '半休・午後'"
        )
        holiday_type = next(item for item in service.list_shift_types() if item.name == "公休")
        day_type = next(item for item in service.list_shift_types() if item.name == "日勤")
        auto_assignable_type = replace(
            day_type,
            shift_type_id=str(uuid4()),
            name="生成候補",
            abbreviation="生",
            display_order=100,
            breaks=(),
        )
        service.save_shift_type(auto_assignable_type, is_new=True)
        month_repository = SQLiteMonthRepository(connection)
        month_service = ShiftMonthService(month_repository, masters, common)
        month_id = month_service.create_month("2027-04", (regular_target_id, part_target_id))
        created_month = month_repository.list_months()[0]
        assert created_month.snapshot_format_version == 3
        snapshot_shift_types = parse_month_snapshot(created_month.snapshot_json).shift_types
        assert {item.name: item.paid_leave_half_units for item in snapshot_shift_types}["有休"] == 2
        assert {item.name: item.paid_leave_half_units for item in snapshot_shift_types}[
            "半休・午前"
        ] == 1
        current_snapshot = parse_month_snapshot(created_month.snapshot_json)
        legacy_snapshot = replace(
            current_snapshot,
            format_version=1,
            shift_types=tuple(
                replace(item, paid_leave_half_units=0) for item in current_snapshot.shift_types
            ),
        )
        legacy_json = snapshot_json(legacy_snapshot)
        with month_repository.transaction():
            month_repository.save_month(
                replace(
                    created_month,
                    snapshot_json=legacy_json,
                    snapshot_format_version=1,
                    snapshot_sha256=snapshot_sha256(legacy_json),
                )
            )
        common.staff = (staff_regular, staff_part, staff_new)
        new_master_target_id = service.save_shift_target(
            target_id=None,
            staff_id=staff_new.staff_id,
            employment_category_id=regular_category.employment_category_id,
            employment_start_date=None,
            employment_end_date=None,
            display_order=2,
            is_active=True,
            attribute_ids=(),
            shift_type_preferences=(),
            monthly_overrides=TargetMonthlyConditionOverrides("regular"),
            availability=(),
        )
        month_target_by_id = {
            item.shift_target_id: item for item in month_repository.list_targets(month_id)
        }
        part_month_target = month_target_by_id[part_target_id]
        regular_month_target = month_target_by_id[regular_target_id]
        fixed_request = ShiftRequest(
            str(uuid4()),
            part_month_target.shift_month_target_id,
            "2027-04-10",
            "fixed_leave",
            holiday_type.shift_type_id,
            None,
            None,
            False,
            None,
            staff_part.staff_id,
            staff_part.display_name,
            "2026-01-01",
        )
        part_request = ShiftRequest(
            str(uuid4()),
            part_month_target.shift_month_target_id,
            "2027-04-11",
            "part_available",
            None,
            "09:00",
            "10:00",
            False,
            None,
            staff_part.staff_id,
            staff_part.display_name,
            "2026-01-01",
        )
        retained_request = ShiftRequest(
            str(uuid4()),
            part_month_target.shift_month_target_id,
            "2027-04-05",
            "day_off",
            None,
            None,
            None,
            False,
            "medium",
            staff_part.staff_id,
            staff_part.display_name,
            "2026-01-01",
        )
        with month_repository.transaction():
            month_repository.save_request(fixed_request)
            month_repository.save_request(part_request)
            month_repository.save_request(retained_request)
            for target, target_date, shift_type_id in (
                (part_month_target, "2027-04-12", day_type.shift_type_id),
                (part_month_target, "2027-04-20", holiday_type.shift_type_id),
                (part_month_target, "2027-04-13", holiday_type.shift_type_id),
                (regular_month_target, "2027-04-01", holiday_type.shift_type_id),
            ):
                month_repository.save_assignment(
                    ShiftAssignment(
                        target.shift_month_target_id,
                        target_date,
                        shift_type_id,
                        target_date == "2027-04-13",
                        "2026-01-01",
                    )
                )

        service.save_shift_target(
            target_id=part_target_id,
            staff_id=staff_part.staff_id,
            employment_category_id=part_category.employment_category_id,
            employment_start_date=None,
            employment_end_date="2027-04-15",
            display_order=1,
            is_active=True,
            attribute_ids=(),
            shift_type_preferences=(),
            monthly_overrides=TargetMonthlyConditionOverrides("part", part_method="regular"),
            availability=(),
        )
        service.save_shift_target(
            target_id=regular_target_id,
            staff_id=staff_regular.staff_id,
            employment_category_id=regular_category.employment_category_id,
            employment_start_date=None,
            employment_end_date=None,
            display_order=0,
            is_active=False,
            attribute_ids=(),
            shift_type_preferences=(),
            monthly_overrides=TargetMonthlyConditionOverrides("regular"),
            availability=(),
        )
        connection.execute(
            "UPDATE shift_types SET fixed_preference = 0 WHERE shift_type_id = ?",
            (holiday_type.shift_type_id,),
        )
        connection.execute(
            "UPDATE shift_types SET is_active = 0 WHERE shift_type_id = ?",
            (day_type.shift_type_id,),
        )
        connection.execute(
            "UPDATE shift_types SET auto_assignable = 0 WHERE shift_type_id = ?",
            (auto_assignable_type.shift_type_id,),
        )
        common.staff = (
            staff_regular,
            replace(staff_part, display_name="パート更新"),
            staff_new,
        )

        preview = month_service.preview_refresh(month_id)
        assert preview.current_snapshot.format_version == 1
        assert preview.proposed_snapshot.format_version == 3
        assert "勤務種類" in preview.changed_sections
        assert "自動生成で割り当てる設定" in preview.changed_sections
        assert "写しの形式版 1 → 3" in preview.changed_sections
        assert next(
            item
            for item in preview.current_snapshot.shift_types
            if item.shift_type_id == auto_assignable_type.shift_type_id
        ).auto_assignable
        assert not next(
            item
            for item in preview.proposed_snapshot.shift_types
            if item.shift_type_id == auto_assignable_type.shift_type_id
        ).auto_assignable
        assert {item.shift_target_id for item in preview.proposed_snapshot.targets} == {
            part_target_id
        }
        assert new_master_target_id not in {
            item.shift_target_id for item in preview.proposed_snapshot.targets
        }
        assert {"対象者", "勤務種類"}.issubset(preview.changed_sections)
        cells = {(item.target_id, item.date): item for item in preview.affected_cells}
        assert (
            "勤務種類の固定希望フラグが無効になりました。"
            in cells[(part_target_id, "2027-04-10")].reasons
        )
        assert cells[(part_target_id, "2027-04-10")].request_ids == (
            fixed_request.shift_request_id,
        )
        assert (
            "パート方式が希望日のみではなくなりました。"
            in cells[(part_target_id, "2027-04-11")].reasons
        )
        assert "勤務種類が写しから除外されます。" in cells[(part_target_id, "2027-04-12")].reasons
        assert "在籍期間外になっています。" in cells[(part_target_id, "2027-04-20")].reasons
        assert (
            len([cell for cell in preview.affected_cells if cell.target_id == regular_target_id])
            == 30
        )

        original_month = month_repository.list_months()[0]
        with pytest.raises(ValueError, match="影響セル"):
            month_service.refresh_month(preview)
        assert month_repository.list_months()[0] == original_month
        assert {
            item.shift_request_id
            for item in month_repository.list_requests(part_month_target.shift_month_target_id)
        } == {
            fixed_request.shift_request_id,
            part_request.shift_request_id,
            retained_request.shift_request_id,
        }
        original_delete_request = month_repository.delete_request

        def fail_after_request_delete(request_id: str) -> None:
            original_delete_request(request_id)
            raise RuntimeError("希望の削除後に失敗")

        with monkeypatch.context() as patch:
            patch.setattr(month_repository, "delete_request", fail_after_request_delete)
            with pytest.raises(RuntimeError, match="削除後"):
                month_service.refresh_month(preview, clear_affected=True)
        assert month_repository.list_months()[0] == original_month
        assert len(month_repository.list_targets(month_id)) == 2
        assert len(month_repository.list_requests(part_month_target.shift_month_target_id)) == 3

        month_service.refresh_month(preview, clear_affected=True)
        refreshed_month = month_repository.list_months()[0]
        assert refreshed_month.snapshot_sha256 == snapshot_sha256(refreshed_month.snapshot_json)
        refreshed_targets = month_repository.list_targets(month_id)
        assert len(refreshed_targets) == 1
        assert refreshed_targets[0].staff_name_snapshot == "パート更新"
        assert month_repository.list_requests(refreshed_targets[0].shift_month_target_id) == (
            retained_request,
        )
        assert tuple(
            item.assignment_date
            for item in month_repository.list_assignments(
                refreshed_targets[0].shift_month_target_id
            )
        ) == ("2027-04-13",)
        refreshed_snapshot = parse_month_snapshot(refreshed_month.snapshot_json)
        assert refreshed_month.snapshot_format_version == 3
        assert refreshed_snapshot.format_version == 3
        assert refreshed_snapshot.targets[0].staff_name_snapshot == "パート更新"

        service.save_shift_target(
            target_id=part_target_id,
            staff_id=staff_part.staff_id,
            employment_category_id=part_category.employment_category_id,
            employment_start_date=None,
            employment_end_date="2027-04-15",
            display_order=1,
            is_active=False,
            attribute_ids=(),
            shift_type_preferences=(),
            monthly_overrides=TargetMonthlyConditionOverrides("part", part_method="regular"),
            availability=(),
        )
        with pytest.raises(MonthPreparationError, match="対象者を 1 人以上"):
            month_service.preview_refresh(month_id)
        assert month_repository.list_months()[0] == refreshed_month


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


def test_prepare_month_prerequisites_and_monthly_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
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

        attribute_id = service.save_attribute(
            attribute_id=None,
            attribute_type="qualification",
            name="資格",
            display_order=0,
            is_active=True,
        )
        day = preview.days[0]
        service.calendar.save_staffing_requirements(
            day.day_type_id,
            tuple(StaffingRequirement(index, 2, 4) for index in range(48)),
        )
        service.calendar.save_staffing_attribute_requirements(
            day.day_type_id,
            attribute_id,
            tuple(StaffingAttributeRequirement(attribute_id, index, 1) for index in range(48)),
        )
        staffing_inactive_id = service.save_attribute(
            attribute_id=None,
            attribute_type="qualification",
            name="無効化済み必要資格",
            display_order=2,
            is_active=True,
        )
        service.calendar.save_staffing_attribute_requirements(
            day.day_type_id,
            staffing_inactive_id,
            tuple(
                StaffingAttributeRequirement(staffing_inactive_id, index, 1) for index in range(48)
            ),
        )
        service.save_attribute(
            attribute_id=staffing_inactive_id,
            attribute_type="qualification",
            name="無効化済み必要資格",
            display_order=2,
            is_active=False,
        )
        service.calendar.save_staffing_date_override(
            day.calendar_day_id,
            tuple(StaffingRequirement(index, 3, 5) for index in range(48)),
            tuple(StaffingAttributeRequirement(attribute_id, index, 2) for index in range(48)),
        )
        inactive_attribute_id = service.save_attribute(
            attribute_id=None,
            attribute_type="label",
            name="既存の属性",
            display_order=1,
            is_active=True,
        )
        holiday_type = next(item for item in service.list_shift_types() if item.is_default_holiday)
        incomplete_type = next(item for item in service.list_shift_types() if item.name == "日勤")
        service.save_shift_target(
            target_id=target_id,
            staff_id=staff.staff_id,
            employment_category_id=category.employment_category_id,
            employment_start_date=None,
            employment_end_date=None,
            display_order=0,
            is_active=True,
            attribute_ids=(inactive_attribute_id,),
            shift_type_preferences=(
                TargetShiftTypePreference(holiday_type.shift_type_id, "normal"),
                TargetShiftTypePreference(incomplete_type.shift_type_id, "avoid"),
            ),
            monthly_overrides=TargetMonthlyConditionOverrides("regular"),
            availability=(),
        )
        service.save_attribute(
            attribute_id=inactive_attribute_id,
            attribute_type="label",
            name="既存の属性",
            display_order=1,
            is_active=False,
        )
        service.save_employment_category(
            category_id=category.employment_category_id,
            name=category.name,
            condition_type=category.condition_type,
            display_order=category.display_order,
            is_active=False,
        )
        sequence = ConstraintRule(
            str(uuid4()),
            "sequence",
            "all",
            None,
            "required",
            None,
            True,
            90,
            None,
            (
                ("previous", holiday_type.shift_type_id),
                ("following", holiday_type.shift_type_id),
                ("following", incomplete_type.shift_type_id),
            ),
        )
        individual = ConstraintRule(
            str(uuid4()),
            "max_consecutive_days",
            "individual",
            target_id,
            "required",
            None,
            True,
            91,
            5,
        )
        service.save_constraint_rule(sequence, is_new=True)
        service.save_constraint_rule(individual, is_new=True)
        result = build_month_snapshot(
            masters,
            preview.target_month,
            preview.days,
            preview.shift_types,
            tuple((item.target, item.conditions, staff.display_name) for item in preview.targets),
        )
        snapshot = result.snapshot
        assert snapshot.calendar_days[0].requirements[0].minimum_staff == 3
        assert (
            next(
                item.minimum_staff
                for item in snapshot.calendar_days[0].attribute_requirements
                if item.attribute_id == attribute_id and item.interval_index == 0
            )
            == 2
        )
        assert any(
            item.attribute_id == inactive_attribute_id and not item.is_active
            for item in snapshot.attributes
        )
        assert any(
            item.attribute_id == staffing_inactive_id and not item.is_active
            for item in snapshot.attributes
        )
        assert (
            next(
                item.minimum_staff
                for item in snapshot.calendar_days[1].attribute_requirements
                if item.attribute_id == staffing_inactive_id and item.interval_index == 0
            )
            == 1
        )
        assert any(
            item.employment_category_id == category.employment_category_id and not item.is_active
            for item in snapshot.employment_categories
        )
        assert snapshot.targets[0].shift_type_preferences == (
            TargetShiftTypePreference(holiday_type.shift_type_id, "normal"),
        )
        assert result.excluded_rules
        assert any(
            item.constraint_rule_id == sequence.constraint_rule_id for item in result.excluded_rules
        )
        assert all(
            item.constraint_rule_id != sequence.constraint_rule_id
            for item in snapshot.constraint_rules
        )
        assert any(
            item.constraint_rule_id == individual.constraint_rule_id
            for item in snapshot.constraint_rules
        )
        serialized = snapshot_json(snapshot)
        assert parse_month_snapshot(serialized) == snapshot
        assert len(snapshot_sha256(serialized)) == 64
        legacy_json = snapshot_json(
            replace(
                snapshot,
                format_version=1,
                shift_types=tuple(
                    replace(item, paid_leave_half_units=0) for item in snapshot.shift_types
                ),
            )
        )
        assert all("auto_assignable" not in item for item in json.loads(legacy_json)["shift_types"])
        legacy_snapshot = parse_month_snapshot(legacy_json)
        assert legacy_snapshot.format_version == 1
        assert all(
            item.auto_assignable
            is not (
                item.fixed_preference or (item.category == "work" and not item.counts_for_staffing)
            )
            for item in legacy_snapshot.shift_types
        )
        damaged = json.loads(serialized)
        damaged["targets"][0]["shift_type_preferences"] = [
            {"shift_type_id": "missing", "preference": "normal"}
        ]
        with pytest.raises(ValueError, match="勤務種類"):
            parse_month_snapshot(json.dumps(damaged))
        damaged = json.loads(serialized)
        del damaged["targets"][0]["display_order"]
        with pytest.raises(ValueError, match="JSON 形式"):
            parse_month_snapshot(json.dumps(damaged))
        damaged = json.loads(serialized)
        damaged["format_version"] = 4
        with pytest.raises(ValueError, match="形式版"):
            parse_month_snapshot(json.dumps(damaged))
        damaged = json.loads(serialized)
        damaged["calendar_days"][0]["attribute_requirements"].pop()
        with pytest.raises(ValueError, match="48 区間"):
            parse_month_snapshot(json.dumps(damaged))
        damaged = json.loads(serialized)
        damaged["targets"][0]["monthly_conditions"]["conditions"]["regular_hours_min"] = "0.001"
        with pytest.raises(ValueError, match="分単位"):
            parse_month_snapshot(json.dumps(damaged))
        with pytest.raises(ValueError, match="重複"):
            parse_month_snapshot('{"format_version":1,"format_version":1}')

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

        month_repository = SQLiteMonthRepository(connection)
        month_service = ShiftMonthService(month_repository, masters, common)
        original_save_target = month_repository.save_target

        def fail_target_save(value: ShiftMonthTarget) -> None:
            original_save_target(value)
            raise RuntimeError("対象者の保存失敗")

        with monkeypatch.context() as patch:
            patch.setattr(month_repository, "save_target", fail_target_save)
            with pytest.raises(RuntimeError, match="保存失敗"):
                month_service.create_month("2027-04", (target_id,))
        assert month_repository.list_months() == ()

        month_id = month_service.create_month("2027-04", (target_id,))
        month = month_repository.list_months()[0]
        assert month.snapshot_format_version == 3
        assert month.snapshot_sha256 == snapshot_sha256(month.snapshot_json)
        assert parse_month_snapshot(month.snapshot_json).targets[0].shift_target_id == target_id
        current_snapshot = parse_month_snapshot(month.snapshot_json)
        legacy_snapshot = replace(
            current_snapshot,
            format_version=1,
            shift_types=tuple(
                replace(item, paid_leave_half_units=0) for item in current_snapshot.shift_types
            ),
        )
        legacy_json = snapshot_json(legacy_snapshot)
        month = replace(
            month,
            snapshot_json=legacy_json,
            snapshot_format_version=1,
            snapshot_sha256=snapshot_sha256(legacy_json),
        )
        with month_repository.transaction():
            month_repository.save_month(month)
        with pytest.raises(ValueError, match="既に作成"):
            month_service.create_month("2027-04", (target_id,))

        second_staff = CommonStaff(str(uuid4()), "追加担当者", True)
        common.staff = (staff, second_staff)
        new_category_id = service.save_employment_category(
            category_id=None,
            name="新規正社員",
            condition_type="regular",
            display_order=5,
            is_active=True,
        )
        service.save_monthly_conditions(
            new_category_id,
            replace(
                service.get_monthly_conditions(new_category_id),
                fixed_days_off_enabled=True,
                fixed_days_off=8,
            ),
        )
        service.calendar.save_calendar_month_value(
            year.fiscal_year_id, 4, new_category_id, 10, "168"
        )
        new_attribute_id = service.save_attribute(
            attribute_id=None,
            attribute_type="label",
            name="新規属性",
            display_order=5,
            is_active=True,
        )
        second_id = service.save_shift_target(
            target_id=None,
            staff_id=second_staff.staff_id,
            employment_category_id=new_category_id,
            employment_start_date=None,
            employment_end_date=None,
            display_order=1,
            is_active=True,
            attribute_ids=(new_attribute_id,),
            shift_type_preferences=(
                TargetShiftTypePreference(holiday_type.shift_type_id, "normal"),
                TargetShiftTypePreference(incomplete_type.shift_type_id, "avoid"),
            ),
            monthly_overrides=TargetMonthlyConditionOverrides("regular"),
            availability=(),
        )
        previous_snapshot = parse_month_snapshot(month.snapshot_json)
        with month_repository.transaction():
            month_repository.save_month(replace(month, snapshot_sha256="b" * 64))
        with pytest.raises(ValueError, match="ハッシュ"):
            month_service.add_target(month_id, second_id)
        with month_repository.transaction():
            month_repository.save_month(month)
        common.staff = (staff, replace(second_staff, is_active=False))
        with pytest.raises(ValueError, match="無効"):
            month_service.add_target(month_id, second_id)
        common.staff = (staff, second_staff)
        with monkeypatch.context() as patch:
            patch.setattr(month_repository, "save_target", fail_target_save)
            with pytest.raises(RuntimeError, match="保存失敗"):
                month_service.add_target(month_id, second_id)
        assert month_repository.list_months()[0] == month
        assert len(month_repository.list_targets(month_id)) == 1
        month_service.add_target(month_id, second_id)
        updated_month = month_repository.list_months()[0]
        updated_snapshot = parse_month_snapshot(updated_month.snapshot_json)
        assert updated_month.snapshot_format_version == 1
        assert updated_snapshot.format_version == 1
        assert updated_month.snapshot_sha256 == snapshot_sha256(updated_month.snapshot_json)
        assert updated_snapshot.calendar_days == previous_snapshot.calendar_days
        assert updated_snapshot.shift_types == previous_snapshot.shift_types
        assert updated_snapshot.constraint_rules == previous_snapshot.constraint_rules
        assert any(item.attribute_id == new_attribute_id for item in updated_snapshot.attributes)
        assert any(
            item.employment_category_id == new_category_id
            for item in updated_snapshot.employment_categories
        )
        assert any(
            item.employment_category_id == new_category_id and item.prescribed_days_off == 10
            for item in updated_snapshot.monthly_values
        )
        added_target = next(
            item for item in updated_snapshot.targets if item.shift_target_id == second_id
        )
        assert added_target.monthly_conditions.effective_days_off == 10
        assert added_target.shift_type_preferences == (
            TargetShiftTypePreference(holiday_type.shift_type_id, "normal"),
        )
        assert len(updated_snapshot.targets) == 2
        with pytest.raises(ValueError, match="既に"):
            month_service.add_target(month_id, second_id)
        second_target = next(
            item
            for item in month_repository.list_targets(month_id)
            if item.shift_target_id == second_id
        )
        assert (
            month_service.removal_preview(month_id, second_target.shift_month_target_id).target
            == second_target
        )
        request = ShiftRequest(
            str(uuid4()),
            second_target.shift_month_target_id,
            "2027-04-01",
            "day_off",
            None,
            None,
            None,
            False,
            "high",
            staff.staff_id,
            staff.display_name,
            "2026-01-01",
        )
        assignment = ShiftAssignment(
            second_target.shift_month_target_id,
            "2027-04-01",
            holiday_type.shift_type_id,
            True,
            "2026-01-01",
        )
        with month_repository.transaction():
            month_repository.save_request(request)
            month_repository.save_assignment(assignment)
        removal_preview = month_service.removal_preview(
            month_id, second_target.shift_month_target_id
        )
        assert (removal_preview.request_count, removal_preview.assignment_count) == (1, 1)
        original_delete = month_repository.delete_target

        def fail_target_delete(value: str) -> None:
            original_delete(value)
            raise RuntimeError("対象者の削除失敗")

        with monkeypatch.context() as patch:
            patch.setattr(month_repository, "delete_target", fail_target_delete)
            with pytest.raises(RuntimeError, match="削除失敗"):
                month_service.remove_target(month_id, second_target.shift_month_target_id)
        assert month_repository.list_months()[0] == updated_month
        assert len(month_repository.list_targets(month_id)) == 2
        assert month_repository.list_requests(second_target.shift_month_target_id) == (request,)
        assert month_repository.list_assignments(second_target.shift_month_target_id) == (
            assignment,
        )
        month_service.remove_target(month_id, second_target.shift_month_target_id)
        assert not month_repository.list_requests(second_target.shift_month_target_id)
        assert not month_repository.list_assignments(second_target.shift_month_target_id)
        assert (
            len(parse_month_snapshot(month_repository.list_months()[0].snapshot_json).targets) == 1
        )
        assert month_repository.list_months()[0].snapshot_format_version == 1
        first_target = month_repository.list_targets(month_id)[0]
        month_service.remove_target(month_id, first_target.shift_month_target_id)
        final_snapshot = parse_month_snapshot(month_repository.list_months()[0].snapshot_json)
        assert final_snapshot.targets == ()
        assert all(
            item.constraint_rule_id != individual.constraint_rule_id
            for item in final_snapshot.constraint_rules
        )

        connection.execute(
            "UPDATE shift_types SET is_default_holiday = 0 WHERE is_default_holiday = 1"
        )
        check_error("勤務種類", (target_id,))


def test_request_service_validates_and_records_request_editor(tmp_path: Path) -> None:
    with closing(open_database(tmp_path / "shift.db")) as connection:
        primary = CommonStaff(str(uuid4()), "入力者甲", True)
        editor = CommonStaff(str(uuid4()), "入力者乙", True)
        common = _Common((primary, editor))
        masters = SQLiteShiftMasterRepository(connection)
        service = ShiftService(common, masters, SQLiteMonthRepository(connection))
        service.save_settings(replace(service.get_settings(), accounting_method="split"))
        service.calendar.create_fiscal_year(2027)
        category = next(
            item
            for item in service.list_employment_categories()
            if item.condition_type == "regular"
        )
        target_id = service.save_shift_target(
            target_id=None,
            staff_id=primary.staff_id,
            employment_category_id=category.employment_category_id,
            employment_start_date="2027-04-02",
            employment_end_date="2027-04-29",
            display_order=0,
            is_active=True,
            attribute_ids=(),
            shift_type_preferences=(),
            monthly_overrides=TargetMonthlyConditionOverrides("regular"),
            availability=(),
        )
        connection.execute("UPDATE shift_types SET fixed_preference = 1 WHERE name = '公休'")
        month_service = service.months
        assert month_service is not None
        month_id = month_service.create_month("2027-04", (target_id,))
        month_target = month_service.list_targets(month_id)[0]
        snapshot = month_service.get_snapshot(month_id)
        fixed_type = next(item for item in snapshot.shift_types if item.fixed_preference)
        regular_type = next(item for item in snapshot.shift_types if not item.fixed_preference)

        with pytest.raises(ValueError, match="作成中または変更編集中"):
            month_service.save_request(
                month_id,
                month_target.shift_month_target_id,
                request_date="2027-04-05",
                request_type="unavailable",
                shift_type_id=None,
                start_time=None,
                end_time=None,
                ends_next_day=False,
                priority=None,
                entered_by_staff_id=primary.staff_id,
            )
        month_service.start_drafting(month_id)

        whole_day_id = month_service.save_request(
            month_id,
            month_target.shift_month_target_id,
            request_date="2027-04-05",
            request_type="unavailable",
            shift_type_id=None,
            start_time=None,
            end_time=None,
            ends_next_day=False,
            priority=None,
            entered_by_staff_id=primary.staff_id,
        )
        whole_day = next(
            item
            for item in month_service.list_requests(month_target.shift_month_target_id)
            if item.shift_request_id == whole_day_id
        )
        assert (whole_day.start_time, whole_day.end_time, whole_day.ends_next_day) == (
            None,
            None,
            False,
        )
        assert whole_day.entered_by_name_snapshot == primary.display_name
        assert whole_day.entered_at.endswith("Z")

        preference_id = month_service.save_request(
            month_id,
            month_target.shift_month_target_id,
            request_date="2027-04-10",
            request_type="day_off",
            shift_type_id=None,
            start_time=None,
            end_time=None,
            ends_next_day=False,
            priority="high",
            entered_by_staff_id=primary.staff_id,
        )
        updated_id = month_service.save_request(
            month_id,
            month_target.shift_month_target_id,
            request_date="2027-04-10",
            request_type="shift_type_want",
            shift_type_id=regular_type.shift_type_id,
            start_time=None,
            end_time=None,
            ends_next_day=False,
            priority="medium",
            entered_by_staff_id=editor.staff_id,
            request_id=preference_id,
        )
        assert updated_id == preference_id
        updated = next(
            item
            for item in month_service.list_requests(month_target.shift_month_target_id)
            if item.shift_request_id == preference_id
        )
        assert updated.request_type == "shift_type_want"
        assert updated.entered_by_staff_id == editor.staff_id
        assert updated.entered_by_name_snapshot == editor.display_name
        assert updated.priority == "medium"

        fixed_id = month_service.save_request(
            month_id,
            month_target.shift_month_target_id,
            request_date="2027-04-11",
            request_type="fixed_leave",
            shift_type_id=fixed_type.shift_type_id,
            start_time=None,
            end_time=None,
            ends_next_day=False,
            priority=None,
            entered_by_staff_id=primary.staff_id,
        )
        assert fixed_id
        with pytest.raises(ValueError, match="固定希望"):
            month_service.save_request(
                month_id,
                month_target.shift_month_target_id,
                request_date="2027-04-11",
                request_type="day_off",
                shift_type_id=None,
                start_time=None,
                end_time=None,
                ends_next_day=False,
                priority="high",
                entered_by_staff_id=primary.staff_id,
            )
        with pytest.raises(ValueError, match="固定希望"):
            month_service.save_request(
                month_id,
                month_target.shift_month_target_id,
                request_date="2027-04-12",
                request_type="fixed_leave",
                shift_type_id=regular_type.shift_type_id,
                start_time=None,
                end_time=None,
                ends_next_day=False,
                priority=None,
                entered_by_staff_id=primary.staff_id,
            )

        overnight_id = month_service.save_request(
            month_id,
            month_target.shift_month_target_id,
            request_date="2027-04-07",
            request_type="unavailable",
            shift_type_id=None,
            start_time="23:00",
            end_time="01:00",
            ends_next_day=True,
            priority=None,
            entered_by_staff_id=primary.staff_id,
        )
        assert overnight_id
        with pytest.raises(ValueError, match="重複"):
            month_service.save_request(
                month_id,
                month_target.shift_month_target_id,
                request_date="2027-04-08",
                request_type="unavailable",
                shift_type_id=None,
                start_time="00:30",
                end_time="01:00",
                ends_next_day=False,
                priority=None,
                entered_by_staff_id=primary.staff_id,
            )
        with pytest.raises(ValueError, match="対象者の在籍期間"):
            month_service.save_request(
                month_id,
                month_target.shift_month_target_id,
                request_date="2027-04-01",
                request_type="day_off",
                shift_type_id=None,
                start_time=None,
                end_time=None,
                ends_next_day=False,
                priority="high",
                entered_by_staff_id=primary.staff_id,
            )
        with pytest.raises(ValueError, match="対象月内"):
            month_service.save_request(
                month_id,
                month_target.shift_month_target_id,
                request_date="2027-05-01",
                request_type="day_off",
                shift_type_id=None,
                start_time=None,
                end_time=None,
                ends_next_day=False,
                priority="high",
                entered_by_staff_id=primary.staff_id,
            )
        with pytest.raises(ValueError, match="希望日のみ"):
            month_service.save_request(
                month_id,
                month_target.shift_month_target_id,
                request_date="2027-04-15",
                request_type="part_available",
                shift_type_id=None,
                start_time="09:00",
                end_time="17:00",
                ends_next_day=False,
                priority=None,
                entered_by_staff_id=primary.staff_id,
            )
        with pytest.raises(ValueError, match="有効な担当者"):
            month_service.save_request(
                month_id,
                month_target.shift_month_target_id,
                request_date="2027-04-15",
                request_type="day_off",
                shift_type_id=None,
                start_time=None,
                end_time=None,
                ends_next_day=False,
                priority="high",
                entered_by_staff_id=str(uuid4()),
            )
        assert len(month_service.list_requests(month_target.shift_month_target_id)) == 4
