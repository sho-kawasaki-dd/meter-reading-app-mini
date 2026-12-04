"""月別検針日の登録・取消と検証を扱う service。"""

from __future__ import annotations

import calendar
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import date, datetime

from meter_reading_mini.core.contract_models import ReadingCycle
from meter_reading_mini.core.errors import ValidationError
from meter_reading_mini.core.meter_reading_sync_repositories import (
    MonthlyReadingDateRecord,
    MonthlyReadingDateRepository,
    PlannedReadingRecompositionRepository,
    StaffRepository,
)
from meter_reading_mini.core.timeutil import utc_now
from meter_reading_mini.core.timezone_settings import build_business_date_provider


@dataclass(frozen=True, slots=True)
class MonthlyReadingDateRequest:
    measurement_definition_ids: tuple[str, ...]
    target_month: str
    reading_date: date | None
    staff_id: str
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class MonthlyReadingDatePreviewItem:
    measurement_definition_id: str
    change_kind: str
    current_reading_date: date | None
    proposed_reading_date: date | None
    current_planned_date: date | None
    proposed_planned_date: date | None
    issues: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class MonthlyReadingDatePreview:
    items: tuple[MonthlyReadingDatePreviewItem, ...]
    can_apply: bool


class MonthlyReadingDateService:
    def __init__(
        self,
        repository: MonthlyReadingDateRepository,
        staff_repository: StaffRepository,
        recomposition_repository: PlannedReadingRecompositionRepository,
        *,
        transaction_factory: Callable[[], AbstractContextManager[object]],
        current_business_date_provider: Callable[[], date] | None = None,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._repository = repository
        self._staff_repository = staff_repository
        self._recomposition_repository = recomposition_repository
        self._transaction_factory = transaction_factory
        self._current_business_date_provider = (
            current_business_date_provider or build_business_date_provider()
        )
        self._clock = clock

    def list_history(
        self, measurement_definition_id: str, target_month: str
    ) -> list[MonthlyReadingDateRecord]:
        return self._repository.list_monthly_reading_date_history(
            measurement_definition_id, target_month
        )

    def preview(self, request: MonthlyReadingDateRequest) -> MonthlyReadingDatePreview:
        current_business_date = self._current_business_date_provider()
        items: list[MonthlyReadingDatePreviewItem] = []
        for definition_id in request.measurement_definition_ids:
            definition = self._repository.get_measurement_definition(definition_id)
            current = self._repository.get_current_monthly_reading_date(
                definition_id, request.target_month
            )
            issues: list[str] = []
            if definition is None:
                issues.append("測定定義が存在しません。")
            else:
                if definition.reading_cycle not in (
                    ReadingCycle.MONTHLY,
                    ReadingCycle.EVERY_TWO_MONTHS,
                ):
                    issues.append("月次・隔月の測定定義だけ指定できます。")
                if not definition.is_active and request.reading_date is not None:
                    issues.append("無効な測定定義には検針日を指定・変更できません。")
            if request.reading_date is not None:
                try:
                    month_start = date.fromisoformat(request.target_month + "-01")
                    month_end = date(
                        month_start.year,
                        month_start.month,
                        calendar.monthrange(month_start.year, month_start.month)[1],
                    )
                except ValueError:
                    issues.append("対象月が不正です。")
                else:
                    if (
                        request.reading_date.year != month_start.year
                        or request.reading_date.month != month_start.month
                    ):
                        issues.append("検針日は対象月の中の日付で指定してください。")
                    if not month_start <= request.reading_date <= month_end:
                        issues.append("検針日は対象月の中で指定してください。")
                    if request.reading_date < current_business_date:
                        issues.append("現在業務日より前の検針日は指定できません。")

            staff = self._staff_repository.get_staff(request.staff_id)
            if staff is None or not staff.is_active:
                issues.append("有効な担当者を選択してください。")
            if request.reason is not None and not request.reason.strip():
                issues.append("理由は空白だけにはできません。")

            current_date = current.reading_date if current is not None else None
            if (
                current_date == request.reading_date
                or (request.reading_date is None and current is None)
            ):
                change_kind = "unchanged"
            else:
                change_kind = "change"
            items.append(
                MonthlyReadingDatePreviewItem(
                    measurement_definition_id=definition_id,
                    change_kind=change_kind if not issues else "rejected",
                    current_reading_date=current_date,
                    proposed_reading_date=request.reading_date,
                    current_planned_date=current_date,
                    proposed_planned_date=request.reading_date,
                    issues=tuple(issues),
                )
            )
        can_apply = not any(item.issues for item in items) and any(
            item.change_kind == "change" for item in items
        )
        return MonthlyReadingDatePreview(items=tuple(items), can_apply=can_apply)

    def apply(
        self,
        request: MonthlyReadingDateRequest,
        *,
        expected_preview: MonthlyReadingDatePreview | None = None,
    ) -> None:
        preview = self.preview(request)
        if not preview.can_apply:
            raise ValidationError(
                "変更できる項目がないか、入力に拒否事項があります。"
                + "".join(
                    f" {item.measurement_definition_id}: {'、'.join(item.issues)}"
                    for item in preview.items
                    if item.issues
                )
            )
        if expected_preview is not None and expected_preview != preview:
            raise ValidationError("プレビュー後に状態が変わったため、再度プレビューしてください。")

        staff = self._staff_repository.get_staff(request.staff_id)
        if staff is None:
            raise ValidationError("有効な担当者を選択してください。")
        now = self._clock()
        with self._transaction_factory():
            for item in preview.items:
                if item.change_kind != "change":
                    continue
                current = self._repository.get_current_monthly_reading_date(
                    item.measurement_definition_id, request.target_month
                )
                revision = current.revision + 1 if current is not None else 1
                self._repository.append_monthly_reading_date(
                    MonthlyReadingDateRecord(
                        measurement_definition_id=item.measurement_definition_id,
                        target_month=request.target_month,
                        revision=revision,
                        reading_date=request.reading_date,
                        staff_id=staff.staff_id,
                        staff_name=staff.display_name,
                        reason=request.reason,
                        recorded_at=now,
                    )
                )
                self._recomposition_repository.recompose_future_planned_readings(
                    item.measurement_definition_id,
                    from_business_date=max(
                        self._current_business_date_provider(),
                        date.fromisoformat(request.target_month + "-01"),
                    ),
                )


__all__ = [
    "MonthlyReadingDatePreview",
    "MonthlyReadingDatePreviewItem",
    "MonthlyReadingDateRequest",
    "MonthlyReadingDateService",
]
