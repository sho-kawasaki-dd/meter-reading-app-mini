from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True, slots=True)
class CommonStaff:
    staff_id: str
    display_name: str
    is_active: bool


class CommonSettingsReader(Protocol):
    def list_staff(self, *, include_inactive: bool = False) -> tuple[CommonStaff, ...]: ...

    def get_timezone(self) -> str: ...
