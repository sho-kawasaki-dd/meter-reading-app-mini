from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Literal
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from building_manager_mini.core.settings_contracts import CommonSettingsError, Staff

METER_DATABASE_ID = "meter-reading"
COMMON_DATABASE_ID = "common"

type LegacySeriesChoice = Literal["same", "separate"]


class LegacyRestorePlanError(CommonSettingsError):
    pass


@dataclass(frozen=True, slots=True)
class LegacyStaffRecord:
    legacy_staff_id: int
    display_name: str
    is_active: bool
    correction_reference_count: int

    def __post_init__(self) -> None:
        if type(self.legacy_staff_id) is not int or self.legacy_staff_id <= 0:
            raise LegacyRestorePlanError("旧担当者 ID が不正です。")
        if not (name := self.display_name.strip()):
            raise LegacyRestorePlanError("旧担当者名は必須です。")
        if type(self.is_active) is not bool:
            raise LegacyRestorePlanError("旧担当者の有効状態が不正です。")
        if type(self.correction_reference_count) is not int or self.correction_reference_count < 0:
            raise LegacyRestorePlanError("旧担当者の参照件数が不正です。")
        object.__setattr__(self, "display_name", name)


@dataclass(frozen=True, slots=True)
class LegacyRestoreSource:
    source_schema_version: int
    candidate_path: Path
    legacy_staff: tuple[LegacyStaffRecord, ...]
    legacy_timezone: str

    def __post_init__(self) -> None:
        if type(self.source_schema_version) is not int or not 1 <= self.source_schema_version <= 6:
            raise LegacyRestorePlanError("旧検針 DB のスキーマ版は v1〜v6 に限られます。")
        staff = tuple(self.legacy_staff)
        if len({item.legacy_staff_id for item in staff}) != len(staff):
            raise LegacyRestorePlanError("旧担当者 ID が重複しています。")
        if len({item.display_name for item in staff}) != len(staff):
            raise LegacyRestorePlanError("旧担当者名が重複しています。")
        object.__setattr__(self, "legacy_staff", staff)
        object.__setattr__(self, "legacy_timezone", _validate_timezone(self.legacy_timezone))


@dataclass(frozen=True, slots=True)
class LegacyRestoreContext:
    legacy_staff: tuple[LegacyStaffRecord, ...]
    legacy_timezone: str
    meter_database_exists: bool
    current_series_id: str | None
    common_staff: tuple[Staff, ...]
    legacy_staff_id_map: Mapping[int, str]
    current_timezone: str
    business_date_dependencies: bool | None

    def __post_init__(self) -> None:
        legacy_staff = tuple(self.legacy_staff)
        common_staff = tuple(self.common_staff)
        if len({item.legacy_staff_id for item in legacy_staff}) != len(legacy_staff):
            raise LegacyRestorePlanError("旧担当者 ID が重複しています。")
        if len({item.display_name for item in legacy_staff}) != len(legacy_staff):
            raise LegacyRestorePlanError("旧担当者名が重複しています。")
        if type(self.meter_database_exists) is not bool:
            raise LegacyRestorePlanError("現行の検針 DB の状態が不正です。")
        if (
            self.business_date_dependencies is not None
            and type(self.business_date_dependencies) is not bool
        ):
            raise LegacyRestorePlanError("業務日依存データの判定結果が不正です。")

        if self.current_series_id is not None:
            _validate_uuid(self.current_series_id, "現行の系統 UUID")
            if not self.meter_database_exists:
                raise LegacyRestorePlanError("検針 DB がない状態に系統 UUID は指定できません。")

        staff_by_id: dict[str, Staff] = {}
        names: set[str] = set()
        for staff in common_staff:
            _validate_uuid(staff.staff_id, "共通担当者 ID")
            name = _validate_name(staff.display_name)
            if staff.staff_id in staff_by_id or name in names:
                raise LegacyRestorePlanError("共通担当者 ID または氏名が重複しています。")
            staff_by_id[staff.staff_id] = staff
            names.add(name)

        legacy_map = dict(self.legacy_staff_id_map)
        mapped_staff_ids: set[str] = set()
        for legacy_id, staff_id in legacy_map.items():
            if type(legacy_id) is not int or legacy_id <= 0:
                raise LegacyRestorePlanError("旧担当者対応表の旧 ID が不正です。")
            _validate_uuid(staff_id, "旧担当者対応表の担当者 ID")
            if staff_id not in staff_by_id:
                raise LegacyRestorePlanError(
                    "旧担当者対応表が存在しない共通担当者を参照しています。"
                )
            if staff_id in mapped_staff_ids:
                raise LegacyRestorePlanError("同じ系統の旧担当者対応表が 1 対 1 ではありません。")
            mapped_staff_ids.add(staff_id)

        object.__setattr__(self, "legacy_staff", legacy_staff)
        object.__setattr__(self, "common_staff", common_staff)
        object.__setattr__(self, "legacy_staff_id_map", MappingProxyType(legacy_map))
        object.__setattr__(self, "legacy_timezone", _validate_timezone(self.legacy_timezone))
        object.__setattr__(self, "current_timezone", _validate_timezone(self.current_timezone))


