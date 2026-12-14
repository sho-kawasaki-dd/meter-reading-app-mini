from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest
from PySide6.QtCore import QDate
from PySide6.QtWidgets import QApplication, QTableWidget

from shift_mini.core.calendar_contracts import (
    StaffingAttributeRequirement,
    StaffingRequirement,
)
from shift_mini.core.common_settings import CommonStaff
from shift_mini.core.month_contracts import ShiftMonth
from shift_mini.core.service import ShiftService
from shift_mini.db.confirmation_repositories import SQLiteConfirmationRepository
from shift_mini.db.integrity import validate_database
from shift_mini.db.migrations import open_database
from shift_mini.db.month_repositories import SQLiteMonthRepository
from shift_mini.db.repositories import SQLiteShiftMasterRepository
from shift_mini.ui.main_window import ShiftMainWindow
from shift_mini.ui.support_pages import SupportSlotsPage, _SupportSlotDialog


class _CommonSettings:
    def list_staff(self, *, include_inactive: bool = False) -> tuple[CommonStaff, ...]:
        return ()

    def get_timezone(self) -> str:
        return "Asia/Tokyo"


def _cell_text(table: QTableWidget, row: int, column: int) -> str:
    item = table.item(row, column)
    assert item is not None
    return item.text()


@pytest.fixture
def support_database(tmp_path: Path):
    path = tmp_path / "shift.db"
    connection = open_database(path)
    service = ShiftService(
        _CommonSettings(),
        SQLiteShiftMasterRepository(connection),
        SQLiteMonthRepository(connection),
        confirmation_repository=SQLiteConfirmationRepository(connection),
    )
    try:
        yield connection, path, service
    finally:
        connection.close()


def _requirements(value: int) -> tuple[StaffingRequirement, ...]:
    return tuple(StaffingRequirement(index, value if index == 18 else 0) for index in range(48))


def _attribute_requirements(
    attribute_id: str, value: int
) -> tuple[StaffingAttributeRequirement, ...]:
    return tuple(
        StaffingAttributeRequirement(attribute_id, index, value if index == 18 else 0)
        for index in range(48)
    )


def _prepare_calendar(service: ShiftService) -> tuple[str, str]:
    year = service.calendar.create_fiscal_year(2027)
    day = next(
        item
        for item in service.calendar.list_calendar_days(year.fiscal_year_id)
        if item.calendar_date == "2027-04-02"
    )
    day_type = next(
        item for item in service.calendar.list_day_types() if item.day_type_id == day.day_type_id
    )
    attribute_id = service.save_attribute(
        attribute_id=None,
        attribute_type="qualification",
        name="介護福祉士",
        display_order=0,
        is_active=True,
    )
    service.calendar.save_staffing_requirements(day_type.day_type_id, _requirements(3))
    service.calendar.save_staffing_attribute_requirements(
        day_type.day_type_id, attribute_id, _attribute_requirements(attribute_id, 2)
    )
    return day.calendar_day_id, attribute_id


def _save_month_and_version(
    connection,
    year_month: str,
    status: str,
    support_slot_id: str,
) -> str:
    month_id = str(uuid4())
    timestamp = "2027-04-01T00:00:00Z"
    months = SQLiteMonthRepository(connection)
    with months.transaction():
        months.save_month(
            ShiftMonth(
                month_id,
                year_month,
                status,
                "{}",
                1,
                "a" * 64,
                timestamp,
                timestamp,
                timestamp,
                timestamp,
                timestamp if status == "revising" else None,
            )
        )
    connection.execute(
        """
        INSERT INTO shift_month_versions (
            shift_month_id, version, confirmed_at, confirmed_by_staff_id,
            confirmed_by_name_snapshot, change_reason, required_violation_reason,
            unconfirmed_support_reason, snapshot_sha256, content_sha256,
            evaluation_json, required_violation_count, warning_count,
            shortage_interval_count, previous_month_id, previous_version,
            next_month_id, next_version
        ) VALUES (?, 1, ?, ?, '担当者', NULL, NULL, NULL, ?, ?, '{}', 0, 0, 0,
                  NULL, NULL, NULL, NULL)
        """,
        (month_id, timestamp, str(uuid4()), "b" * 64, "c" * 64),
    )
    connection.execute(
        """
        INSERT INTO shift_version_support_slots (
            shift_month_id, version, support_slot_id, slot_date, start_time,
            end_time, staff_count, source_name, staff_name, notes, status, attributes_json
        )
        SELECT ?, 1, support_slot_id, slot_date, start_time, end_time,
               staff_count, source_name, staff_name, notes, status, '[]'
        FROM support_slots WHERE support_slot_id = ?
        """,
        (month_id, support_slot_id),
    )
    return month_id


