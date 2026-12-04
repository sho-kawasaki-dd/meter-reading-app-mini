from __future__ import annotations

from uuid import uuid4

import pytest

from building_manager_mini.core.legacy_restore import (
    AddNewStaff,
    LegacyRestoreChoices,
    LegacyRestoreContext,
    LegacyRestorePlanError,
    LegacyStaffRecord,
    MatchExistingStaff,
    build_legacy_restore_plan,
    unresolved_legacy_staff,
    validate_legacy_restore_startup_state,
)
from building_manager_mini.core.settings_contracts import Staff


def _staff(name: str, *, active: bool = True, staff_id: str | None = None) -> Staff:
    return Staff(staff_id or str(uuid4()), name, active, "")


def _context(
    *,
    legacy_staff: tuple[LegacyStaffRecord, ...] = (),
    legacy_timezone: str = "Asia/Tokyo",
    meter_database_exists: bool = True,
    current_series_id: str | None = None,
    common_staff: tuple[Staff, ...] = (),
    legacy_staff_id_map: dict[int, str] | None = None,
    current_timezone: str = "Asia/Tokyo",
    business_date_dependencies: bool | None = False,
) -> LegacyRestoreContext:
    return LegacyRestoreContext(
        legacy_staff,
        legacy_timezone,
        meter_database_exists,
        current_series_id,
        common_staff,
        legacy_staff_id_map or {},
        current_timezone,
        business_date_dependencies,
    )


@pytest.mark.parametrize(
    ("legacy_staff_id", "name", "reference_count"),
    [(0, "旧担当", 0), (1, "  ", 0), (1, "旧担当", -1)],
)
def test_legacy_staff_record_rejects_invalid_values(
    legacy_staff_id: int, name: str, reference_count: int
) -> None:
    with pytest.raises(LegacyRestorePlanError):
        LegacyStaffRecord(legacy_staff_id, name, True, reference_count)


def test_context_rejects_duplicate_legacy_ids_and_names() -> None:
    with pytest.raises(LegacyRestorePlanError, match="ID が重複"):
        _context(
            legacy_staff=(
                LegacyStaffRecord(1, "旧 A", True, 0),
                LegacyStaffRecord(1, "旧 B", True, 0),
            )
        )
    with pytest.raises(LegacyRestorePlanError, match="名が重複"):
        _context(
            legacy_staff=(
                LegacyStaffRecord(1, " 旧担当 ", True, 0),
                LegacyStaffRecord(2, "旧担当", True, 0),
            )
        )


def test_context_rejects_inconsistent_meter_state_and_invalid_timezone() -> None:
    with pytest.raises(LegacyRestorePlanError, match="系統 UUID は指定できません"):
        _context(meter_database_exists=False, current_series_id=str(uuid4()))
    with pytest.raises(LegacyRestorePlanError, match="タイムゾーンが不正"):
        _context(current_timezone="Not/A_Zone")


@pytest.mark.parametrize(
    (
        "common_exists",
        "meter_version",
        "legacy_exists",
        "restoring_legacy",
        "allowed",
    ),
    [
        (True, None, False, False, True),
        (True, 7, True, False, True),
        (True, 8, True, False, True),
        (True, None, True, True, True),
        (True, None, True, False, False),
        (False, 7, False, False, False),
        (True, 6, False, False, False),
        (False, None, False, False, False),
    ],
)
def test_legacy_restore_startup_state_policy(
    common_exists: bool,
    meter_version: int | None,
    legacy_exists: bool,
    restoring_legacy: bool,
    allowed: bool,
) -> None:
    if allowed:
        validate_legacy_restore_startup_state(
            common_database_exists=common_exists,
            meter_database_schema_version=meter_version,
            legacy_database_exists=legacy_exists,
            restoring_legacy_database=restoring_legacy,
        )
    else:
        with pytest.raises(LegacyRestorePlanError):
            validate_legacy_restore_startup_state(
                common_database_exists=common_exists,
                meter_database_schema_version=meter_version,
                legacy_database_exists=legacy_exists,
                restoring_legacy_database=restoring_legacy,
            )


def test_context_rejects_mapping_to_missing_common_staff() -> None:
    with pytest.raises(LegacyRestorePlanError, match="存在しない共通担当者"):
        _context(
            current_series_id=str(uuid4()),
            legacy_staff_id_map={1: str(uuid4())},
        )