@dataclass(frozen=True, slots=True)
class MatchExistingStaff:
    legacy_staff_id: int
    common_staff_id: str


@dataclass(frozen=True, slots=True)
class AddNewStaff:
    legacy_staff_id: int
    display_name: str


type LegacyStaffResolution = MatchExistingStaff | AddNewStaff


@dataclass(frozen=True, slots=True)
class LegacyRestoreChoices:
    series_choice: LegacySeriesChoice
    staff_resolutions: tuple[LegacyStaffResolution, ...] = ()
    confirm_timezone_change: bool = False


@dataclass(frozen=True, slots=True)
class LegacyStaffMatch:
    legacy_staff_id: int
    legacy_display_name: str
    is_active: bool
    correction_reference_count: int
    common_staff_id: str
    disposition: Literal["reused", "matched", "added"]


@dataclass(frozen=True, slots=True)
class LegacyRestorePlan:
    series_choice: LegacySeriesChoice
    source_series_id: str
    staff_matches: tuple[LegacyStaffMatch, ...]
    staff_id_map: tuple[tuple[int, str], ...]
    mapping_additions: tuple[tuple[int, str], ...]
    staff_to_add: tuple[Staff, ...]
    timezone: str
    timezone_changed: bool
    replacement_database_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class LegacyRestorePreview:
    source_schema_version: int
    source_sha256: str
    source_timezone: str
    source_record_counts: tuple[tuple[str, int], ...]
    plan: LegacyRestorePlan
    will_create_automatic_backup: bool


def unresolved_legacy_staff(
    context: LegacyRestoreContext, series_choice: LegacySeriesChoice
) -> tuple[LegacyStaffRecord, ...]:
    """選択した系統で対応表から自動再利用できない旧担当者を返す。"""
    _validate_series_choice(context, series_choice)
    if series_choice == "separate":
        return context.legacy_staff
    return tuple(
        staff
        for staff in context.legacy_staff
        if staff.legacy_staff_id not in context.legacy_staff_id_map
    )


def validate_legacy_restore_startup_state(
    *,
    common_database_exists: bool,
    meter_database_schema_version: int | None,
    legacy_database_exists: bool,
    restoring_legacy_database: bool,
) -> None:
    """旧単体復元を許可する現行 DB 状態か検査する。"""
    if not common_database_exists:
        raise LegacyRestorePlanError(
            "共通 DB がないため旧単体復元を開始できません。共通入口から状態を確認してください。"
        )
    if meter_database_schema_version is not None and meter_database_schema_version != 7:
        raise LegacyRestorePlanError("検針 DB が現行版ではないため旧単体復元を開始できません。")
    if (
        meter_database_schema_version is None
        and legacy_database_exists
        and not restoring_legacy_database
    ):
        raise LegacyRestorePlanError(
            "旧保存先の検針 DB があるため、その DB を復元元に指定してください。"
        )


