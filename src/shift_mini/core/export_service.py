from __future__ import annotations

import hashlib
import os
import re
import tempfile
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

from building_manager_mini.core.timeutil import utc_now
from shift_mini.core.common_settings import CommonStaff
from shift_mini.core.confirmation_contracts import (
    VersionEvaluationInputs,
    VersionReference,
    VersionSupportSlot,
    VersionTarget,
)
from shift_mini.core.csv_export import render_csv
from shift_mini.core.export_contracts import (
    ExportDocument,
    ExportFormat,
    ExportHistoryEntry,
    ExportKind,
    ExportRecord,
    ExportRepository,
    PdfRenderer,
    XlsxRenderer,
)
from shift_mini.core.export_document import build_export_document
from shift_mini.core.month_contracts import ShiftMonth
from shift_mini.core.service import ShiftService
from shift_mini.core.support_contracts import SupportSlot
from shift_mini.core.version_content import version_content_sha256

_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")
_SUPPORTED_FORMATS = frozenset({"csv", "xlsx", "pdf"})


@dataclass(frozen=True, slots=True)
class RenderedExport:
    shift_month_id: str
    export_kind: ExportKind
    version: int | None
    format: ExportFormat
    content_sha256: str
    exported_by_staff_id: str
    exported_by_name: str
    exported_at: datetime
    data: bytes
    page_count: int | None = None


@dataclass(frozen=True, slots=True)
class ExportResult:
    export_id: str
    file_sha256: str
    byte_count: int
    file_name: str
    warning: str | None = None


