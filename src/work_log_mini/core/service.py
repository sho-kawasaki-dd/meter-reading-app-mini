from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from datetime import date
from typing import Protocol
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from building_manager_mini.core.timeutil import local_date_utc_range, utc_now
from work_log_mini.core.content_hash import build_journal_content, calculate_content_hash
from work_log_mini.core.contracts import (
    ClientRecord,
    CommonSettingsReader,
    JournalFieldInput,
    JournalFieldRecord,
    JournalListRecord,
    JournalRecord,
    StaffRecord,
    TemplateFieldRecord,
)
from work_log_mini.core.errors import WorkLogError

_DECIMAL = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?\Z")
_TIME = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]\Z")
_INPUT_TYPES = frozenset({"time", "text", "number"})
_UTC_FORMAT = "%Y-%m-%d %H:%M:%S"


def _ignore_staff_selection(_staff_id: str) -> None:
    return


class JournalRepository(Protocol):
    def transaction(self) -> AbstractContextManager[None]: ...

    def list_journals(self, client_id: str) -> list[JournalListRecord]: ...

    def list_template_fields(self, client_id: str) -> list[TemplateFieldRecord]: ...

    def replace_template_fields(
        self, client_id: str, fields: list[TemplateFieldRecord]
    ) -> None: ...

    def get_journal(self, client_id: str, business_date: date) -> JournalRecord | None: ...

    def get_journal_by_id(self, journal_id: str) -> JournalRecord | None: ...

    def list_content_incidents(
        self, client_id: str, start_utc: str, end_utc: str
    ) -> list[dict[str, object]]: ...

    def create_journal(
        self,
        *,
        journal_id: str,
        client_id: str,
        business_date: date,
        saved_at: str,
        staff_id: str,
        staff_name: str,
        content_hash: str,
        fields: list[JournalFieldRecord],
    ) -> None: ...

    def update_journal(
        self,
        *,
        journal_id: str,
        saved_at: str,
        staff_id: str,
        staff_name: str,
        content_hash: str,
        fields: list[JournalFieldRecord],
    ) -> None: ...


