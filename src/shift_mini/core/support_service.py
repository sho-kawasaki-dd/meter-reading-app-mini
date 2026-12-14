from __future__ import annotations

import re
import uuid
from collections.abc import Callable
from dataclasses import replace
from datetime import date

from building_manager_mini.core.timeutil import utc_now
from shift_mini.core.calendar_service import ShiftCalendarService
from shift_mini.core.confirmation_contracts import ConfirmationRepository
from shift_mini.core.master_contracts import Attribute, ShiftMasterRepository
from shift_mini.core.month_contracts import MonthRepository
from shift_mini.core.support_contracts import SupportSlot, SupportStaffingPreview

_TIME = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]\Z")
_STATUSES = frozenset({"unconfirmed", "confirmed", "cancelled"})
_ATTRIBUTE_TYPES = ("position", "qualification", "label")


class ShiftSupportService:
    def __init__(
        self,
        repository: ShiftMasterRepository,
        calendar: ShiftCalendarService,
        list_attributes: Callable[[str], tuple[Attribute, ...]],
        *,
        month_repository: MonthRepository | None = None,
        confirmation_repository: ConfirmationRepository | None = None,
    ) -> None:
        self._repository = repository
        self._calendar = calendar
        self._list_attributes = list_attributes
        self._months = month_repository
        self._confirmations = confirmation_repository

    def list_month(self, year_month: str) -> tuple[SupportSlot, ...]:
        try:
            year, month = (int(part) for part in year_month.split("-"))
            start = date(year, month, 1)
        except (ValueError, TypeError) as error:
            raise ValueError("対象月は YYYY-MM 形式で指定してください。") from error
        if start.strftime("%Y-%m") != year_month:
            raise ValueError("対象月は YYYY-MM 形式で指定してください。")
        end_year = year + (month == 12)
        end_month = month % 12 + 1
        end = f"{end_year:04d}-{end_month:02d}-01"
        return self._repository.list_support_slots(start.isoformat(), end)

    def save(
        self,
        *,
        support_slot_id: str | None,
        slot_date: str,
        start_time: str,
        end_time: str,
        staff_count: int,
        source_name: str,
        staff_name: str | None,
        notes: str,
        status: str,
        attribute_ids: tuple[str, ...],
    ) -> str:
        _validate_date(slot_date)
        start = _time_minutes(start_time, "開始時刻", allow_end_of_day=False)
        end = _time_minutes(end_time, "終了時刻", allow_end_of_day=True)
        if start >= end:
            raise ValueError("開始時刻は終了時刻より前にしてください。")
        if start % 30 or end % 30:
            raise ValueError("開始・終了時刻は 30 分単位にしてください。")
        if type(staff_count) is not int or not 1 <= staff_count <= 99:
            raise ValueError("応援人数は 1〜99 人にしてください。")
        if not source_name.strip():
            raise ValueError("派遣元を入力してください。")
        if source_name != source_name.strip():
            raise ValueError("派遣元の前後に空白を含めないでください。")
        normalized_staff_name = staff_name.strip() if staff_name and staff_name.strip() else None
        if status not in _STATUSES:
            raise ValueError("応援枠の状態が不正です。")
        if len(set(attribute_ids)) != len(attribute_ids):
            raise ValueError("属性が重複しています。")
        for attribute_id in attribute_ids:
            _validate_uuid(attribute_id)

        identifier = str(uuid.uuid4()) if support_slot_id is None else support_slot_id
        _validate_uuid(identifier)
        with self._repository.transaction():
            existing = self._repository.get_support_slot(identifier)
            if support_slot_id is None and existing is not None:
                raise ValueError("応援枠の識別子が既に使われています。")
            if support_slot_id is not None and existing is None:
                raise ValueError("受入応援枠が見つかりません。")
            self._ensure_slot_mutable(existing, slot_date)

            old_attributes = set(() if existing is None else existing.attribute_ids)
            available_attributes = {
                item.attribute_id: item
                for kind in _ATTRIBUTE_TYPES
                for item in self._list_attributes(kind)
            }
            for attribute_id in attribute_ids:
                attribute = available_attributes.get(attribute_id)
                if attribute is None:
                    raise ValueError("存在しない属性が指定されています。")
                if not attribute.is_active and attribute_id not in old_attributes:
                    raise ValueError("無効な属性は新しい応援枠に指定できません。")

            now = _utc_timestamp()
            slot = SupportSlot(
                identifier,
                slot_date,
                start_time,
                end_time,
                staff_count,
                source_name,
                normalized_staff_name,
                notes,
                status,
                tuple(sorted(attribute_ids)),
                existing.created_at if existing is not None else now,
                now,
            )
            self._repository.save_support_slot(slot, is_new=existing is None)
        return identifier

    def set_status(self, support_slot_id: str, status: str) -> None:
        _validate_uuid(support_slot_id)
        if status not in _STATUSES:
            raise ValueError("応援枠の状態が不正です。")
        with self._repository.transaction():
            slot = self._repository.get_support_slot(support_slot_id)
            if slot is None:
                raise ValueError("受入応援枠が見つかりません。")
            self._ensure_slot_mutable(slot, slot.slot_date)
            self._repository.save_support_slot(
                replace(slot, status=status, updated_at=_utc_timestamp()),
                is_new=False,
            )

    def delete(self, support_slot_id: str) -> None:
        _validate_uuid(support_slot_id)
        with self._repository.transaction():
            slot = self._repository.get_support_slot(support_slot_id)
            if slot is None:
                raise ValueError("受入応援枠が見つかりません。")
            self._ensure_slot_mutable(slot, slot.slot_date, deleting=True)
            self._repository.delete_support_slot(support_slot_id)

    def _ensure_slot_mutable(
        self,
        existing: SupportSlot | None,
        new_date: str,
        *,
        deleting: bool = False,
    ) -> None:
        if self._months is None:
            return
        months = {item.target_month: item for item in self._months.list_months()}
        relevant = {
            month.target_month: month
            for value in (None if existing is None else existing.slot_date, new_date)
            if value is not None
            if (month := months.get(value[:7])) is not None
        }
        if any(month.status == "confirmed" for month in relevant.values()):
            raise ValueError(
                "確定済みの月に関わる応援枠は変更できません。変更編集を開始してください。"
            )

        if (
            existing is not None
            and any(month.status == "revising" for month in relevant.values())
            and existing.slot_date[:7] != new_date[:7]
        ):
            raise ValueError("変更編集中は応援枠を月をまたいで移動できません。")

        slot_id = None if existing is None else existing.support_slot_id
        is_versioned = (
            slot_id is not None
            and self._confirmations is not None
            and self._confirmations.support_slot_in_any_version(slot_id)
        )
        if is_versioned and existing is not None and existing.slot_date[:7] != new_date[:7]:
            raise ValueError("確定版に記録された応援枠の日付を対象月外へ変更できません。")
        if deleting and is_versioned:
            raise ValueError("確定版に記録された応援枠は削除できません。中止で記録してください。")

    def preview(self, slot_date: str) -> tuple[SupportStaffingPreview, ...]:
        _validate_date(slot_date)
        day = next(
            (
                item
                for year in self._calendar.list_fiscal_years()
                for item in self._calendar.list_calendar_days(year.fiscal_year_id)
                if item.calendar_date == slot_date
            ),
            None,
        )
        if day is None:
            raise ValueError("プレビューには対象日を含む年度カレンダーが必要です。")

        day_type_requirements = self._calendar.list_staffing_requirements(day.day_type_id)
        overrides = {
            item.calendar_day_id: item
            for item in self._calendar.list_staffing_date_overrides(day.fiscal_year_id)
        }
        override = overrides.get(day.calendar_day_id)
        general_requirements = (
            override.requirements if override is not None else day_type_requirements
        )
        general_by_interval = {
            item.interval_index: item.minimum_staff for item in general_requirements
        }

        attributes = {
            item.attribute_id: item
            for kind in _ATTRIBUTE_TYPES
            for item in self._list_attributes(kind)
        }
        attribute_requirements: dict[str, dict[int, int]] = {}
        for attribute_id in attributes:
            if override is not None:
                values = {
                    item.interval_index: item.minimum_staff
                    for item in override.attribute_requirements
                    if item.attribute_id == attribute_id
                }
                if values:
                    attribute_requirements[attribute_id] = values
                    continue
            values = self._calendar.list_staffing_attribute_requirements(
                day.day_type_id, attribute_id
            )
            attribute_requirements[attribute_id] = {
                item.interval_index: item.minimum_staff for item in values
            }

        slots = tuple(
            slot
            for slot in self._repository.list_support_slots(slot_date, _next_date(slot_date))
            if slot.slot_date == slot_date and slot.status != "cancelled"
        )
        output: list[SupportStaffingPreview] = []
        for interval in range(48):
            covering = tuple(
                slot
                for slot in slots
                if _time_minutes(slot.start_time, "開始時刻", allow_end_of_day=False)
                <= interval * 30
                and _time_minutes(slot.end_time, "終了時刻", allow_end_of_day=True)
                >= (interval + 1) * 30
            )
            output.append(
                _preview_row(
                    interval,
                    None,
                    "全体",
                    general_by_interval.get(interval, 0),
                    covering,
                )
            )
            for attribute_id, requirements in attribute_requirements.items():
                baseline = requirements.get(interval, 0)
                attribute_slots = tuple(
                    slot for slot in covering if attribute_id in slot.attribute_ids
                )
                if baseline == 0 and not attribute_slots:
                    continue
                attribute = attributes[attribute_id]
                output.append(
                    _preview_row(
                        interval,
                        attribute_id,
                        attribute.name,
                        baseline,
                        attribute_slots,
                    )
                )
        return tuple(output)