def build_legacy_restore_plan(
    context: LegacyRestoreContext, choices: LegacyRestoreChoices
) -> LegacyRestorePlan:
    """利用者の明示的な照合選択を検証し、確定候補の不変な計画を作る。"""
    _validate_series_choice(context, choices.series_choice)
    if type(choices.confirm_timezone_change) is not bool:
        raise LegacyRestorePlanError("タイムゾーン変更の確認状態が不正です。")

    same_series = choices.series_choice == "same"
    existing_map = dict(context.legacy_staff_id_map) if same_series else {}
    unresolved = unresolved_legacy_staff(context, choices.series_choice)
    unresolved_by_id = {staff.legacy_staff_id: staff for staff in unresolved}
    resolutions: dict[int, LegacyStaffResolution] = {}
    for resolution in choices.staff_resolutions:
        if resolution.legacy_staff_id in resolutions:
            raise LegacyRestorePlanError("同じ旧担当者に複数の照合方法が指定されています。")
        if resolution.legacy_staff_id not in unresolved_by_id:
            raise LegacyRestorePlanError("対応不要または存在しない旧担当者が指定されています。")
        resolutions[resolution.legacy_staff_id] = resolution
    if set(resolutions) != set(unresolved_by_id):
        raise LegacyRestorePlanError("未解決の旧担当者すべてに照合方法を指定してください。")

    common_staff_by_id = {staff.staff_id: staff for staff in context.common_staff}
    used_staff_ids: set[str] = set(context.legacy_staff_id_map.values()) if same_series else set()
    existing_names = {staff.display_name.strip() for staff in context.common_staff}
    new_names: set[str] = set()
    new_staff: list[Staff] = []
    staff_matches: dict[int, LegacyStaffMatch] = {}
    staff_id_map = dict(existing_map)
    mapping_additions: list[tuple[int, str]] = []

    for staff in context.legacy_staff:
        existing_id = existing_map.get(staff.legacy_staff_id)
        if existing_id is not None:
            staff_matches[staff.legacy_staff_id] = _match(staff, existing_id, "reused")

    for legacy_id, resolution in resolutions.items():
        legacy_staff = unresolved_by_id[legacy_id]
        if isinstance(resolution, MatchExistingStaff):
            common_staff_id = _validate_uuid(resolution.common_staff_id, "共通担当者 ID")
            if common_staff_id not in common_staff_by_id:
                raise LegacyRestorePlanError("対応先の共通担当者が見つかりません。")
            if common_staff_id in used_staff_ids:
                raise LegacyRestorePlanError(
                    "旧担当者と共通担当者の対応付けは 1 対 1 に限られます。"
                )
            used_staff_ids.add(common_staff_id)
            disposition: Literal["matched", "added"] = "matched"
        else:
            display_name = _validate_name(resolution.display_name)
            if display_name in existing_names or display_name in new_names:
                raise LegacyRestorePlanError(
                    f"担当者名「{display_name}」が重複しています。改名してください。"
                )
            new_names.add(display_name)
            common_staff_id = str(uuid4())
            new_staff.append(Staff(common_staff_id, display_name, legacy_staff.is_active, ""))
            disposition = "added"

        staff_id_map[legacy_id] = common_staff_id
        mapping_additions.append((legacy_id, common_staff_id))
        staff_matches[legacy_id] = _match(legacy_staff, common_staff_id, disposition)

    timezone_changed = context.legacy_timezone != context.current_timezone
    if timezone_changed:
        if context.business_date_dependencies is not False:
            raise LegacyRestorePlanError(
                "業務日依存データがある、または判定できないためタイムゾーンを変更できません。"
            )
        if not choices.confirm_timezone_change:
            raise LegacyRestorePlanError("業務タイムゾーンの採用を確認してください。")

    source_series_id = context.current_series_id if same_series else str(uuid4())
    if source_series_id is None:
        raise LegacyRestorePlanError("同じ系統の UUID を確認できません。")

    common_changed = bool(new_staff or mapping_additions or timezone_changed)
    replacement_database_ids = (
        (COMMON_DATABASE_ID, METER_DATABASE_ID) if common_changed else (METER_DATABASE_ID,)
    )
    return LegacyRestorePlan(
        series_choice=choices.series_choice,
        source_series_id=source_series_id,
        staff_matches=tuple(staff_matches[key] for key in sorted(staff_matches)),
        staff_id_map=tuple(sorted(staff_id_map.items())),
        mapping_additions=tuple(sorted(mapping_additions)),
        staff_to_add=tuple(new_staff),
        timezone=context.legacy_timezone,
        timezone_changed=timezone_changed,
        replacement_database_ids=replacement_database_ids,
    )


def _validate_series_choice(context: LegacyRestoreContext, choice: LegacySeriesChoice) -> None:
    if choice == "same" and context.current_series_id is None:
        raise LegacyRestorePlanError("現行 DB に系統 UUID がないため、同じ系統は選択できません。")


def _validate_uuid(value: str, label: str) -> str:
    try:
        if str(UUID(value)) != value:
            raise ValueError("UUID の表記が不正です。")
    except (AttributeError, TypeError, ValueError) as error:
        raise LegacyRestorePlanError(f"{label} が不正です。") from error
    return value


def _validate_name(value: str) -> str:
    if not (name := value.strip()):
        raise LegacyRestorePlanError("担当者名は必須です。")
    return name


def _validate_timezone(value: str) -> str:
    try:
        return ZoneInfo(value.strip()).key
    except (ValueError, ZoneInfoNotFoundError) as error:
        raise LegacyRestorePlanError(f"業務タイムゾーンが不正です: {value}") from error


def _match(
    staff: LegacyStaffRecord,
    common_staff_id: str,
    disposition: Literal["reused", "matched", "added"],
) -> LegacyStaffMatch:
    return LegacyStaffMatch(
        staff.legacy_staff_id,
        staff.display_name,
        staff.is_active,
        staff.correction_reference_count,
        common_staff_id,
        disposition,
    )