def _save(
    service: ShiftService,
    *,
    start_time: str = "09:00",
    end_time: str = "10:00",
    staff_count: int = 2,
    status: str = "confirmed",
    attribute_ids: tuple[str, ...] = (),
) -> str:
    return service.support_slots.save(
        support_slot_id=None,
        slot_date="2027-04-02",
        start_time=start_time,
        end_time=end_time,
        staff_count=staff_count,
        source_name="応援派遣元",
        staff_name="応援者",
        notes="備考",
        status=status,
        attribute_ids=attribute_ids,
    )


def test_support_slots_crud_month_listing_and_integrity(support_database) -> None:
    connection, path, service = support_database
    _day_id, attribute_id = _prepare_calendar(service)
    support_id = _save(service, attribute_ids=(attribute_id,))

    slots = service.support_slots.list_month("2027-04")
    assert len(slots) == 1
    assert slots[0].support_slot_id == support_id
    assert slots[0].attribute_ids == (attribute_id,)
    assert service.support_slots.list_month("2027-05") == ()
    assert connection.execute("SELECT COUNT(*) FROM support_slot_attributes").fetchone() == (1,)

    service.support_slots.save(
        support_slot_id=support_id,
        slot_date="2027-04-03",
        start_time="10:00",
        end_time="11:00",
        staff_count=3,
        source_name="派遣元変更",
        staff_name=None,
        notes="編集済み",
        status="unconfirmed",
        attribute_ids=(),
    )
    edited = service.support_slots.list_month("2027-04")[0]
    assert (edited.slot_date, edited.staff_count, edited.status, edited.attribute_ids) == (
        "2027-04-03",
        3,
        "unconfirmed",
        (),
    )
    service.support_slots.set_status(support_id, "cancelled")
    assert service.support_slots.list_month("2027-04")[0].status == "cancelled"
    service.support_slots.delete(support_id)
    assert service.support_slots.list_month("2027-04") == ()
    validate_database(path)


def test_confirmed_month_rejects_support_slot_changes(support_database) -> None:
    connection, _path, service = support_database
    _prepare_calendar(service)
    support_id = _save(service)
    outside_support_id = service.support_slots.save(
        support_slot_id=None,
        slot_date="2027-03-20",
        start_time="09:00",
        end_time="10:00",
        staff_count=1,
        source_name="他月の派遣元",
        staff_name=None,
        notes="",
        status="confirmed",
        attribute_ids=(),
    )
    _save_month_and_version(connection, "2027-04", "confirmed", support_id)

    with pytest.raises(ValueError, match="確定済み"):
        _save(service, status="confirmed")
    with pytest.raises(ValueError, match="確定済み"):
        service.support_slots.save(
            support_slot_id=support_id,
            slot_date="2027-04-02",
            start_time="09:00",
            end_time="10:00",
            staff_count=2,
            source_name="派遣元",
            staff_name=None,
            notes="編集",
            status="confirmed",
            attribute_ids=(),
        )
    with pytest.raises(ValueError, match="確定済み"):
        service.support_slots.set_status(support_id, "cancelled")
    with pytest.raises(ValueError, match="確定済み"):
        service.support_slots.delete(support_id)
    with pytest.raises(ValueError, match="確定済み"):
        service.support_slots.save(
            support_slot_id=outside_support_id,
            slot_date="2027-04-04",
            start_time="09:00",
            end_time="10:00",
            staff_count=1,
            source_name="他月の派遣元",
            staff_name=None,
            notes="確定月への移動",
            status="confirmed",
            attribute_ids=(),
        )