def _preview_row(
    interval: int,
    target_id: str | None,
    target_name: str,
    minimum: int,
    slots: tuple[SupportSlot, ...],
) -> SupportStaffingPreview:
    confirmed = sum(slot.staff_count for slot in slots if slot.status == "confirmed")
    unconfirmed = sum(slot.staff_count for slot in slots if slot.status == "unconfirmed")
    return SupportStaffingPreview(
        interval,
        target_id,
        target_name,
        minimum,
        confirmed,
        unconfirmed,
        max(0, minimum - confirmed - unconfirmed),
    )


def _time_minutes(value: str, label: str, *, allow_end_of_day: bool) -> int:
    if allow_end_of_day and value == "24:00":
        return 1440
    if _TIME.fullmatch(value) is None:
        raise ValueError(f"{label}は HH:MM 形式で指定してください。")
    hour, minute = (int(part) for part in value.split(":"))
    return hour * 60 + minute


def _validate_date(value: str) -> None:
    try:
        parsed = date.fromisoformat(value)
    except (ValueError, TypeError) as error:
        raise ValueError("日付は YYYY-MM-DD 形式で指定してください。") from error
    if parsed.isoformat() != value:
        raise ValueError("日付は YYYY-MM-DD 形式で指定してください。")


def _validate_uuid(value: str) -> None:
    try:
        if str(uuid.UUID(value)) != value:
            raise ValueError
    except (ValueError, AttributeError) as error:
        raise ValueError("識別子が UUID 形式ではありません。") from error


def _next_date(value: str) -> str:
    parsed = date.fromisoformat(value)
    if parsed == date.max:
        return "10000-01-01"
    return date.fromordinal(parsed.toordinal() + 1).isoformat()


def _utc_timestamp() -> str:
    return utc_now().isoformat(timespec="seconds").replace("+00:00", "Z")
