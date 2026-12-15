import logging
import os
from collections.abc import Callable
from dataclasses import replace
from datetime import date
from zoneinfo import ZoneInfo

from PySide6.QtCore import QDate
from PySide6.QtWidgets import (
    QLabel,
    QMessageBox,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from building_manager_mini.core.timeutil import utc_now
from shift_mini.core.evaluator import evaluate
from shift_mini.core.export_service import ShiftExportService
from shift_mini.core.generation_contracts import (
    GenerationOutcome,
    PreparedGeneration,
)
from shift_mini.core.generation_service import (
    GenerationService,
    default_generation_start_date,
)
from shift_mini.core.objective import effective_worker_count
from shift_mini.core.service import ShiftService
from shift_mini.ui import scroll_page
from shift_mini.ui.calendar_pages import ShiftCalendarPage, StaffingRequirementsPage
from shift_mini.ui.constraint_pages import ConstraintRulesPage
from shift_mini.ui.generation_dialogs import (
    GenerationHistoryDialog,
    GenerationOptionsDialog,
    GenerationProgressDialog,
    GenerationResultDialog,
)
from shift_mini.ui.generation_worker import GenerationWorker, outcome_from_signal
from shift_mini.ui.master_pages import (
    EmploymentAndAttributesPage,
    ShiftSettingsPage,
    ShiftTypesPage,
)
from shift_mini.ui.month_pages import ShiftMonthsPage
from shift_mini.ui.solver_settings_page import SolverSettingsPage
from shift_mini.ui.support_pages import SupportSlotsPage
from shift_mini.ui.target_page import ShiftTargetsPage

_TAB_NAMES = (
    "月間シフト",
    "対象者",
    "雇用区分と属性",
    "勤務種類",
    "カレンダー",
    "必要人員",
    "受入応援枠",
    "制約ルール",
    "設定",
)
logger = logging.getLogger(__name__)


def _ignore_generation_state(active: bool) -> None:
    del active


class ShiftMainWindow(QWidget):
    def __init__(
        self,
        service: ShiftService,
        *,
        open_common_settings: Callable[[], None],
        open_backup_restore: Callable[[], None],
    ) -> None:
        super().__init__()
        self._service = service
        self._unsaved_changes = False
        self._generation_service: GenerationService | None = None
        self._generation_active = False
        self._on_generation_state_changed: Callable[[bool], None] = _ignore_generation_state
        self._worker: GenerationWorker | None = None
        self._prepared: PreparedGeneration | None = None
        self._progress_dialog: GenerationProgressDialog | None = None
        self.solver_settings_page: SolverSettingsPage | None = None
        self.setWindowTitle("シフト管理")
        layout = QVBoxLayout(self)

        self.common_settings_button = QPushButton("共通設定", self)
        self.backup_restore_button = QPushButton("バックアップ・復元", self)
        self._shared_action_buttons = [self.common_settings_button, self.backup_restore_button]
        self.common_settings_button.clicked.connect(open_common_settings)
        self.backup_restore_button.clicked.connect(open_backup_restore)
        layout.addWidget(self.common_settings_button)
        layout.addWidget(self.backup_restore_button)

        self.tabs = QTabWidget(self)
        self.months_page = ShiftMonthsPage(service, self.tabs)
        self.targets_page = ShiftTargetsPage(service, self.tabs)
        self.settings_page = ShiftSettingsPage(service, self.tabs)
        self.employment_page = EmploymentAndAttributesPage(service, self.tabs)
        self.constraint_page = ConstraintRulesPage(service, self.tabs)
        self.shift_types_page = ShiftTypesPage(
            service,
            self.tabs,
            open_constraint_rules=self._open_constraint_rules,
        )
        self.calendar_page = ShiftCalendarPage(service, self.tabs)
        self.staffing_page = StaffingRequirementsPage(service, self.tabs)
        self.support_page = SupportSlotsPage(service, self.tabs)
        self.tab_pages: dict[str, QWidget] = {}
        for name in _TAB_NAMES:
            if name == "月間シフト":
                page = self.months_page
            elif name == "対象者":
                page = self.targets_page
                target_common_button = QPushButton("共通設定を開く", page)
                target_common_button.clicked.connect(open_common_settings)
                self._shared_action_buttons.append(target_common_button)
                target_layout = page.layout()
                if target_layout is None:
                    raise RuntimeError("対象者画面のレイアウトがありません。")
                target_layout.addWidget(target_common_button)
            elif name == "雇用区分と属性":
                page = self.employment_page
            elif name == "勤務種類":
                page = self.shift_types_page
            elif name == "カレンダー":
                page = self.calendar_page
            elif name == "必要人員":
                page = self.staffing_page
            elif name == "受入応援枠":
                page = self.support_page
            elif name == "制約ルール":
                page = self.constraint_page
            elif name == "設定":
                page = QWidget(self.tabs)
                page_layout = QVBoxLayout(page)
                self._settings_layout = page_layout
                page_layout.addWidget(self.settings_page)
                settings_common_button = QPushButton("共通設定を開く", page)
                settings_common_button.clicked.connect(open_common_settings)
                self._shared_action_buttons.append(settings_common_button)
                page_layout.addWidget(settings_common_button)
            else:
                page = QWidget(self.tabs)
                page_layout = QVBoxLayout(page)
                label = QLabel(f"{name}の管理は準備中です。", page)
                page_layout.addWidget(label)
                page_layout.addStretch()
            self.tab_pages[name] = page
            scroll_page(page)
            self.tabs.addTab(page, name)
        layout.addWidget(self.tabs)
        self.months_page.open_support_requested.connect(self._open_support_for_month)
        self.months_page.generate_requested.connect(self._start_generation)
        self.months_page.history_requested.connect(self._show_generation_history)
        self.tabs.currentChanged.connect(self._main_tab_changed)
        self.reload()

    def configure_generation(
        self,
        generation_service: GenerationService,
        *,
        on_state_changed: Callable[[bool], None],
    ) -> None:
        self._generation_service = generation_service
        self._on_generation_state_changed = on_state_changed
        settings_tab = self.tab_pages["設定"]
        self.solver_settings_page = SolverSettingsPage(
            generation_service,
            parent=settings_tab,
        )
        self._settings_layout.insertWidget(1, self.solver_settings_page)

    def configure_export(self, exporter: ShiftExportService) -> None:
        self.months_page.configure_export(exporter)

    def reload(self) -> None:
        timezone = self._service.timezone()
        self.months_page.reload()
        self.targets_page.reload()
        if not self.settings_page.has_unsaved_changes():
            self.settings_page.reload()
        if (
            self.solver_settings_page is not None
            and not self.solver_settings_page.has_unsaved_changes()
        ):
            self.solver_settings_page.reload()
        self.employment_page.reload()
        self.shift_types_page.reload()
        self.calendar_page.reload()
        self.staffing_page.reload()
        self.support_page.reload()
        self.constraint_page.reload()
        self.setToolTip(f"業務タイムゾーン: {timezone}")

    def has_unsaved_changes(self) -> bool:
        return (
            self._unsaved_changes
            or self.settings_page.has_unsaved_changes()
            or (
                self.solver_settings_page is not None
                and self.solver_settings_page.has_unsaved_changes()
            )
            or self.calendar_page.has_unsaved_changes()
            or self.staffing_page.has_unsaved_changes()
            or self.support_page.has_unsaved_changes()
        )

    def set_generation_active(self, active: bool) -> None:
        self._generation_active = active
        self.months_page.set_generation_active(active)
        for button in self._shared_action_buttons:
            button.setEnabled(not active)
        self._on_generation_state_changed(active)

    def shutdown(self) -> None:
        worker = self._worker
        if worker is None:
            return
        worker.request_stop()
        worker.wait()
        self._finish_worker(worker.outcome, worker.error, show_dialog=False)

    def _start_generation(self, shift_month_id: str) -> None:
        service = self._generation_service
        month = self.months_page.selected_month()
        if (
            service is None
            or month is None
            or month.shift_month_id != shift_month_id
            or month.status not in {"drafting", "revising"}
            or self._generation_active
        ):
            return
        today = utc_now().astimezone(ZoneInfo(self._service.timezone())).date()
        start_date = default_generation_start_date(month.target_month, today)
        try:
            settings = service.get_settings()
            preview = service.preview(shift_month_id, start_date)
        except ValueError as error:
            QMessageBox.warning(self, "自動生成を開始できません", str(error))
            return
        except Exception:
            logger.exception("自動生成の事前確認に失敗しました。")
            QMessageBox.critical(
                self, "自動生成を開始できません", "予期しないエラーが発生しました。"
            )
            return

        def warning_lines(selected_date: date) -> tuple[str, ...]:
            selected = (
                preview
                if selected_date == start_date
                else service.preview(shift_month_id, selected_date)
            )
            warnings: list[str] = []
            if not selected.previous_month_confirmed:
                warnings.extend(
                    ("前月未確定です。", "当月 1 日未明の前日持ち越しは算入されません。")
                )
            if selected.empty_before_start_count:
                warnings.append(
                    f"開始日より前に空欄が {selected.empty_before_start_count} 件あり、"
                    "データ整合性違反として残ります。"
                )
            if selected.unconfirmed_support_count:
                warnings.append(
                    f"未確定の受入応援 {selected.unconfirmed_support_count} 件を"
                    "必要人員に算入します。"
                )
            if selected.snapshot_format_version < 3:
                warnings.append(
                    "有休取得日数の設定がない形式の写しです。有休数は 0 として集計されます。"
                )
            warnings.append("対象開始日より前の割当は固定され、空欄は空欄のまま残ります。")
            return tuple(warnings)

        dialog = GenerationOptionsDialog(
            month.target_month,
            start_date,
            time_limit_seconds=settings.time_limit_seconds,
            worker_count=effective_worker_count(settings.worker_limit, os.cpu_count()),
            warnings=warning_lines(start_date),
            preview_warnings=warning_lines,
            parent=self,
        )
        if dialog.exec() != GenerationOptionsDialog.DialogCode.Accepted:
            return
        try:
            solver = service.create_solver()
            options = dialog.options()
            preparation = service.prepare(shift_month_id, options)
        except ValueError as error:
            QMessageBox.warning(self, "自動生成を開始できません", str(error))
            return
        except Exception:
            logger.exception("自動生成の準備に失敗しました。")
            QMessageBox.critical(
                self, "自動生成を開始できません", "予期しないエラーが発生しました。"
            )
            return
        self._prepared = preparation.prepared
        self._worker = GenerationWorker(solver, preparation.prepared)
        self._progress_dialog = GenerationProgressDialog(self)
        self._worker.progress.connect(self._progress_dialog.update_progress)
        self._worker.completed.connect(self._worker_completed)
        self._worker.failed.connect(self._worker_failed)
        self._progress_dialog.stop_requested.connect(self._worker.request_stop)
        self.set_generation_active(True)
        self._worker.start()
        self._progress_dialog.exec()

    def _worker_completed(self, value: object) -> None:
        try:
            outcome = outcome_from_signal(value)
        except Exception as error:
            self._finish_worker(None, error)
            return
        self._finish_worker(outcome, None)

    def _worker_failed(self, error: object) -> None:
        self._finish_worker(
            None,
            error
            if isinstance(error, Exception)
            else RuntimeError("自動生成中に不明なエラーが発生しました。"),
        )

    def _finish_worker(
        self,
        outcome: GenerationOutcome | None,
        error: Exception | None,
        *,
        show_dialog: bool = True,
    ) -> None:
        worker = self._worker
        if worker is None:
            return
        if worker.isRunning():
            worker.wait()
        service = self._generation_service
        prepared = self._prepared
        self._worker = None
        self._prepared = None
        if self._progress_dialog is not None:
            self._progress_dialog.finish()
            self._progress_dialog.deleteLater()
            self._progress_dialog = None
        self.set_generation_active(False)
        worker.deleteLater()

        if service is None or prepared is None:
            if error is not None:
                logger.error(
                    "自動生成の状態が失われました: %s",
                    error,
                    exc_info=(type(error), error, error.__traceback__),
                )
            return
        try:
            if error is not None:
                logger.error(
                    "自動生成ワーカーが異常終了しました。",
                    exc_info=(type(error), error, error.__traceback__),
                )
                service.record_error(prepared.generation_run_id)
                if show_dialog:
                    QMessageBox.critical(
                        self, "自動生成に失敗しました", "予期しないエラーが発生しました。"
                    )
                return
            if outcome is None:
                service.record_error(prepared.generation_run_id)
                return
            run = service.complete(prepared, outcome)
            if run.status == "error":
                logger.error("CP-SAT が不正なモデルを報告しました。")
                if show_dialog:
                    QMessageBox.critical(
                        self, "自動生成に失敗しました", "予期しないエラーが発生しました。"
                    )
                return
            result_problem = replace(prepared.problem, assignments=run.assignments)
            evaluation = evaluate(result_problem)
            if not show_dialog:
                return
            target_names = {
                target.shift_target_id: target.staff_name for target in prepared.problem.targets
            }
            result_dialog = GenerationResultDialog(
                run,
                evaluation,
                target_names=target_names,
                parent=self,
            )
            accepted = result_dialog.exec() == GenerationResultDialog.DialogCode.Accepted
            try:
                if run.status in {"optimal", "feasible"}:
                    if accepted:
                        service.adopt(run.generation_run_id)
                        self.months_page.reload()
                    else:
                        service.discard(run.generation_run_id)
            except ValueError as adoption_error:
                QMessageBox.warning(self, "生成結果を反映できません", str(adoption_error))
            except Exception:
                logger.exception("生成結果の採否を記録できませんでした。")
                QMessageBox.critical(
                    self, "生成結果を反映できません", "予期しないエラーが発生しました。"
                )
            candidate = result_dialog.selected_candidate
            if candidate is not None:
                self.months_page.navigate_to_candidate(candidate)
        except Exception:
            logger.exception("自動生成結果の記録に失敗しました。")
            try:
                service.record_error(prepared.generation_run_id)
            except Exception:
                logger.exception("自動生成履歴を error に更新できませんでした。")
            if show_dialog:
                QMessageBox.critical(self, "自動生成に失敗しました", "結果を記録できませんでした。")

    def _show_generation_history(self, shift_month_id: str) -> None:
        if self._generation_service is None:
            return
        try:
            runs = self._generation_service.list_runs(shift_month_id)
        except Exception:
            logger.exception("自動生成履歴を読み込めませんでした。")
            QMessageBox.critical(
                self, "自動生成履歴を表示できません", "履歴を読み込めませんでした。"
            )
            return
        GenerationHistoryDialog(runs, parent=self).exec()

    def _open_constraint_rules(self, shift_type_id: str | None) -> None:
        self.constraint_page.open_for_shift_type(shift_type_id)
        self.tabs.setCurrentWidget(self.constraint_page)

    def _open_support_for_month(self, target_month: str) -> None:
        self.support_page.month_edit.setDate(QDate.fromString(f"{target_month}-01", "yyyy-MM-dd"))
        self.support_page.reload()
        self.tabs.setCurrentWidget(self.support_page)

    def _main_tab_changed(self, _index: int) -> None:
        if self.tabs.currentWidget() is self.months_page:
            self.months_page.reload()