def test_revising_month_allows_same_month_updates_and_new_slot_deletion(
    support_database,
) -> None:
    connection, _path, service = support_database
    _prepare_calendar(service)
    support_id = _save(service)
    _save_month_and_version(connection, "2027-04", "revising", support_id)

    service.support_slots.save(
        support_slot_id=support_id,
        slot_date="2027-04-03",
        start_time="10:00",
        end_time="11:00",
        staff_count=3,
        source_name="更新した派遣元",
        staff_name="応援者",
        notes="同月内の変更",
        status="confirmed",
        attribute_ids=(),
    )
    assert service.support_slots.list_month("2027-04")[0].slot_date == "2027-04-03"
    with pytest.raises(ValueError, match="変更編集中"):
        service.support_slots.save(
            support_slot_id=support_id,
            slot_date="2027-05-01",
            start_time="10:00",
            end_time="11:00",
            staff_count=3,
            source_name="更新した派遣元",
            staff_name="応援者",
            notes="月外への移動",
            status="confirmed",
            attribute_ids=(),
        )
    with pytest.raises(ValueError, match="中止"):
        service.support_slots.delete(support_id)

    added_id = service.support_slots.save(
        support_slot_id=None,
        slot_date="2027-04-04",
        start_time="09:00",
        end_time="10:00",
        staff_count=1,
        source_name="今回追加",
        staff_name=None,
        notes="",
        status="unconfirmed",
        attribute_ids=(),
    )
    service.support_slots.delete(added_id)
    assert all(
        item.support_slot_id != added_id for item in service.support_slots.list_month("2027-04")
    )


@pytest.mark.parametrize(
    ("start_time", "end_time", "staff_count", "message"),
    (
        ("09:15", "10:00", 2, "30 分単位"),
        ("09:00", "09:00", 2, "終了時刻より前"),
        ("09:00", "10:00", 0, "1〜99"),
        ("09:00", "10:00", 100, "1〜99"),
    ),
)
def test_support_slots_reject_invalid_times_and_staff_counts(
    support_database,
    start_time: str,
    end_time: str,
    staff_count: int,
    message: str,
) -> None:
    _connection, _path, service = support_database
    _prepare_calendar(service)
    with pytest.raises(ValueError, match=message):
        service.support_slots.save(
            support_slot_id=None,
            slot_date="2027-04-02",
            start_time=start_time,
            end_time=end_time,
            staff_count=staff_count,
            source_name="派遣元",
            staff_name=None,
            notes="",
            status="confirmed",
            attribute_ids=(),
        )


def test_support_slot_preview_separates_status_and_routes_attribute_staff(support_database) -> None:
    connection, _path, service = support_database
    day_id, attribute_id = _prepare_calendar(service)
    _save(service, status="confirmed", staff_count=2, attribute_ids=(attribute_id,))
    _save(service, start_time="09:30", end_time="10:30", status="unconfirmed", staff_count=1)
    _save(service, status="cancelled", staff_count=8, attribute_ids=(attribute_id,))

    day_type_id = next(
        day.day_type_id
        for year in service.calendar.list_fiscal_years()
        for day in service.calendar.list_calendar_days(year.fiscal_year_id)
        if day.calendar_day_id == day_id
    )
    before = service.calendar.list_staffing_requirements(day_type_id)
    preview = service.support_slots.preview("2027-04-02")
    general = next(item for item in preview if item.interval_index == 18 and item.target_id is None)
    attribute = next(
        item for item in preview if item.interval_index == 18 and item.target_id == attribute_id
    )
    assert (
        general.minimum_staff,
        general.confirmed_support,
        general.unconfirmed_support,
        general.own_required,
    ) == (3, 2, 0, 1)
    next_general = next(
        item for item in preview if item.interval_index == 19 and item.target_id is None
    )
    assert (
        next_general.minimum_staff,
        next_general.confirmed_support,
        next_general.unconfirmed_support,
        next_general.own_required,
    ) == (0, 2, 1, 0)
    assert (
        attribute.minimum_staff,
        attribute.confirmed_support,
        attribute.unconfirmed_support,
        attribute.own_required,
    ) == (2, 2, 0, 0)
    next_attribute = next(
        item for item in preview if item.target_id == attribute_id and item.interval_index == 19
    )
    assert (
        next_attribute.minimum_staff,
        next_attribute.confirmed_support,
        next_attribute.unconfirmed_support,
    ) == (0, 2, 0)
    assert service.calendar.list_staffing_requirements(day_type_id) == before
    assert connection.execute(
        "SELECT COUNT(*) FROM support_slots WHERE status = 'cancelled'"
    ).fetchone() == (1,)


