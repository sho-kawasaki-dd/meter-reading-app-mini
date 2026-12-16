from __future__ import annotations

import calendar
import hashlib
import json
import os
import re
import tempfile
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from threading import Event
from typing import Protocol
from uuid import uuid4
from zoneinfo import ZoneInfo

from building_manager_mini.core.timeutil import utc_now
from work_log_mini.core.contracts import (
    JournalListRecord,
    JournalMeterComparisonPlan,
    JournalMeterComparisonState,
    JournalMeterItemComparison,
    StaffRecord,
)
from work_log_mini.core.errors import WorkLogError
from work_log_mini.core.jma_daily_parser import WeatherField
from work_log_mini.core.journal_document import (
    DocumentBuildResult,
    DocumentRepository,
    JournalDocumentSnapshot,
    build_journal_documents,
    read_document_snapshots_in_transaction,
)
from work_log_mini.core.output_contracts import (
    JournalExportEntry,
    JournalExportKind,
    JournalExportRecord,
    LatestPdfExport,
    PdfRenderer,
)
from work_log_mini.core.output_html import render_journal_html
from work_log_mini.core.service import WorkLogService
from work_log_mini.core.shift_contracts import (
    JournalShiftComparisonState,
    JournalShiftReviewRecord,
    JournalShiftSnapshotRecord,
    ShiftReadResponse,
)
from work_log_mini.core.weather_contracts import (
    JournalWeatherComparisonState,
    JournalWeatherFetchPlan,
    JournalWeatherFetchResult,
    JournalWeatherItemReviewRecord,
)

_SUMMARY_FIELDS = frozenset({WeatherField.WEATHER_DAY, WeatherField.WEATHER_NIGHT})


class OutputRepository(DocumentRepository, Protocol):
    def list_journals(self, client_id: str) -> list[JournalListRecord]: ...

    def is_journal_shift_auto_import_opted_out(self, journal_id: str) -> bool: ...

    def get_latest_journal_shift_review(
        self, journal_id: str
    ) -> JournalShiftReviewRecord | None: ...

    def get_latest_journal_weather_item_review(
        self, journal_id: str, item_id: WeatherField
    ) -> JournalWeatherItemReviewRecord | None: ...

    def record_export_in_transaction(self, export: JournalExportRecord) -> None: ...

    def get_latest_pdf_export(self, journal_id: str) -> LatestPdfExport | None: ...


@dataclass(frozen=True, slots=True)
class OutputWarning:
    business_date: date
    item: str
    reason: str


@dataclass(frozen=True, slots=True)
class JournalShiftOutputPlan:
    journal_id: str
    business_date: date
    include_in_daily_report: bool
    auto_import_opted_out: bool
    snapshot: JournalShiftSnapshotRecord | None
    review: JournalShiftReviewRecord | None


@dataclass(frozen=True, slots=True)
class OutputPlan:
    kind: JournalExportKind
    client_id: str
    staff: StaffRecord
    timezone: ZoneInfo
    period_start: date
    period_end: date
    missing_dates: tuple[date, ...]
    snapshots: tuple[JournalDocumentSnapshot, ...]
    meter_plans: tuple[JournalMeterComparisonPlan, ...]
    weather_plans: tuple[JournalWeatherFetchPlan, ...]
    weather_reviews: tuple[tuple[JournalWeatherItemReviewRecord | None, ...], ...]
    shift_integration_enabled: bool
    shift_plans: tuple[JournalShiftOutputPlan, ...]


@dataclass(frozen=True, slots=True)
class OutputWork:
    plan: OutputPlan
    documents: tuple[DocumentBuildResult, ...]
    meter_results: tuple[tuple[JournalMeterItemComparison, ...], ...]
    weather_results: tuple[tuple[JournalWeatherFetchResult, ...] | None, ...]
    shift_response: ShiftReadResponse | None = None
    shift_error: str | None = None


@dataclass(frozen=True, slots=True)
class OutputConfirmation:
    work: OutputWork
    warnings: tuple[OutputWarning, ...]
    revoked: tuple[OutputWarning, ...]
    estimated_bytes: int


