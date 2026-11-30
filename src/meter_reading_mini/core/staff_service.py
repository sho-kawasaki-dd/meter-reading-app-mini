"""共通設定 DB に登録された担当者の参照を扱う service。"""

from __future__ import annotations

from uuid import UUID

from meter_reading_mini.core.errors import DomainError, InactiveMasterError
from meter_reading_mini.core.meter_reading_sync_repositories import StaffRecord, StaffRepository


class StaffValidationError(DomainError):
    """担当者入力の検証エラー。"""


class StaffService:
    """Repository を通じて担当者を参照し、有効性を検査する。"""

    def __init__(self, repository: StaffRepository) -> None:
        self._repository = repository

    def list_staff(self, *, include_inactive: bool = False) -> list[StaffRecord]:
        return self._repository.list_staff(include_inactive=include_inactive)

    def get_staff(self, staff_id: str) -> StaffRecord | None:
        return self._repository.get_staff(normalize_staff_id(staff_id))

    def require_active_staff(self, staff_id: str) -> StaffRecord:
        normalized_id = normalize_staff_id(staff_id)
        staff = self._repository.get_staff(normalized_id)
        if staff is None or not staff.is_active:
            raise InactiveMasterError(f"有効な担当者を指定してください: {normalized_id}")
        return staff


def normalize_staff_id(staff_id: str) -> str:
    try:
        parsed = UUID(staff_id)
    except ValueError as exc:
        raise StaffValidationError("担当者 ID は UUID で指定してください。") from exc
    if str(parsed) != staff_id:
        raise StaffValidationError("担当者 ID は正規形式の UUID で指定してください。")
    return staff_id


__all__ = [
    "StaffService",
    "StaffValidationError",
    "normalize_staff_id",
]