def test_support_preview_uses_date_override_without_changing_baseline(support_database) -> None:
    _connection, _path, service = support_database
    day_id, attribute_id = _prepare_calendar(service)
    service.calendar.save_staffing_date_override(
        day_id,
        _requirements(5),
        _attribute_requirements(attribute_id, 4),
    )
    preview = service.support_slots.preview("2027-04-02")
    general = next(item for item in preview if item.interval_index == 18 and item.target_id is None)
    attribute = next(
        item for item in preview if item.interval_index == 18 and item.target_id == attribute_id
    )
    assert general.minimum_staff == 5
    assert attribute.minimum_staff == 4
    day_type_id = next(
        day.day_type_id
        for year in service.calendar.list_fiscal_years()
        for day in service.calendar.list_calendar_days(year.fiscal_year_id)
        if day.calendar_day_id == day_id
    )
    assert service.calendar.list_staffing_requirements(day_type_id)[18].minimum_staff == 3


def test_support_slots_reject_missing_calendar_and_invalid_attribute(support_database) -> None:
    _connection, _path, service = support_database
    with pytest.raises(ValueError, match="年度カレンダー"):
        service.support_slots.preview("2027-04-02")
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        service.support_slots.preview("2027-02-30")
    _prepare_calendar(service)
    with pytest.raises(ValueError, match="存在しない属性"):
        _save(service, attribute_ids=(str(uuid4()),))


def test_support_slots_reject_invalid_months_and_inputs(support_database) -> None:
    _connection, _path, service = support_database
    for year_month in ("2027-4", "2027-13", "not-a-month"):
        with pytest.raises(ValueError, match="YYYY-MM"):
            service.support_slots.list_month(year_month)
    _day_id, attribute_id = _prepare_calendar(service)
    valid = {
        "support_slot_id": None,
        "slot_date": "2027-04-02",
        "start_time": "09:00",
        "end_time": "10:00",
        "staff_count": 1,
        "source_name": "派遣元",
        "staff_name": None,
        "notes": "",
        "status": "confirmed",
        "attribute_ids": (),
    }
    for changes, message in (
        ({"slot_date": "2027-02-30"}, "YYYY-MM-DD"),
        ({"source_name": ""}, "派遣元"),
        ({"source_name": " 派遣元"}, "前後に空白"),
        ({"status": "unknown"}, "状態"),
        ({"attribute_ids": ("bad-uuid",)}, "UUID"),
        ({"attribute_ids": (attribute_id, attribute_id)}, "重複"),
    ):
        with pytest.raises(ValueError, match=message):
            service.support_slots.save(**(valid | changes))


def test_support_slots_allow_end_of_day_and_keep_existing_inactive_attributes(
    support_database,
) -> None:
    _connection, _path, service = support_database
    _day_id, attribute_id = _prepare_calendar(service)
    support_id = _save(
        service,
        start_time="23:30",
        end_time="24:00",
        attribute_ids=(attribute_id,),
    )
    service.save_attribute(
        attribute_id=attribute_id,
        attribute_type="qualification",
        name="介護福祉士",
        display_order=0,
        is_active=False,
    )
    with pytest.raises(ValueError, match="無効な属性"):
        _save(service, start_time="20:00", end_time="21:00", attribute_ids=(attribute_id,))
    service.support_slots.save(
        support_slot_id=support_id,
        slot_date="2027-04-02",
        start_time="23:30",
        end_time="24:00",
        staff_count=2,
        source_name="派遣元",
        staff_name=None,
        notes="",
        status="confirmed",
        attribute_ids=(attribute_id,),
    )
    assert service.support_slots.list_month("2027-04")[0].attribute_ids == (attribute_id,)
    final_interval = next(
        item
        for item in service.support_slots.preview("2027-04-02")
        if item.interval_index == 47 and item.target_id == attribute_id
    )
    assert final_interval.confirmed_support == 2