def test_same_series_reuses_mapping_without_rewinding_current_staff() -> None:
    series_id = str(uuid4())
    current_staff = _staff("現在の氏名", active=True)
    context = _context(
        legacy_staff=(LegacyStaffRecord(1, "旧氏名", False, 3),),
        current_series_id=series_id,
        common_staff=(current_staff,),
        legacy_staff_id_map={1: current_staff.staff_id},
    )

    plan = build_legacy_restore_plan(context, LegacyRestoreChoices("same"))

    assert plan.source_series_id == series_id
    assert plan.staff_id_map == ((1, current_staff.staff_id),)
    assert plan.staff_matches[0].disposition == "reused"
    assert plan.staff_matches[0].legacy_display_name == "旧氏名"
    assert plan.staff_matches[0].is_active is False
    assert plan.staff_matches[0].correction_reference_count == 3
    assert plan.staff_to_add == ()
    assert plan.mapping_additions == ()
    assert plan.replacement_database_ids == ("meter-reading",)


@pytest.mark.parametrize(
    ("meter_database_exists", "current_series_id"),
    [(False, None), (True, None)],
)
def test_same_series_is_unavailable_without_an_existing_series_uuid(
    meter_database_exists: bool, current_series_id: str | None
) -> None:
    context = _context(
        legacy_staff=(LegacyStaffRecord(1, "旧担当", True, 0),),
        meter_database_exists=meter_database_exists,
        current_series_id=current_series_id,
    )

    assert unresolved_legacy_staff(context, "separate") == context.legacy_staff
    with pytest.raises(LegacyRestorePlanError, match="同じ系統は選択できません"):
        build_legacy_restore_plan(context, LegacyRestoreChoices("same"))


def test_separate_series_requires_explicit_matches_and_creates_new_staff() -> None:
    series_id = str(uuid4())
    existing = _staff("既存担当")
    context = _context(
        legacy_staff=(
            LegacyStaffRecord(1, "旧担当 A", True, 2),
            LegacyStaffRecord(2, "旧担当 B", False, 0),
        ),
        current_series_id=series_id,
        common_staff=(existing,),
        legacy_staff_id_map={1: existing.staff_id},
    )

    assert tuple(item.legacy_staff_id for item in unresolved_legacy_staff(context, "same")) == (2,)
    assert tuple(item.legacy_staff_id for item in unresolved_legacy_staff(context, "separate")) == (
        1,
        2,
    )
    with pytest.raises(LegacyRestorePlanError, match="未解決"):
        build_legacy_restore_plan(context, LegacyRestoreChoices("separate"))

    plan = build_legacy_restore_plan(
        context,
        LegacyRestoreChoices(
            "separate",
            (
                MatchExistingStaff(1, existing.staff_id),
                AddNewStaff(2, "  新規担当  "),
            ),
        ),
    )

    assert plan.source_series_id != series_id
    assert plan.staff_id_map[0][0] == 1
    assert plan.staff_id_map[1][0] == 2
    assert plan.mapping_additions[0] == (1, existing.staff_id)
    assert plan.staff_matches[0].disposition == "matched"
    assert plan.staff_matches[1].disposition == "added"
    assert plan.staff_to_add[0].display_name == "新規担当"
    assert plan.staff_to_add[0].is_active is False
    assert plan.replacement_database_ids == ("common", "meter-reading")


def test_duplicate_legacy_id_resolution_is_rejected() -> None:
    context = _context(
        legacy_staff=(LegacyStaffRecord(1, "旧 A", True, 0), LegacyStaffRecord(2, "旧 B", True, 0))
    )

    with pytest.raises(LegacyRestorePlanError):
        build_legacy_restore_plan(
            context,
            LegacyRestoreChoices(
                "separate",
                (MatchExistingStaff(1, str(uuid4())), MatchExistingStaff(1, str(uuid4()))),
            ),
        )


def test_same_staff_cannot_be_assigned_to_multiple_legacy_ids() -> None:
    common_staff = _staff("既存担当")
    context = _context(
        legacy_staff=(LegacyStaffRecord(1, "旧 A", True, 0), LegacyStaffRecord(2, "旧 B", True, 0)),
        common_staff=(common_staff,),
    )
    choices = LegacyRestoreChoices(
        "separate",
        (
            MatchExistingStaff(1, common_staff.staff_id),
            MatchExistingStaff(2, common_staff.staff_id),
        ),
    )

    with pytest.raises(LegacyRestorePlanError, match="1 対 1"):
        build_legacy_restore_plan(context, choices)


