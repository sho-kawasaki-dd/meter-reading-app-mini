"""自動生成の条件・進捗・結果・履歴ダイアログ。"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from datetime import date

from PySide6.QtCore import QDate, QElapsedTimer, Qt, QTimer, Signal
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QDateEdit,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QWidget,
)

from shift_mini.core.evaluator import EvaluationResult
from shift_mini.core.generation_contracts import (
    GenerationOptions,
    GenerationProgress,
    GenerationRun,
    GenerationStage,
    InfeasibilityCandidate,
)
from shift_mini.core.objective import OBJECTIVE_DEFINITIONS
from shift_mini.ui import ScrollableDialog, scrollable_layout

_STAGE_LABELS = {
    GenerationStage.MODEL_BUILDING: "モデル構築中",
    GenerationStage.FEASIBILITY_SEARCH: "実行可能解を探索中",
    GenerationStage.IMPROVING: "改善中",
    GenerationStage.INFEASIBILITY_SEARCH: "矛盾候補を抽出中",
}
_STATUS_LABELS = {
    "optimal": "最適解",
    "feasible": "実行可能解",
    "infeasible": "解なし",
    "unknown": "解未発見",
    "error": "異常終了",
    "running": "実行中",
}
_STOP_LABELS = {
    "completed": "完了",
    "time_limit": "時間上限",
    "user_stop": "利用者が中断",
}
_ADOPTION_LABELS = {
    "pending": "未決定",
    "adopted": "採用",
    "discarded": "破棄",
    "no_solution": "解なし",
}
_ISSUE_CATEGORY_LABELS = {
    "integrity": "データ整合性",
    "required": "必須条件",
    "effort": "努力目標",
    "warning": "警告",
}
_CANDIDATE_SCOPE_LABELS = {
    "rule_target_date": "対象者・日付・ルール",
    "rule_target": "対象者・ルール",
    "rule_date": "日付・ルール",
    "target_date": "対象者・日付",
}
logger = logging.getLogger(__name__)


class GenerationOptionsDialog(ScrollableDialog):
    def __init__(
        self,
        target_month: str,
        initial_start_date: date,
        *,
        time_limit_seconds: int,
        worker_count: int,
        warnings: tuple[str, ...],
        preview_warnings: Callable[[date], tuple[str, ...]] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("自動生成")
        layout = scrollable_layout(self)
        form = QFormLayout()
        self.start_date = QDateEdit(self)
        self.start_date.setCalendarPopup(True)
        self.start_date.setDisplayFormat("yyyy-MM-dd")
        first = QDate.fromString(f"{target_month}-01", Qt.DateFormat.ISODate)
        last = first.addMonths(1).addDays(-1)
        self.start_date.setDateRange(first, last)
        self.start_date.setDate(
            QDate(initial_start_date.year, initial_start_date.month, initial_start_date.day)
        )
        self.minimize_changes = QCheckBox("現在の案からの変更を少なくする", self)
        form.addRow("対象開始日", self.start_date)
        form.addRow("", self.minimize_changes)
        form.addRow("生成時間上限", QLabel(f"{time_limit_seconds} 秒", self))
        form.addRow("実際のワーカー数", QLabel(str(worker_count), self))
        layout.addLayout(form)
        self.warning_label = QLabel("\n".join(f"⚠ {item}" for item in warnings), self)
        self.warning_label.setWordWrap(True)
        layout.addWidget(self.warning_label)
        self._preview_warnings = preview_warnings
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            parent=self,
        )
        self.start_button = buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.start_button.setText("生成開始")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("キャンセル")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        if preview_warnings is not None:
            self.start_date.dateChanged.connect(self._refresh_warnings)

    def options(self) -> GenerationOptions:
        selected = self.start_date.date()
        return GenerationOptions(
            date(selected.year(), selected.month(), selected.day()),
            self.minimize_changes.isChecked(),
        )

    def _refresh_warnings(self, selected: QDate) -> None:
        if self._preview_warnings is None:
            return
        start_date = date(selected.year(), selected.month(), selected.day())
        try:
            warnings = self._preview_warnings(start_date)
        except ValueError as error:
            self.warning_label.setText(str(error))
            self.start_button.setEnabled(False)
            return
        except Exception:
            logger.exception("生成条件の再確認に失敗しました。")
            self.warning_label.setText("生成条件を確認できません。")
            self.start_button.setEnabled(False)
            return
        self.warning_label.setText("\n".join(f"⚠ {item}" for item in warnings))
        self.start_button.setEnabled(True)


class GenerationProgressDialog(ScrollableDialog):
    stop_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("自動生成中")
        self.setModal(True)
        layout = scrollable_layout(self)
        self.stage_label = QLabel("準備中", self)
        self.elapsed_label = QLabel("経過時間: 0.0 秒", self)
        self.objective_label = QLabel("最良案の評価値: —", self)
        for label in (self.stage_label, self.elapsed_label, self.objective_label):
            layout.addWidget(label)
        self.stop_button = QPushButton("中断", self)
        self.stop_button.clicked.connect(self.request_stop)
        layout.addWidget(self.stop_button)
        self._elapsed = QElapsedTimer()
        self._elapsed.start()
        self._can_close = False
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._update_elapsed)
        self._timer.start(200)

    def update_progress(self, value: object) -> None:
        if not isinstance(value, GenerationProgress):
            return
        self.stage_label.setText(_STAGE_LABELS[value.stage])
        if value.objective_value is not None:
            self.objective_label.setText(f"最良案の評価値: {value.objective_value:,}")

    def request_stop(self) -> None:
        if self.stop_button.isEnabled():
            self.stop_button.setEnabled(False)
            self.stage_label.setText("中断しています…")
            self.stop_requested.emit()

    def finish(self) -> None:
        self._can_close = True
        self._timer.stop()
        self.accept()

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        if not self._can_close:
            self.request_stop()
            event.ignore()
            return
        super().closeEvent(event)

    def _update_elapsed(self) -> None:
        self.elapsed_label.setText(f"経過時間: {self._elapsed.elapsed() / 1000:.1f} 秒")


class GenerationResultDialog(ScrollableDialog):
    def __init__(
        self,
        run: GenerationRun,
        evaluation: EvaluationResult,
        *,
        target_names: Mapping[str, str] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("自動生成結果")
        self.resize(760, 560)
        self._selected_candidate: InfeasibilityCandidate | None = None
        layout = scrollable_layout(self)
        summary = [
            f"状態: {_STATUS_LABELS.get(run.display_status, run.display_status)}",
            f"終了理由: {_STOP_LABELS.get(run.stop_reason or '', run.stop_reason or '—')}",
            f"評価値: {run.objective_value if run.objective_value is not None else '—'}",
            f"変更セル数: {run.changed_cells if run.changed_cells is not None else '—'}",
            f"前月: {'確定' if run.previous_month_confirmed else '未確定 (前日持ち越し未算入)'}",
            f"評価器との不一致: {'あり' if run.evaluator_mismatch else 'なし'}",
        ]
        shortage_points = tuple(point for point in evaluation.staffing if point.shortage > 0)
        usual_shortages = sum(1 for point in shortage_points if point.shortage_source is None)
        support_shortages = sum(
            1 for point in shortage_points if point.shortage_source == "unconfirmed_support"
        )
        cancelled_shortages = sum(
            1 for point in shortage_points if point.shortage_source == "cancelled_support"
        )
        summary.extend(
            (
                f"不足区間: {len(shortage_points)} (通常 {usual_shortages}、"
                f"未確定応援影響 {support_shortages}、中止応援 {cancelled_shortages})",
                "違反・警告: "
                + "、".join(
                    f"{label} {sum(issue.category == key for issue in evaluation.issues)} 件"
                    for key, label in (
                        ("integrity", "データ整合性"),
                        ("required", "必須条件"),
                        ("effort", "努力目標"),
                        ("warning", "警告"),
                    )
                ),
            )
        )
        self.summary_label = QLabel("\n".join(summary), self)
        self.summary_label.setWordWrap(True)
        layout.addWidget(self.summary_label)

        self.objective_table = QTableWidget(0, 4, self)
        self.objective_table.setHorizontalHeaderLabels(("評価項目", "数量", "重み", "加重点"))
        weights = dict(run.parameters.objective_weights)
        quantities = dict(run.objective_breakdown or ())
        for definition in OBJECTIVE_DEFINITIONS:
            row = self.objective_table.rowCount()
            self.objective_table.insertRow(row)
            for column, value in enumerate(
                (
                    definition.label,
                    str(quantities.get(definition.term, 0)),
                    str(weights.get(definition.term, 0)),
                    str(quantities.get(definition.term, 0) * weights.get(definition.term, 0)),
                )
            ):
                self.objective_table.setItem(row, column, QTableWidgetItem(value))
        layout.addWidget(self.objective_table)

        self.candidate_table = QTableWidget(0, 4, self)
        self.candidate_table.setHorizontalHeaderLabels(("対象", "日付", "ルール", "範囲"))
        candidates = run.infeasibility_candidates or ()
        target_labels = target_names or {}
        for candidate in candidates:
            row = self.candidate_table.rowCount()
            self.candidate_table.insertRow(row)
            values = (
                target_labels.get(candidate.shift_target_id or "", "全体"),
                candidate.assignment_date.isoformat() if candidate.assignment_date else "—",
                candidate.rule_id or candidate.rule_type,
                _CANDIDATE_SCOPE_LABELS.get(candidate.scope.value, candidate.scope.value),
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setData(Qt.ItemDataRole.UserRole, candidate)
                self.candidate_table.setItem(row, column, item)
        self.candidate_table.cellClicked.connect(self._candidate_selected)
        layout.addWidget(self.candidate_table)

        self.issue_summary = QTextEdit(self)
        self.issue_summary.setReadOnly(True)
        self.issue_summary.setMaximumHeight(120)
        self.issue_summary.setPlainText(
            "\n".join(
                f"{_ISSUE_CATEGORY_LABELS.get(issue.category, issue.category)}: {issue.message}"
                for issue in evaluation.issues[:30]
            )
            or "評価器の違反・警告はありません。"
        )
        layout.addWidget(self.issue_summary)

        buttons = QHBoxLayout()
        self.adopt_button = QPushButton("採用", self)
        self.discard_button = QPushButton("破棄", self)
        self.close_button = QPushButton("閉じる", self)
        has_solution = run.status in {"optimal", "feasible"}
        self.adopt_button.setVisible(has_solution)
        self.discard_button.setVisible(has_solution)
        self.close_button.setVisible(not has_solution)
        self.adopt_button.clicked.connect(self.accept)
        self.discard_button.clicked.connect(self.reject)
        self.close_button.clicked.connect(self.reject)
        for button in (self.adopt_button, self.discard_button, self.close_button):
            buttons.addWidget(button)
        layout.addLayout(buttons)

    @property
    def selected_candidate(self) -> InfeasibilityCandidate | None:
        return self._selected_candidate

    def _candidate_selected(self, row: int, column: int) -> None:
        item = self.candidate_table.item(row, column)
        candidate = None if item is None else item.data(Qt.ItemDataRole.UserRole)
        self._selected_candidate = (
            candidate if isinstance(candidate, InfeasibilityCandidate) else None
        )


class GenerationHistoryDialog(ScrollableDialog):
    def __init__(
        self,
        runs: tuple[GenerationRun, ...],
        *,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("自動生成履歴")
        self.resize(900, 520)
        layout = scrollable_layout(self)
        self.table = QTableWidget(0, 7, self)
        self.table.setHorizontalHeaderLabels(
            ("開始日時 (UTC)", "状態", "終了理由", "評価値", "所要時間 (ms)", "変更セル", "採否")
        )
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self._runs = runs
        for run in runs:
            row = self.table.rowCount()
            self.table.insertRow(row)
            values = (
                run.started_at,
                _STATUS_LABELS.get(run.display_status, run.display_status),
                _STOP_LABELS.get(run.stop_reason or "", run.stop_reason or "—"),
                str(run.objective_value) if run.objective_value is not None else "—",
                str((run.build_ms or 0) + (run.solve_ms or 0)),
                str(run.changed_cells) if run.changed_cells is not None else "—",
                _ADOPTION_LABELS.get(run.adoption_status, run.adoption_status),
            )
            for column, value in enumerate(values):
                self.table.setItem(row, column, QTableWidgetItem(value))
        self.details = QTextEdit(self)
        self.details.setReadOnly(True)
        layout.addWidget(self.table)
        layout.addWidget(self.details)
        self.table.itemSelectionChanged.connect(self._show_selected_details)
        if runs:
            self.table.selectRow(0)
        else:
            self.details.setPlainText("生成履歴はありません。")
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, parent=self)
        buttons.button(QDialogButtonBox.StandardButton.Close).clicked.connect(self.accept)
        layout.addWidget(buttons)

    def _show_selected_details(self) -> None:
        row = self.table.currentRow()
        if not 0 <= row < len(self._runs):
            return
        run = self._runs[row]
        details = [
            f"状態: {_STATUS_LABELS.get(run.display_status, run.display_status)}",
            f"終了理由: {_STOP_LABELS.get(run.stop_reason or '', run.stop_reason or '—')}",
            f"採否: {_ADOPTION_LABELS.get(run.adoption_status, run.adoption_status)}",
            f"開始日時: {run.started_at}",
            f"入力 SHA-256: {run.input_sha256}",
            f"写し SHA-256: {run.snapshot_sha256}",
            "生成時の写し: "
            + (
                "保存済み"
                if run.snapshot_json is not None
                else "未保存（過去の参照を検証できません）"
            ),
            f"開始日: {run.options.start_date.isoformat()}",
            f"差分最小化: {'有効' if run.options.minimize_changes else '無効'}",
            f"時間上限: {run.parameters.time_limit_seconds} 秒",
            f"ワーカー数: {run.parameters.worker_count} / "
            f"設定上限 {run.parameters.configured_worker_count}",
            f"モデル構築: {run.build_ms if run.build_ms is not None else '—'} ms",
            f"求解: {run.solve_ms if run.solve_ms is not None else '—'} ms",
            "評価内訳:",
        ]
        details.extend(
            f"  {term.value}: {quantity}" for term, quantity in run.objective_breakdown or ()
        )
        details.append("矛盾候補:")
        details.extend(
            f"  {item.rule_type} / {item.rule_id or '—'} / "
            f"{item.shift_target_id or '全体'} / {item.assignment_date or '—'}"
            for item in run.infeasibility_candidates or ()
        )
        self.details.setPlainText("\n".join(details))