@dataclass(frozen=True, slots=True)
class RenderedOutput:
    confirmation: OutputConfirmation
    exported_at: datetime
    data: bytes
    page_count: int | None


@dataclass(frozen=True, slots=True)
class OutputResult:
    export_id: str
    sha256: str
    byte_count: int
    page_count: int | None
    revisions: tuple[tuple[date, int], ...]


def output_filename(plan: OutputPlan) -> str:
    name = "".join(
        "_" if char in '<>:"/\\|?*' or unicodedata.category(char) == "Cc" else char
        for char in plan.snapshots[0].client_name
    ).rstrip(" .")
    if not name or re.fullmatch(
        r"(?i:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])", name.split(".", 1)[0].rstrip(" ")
    ):
        name = f"_{name or 'クライアント'}"
    if plan.kind == "monthly_pdf":
        return f"{name}_業務日誌_{plan.period_start:%Y-%m}.pdf"
    suffix = "html" if plan.kind == "daily_html" else "pdf"
    revision = plan.snapshots[0].journal.revision
    return f"{name}_業務日誌_{plan.period_start.isoformat()}_v{revision}.{suffix}"


class JournalOutputService:
    def __init__(
        self,
        service: WorkLogService,
        repository: OutputRepository,
        pdf_renderer: PdfRenderer,
        *,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._service = service
        self._repository = repository
        self._pdf_renderer = pdf_renderer
        self._clock = clock

    def _staff(self, staff_id: str) -> StaffRecord:
        staff = next(
            (item for item in self._service.list_staff() if item.staff_id == staff_id), None
        )
        if staff is None:
            raise WorkLogError("有効な出力担当者を選択してください。")
        return staff

    def prepare(
        self, client_id: str, business_date: date, kind: JournalExportKind, staff_id: str
    ) -> OutputPlan:
        if kind not in {"daily_html", "daily_pdf", "monthly_pdf"}:
            raise WorkLogError("出力形式が不正です。")
        staff = self._staff(staff_id)
        client = next(
            (item for item in self._service.list_clients() if item.client_id == client_id), None
        )
        if client is None:
            raise WorkLogError("クライアントが見つかりません。")
        timezone = ZoneInfo(self._service.business_timezone_name())
        now = self._clock()
        if now.utcoffset() is None:
            raise WorkLogError("現在時刻にタイムゾーンがありません。")
        today = now.astimezone(timezone).date()
        start = business_date.replace(day=1) if kind == "monthly_pdf" else business_date
        end = (
            min(
                business_date.replace(
                    day=calendar.monthrange(business_date.year, business_date.month)[1]
                ),
                today,
            )
            if kind == "monthly_pdf"
            else business_date
        )
        if end < start:
            raise WorkLogError("対象期間に出力できる日誌がありません。")
        with self._repository.transaction():
            journals = sorted(
                (
                    j
                    for j in self._repository.list_journals(client_id)
                    if start <= j.business_date <= end
                ),
                key=lambda j: j.business_date,
            )
            if not journals:
                raise WorkLogError("対象期間に出力できる日誌がありません。")
            snapshots = read_document_snapshots_in_transaction(
                self._repository, [j.journal_id for j in journals], client, timezone
            )
            meter_plans = tuple(
                self._service.prepare_journal_meter_comparison(j.journal_id) for j in journals
            )
            weather_plans = tuple(
                self._service.prepare_journal_weather_comparison(j.journal_id) for j in journals
            )
            reviews = tuple(self._weather_reviews(plan) for plan in weather_plans)
            shift_plans = tuple(
                JournalShiftOutputPlan(
                    journal.journal_id,
                    journal.business_date,
                    self._service.get_client_shift_setting(client_id),
                    self._repository.is_journal_shift_auto_import_opted_out(journal.journal_id),
                    self._repository.get_journal_shift_snapshot(journal.journal_id),
                    self._repository.get_latest_journal_shift_review(journal.journal_id),
                )
                for journal in journals
            )
        present = {j.business_date for j in journals}
        missing = (
            tuple(
                start + timedelta(days=n)
                for n in range((end - start).days + 1)
                if start + timedelta(days=n) not in present
            )
            if kind == "monthly_pdf"
            else ()
        )
        return OutputPlan(
            kind,
            client_id,
            staff,
            timezone,
            start,
            end,
            missing,
            snapshots,
            meter_plans,
            weather_plans,
            reviews,
            self._service.shift_integration_enabled,
            shift_plans,
        )

    def _weather_reviews(
        self, plan: JournalWeatherFetchPlan
    ) -> tuple[JournalWeatherItemReviewRecord | None, ...]:
        return tuple(
            self._repository.get_latest_journal_weather_item_review(plan.journal_id, item.item_id)
            for target in plan.targets
            for item in target.previous_items
        )

    def fetch(self, plan: OutputPlan, *, cancel_event: Event | None = None) -> OutputWork:
        meter: list[tuple[JournalMeterItemComparison, ...]] = []
        for comparison in plan.meter_plans:
            if cancel_event is not None and cancel_event.is_set():
                raise WorkLogError("出力確認を取り消しました。")
            meter.append(self._service.fetch_journal_meter_comparison(comparison))
        weather = self._service.fetch_journal_weather_comparisons(
            plan.weather_plans, cancel_event=cancel_event
        )
        shift_response: ShiftReadResponse | None = None
        shift_error: str | None = None
        if plan.shift_integration_enabled and any(
            item.snapshot is not None for item in plan.shift_plans
        ):
            if cancel_event is not None and cancel_event.is_set():
                raise WorkLogError("出力確認を取り消しました。")
            try:
                start = min(item.business_date for item in plan.shift_plans)
                end = max(item.business_date for item in plan.shift_plans)
                shift_response = self._service.read_shift_days(start, end)
            except WorkLogError as error:
                shift_error = error.message
            if cancel_event is not None and cancel_event.is_set():
                raise WorkLogError("出力確認を取り消しました。")
        documents = build_journal_documents(plan.snapshots)
        if cancel_event is not None and cancel_event.is_set():
            raise WorkLogError("出力確認を取り消しました。")
        return OutputWork(plan, documents, tuple(meter), weather, shift_response, shift_error)

    def _validate_plan(self, plan: OutputPlan) -> tuple[OutputWarning, ...]:
        if self._staff(plan.staff.staff_id) != plan.staff:
            raise WorkLogError("出力担当者が変更されています。再確認してください。")
        if self._service.business_timezone_name() != plan.timezone.key:
            raise WorkLogError("業務タイムゾーンが変更されています。再確認してください。")
        if self._service.shift_integration_enabled != plan.shift_integration_enabled:
            raise WorkLogError("シフト連携の状態が変更されています。再確認してください。")
        client = next(
            (item for item in self._service.list_clients() if item.client_id == plan.client_id),
            None,
        )
        if client is None:
            raise WorkLogError("クライアントが見つかりません。")
        snapshots = read_document_snapshots_in_transaction(
            self._repository,
            [snapshot.journal.journal_id for snapshot in plan.snapshots],
            client,
            plan.timezone,
        )
        if snapshots != plan.snapshots:
            raise WorkLogError("日誌または表示設定が変更されています。再確認してください。")
        revoked: list[OutputWarning] = []
        for snapshot, meter_plan, weather_plan, reviews in zip(
            plan.snapshots, plan.meter_plans, plan.weather_plans, plan.weather_reviews, strict=True
        ):
            journal = self._repository.get_journal_by_id(snapshot.journal.journal_id)
            if journal is None or journal != snapshot.journal:
                raise WorkLogError("日誌が変更されています。再確認してください。")
            current_meter = self._service.prepare_journal_meter_comparison(journal.journal_id)
            revoked_before = len(revoked)
            for item in self._service.get_revoked_journal_meter_items(journal.journal_id):
                revoked.append(OutputWarning(journal.business_date, item.label, "提出許可の取消"))
            if current_meter != meter_plan and (
                len(revoked) == revoked_before
                or replace(current_meter, permissions=meter_plan.permissions) != meter_plan
            ):
                raise WorkLogError(
                    "検針の設定または確認内容が変更されています。再確認してください。"
                )
            current_weather = self._service.prepare_journal_weather_comparison(journal.journal_id)
            if (
                current_weather != weather_plan
                and not (
                    weather_plan.comparison_deferred
                    and current_weather.settings_generation == weather_plan.settings_generation
                    and current_weather.available_at == weather_plan.available_at
                )
            ) or self._weather_reviews(weather_plan) != reviews:
                raise WorkLogError(
                    "天気の設定または確認内容が変更されています。再確認してください。"
                )
        for shift_plan in plan.shift_plans:
            if (
                self._service.get_client_shift_setting(plan.client_id)
                != shift_plan.include_in_daily_report
                or self._repository.is_journal_shift_auto_import_opted_out(shift_plan.journal_id)
                != shift_plan.auto_import_opted_out
                or self._repository.get_journal_shift_snapshot(shift_plan.journal_id)
                != shift_plan.snapshot
                or self._repository.get_latest_journal_shift_review(shift_plan.journal_id)
                != shift_plan.review
            ):
                raise WorkLogError(
                    "シフトの設定・写しまたは確認内容が変更されています。再確認してください。"
                )
        return tuple(revoked)

    def complete(self, work: OutputWork) -> OutputConfirmation:
        plan = work.plan
        warnings: list[OutputWarning] = []
        with self._repository.transaction():
            revoked = self._validate_plan(plan)
            for (
                snapshot,
                document,
                meter_plan,
                meter,
                weather_plan,
                weather,
                shift_plan,
            ) in zip(
                plan.snapshots,
                work.documents,
                plan.meter_plans,
                work.meter_results,
                plan.weather_plans,
                work.weather_results,
                plan.shift_plans,
                strict=True,
            ):
                current_meter = self._service.prepare_journal_meter_comparison(
                    snapshot.journal.journal_id
                )
                comparisons = self._service.complete_journal_meter_comparison(
                    replace(meter_plan, permissions=current_meter.permissions), meter
                )
                for comparison in comparisons:
                    if (
                        comparison.state is not JournalMeterComparisonState.MATCH
                        and not comparison.confirmed
                    ):
                        warnings.append(
                            OutputWarning(
                                snapshot.journal.business_date,
                                comparison.item.label,
                                comparison.state.value,
                            )
                        )
                visible = [field for field in WeatherField if field not in snapshot.hidden_weather]
                labels = dict(
                    zip(
                        visible,
                        (item.label for item in document.document.weather_items),
                        strict=True,
                    )
                )
                items = {item.item_id: item for item in snapshot.weather_items}
                if weather is None:
                    for field in visible:
                        if field in items and items[field].source == "fetched":
                            warnings.append(
                                OutputWarning(
                                    snapshot.journal.business_date, labels[field], "比較保留"
                                )
                            )
                else:
                    for comparison in self._service.complete_journal_weather_comparison(
                        weather_plan, weather
                    ):
                        if (
                            comparison.state is not JournalWeatherComparisonState.MATCH
                            and not comparison.confirmed
                        ):
                            reason = (
                                "差分あり"
                                if comparison.state is JournalWeatherComparisonState.CHANGED
                                else "取得失敗"
                            )
                            warnings.append(
                                OutputWarning(
                                    snapshot.journal.business_date,
                                    labels[comparison.item.item_id],
                                    reason,
                                )
                            )
                for field in visible:
                    station = (
                        snapshot.summary_station
                        if field in _SUMMARY_FIELDS
                        else snapshot.measurement_station
                    )
                    if (
                        field not in items
                        and station is not None
                        and field in station.observed_fields
                    ):
                        warnings.append(
                            OutputWarning(snapshot.journal.business_date, labels[field], "未入力")
                        )
                warnings.extend(self._shift_warnings(work, shift_plan))
        estimated = sum(
            sum(
                len(photo.image_data)
                for incident in result.document.incidents
                for photo in incident.photos
            )
            + 100_000
            for result in work.documents
        )
        return OutputConfirmation(work, tuple(warnings), revoked, estimated)

    @staticmethod
    def _shift_warnings(
        work: OutputWork, shift_plan: JournalShiftOutputPlan
    ) -> list[OutputWarning]:
        warnings: list[OutputWarning] = []
        item = "勤務者 (シフト)"
        snapshot = shift_plan.snapshot
        if snapshot is None:
            if (
                work.plan.shift_integration_enabled
                and shift_plan.include_in_daily_report
                and not shift_plan.auto_import_opted_out
            ):
                warnings.append(OutputWarning(shift_plan.business_date, item, "シフト未取込"))
            return warnings
        if snapshot.status == "unconfirmed":
            warnings.append(OutputWarning(shift_plan.business_date, item, "シフト未確定"))
        if not work.plan.shift_integration_enabled:
            warnings.append(OutputWarning(shift_plan.business_date, item, "再比較不能"))
            return warnings
        if work.shift_error is not None or work.shift_response is None:
            warnings.append(OutputWarning(shift_plan.business_date, item, "取得失敗"))
            return warnings
        latest_by_date = {day.business_date: day for day in work.shift_response.days}
        latest = latest_by_date.get(shift_plan.business_date)
        if latest is None:
            warnings.append(OutputWarning(shift_plan.business_date, item, "取得失敗"))
            return warnings
        try:
            comparison = WorkLogService.compare_journal_shift_snapshot(
                snapshot, latest, shift_plan.review
            )
        except WorkLogError:
            warnings.append(OutputWarning(shift_plan.business_date, item, "取得失敗"))
            return warnings
        if comparison.state is JournalShiftComparisonState.CHANGED and not comparison.confirmed:
            warnings.append(OutputWarning(shift_plan.business_date, item, "差分あり"))
        return warnings

    def render(
        self,
        confirmation: OutputConfirmation,
        *,
        allow_warnings: bool = False,
        exported_at: datetime | None = None,
    ) -> RenderedOutput:
        if confirmation.revoked:
            raise WorkLogError("提出許可が取り消された検針項目があります。日誌から外してください。")
        if confirmation.warnings and not allow_warnings:
            raise WorkLogError("出力前の警告を確認してください。")
        plan = confirmation.work.plan
        exported_at = exported_at if exported_at is not None else self._clock()
        if exported_at.utcoffset() is None:
            raise WorkLogError("出力日時にタイムゾーンがありません。")
        exported_at = exported_at.astimezone(UTC).replace(microsecond=0)
        kind = "monthly" if plan.kind == "monthly_pdf" else "daily"
        html = render_journal_html(
            [result.document for result in confirmation.work.documents],
            document_kind=kind,
            exported_at=exported_at,
            exported_by_name=plan.staff.display_name,
            timezone=plan.timezone,
        )
        if plan.kind == "daily_html":
            return RenderedOutput(confirmation, exported_at, html.encode("utf-8"), None)
        pdf = self._pdf_renderer.render(html, document_kind=kind)
        if not pdf.pdf_bytes or pdf.page_count < 1:
            raise WorkLogError("PDF の生成結果が不正です。")
        return RenderedOutput(confirmation, exported_at, pdf.pdf_bytes, pdf.page_count)

    def save(
        self,
        output: RenderedOutput,
        destination: Path,
        *,
        record_in_transaction: Callable[[JournalExportRecord], None] | None = None,
        additional_file_paths: tuple[Path, ...] = (),
        create_destination_parent: bool = False,
    ) -> OutputResult:
        plan = output.confirmation.work.plan
        if output.confirmation.revoked:
            raise WorkLogError("提出許可が取り消された検針項目があります。")
        if (
            not destination.name
            or any(c in destination.name for c in "/\\")
            or any(unicodedata.category(c) == "Cc" for c in destination.name)
        ):
            raise WorkLogError("出力ファイル名が不正です。")
        if (
            not output.data
            or output.exported_at.utcoffset() is None
            or (plan.kind == "daily_html") != (output.page_count is None)
            or (output.page_count is not None and output.page_count < 1)
        ):
            raise WorkLogError("出力データが不正です。")
        digest = hashlib.sha256(output.data).hexdigest()
        export_id = str(uuid4())
        entries = tuple(
            JournalExportEntry(
                snapshot.journal.journal_id,
                snapshot.journal.business_date,
                snapshot.journal.revision,
                snapshot.journal.content_hash,
                document.photos,
            )
            for snapshot, document in zip(
                plan.snapshots, output.confirmation.work.documents, strict=True
            )
        )
        warnings_json = json.dumps(
            [
                {
                    "business_date": warning.business_date.isoformat(),
                    "item": warning.item,
                    "reason": warning.reason,
                }
                for warning in output.confirmation.warnings
            ],
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        record = JournalExportRecord(
            export_id,
            plan.client_id,
            plan.kind,
            plan.period_start,
            plan.period_end,
            output.exported_at.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S"),
            plan.staff.staff_id,
            plan.staff.display_name,
            destination.name,
            len(output.data),
            digest,
            output.page_count,
            warnings_json,
            entries,
        )
        temp_path: Path | None = None
        backup_path: Path | None = None
        backed_up = False
        installed = False
        parent_created = False
        if additional_file_paths and not create_destination_parent:
            raise WorkLogError("追加ファイルには専用の保存先が必要です。")
        if create_destination_parent and any(
            path.parent != destination.parent or path == destination
            for path in additional_file_paths
        ):
            raise WorkLogError("追加ファイルの保存先が不正です。")
        try:
            if create_destination_parent:
                try:
                    destination.parent.mkdir(parents=True, exist_ok=False)
                except FileExistsError as error:
                    raise WorkLogError("送付 ID の一時フォルダーが既に存在します。") from error
                parent_created = True
            with tempfile.NamedTemporaryFile(
                dir=destination.parent, prefix=".work-log-", delete=False
            ) as temp:
                temp_path = Path(temp.name)
                temp.write(output.data)
            with self._repository.transaction():
                if self._validate_plan(plan):
                    raise WorkLogError("提出許可が取り消された検針項目があります。")
                self._repository.record_export_in_transaction(record)
                if record_in_transaction is not None:
                    record_in_transaction(record)
                if destination.exists():
                    with tempfile.NamedTemporaryFile(
                        dir=destination.parent, prefix=".work-log-backup-", delete=False
                    ) as backup:
                        backup_path = Path(backup.name)
                    backup_path.unlink()
                    os.replace(destination, backup_path)
                    backed_up = True
                os.replace(temp_path, destination)
                installed = True
        except BaseException as error:
            failures: list[BaseException] = []
            if installed:
                try:
                    destination.unlink()
                except OSError as cleanup_error:
                    failures.append(cleanup_error)
            if backed_up and backup_path is not None:
                try:
                    os.replace(backup_path, destination)
                except OSError as restore_error:
                    failures.append(restore_error)
            elif backup_path is not None and backup_path.exists():
                try:
                    backup_path.unlink()
                except OSError as cleanup_error:
                    failures.append(cleanup_error)
            if temp_path is not None and temp_path.exists():
                try:
                    temp_path.unlink()
                except OSError as cleanup_error:
                    failures.append(cleanup_error)
            if parent_created:
                for path in additional_file_paths:
                    if path.exists():
                        try:
                            path.unlink()
                        except OSError as cleanup_error:
                            failures.append(cleanup_error)
                try:
                    destination.parent.rmdir()
                except OSError as cleanup_error:
                    failures.append(cleanup_error)
            if failures:
                raise BaseExceptionGroup(
                    "出力の復旧に失敗しました。", [error, *failures]
                ) from error
            raise
        try:
            if backup_path is not None:
                backup_path.unlink(missing_ok=True)
            self._service.set_last_saved_staff_id(plan.staff.staff_id)
        except OSError as error:
            raise WorkLogError(
                "出力と履歴は保存されましたが、退避ファイルの削除または担当者の記憶に失敗しました。"
            ) from error
        return OutputResult(
            export_id,
            digest,
            len(output.data),
            output.page_count,
            tuple((entry.business_date, entry.revision) for entry in entries),
        )

    def latest_pdf(self, journal_id: str) -> tuple[LatestPdfExport | None, bool]:
        journal = self._repository.get_journal_by_id(journal_id)
        if journal is None:
            raise WorkLogError("日誌が見つかりません。")
        latest = self._repository.get_latest_pdf_export(journal_id)
        return latest, latest is not None and journal.revision > latest.revision
