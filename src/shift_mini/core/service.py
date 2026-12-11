from __future__ import annotations

from shift_mini.core.common_settings import CommonSettingsReader, CommonStaff


class ShiftService:
    def __init__(self, common_settings: CommonSettingsReader) -> None:
        self._common_settings = common_settings

    def list_staff(self, *, include_inactive: bool = False) -> tuple[CommonStaff, ...]:
        return self._common_settings.list_staff(include_inactive=include_inactive)

    def timezone(self) -> str:
        return self._common_settings.get_timezone()
