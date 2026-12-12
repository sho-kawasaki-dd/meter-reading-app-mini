from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class SupportSlot:
    support_slot_id: str
    slot_date: str
    start_time: str
    end_time: str
    staff_count: int
    source_name: str
    staff_name: str | None
    notes: str
    status: str
    attribute_ids: tuple[str, ...]
    created_at: str
    updated_at: str


@dataclass(frozen=True, slots=True)
class SupportStaffingPreview:
    interval_index: int
    target_id: str | None
    target_name: str
    minimum_staff: int
    confirmed_support: int
    unconfirmed_support: int
    own_required: int