class ShiftExportService:
    def __init__(
        self,
        service: ShiftService,
        repository: ExportRepository,
        *,
        xlsx_renderer: XlsxRenderer | None = None,
        pdf_renderer: PdfRenderer | None = None,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._service = service
        self._repository = repository
        self._xlsx_renderer = xlsx_renderer
        self._pdf_renderer = pdf_renderer
        self._clock = clock

    def history(self, shift_month_id: str) -> tuple[ExportHistoryEntry, ...]:
        self._month(shift_month_id)
        return self._repository.list_exports(shift_month_id)

    def prepare(
        self,
        shift_month_id: str,
        *,
        version: int | None,
        exported_by_staff_id: str,
    ) -> ExportDocument:
        self._staff(exported_by_staff_id)
        with self._repository.transaction():
            return self._build_document(
                shift_month_id,
                version=version,
                exported_by_staff_id=exported_by_staff_id,
                exported_at=self._now(),
            )

    def render(
        self,
        document: ExportDocument,
        *,
        format: ExportFormat,
        exported_by_staff_id: str,
    ) -> RenderedExport:
        if format not in _SUPPORTED_FORMATS:
            raise ValueError("CSV・xlsx・PDF のいずれかを選択してください。")
        staff = self._staff(exported_by_staff_id)
        if document.exported_by_name != staff.display_name:
            raise ValueError("出力者が変更されています。出力内容を作り直してください。")
        page_count = None
        if format == "csv":
            data = render_csv(document)
        elif format == "xlsx":
            if self._xlsx_renderer is None:
                raise RuntimeError("xlsx 出力部品が設定されていません。")
            data = self._xlsx_renderer(document)
        else:
            if self._pdf_renderer is None:
                raise RuntimeError("PDF 出力部品が設定されていません。")
            data, page_count = self._pdf_renderer(document)
            if type(page_count) is not int or page_count < 1:
                raise ValueError("PDF のページ数が不正です。")
        if not data:
            raise ValueError("出力データが空です。")
        return RenderedExport(
            shift_month_id=document.shift_month_id,
            export_kind=document.export_kind,
            version=document.version,
            format=format,
            content_sha256=document.content_sha256,
            exported_by_staff_id=staff.staff_id,
            exported_by_name=staff.display_name,
            exported_at=document.exported_at,
            data=data,
            page_count=page_count,
        )

    def save(self, output: RenderedExport, destination: Path) -> ExportResult:
        if output.format not in _SUPPORTED_FORMATS:
            raise ValueError("出力形式が不正です。")
        if output.exported_at.utcoffset() is None or not output.data:
            raise ValueError("出力データが不正です。")
        if output.format == "pdf":
            if type(output.page_count) is not int or output.page_count < 1:
                raise ValueError("出力ページ数が形式と一致しません。")
        elif output.page_count is not None:
            raise ValueError("出力ページ数が形式と一致しません。")
        if destination.suffix.casefold() != f".{output.format}":
            raise ValueError(f"保存先の拡張子は .{output.format} にしてください。")
        if (
            not destination.name
            or any(character in destination.name for character in "/\\")
            or any(unicodedata.category(character) == "Cc" for character in destination.name)
        ):
            raise ValueError("出力ファイル名が不正です。")
        if not destination.parent.is_dir():
            raise ValueError("出力先のフォルダーが存在しません。")

        export_id = str(uuid4())
        file_digest = hashlib.sha256(output.data).hexdigest()
        record = ExportRecord(
            export_id,
            output.shift_month_id,
            output.export_kind,
            output.version,
            output.format,
            output.content_sha256,
            destination.name,
            len(output.data),
            file_digest,
            output.page_count,
            output.exported_by_staff_id,
            output.exported_by_name,
            output.exported_at.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z"),
        )
        temporary_path: Path | None = None
        backup_path: Path | None = None
        backed_up = False
        installed = False
        try:
            with tempfile.NamedTemporaryFile(
                dir=destination.parent, prefix=".shift-export-", delete=False
            ) as temporary:
                temporary_path = Path(temporary.name)
                temporary.write(output.data)
            with self._repository.transaction():
                staff = self._staff(output.exported_by_staff_id)
                if staff.display_name != output.exported_by_name:
                    raise ValueError("出力者が変更されています。出力をやり直してください。")
                current = self._build_document(
                    output.shift_month_id,
                    version=output.version if output.export_kind == "confirmed" else None,
                    exported_by_staff_id=output.exported_by_staff_id,
                    exported_at=output.exported_at,
                )
                if current.content_sha256 != output.content_sha256:
                    raise ValueError("出力内容が変更されています。出力を作り直してください。")
                self._repository.record_export(record)
                if destination.exists():
                    with tempfile.NamedTemporaryFile(
                        dir=destination.parent, prefix=".shift-export-backup-", delete=False
                    ) as backup:
                        backup_path = Path(backup.name)
                    backup_path.unlink()
                    os.replace(destination, backup_path)
                    backed_up = True
                os.replace(temporary_path, destination)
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
            if temporary_path is not None and temporary_path.exists():
                try:
                    temporary_path.unlink()
                except OSError as cleanup_error:
                    failures.append(cleanup_error)
            if failures:
                raise BaseExceptionGroup(
                    "出力ファイルの復旧に失敗しました。", [error, *failures]
                ) from error
            raise

        warning = None
        try:
            if backup_path is not None:
                backup_path.unlink(missing_ok=True)
            self._service.set_last_confirmation_staff_id(output.exported_by_staff_id)
        except (OSError, ValueError) as error:
            warning = f"出力と履歴は保存されましたが、後処理に失敗しました: {error}"
        return ExportResult(export_id, file_digest, len(output.data), destination.name, warning)

    def default_filename(self, shift_month_id: str, version: int | None, format: str) -> str:
        month = self._month(shift_month_id)
        if format not in _SUPPORTED_FORMATS:
            raise ValueError("出力形式が不正です。")
        suffix = f"版{version}" if version is not None else "案"
        return f"シフト表_{month.target_month}_{suffix}.{format}"

    def _build_document(
        self,
        shift_month_id: str,
        *,
        version: int | None,
        exported_by_staff_id: str,
        exported_at: datetime,
    ) -> ExportDocument:
        month = self._month(shift_month_id)
        confirmations = self._service.confirmations
        months = self._service.months
        if confirmations is None or months is None:
            raise RuntimeError("確定版と月間シフトの実行情報がありません。")
        if month.status == "preparing":
            raise ValueError("準備中の月は出力できません。")
        if version is None and month.status not in {"drafting", "revising"}:
            raise ValueError("案を出力できるのは作成中または変更編集中の月だけです。")
        export_kind: ExportKind = "draft" if version is None else "confirmed"
        if version is not None and (
            type(version) is not int
            or version < 1
            or version > confirmations.latest_version(shift_month_id)
        ):
            raise ValueError("出力する確定版が見つかりません。")

        if version is None:
            targets = self._current_targets(shift_month_id)
            assignments = tuple(
                assignment
                for target in months.list_targets(shift_month_id)
                for assignment in months.list_assignments(target.shift_month_target_id)
            )
            requests = tuple(
                request
                for target in months.list_targets(shift_month_id)
                for request in months.list_requests(target.shift_month_target_id)
            )
            support_slots = self._current_support_slots(month.target_month)
            references = confirmations.adjacent_references(month.target_month)
            content_hash = version_content_sha256(
                snapshot_sha256=month.snapshot_sha256,
                targets=targets,
                assignments=assignments,
                requests=requests,
                support_slots=tuple(
                    VersionSupportSlot(slot, attrs) for slot, attrs in support_slots
                ),
                previous_reference=_reference_tuple(references[0]),
                next_reference=_reference_tuple(references[1]),
            )
            version_inputs = VersionEvaluationInputs(
                assignments, requests, tuple(item[0] for item in support_slots)
            )
            confirmed_at = None
        else:
            history = next(
                (
                    item
                    for item in confirmations.version_history(shift_month_id)
                    if item.version == version
                ),
                None,
            )
            if history is None:
                raise ValueError("出力する確定版が見つかりません。")
            targets = confirmations.version_targets(shift_month_id, version)
            support_versions = confirmations.version_support_slots(shift_month_id, version)
            support_slots = tuple((item.slot, item.attributes) for item in support_versions)
            version_inputs = confirmations.version_evaluation_inputs(shift_month_id, version)
            references = confirmations.version_references(shift_month_id, version)
            content_hash = history.content_sha256
            confirmed_at = history.confirmed_at

        document_version = (
            confirmations.latest_version(shift_month_id)
            if version is None and month.status == "revising"
            else version
        )
        problem = self._service.build_export_problem(
            shift_month_id,
            version_inputs=version_inputs,
            references=references,
        )
        from shift_mini.core.evaluator import evaluate

        evaluation = evaluate(problem)
        snapshot = months.get_snapshot(shift_month_id)
        staff = self._staff(exported_by_staff_id)
        local_time = exported_at.astimezone(ZoneInfo(self._service.timezone()))
        return build_export_document(
            shift_month_id=shift_month_id,
            problem=problem,
            evaluation=evaluation,
            snapshot=snapshot,
            targets=targets,
            support_slots=support_slots,
            export_kind=export_kind,
            version=document_version,
            confirmed_at=confirmed_at,
            exported_at=local_time,
            exported_by_name=staff.display_name,
            snapshot_sha256=month.snapshot_sha256,
            content_sha256=content_hash,
        )

    def _current_targets(self, shift_month_id: str) -> tuple[VersionTarget, ...]:
        months = self._service.months
        if months is None:
            raise RuntimeError("月間シフトの実行情報がありません。")
        staff = {item.staff_id: item for item in self._service.list_staff(include_inactive=True)}
        targets: list[VersionTarget] = []
        for target in months.list_targets(shift_month_id):
            current = staff.get(target.staff_id)
            if current is None:
                raise ValueError("対象者に対応する共通担当者が見つかりません。")
            targets.append(
                VersionTarget(
                    target.shift_month_target_id,
                    target.shift_target_id,
                    target.staff_id,
                    current.display_name,
                    target.display_order,
                )
            )
        return tuple(targets)

    def _current_support_slots(
        self, target_month: str
    ) -> tuple[tuple[SupportSlot, tuple[tuple[str, str], ...]], ...]:
        slots = self._service.support_slots.list_month(target_month)
        names = {
            item.attribute_id: item.name
            for kind in ("position", "qualification", "label")
            for item in self._service.list_attributes(kind)
        }
        return tuple(
            (slot, tuple((item, names[item]) for item in slot.attribute_ids if item in names))
            for slot in slots
        )

    def _month(self, shift_month_id: str) -> ShiftMonth:
        months = self._service.months
        if months is None:
            raise RuntimeError("月間シフトの実行情報がありません。")
        month = next(
            (item for item in months.list_months() if item.shift_month_id == shift_month_id),
            None,
        )
        if month is None:
            raise ValueError("対象月が見つかりません。")
        return month

    def _staff(self, staff_id: str) -> CommonStaff:
        try:
            import uuid

            parsed = uuid.UUID(staff_id)
        except (AttributeError, ValueError) as error:
            raise ValueError("出力担当者の UUID が不正です。") from error
        if str(parsed) != staff_id or _UUID.fullmatch(staff_id) is None:
            raise ValueError("出力担当者の UUID が不正です。")
        staff = next(
            (
                item
                for item in self._service.list_staff(include_inactive=True)
                if item.staff_id == staff_id and item.is_active
            ),
            None,
        )
        if staff is None:
            raise ValueError("有効な出力担当者を選択してください。")
        return staff

    def _now(self) -> datetime:
        value = self._clock()
        if value.utcoffset() is None:
            raise ValueError("出力日時にタイムゾーンがありません。")
        return value


def _reference_tuple(reference: VersionReference | None) -> tuple[str, int] | None:
    return None if reference is None else (reference.shift_month_id, reference.version)