def test_support_slots_reject_missing_and_invalid_records(support_database) -> None:
    _connection, _path, service = support_database
    with pytest.raises(ValueError, match="UUID"):
        service.support_slots.set_status("not-a-uuid", "confirmed")
    with pytest.raises(ValueError, match="状態"):
        service.support_slots.set_status(str(uuid4()), "unknown")
    with pytest.raises(ValueError, match="見つかりません"):
        service.support_slots.set_status(str(uuid4()), "confirmed")
    with pytest.raises(ValueError, match="見つかりません"):
        service.support_slots.delete(str(uuid4()))
    with pytest.raises(ValueError, match="見つかりません"):
        service.support_slots.save(
            support_slot_id=str(uuid4()),
            slot_date="2027-04-02",
            start_time="09:00",
            end_time="10:00",
            staff_count=1,
            source_name="派遣元",
            staff_name=None,
            notes="",
            status="confirmed",
            attribute_ids=(),
        )


@pytest.mark.parametrize(
    ("statement", "error"),
    (
        ("UPDATE support_slots SET start_time = '09:15'", "30 分単位"),
        ("UPDATE support_slots SET slot_date = '2027-4-2'", "YYYY-MM-DD"),
        ("UPDATE support_slots SET created_at = 'not-a-time'", "記録時刻が不正"),
        ("UPDATE support_slots SET created_at = '2026-12-12T00:00:00+09:00'", "UTC"),
        ("UPDATE support_slots SET source_name = ' '", "派遣元が不正"),
        ("UPDATE support_slots SET status = 'unknown'", "備考または状態"),
    ),
)
def test_restore_integrity_checks_support_slot_values(
    support_database, statement: str, error: str
) -> None:
    connection, path, service = support_database
    _prepare_calendar(service)
    _save(service)
    validate_database(path)
    connection.execute("PRAGMA ignore_check_constraints = ON")
    connection.execute(statement)
    connection.execute("PRAGMA ignore_check_constraints = OFF")
    with pytest.raises(ValueError, match=error):
        validate_database(path)


def test_restore_integrity_rejects_unknown_support_attribute(support_database) -> None:
    connection, path, service = support_database
    _prepare_calendar(service)
    support_id = _save(service)
    connection.execute("PRAGMA foreign_keys = OFF")
    connection.execute(
        "INSERT INTO support_slot_attributes VALUES (?, ?)",
        (support_id, str(uuid4())),
    )
    with pytest.raises(ValueError, match="内部参照"):
        validate_database(path)


def test_support_slots_page_is_registered_and_previews(
    qapp: QApplication, support_database
) -> None:
    _connection, _path, service = support_database
    _prepare_calendar(service)
    window = ShiftMainWindow(
        service,
        open_common_settings=lambda: None,
        open_backup_restore=lambda: None,
    )
    page = window.support_page
    assert isinstance(window.tab_pages["受入応援枠"], SupportSlotsPage)
    page.month_edit.setDate(QDate(2027, 4, 1))
    page.reload()

    dialog = _SupportSlotDialog(service, page, default_date=QDate(2027, 4, 2))
    dialog.start_time.setCurrentText("09:00")
    dialog.end_time.setCurrentText("09:30")
    dialog.staff_count.setValue(2)
    dialog.source_name.setText("画面入力派遣元")
    dialog.status.setCurrentIndex(dialog.status.findData("unconfirmed"))
    page._save_dialog(dialog, None)
    assert page.table.rowCount() == 1
    assert _cell_text(page.table, 0, 2) == "画面入力派遣元"
    assert _cell_text(page.table, 0, 6) == "未確定"

    current_slot = page._slots[0]
    edit_dialog = _SupportSlotDialog(
        service,
        page,
        current_slot,
        default_date=QDate(2027, 4, 2),
    )
    edit_dialog.status.setCurrentIndex(edit_dialog.status.findData("confirmed"))
    page._save_dialog(edit_dialog, current_slot)
    assert _cell_text(page.table, 0, 6) == "確定"

    page.preview_date.setDate(QDate(2027, 4, 2))
    page._reload_preview()
    assert page.preview_table.rowCount() == 49
    assert _cell_text(page.preview_table, 18, 1) == "09:00〜09:30"
    window.close()