class WorkLogService:
    def __init__(
        self,
        common_settings: CommonSettingsReader,
        journals: JournalRepository,
        *,
        last_saved_staff_id: str | None = None,
        save_last_staff_id: Callable[[str], None] | None = None,
    ) -> None:
        self._common_settings = common_settings
        self._journals = journals
        self._last_saved_staff_id = last_saved_staff_id
        self._save_last_staff_id = save_last_staff_id or _ignore_staff_selection

    def list_clients(self) -> list[ClientRecord]:
        return sorted(
            self._common_settings.list_clients(include_inactive=True),
            key=lambda client: (client.display_order, client.display_name, client.client_id),
        )

    def list_staff(self) -> list[StaffRecord]:
        return sorted(
            (staff for staff in self._common_settings.list_staff() if staff.is_active),
            key=lambda staff: (staff.display_name, staff.staff_id),
        )

    def list_journals(self, client_id: str) -> list[JournalListRecord]:
        if not client_id:
            raise WorkLogError("クライアントを選択してください。")
        return self._journals.list_journals(client_id)

    def list_template_fields(self, client_id: str) -> list[TemplateFieldRecord]:
        if not client_id:
            raise WorkLogError("クライアントを選択してください。")
        return self._journals.list_template_fields(client_id)

    def get_journal(self, client_id: str, business_date: date) -> JournalRecord | None:
        if not client_id:
            raise WorkLogError("クライアントを選択してください。")
        return self._journals.get_journal(client_id, business_date)

    def replace_template_fields(self, client_id: str, fields: list[TemplateFieldRecord]) -> None:
        self._require_active_client(client_id)
        normalized: list[TemplateFieldRecord] = []
        seen_ids: set[str] = set()
        for order, field in enumerate(fields):
            field_id = field.field_id.strip()
            label = field.label.strip()
            if not field_id or field_id in seen_ids:
                raise WorkLogError("テンプレート欄の識別子が不正または重複しています。")
            if not label:
                raise WorkLogError("テンプレート欄のラベルを入力してください。")
            if field.input_type not in _INPUT_TYPES:
                raise WorkLogError("テンプレート欄の入力型が不正です。")
            seen_ids.add(field_id)
            normalized.append(TemplateFieldRecord(field_id, label, field.input_type, order))
        with self._journals.transaction():
            self._journals.replace_template_fields(client_id, normalized)

    def create_journal(self, client_id: str, business_date: date, staff_id: str) -> JournalRecord:
        self._require_active_client(client_id)
        staff = self._require_active_staff(staff_id)
        timezone = self._business_timezone()
        journal_id = str(uuid4())
        saved_at = utc_now().strftime(_UTC_FORMAT)
        with self._journals.transaction():
            if self._journals.get_journal(client_id, business_date) is not None:
                raise WorkLogError("このクライアント・業務日の日誌は既にあります。")
            template = self._journals.list_template_fields(client_id)
            fields = [
                JournalFieldRecord(
                    field_id=field.field_id,
                    label=field.label,
                    input_type=field.input_type,
                    display_order=order,
                    value=None,
                    note=None,
                )
                for order, field in enumerate(template)
            ]
            content_hash = self._content_hash(client_id, business_date, fields, timezone)
            self._journals.create_journal(
                journal_id=journal_id,
                client_id=client_id,
                business_date=business_date,
                saved_at=saved_at,
                staff_id=staff.staff_id,
                staff_name=staff.display_name,
                content_hash=content_hash,
                fields=fields,
            )
        record = self._journals.get_journal(client_id, business_date)
        if record is None:
            raise WorkLogError("作成した日誌を読み込めません。")
        return record

    def save_journal(
        self,
        journal_id: str,
        fields: list[JournalFieldInput],
        staff_id: str,
    ) -> JournalRecord:
        staff = self._require_active_staff(staff_id)
        timezone = self._business_timezone()
        saved_at = utc_now().strftime(_UTC_FORMAT)
        with self._journals.transaction():
            current = self._journals.get_journal_by_id(journal_id)
            if current is None:
                raise WorkLogError("日誌が見つかりません。")
            self._require_active_client(current.client_id)
            current_fields = {field.field_id: field for field in current.fields}
            if len(fields) != len(current_fields) or {field.field_id for field in fields} != set(
                current_fields
            ):
                raise WorkLogError(
                    "日誌のテンプレート欄が変更されています。画面を再読み込みしてください。"
                )
            fields_by_id = {field.field_id: field for field in fields}
            normalized: list[JournalFieldRecord] = []
            for field in current.fields:
                value = fields_by_id[field.field_id].value or None
                note = fields_by_id[field.field_id].note or None
                self._validate_field_value(field.input_type, value, field.label)
                normalized.append(
                    JournalFieldRecord(
                        field.field_id,
                        field.label,
                        field.input_type,
                        field.display_order,
                        value,
                        note,
                    )
                )
            content_hash = self._content_hash(
                current.client_id, current.business_date, normalized, timezone
            )
            if content_hash == current.content_hash:
                return current
            self._journals.update_journal(
                journal_id=journal_id,
                saved_at=saved_at,
                staff_id=staff.staff_id,
                staff_name=staff.display_name,
                content_hash=content_hash,
                fields=normalized,
            )
        updated = self._journals.get_journal_by_id(journal_id)
        if updated is None:
            raise WorkLogError("保存した日誌を読み込めません。")
        return updated

    def get_last_saved_staff_id(self) -> str | None:
        if self._last_saved_staff_id is not None and not any(
            staff.staff_id == self._last_saved_staff_id and staff.is_active
            for staff in self._common_settings.list_staff(include_inactive=True)
        ):
            self._last_saved_staff_id = None
        return self._last_saved_staff_id

    def set_last_saved_staff_id(self, staff_id: str) -> None:
        staff = self._require_active_staff(staff_id)
        self._save_last_staff_id(staff.staff_id)
        self._last_saved_staff_id = staff.staff_id

    def business_date_today(self) -> date:
        return utc_now().astimezone(self._business_timezone()).date()

    def _content_hash(
        self,
        client_id: str,
        business_date: date,
        fields: Sequence[JournalFieldRecord],
        timezone: ZoneInfo,
    ) -> str:
        start, end = local_date_utc_range(business_date, timezone)
        content_fields: list[Mapping[str, object]] = [
            {
                "label": field.label,
                "input_type": field.input_type,
                "display_order": field.display_order,
                "value": field.value,
                "note": field.note,
            }
            for field in fields
        ]
        incidents = self._journals.list_content_incidents(
            client_id,
            start.strftime(_UTC_FORMAT),
            end.strftime(_UTC_FORMAT),
        )
        return calculate_content_hash(
            build_journal_content(business_date.isoformat(), content_fields, incidents)
        )

    def _require_active_client(self, client_id: str) -> ClientRecord:
        client = next(
            (
                item
                for item in self._common_settings.list_clients(include_inactive=True)
                if item.client_id == client_id
            ),
            None,
        )
        if client is None:
            raise WorkLogError("クライアントが見つかりません。")
        if not client.is_active:
            raise WorkLogError("無効化済みクライアントは閲覧専用です。")
        return client

    def _require_active_staff(self, staff_id: str) -> StaffRecord:
        if not staff_id:
            raise WorkLogError("保存担当者を選択してください。")
        staff = next(
            (
                item
                for item in self._common_settings.list_staff()
                if item.staff_id == staff_id and item.is_active
            ),
            None,
        )
        if staff is None:
            raise WorkLogError("担当者が無効、または存在しません。")
        return staff

    def _business_timezone(self) -> ZoneInfo:
        timezone_name = self._common_settings.get_timezone()
        try:
            return ZoneInfo(timezone_name)
        except (ValueError, ZoneInfoNotFoundError) as error:
            raise WorkLogError("共通設定の業務タイムゾーンが不正です。") from error

    @staticmethod
    def _validate_field_value(input_type: str, value: str | None, label: str) -> None:
        if value is None or input_type == "text":
            return
        if input_type == "time" and _TIME.fullmatch(value) is None:
            raise WorkLogError(f"「{label}」は 00:00〜23:59 の HH:MM で入力してください。")
        if input_type == "number":
            if _DECIMAL.fullmatch(value) is None:
                raise WorkLogError(f"「{label}」は有限の plain decimal で入力してください。")
            if value.startswith("-") and value[1:].replace(".", "").strip("0") == "":
                raise WorkLogError(f"「{label}」に負のゼロは入力できません。")
