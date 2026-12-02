from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from building_manager_mini.core.sender_address import normalize_sender_address
from building_manager_mini.core.settings_contracts import (
    Client,
    CommonSettingsError,
    SettingsRepository,
    Staff,
)

_DUPLICATE_STAFF_NAME = "担当者名が重複しています。別の氏名を指定してください。"
_DUPLICATE_CLIENT_NAME = "クライアント名が重複しています。別の名前を指定してください。"


class SettingsService:
    def __init__(
        self,
        repository: SettingsRepository,
        *,
        transaction_factory: Callable[[], AbstractContextManager[object]],
        has_business_date_dependencies: Callable[[], bool],
    ) -> None:
        self._repository = repository
        self._transaction_factory = transaction_factory
        self._has_business_date_dependencies = has_business_date_dependencies

    def list_staff(self, *, include_inactive: bool = False) -> list[Staff]:
        return self._repository.list_staff(include_inactive=include_inactive)

    def get_staff(self, staff_id: str) -> Staff | None:
        return self._repository.get_staff(_validate_id(staff_id))

    def create_staff(self, display_name: str, *, sender_address: str = "") -> Staff:
        staff = Staff(
            str(uuid4()), _validate_name(display_name), True, _validate_address(sender_address)
        )
        with self._transaction_factory():
            self._check_unique_name(staff)
            self._repository.insert_staff(staff)
        return staff

    def update_staff(
        self, staff_id: str, display_name: str, *, is_active: bool, sender_address: str
    ) -> Staff:
        staff = Staff(
            _validate_id(staff_id),
            _validate_name(display_name),
            is_active,
            _validate_address(sender_address),
        )
        with self._transaction_factory():
            self._check_unique_name(staff)
            self._repository.update_staff(staff)
        return staff

    def list_clients(self, *, include_inactive: bool = False) -> list[Client]:
        return self._repository.list_clients(include_inactive=include_inactive)

    def get_client(self, client_id: str) -> Client | None:
        return self._repository.get_client(_validate_id(client_id, label="クライアント ID"))

    def create_client(self, display_name: str, *, display_order: int | None = None) -> Client:
        name = _validate_client_name(display_name)
        with self._transaction_factory():
            clients = self._repository.list_clients(include_inactive=True)
            order = (
                max((item.display_order for item in clients), default=-1) + 1
                if display_order is None
                else _validate_client_order(display_order)
            )
            client = Client(str(uuid4()), name, order, True)
            self._check_unique_client_name(client)
            self._repository.insert_client(client)
        return client

    def update_client(
        self, client_id: str, display_name: str, *, display_order: int, is_active: bool
    ) -> Client:
        client = Client(
            _validate_id(client_id, label="クライアント ID"),
            _validate_client_name(display_name),
            _validate_client_order(display_order),
            _validate_active(is_active, "クライアント"),
        )
        with self._transaction_factory():
            self._check_unique_client_name(client)
            self._repository.update_client(client)
        return client

    def _check_unique_name(self, staff: Staff) -> None:
        if any(
            item.display_name == staff.display_name and item.staff_id != staff.staff_id
            for item in self._repository.list_staff(include_inactive=True)
        ):
            raise CommonSettingsError(_DUPLICATE_STAFF_NAME)

    def _check_unique_client_name(self, client: Client) -> None:
        if any(
            item.display_name == client.display_name and item.client_id != client.client_id
            for item in self._repository.list_clients(include_inactive=True)
        ):
            raise CommonSettingsError(_DUPLICATE_CLIENT_NAME)

    def register_legacy_settings(
        self,
        *,
        source_application: str,
        source_database_id: str,
        staff_by_legacy_id: Mapping[int, Staff],
        timezone: str,
    ) -> None:
        if not source_application.strip():
            raise CommonSettingsError("取得元アプリは必須です。")
        database_id = _validate_id(source_database_id, label="取得元 DB の UUID")
        zone = _validate_timezone(timezone)
        with self._transaction_factory():
            names = {
                staff.display_name for staff in self._repository.list_staff(include_inactive=True)
            }
            for legacy_id, supplied in staff_by_legacy_id.items():
                staff = Staff(
                    _validate_id(supplied.staff_id),
                    _validate_name(supplied.display_name),
                    supplied.is_active,
                    _validate_address(supplied.sender_address),
                )
                if staff.display_name in names:
                    raise CommonSettingsError(_DUPLICATE_STAFF_NAME)
                self._repository.insert_staff(staff)
                self._repository.insert_legacy_staff_mapping(
                    source_application, database_id, legacy_id, staff.staff_id
                )
                names.add(staff.display_name)
            self._set_timezone(zone)

    def apply_legacy_restore(
        self,
        *,
        source_application: str,
        source_database_id: str,
        staff_to_add: tuple[Staff, ...],
        mapping_additions: tuple[tuple[int, str], ...],
        timezone: str | None,
    ) -> None:
        """復元で必要な担当者・対応表・タイムゾーンを候補 DB に一括反映する。"""
        if not source_application.strip():
            raise CommonSettingsError("取得元アプリは必須です。")
        database_id = _validate_id(source_database_id, label="取得元 DB の UUID")
        normalized_staff = tuple(
            Staff(
                _validate_id(staff.staff_id),
                _validate_name(staff.display_name),
                staff.is_active,
                _validate_address(staff.sender_address),
            )
            for staff in staff_to_add
        )
        if any(type(staff.is_active) is not bool for staff in normalized_staff):
            raise CommonSettingsError("担当者の有効状態が不正です。")
        if len({staff.staff_id for staff in normalized_staff}) != len(normalized_staff):
            raise CommonSettingsError("追加する担当者 ID が重複しています。")
        if len({staff.display_name for staff in normalized_staff}) != len(normalized_staff):
            raise CommonSettingsError(_DUPLICATE_STAFF_NAME)
        normalized_timezone = _validate_timezone(timezone) if timezone is not None else None

        normalized_mappings: tuple[tuple[int, str], ...] = tuple(
            (
                _validate_legacy_id(legacy_id),
                _validate_id(staff_id, label="担当者 ID"),
            )
            for legacy_id, staff_id in mapping_additions
        )
        if len({legacy_id for legacy_id, _ in normalized_mappings}) != len(
            normalized_mappings
        ) or len({staff_id for _, staff_id in normalized_mappings}) != len(normalized_mappings):
            raise CommonSettingsError("旧担当者の対応表が 1 対 1 ではありません。")

        with self._transaction_factory():
            current_staff = self._repository.list_staff(include_inactive=True)
            staff_by_id = {staff.staff_id: staff for staff in current_staff}
            names = {staff.display_name for staff in current_staff}
            for staff in normalized_staff:
                if staff.staff_id in staff_by_id:
                    raise CommonSettingsError("追加する担当者 ID が既存担当者と重複しています。")
                if staff.display_name in names:
                    raise CommonSettingsError(_DUPLICATE_STAFF_NAME)
                staff_by_id[staff.staff_id] = staff
                names.add(staff.display_name)

            existing_mappings = self._repository.list_legacy_staff_id_map(
                source_application, database_id
            )
            existing_staff_ids = set(existing_mappings.values())
            if len(existing_staff_ids) != len(existing_mappings):
                raise CommonSettingsError("既存の旧担当者対応表が 1 対 1 ではありません。")
            for legacy_id, staff_id in normalized_mappings:
                if legacy_id in existing_mappings or staff_id in existing_staff_ids:
                    raise CommonSettingsError("既存の旧担当者対応表と重複しています。")
                if staff_id not in staff_by_id:
                    raise CommonSettingsError("対応先の共通担当者が見つかりません。")
                existing_mappings[legacy_id] = staff_id
                existing_staff_ids.add(staff_id)

            for staff in normalized_staff:
                self._repository.insert_staff(staff)
            for legacy_id, staff_id in normalized_mappings:
                self._repository.insert_legacy_staff_mapping(
                    source_application, database_id, legacy_id, staff_id
                )
            if normalized_timezone is not None:
                self._set_timezone(normalized_timezone)

    def get_timezone(self) -> ZoneInfo:
        return _validate_timezone(self._repository.get_timezone())

    def save_timezone(self, timezone: str) -> ZoneInfo:
        value = _validate_timezone(timezone.strip())
        with self._transaction_factory():
            self._set_timezone(value)
        return value

    def _set_timezone(self, value: ZoneInfo) -> None:
        if value.key != self.get_timezone().key and self._has_business_date_dependencies():
            raise CommonSettingsError("業務日依存データがあるためタイムゾーンを変更できません。")
        self._repository.set_timezone(value.key)