def test_same_series_cannot_reuse_staff_already_bound_to_another_legacy_id() -> None:
    series_id = str(uuid4())
    common_staff = _staff("既存担当")
    context = _context(
        legacy_staff=(LegacyStaffRecord(1, "旧 A", True, 0), LegacyStaffRecord(2, "旧 B", True, 0)),
        current_series_id=series_id,
        common_staff=(common_staff,),
        legacy_staff_id_map={1: common_staff.staff_id},
    )

    with pytest.raises(LegacyRestorePlanError, match="1 対 1"):
        build_legacy_restore_plan(
            context,
            LegacyRestoreChoices("same", (MatchExistingStaff(2, common_staff.staff_id),)),
        )


@pytest.mark.parametrize(
    ("common_staff", "resolutions"),
    [
        ((_staff("同じ氏名"),), (AddNewStaff(1, "同じ氏名"),)),
        ((), (AddNewStaff(1, " 重複 "), AddNewStaff(2, "重複"))),
    ],
)
def test_duplicate_names_require_renaming(
    common_staff: tuple[Staff, ...], resolutions: tuple[AddNewStaff, ...]
) -> None:
    context = _context(
        legacy_staff=tuple(
            LegacyStaffRecord(index, f"旧担当 {index}", True, 0)
            for index in range(1, len(resolutions) + 1)
        ),
        common_staff=common_staff,
    )

    with pytest.raises(LegacyRestorePlanError, match="重複"):
        build_legacy_restore_plan(context, LegacyRestoreChoices("separate", resolutions))


@pytest.mark.parametrize("dependencies", [True, None])
def test_timezone_change_is_blocked_by_dependencies_or_unknown_result(
    dependencies: bool | None,
) -> None:
    context = _context(
        legacy_timezone="America/New_York",
        current_timezone="Asia/Tokyo",
        business_date_dependencies=dependencies,
    )

    with pytest.raises(LegacyRestorePlanError, match="判定できない"):
        build_legacy_restore_plan(
            context,
            LegacyRestoreChoices("separate", confirm_timezone_change=True),
        )


def test_timezone_change_requires_confirmation_and_adds_common_database() -> None:
    context = _context(
        legacy_timezone=" America/New_York ",
        current_timezone="Asia/Tokyo",
        business_date_dependencies=False,
    )

    with pytest.raises(LegacyRestorePlanError, match="採用を確認"):
        build_legacy_restore_plan(context, LegacyRestoreChoices("separate"))

    plan = build_legacy_restore_plan(
        context,
        LegacyRestoreChoices("separate", confirm_timezone_change=True),
    )

    assert plan.timezone == "America/New_York"
    assert plan.timezone_changed
    assert plan.replacement_database_ids == ("common", "meter-reading")


def test_equal_timezone_does_not_require_a_dependency_result_or_confirmation() -> None:
    context = _context(business_date_dependencies=None)

    plan = build_legacy_restore_plan(context, LegacyRestoreChoices("separate"))

    assert not plan.timezone_changed
    assert plan.replacement_database_ids == ("meter-reading",)


def test_new_mapping_alone_requires_replacing_both_databases() -> None:
    current_staff = _staff("対応先")
    context = _context(
        legacy_staff=(LegacyStaffRecord(1, "旧担当", True, 0),),
        current_series_id=str(uuid4()),
        common_staff=(current_staff,),
    )

    plan = build_legacy_restore_plan(
        context,
        LegacyRestoreChoices("same", (MatchExistingStaff(1, current_staff.staff_id),)),
    )

    assert plan.staff_to_add == ()
    assert plan.mapping_additions == ((1, current_staff.staff_id),)
    assert plan.replacement_database_ids == ("common", "meter-reading")


def test_invalid_existing_mapping_is_rejected_at_context_creation() -> None:
    common_staff = _staff("担当者")
    with pytest.raises(LegacyRestorePlanError, match="1 対 1"):
        _context(
            current_series_id=str(uuid4()),
            common_staff=(common_staff,),
            legacy_staff_id_map={1: common_staff.staff_id, 2: common_staff.staff_id},
        )
