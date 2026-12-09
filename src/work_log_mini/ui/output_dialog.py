from __future__ import annotations

import logging
import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from threading import Event

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, QTimer, Signal, Slot
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QLabel,
    QListWidget,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from building_manager_mini.core.timeutil import utc_now
from work_log_mini.core.errors import WorkLogError
from work_log_mini.core.output_contracts import JournalExportKind
from work_log_mini.core.output_service import (
    JournalOutputService,
    OutputConfirmation,
    OutputPlan,
    OutputWork,
    RenderedOutput,
)

logger = logging.getLogger(__name__)


@dataclass
class OutputDirectory:
    path: Path | None = None


def _file_name(plan: OutputPlan) -> str:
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


class _Signals(QObject):
    finished = Signal(int, object, object)


class _Worker(QRunnable):
    def __init__(
        self,
        service: JournalOutputService,
        generation: int,
        cancel: Event,
        *,
        plan: OutputPlan | None = None,
        confirmation: OutputConfirmation | None = None,
        exported_at: datetime | None = None,
    ) -> None:
        super().__init__()
        self.service = service
        self.generation = generation
        self.cancel = cancel
        self.plan = plan
        self.confirmation = confirmation
        self.exported_at = exported_at
        self.signals = _Signals()

    @Slot()
    def run(self) -> None:
        try:
            if self.plan is not None:
                result = self.service.fetch(self.plan, cancel_event=self.cancel)
            elif self.confirmation is not None:
                result = self.service.render(
                    self.confirmation, allow_warnings=True, exported_at=self.exported_at
                )
            else:
                raise RuntimeError("出力処理の対象がありません。")
            self.signals.finished.emit(self.generation, result, None)
        except Exception as error:
            self.signals.finished.emit(self.generation, None, error)