def _validate_id(value: str, *, label: str = "担当者 ID") -> str:
    try:
        if str(UUID(value)) != value:
            raise ValueError("UUID の表記が不正です。")
    except ValueError as error:
        raise CommonSettingsError(f"{label} が不正です。") from error
    return value


def _validate_legacy_id(value: int) -> int:
    if type(value) is not int or value <= 0:
        raise CommonSettingsError("旧担当者 ID が不正です。")
    return value


def _validate_name(value: str) -> str:
    name = value.strip()
    if not name:
        raise CommonSettingsError("担当者名は必須です。")
    return name


def _validate_client_name(value: str) -> str:
    name = value.strip()
    if not name:
        raise CommonSettingsError("クライアント名は必須です。")
    return name


def _validate_client_order(value: int) -> int:
    if type(value) is not int:
        raise CommonSettingsError("クライアントの表示順は整数で指定してください。")
    if not -(2**63) <= value < 2**63:
        raise CommonSettingsError("クライアントの表示順が保存可能な範囲を超えています。")
    return value


def _validate_active(value: bool, label: str) -> bool:
    if type(value) is not bool:
        raise CommonSettingsError(f"{label}の有効状態が不正です。")
    return value


def _validate_address(value: str) -> str:
    try:
        return normalize_sender_address(value)
    except ValueError as error:
        raise CommonSettingsError(str(error)) from error


def _validate_timezone(value: str) -> ZoneInfo:
    try:
        return ZoneInfo(value)
    except (ValueError, ZoneInfoNotFoundError) as error:
        raise CommonSettingsError(f"業務タイムゾーンが不正です: {value}") from error