class OutputDialog(QDialog):
    def __init__(
        self,
        service: JournalOutputService,
        client_id: str,
        business_date: date,
        kind: JournalExportKind,
        staff_id: str,
        directory: OutputDirectory,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._service = service
        self._client_id = client_id
        self._business_date = business_date
        self._kind: JournalExportKind = kind
        self._staff_id = staff_id
        self._directory = directory
        self._generation = 0
        self._cancel: Event | None = None
        self._worker: _Worker | None = None
        self._confirmation: OutputConfirmation | None = None
        self._destination: Path | None = None
        self._closed = False
        self.setWindowTitle("出力前の確認")
        self.resize(650, 450)
        self.status = QLabel("出力対象を確認しています。", self)
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.details = QListWidget(self)
        self.progress_bar = QProgressBar(self)
        self.progress_bar.setRange(0, 0)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setAccessibleName("出力処理の進捗")
        self.progress_bar.hide()
        self.output_button = QPushButton("出力", self)
        self.output_button.setEnabled(False)
        self.cancel_button = QPushButton("取消", self)
        layout = QVBoxLayout(self)
        layout.addWidget(self.status)
        layout.addWidget(self.details, 1)
        layout.addWidget(self.progress_bar)
        layout.addWidget(self.output_button)
        layout.addWidget(self.cancel_button)
        self.output_button.clicked.connect(self._start_render)
        self.cancel_button.clicked.connect(self.reject)
        QTimer.singleShot(0, self._start_fetch)

    def _start_fetch(self) -> None:
        if self._closed:
            return
        try:
            plan = self._service.prepare(
                self._client_id, self._business_date, self._kind, self._staff_id
            )
        except WorkLogError as error:
            self._show_error(error)
            return
        except Exception as error:
            self._show_unexpected(error)
            return
        self.status.setText("検針・天気を再確認し、出力用画像を準備しています。")
        self._start_worker(plan=plan)

    def _start_worker(
        self,
        *,
        plan: OutputPlan | None = None,
        confirmation: OutputConfirmation | None = None,
        exported_at: datetime | None = None,
    ) -> None:
        self._generation += 1
        self._cancel = Event()
        worker = _Worker(
            self._service,
            self._generation,
            self._cancel,
            plan=plan,
            confirmation=confirmation,
            exported_at=exported_at,
        )
        self._worker = worker
        worker.signals.finished.connect(self._finished)
        self.progress_bar.show()
        QThreadPool.globalInstance().start(worker)

    @Slot(int, object, object)
    def _finished(self, generation: int, result: object, error: object) -> None:
        if generation != self._generation or self._cancel is None:
            return
        self._cancel = None
        self._worker = None
        self.progress_bar.hide()
        if error is not None:
            if isinstance(error, WorkLogError):
                self._show_error(error)
            else:
                self._show_unexpected(error)
            return
        try:
            if isinstance(result, OutputWork):
                confirmation = self._service.complete(result)
                self._confirmation = confirmation
                plan = confirmation.work.plan
                self.status.setText(
                    f"出力者: {plan.staff.display_name}　"
                    f"予想サイズ: 約 {confirmation.estimated_bytes:,} バイト"
                )
                self.details.clear()
                for warning in confirmation.warnings:
                    self.details.addItem(
                        f"警告　{warning.business_date}　{warning.item}　{warning.reason}"
                    )
                for warning in confirmation.revoked:
                    self.details.addItem(
                        f"出力不可　{warning.business_date}　{warning.item}　{warning.reason}"
                    )
                if confirmation.revoked:
                    self.details.addItem("提出許可が取り消された項目を日誌から外してください。")
                if plan.missing_dates:
                    self.details.addItem(
                        "未作成日: " + "、".join(day.isoformat() for day in plan.missing_dates)
                    )
                if not (confirmation.warnings or confirmation.revoked or plan.missing_dates):
                    self.details.addItem("警告・未作成日はありません。")
                self.output_button.setEnabled(not confirmation.revoked)
            elif isinstance(result, RenderedOutput) and self._destination is not None:
                saved = self._service.save(result, self._destination)
                QMessageBox.information(
                    self,
                    "出力完了",
                    f"保存先: {self._destination}\nサイズ: {saved.byte_count:,} バイト",
                )
                self.accept()
            else:
                raise WorkLogError("出力処理の結果が不正です。")
        except WorkLogError as exc:
            self._show_error(exc)
        except Exception as exc:
            self._show_unexpected(exc)

    def _start_render(self) -> None:
        confirmation = self._confirmation
        if confirmation is None or confirmation.revoked:
            return
        exported_at = utc_now()
        plan = confirmation.work.plan
        default = Path(_file_name(plan))
        if self._directory.path is not None:
            default = self._directory.path / default
        file_filter = (
            "HTML ファイル (*.html)" if plan.kind == "daily_html" else "PDF ファイル (*.pdf)"
        )
        selected, _ = QFileDialog.getSaveFileName(self, "出力先を選択", str(default), file_filter)
        if not selected:
            return
        self._destination = Path(selected)
        self._directory.path = self._destination.parent
        self.output_button.setEnabled(False)
        self.status.setText("文書を生成しています。")
        self._start_worker(confirmation=confirmation, exported_at=exported_at)

    def _show_error(self, error: WorkLogError) -> None:
        self.progress_bar.hide()
        self.output_button.setEnabled(False)
        self.status.setText(error.message)
        QMessageBox.warning(self, "出力できません", error.message)

    def _show_unexpected(self, error: object) -> None:
        logger.error("出力処理で予期しないエラーが発生しました (%s)", type(error).__name__)
        self.progress_bar.hide()
        self.output_button.setEnabled(False)
        self.status.setText("出力処理に失敗しました。")
        QMessageBox.critical(self, "出力できません", "出力処理に失敗しました。")

    def _cancel_work(self) -> None:
        self._closed = True
        self._generation += 1
        if self._cancel is not None:
            self._cancel.set()
        self._cancel = None
        self._confirmation = None
        self._destination = None
        self.progress_bar.hide()

    def reject(self) -> None:
        self._cancel_work()
        super().reject()

    def closeEvent(self, event: QCloseEvent) -> None:
        self._cancel_work()
        super().closeEvent(event)
