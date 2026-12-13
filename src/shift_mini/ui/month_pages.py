from __future__ import annotations

import logging
from datetime import date, timedelta

from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from shift_mini.core.master_contracts import ShiftTarget
from shift_mini.core.month_contracts import ShiftMonth, ShiftMonthTarget, ShiftRequest
from shift_mini.core.month_service import MonthPreparationError
from shift_mini.core.service import ShiftService
from shift_mini.ui.month_grid import MonthPersonDayGrid
from shift_mini.ui.request_dialogs import (
    MonthTargetNotesDialog,
    RequestDraft,
    RequestsForDayDialog,
)

logger = logging.getLogger(__name__)
_MONTH_STATUSES = {"preparing": "準備中", "drafting": "作成中"}
_MASTER_TABS = {"対象者", "設定", "カレンダー", "勤務種類"}
_SUBTABS = ("対象者・備考", "希望", "シフト表", "充足", "集計", "違反・警告")


class ShiftMonthsPage(QWidget):
    def __init__(self, service: ShiftService, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._service = service
        self._months: tuple[ShiftMonth, ...] = ()
        self._targets: tuple[ShiftMonthTarget, ...] = ()
        layout = QVBoxLayout(self)

        controls = QHBoxLayout()
        self.month_combo = QComboBox(self)
        self.status_label = QLabel("対象月がありません。", self)
        self.create_button = QPushButton("月を作成", self)
        self.delete_button = QPushButton("月を削除", self)
        self.add_target_button = QPushButton("対象者を追加", self)
        self.remove_target_button = QPushButton("対象者を除外", self)
        self.refresh_button = QPushButton("設定を取り直す", self)
        for widget in (
            QLabel("対象月", self),
            self.month_combo,
            self.status_label,
            self.create_button,
            self.delete_button,
            self.add_target_button,
            self.remove_target_button,
            self.refresh_button,
        ):
            controls.addWidget(widget)
        layout.addLayout(controls)

        self.warning_label = QLabel(self)
        self.warning_label.setWordWrap(True)
        layout.addWidget(self.warning_label)

        self.tabs = QTabWidget(self)
        self.targets_table = QTableWidget(0, 3, self.tabs)
        self.targets_table.setHorizontalHeaderLabels(("対象者", "警告", "備考"))
        self.targets_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.targets_table.horizontalHeader().setStretchLastSection(True)
        target_page = QWidget(self.tabs)
        target_layout = QVBoxLayout(target_page)
        target_layout.addWidget(self.targets_table)
        self.edit_notes_button = QPushButton("備考を編集", target_page)
        target_layout.addWidget(self.edit_notes_button)
        self.tabs.addTab(target_page, _SUBTABS[0])
        request_page = QWidget(self.tabs)
        request_layout = QVBoxLayout(request_page)
        request_controls = QHBoxLayout()
        request_controls.addWidget(QLabel("入力者", request_page))
        self.request_staff_combo = QComboBox(request_page)
        request_controls.addWidget(self.request_staff_combo)
        request_controls.addStretch()
        request_layout.addLayout(request_controls)
        request_layout.addWidget(
            QLabel("セルを選択してダブルクリックすると希望を編集できます。", request_page)
        )
        self.request_grid = MonthPersonDayGrid(request_page)
        request_layout.addWidget(self.request_grid)
        self.tabs.addTab(request_page, _SUBTABS[1])
        self.placeholder_pages: dict[str, QLabel] = {}
        for title in _SUBTABS[2:]:
            page = QWidget(self.tabs)
            page_layout = QVBoxLayout(page)
            message = QLabel(f"「{title}」は後続 PR で実装します。", page)
            message.setAlignment(Qt.AlignmentFlag.AlignCenter)
            page_layout.addWidget(message)
            self.placeholder_pages[title] = message
            self.tabs.addTab(page, title)
        layout.addWidget(self.tabs)

        self.create_button.clicked.connect(self._create_month)
        self.delete_button.clicked.connect(self._delete_month)
        self.add_target_button.clicked.connect(self._add_target)
        self.remove_target_button.clicked.connect(self._remove_target)
        self.refresh_button.clicked.connect(self._refresh_month)
        self.month_combo.currentIndexChanged.connect(self._month_changed)
        self.targets_table.itemSelectionChanged.connect(self._selection_changed)
        self.edit_notes_button.clicked.connect(self._edit_notes)
        self.request_staff_combo.currentIndexChanged.connect(self._request_staff_changed)
        self.request_grid.cellDoubleClicked.connect(self._edit_requests_for_cell)
        self._update_enabled()
        self.reload()

    def reload(self) -> None:
        month_service = self._service.months
        self._reload_request_staff()
        if month_service is None:
            self._months = ()
            self._targets = ()
            self.month_combo.clear()
            self.status_label.setText("月間シフトの実行情報がありません。")
            self.warning_label.clear()
            self.request_grid.clear_month()
            self._update_enabled()
            return

        selected_id = self._selected_month_id()
        try:
            self._months = month_service.list_months()
            self.month_combo.blockSignals(True)
            self.month_combo.clear()
            for month in self._months:
                status = _MONTH_STATUSES.get(month.status, "未対応")
                self.month_combo.addItem(f"{month.target_month} ({status})", month.shift_month_id)
            selected_index = next(
                (
                    index
                    for index, month in enumerate(self._months)
                    if month.shift_month_id == selected_id
                ),
                0,
            )
            if self._months:
                self.month_combo.setCurrentIndex(selected_index)
            self.month_combo.blockSignals(False)
            self._month_changed()
        except Exception:
            self.month_combo.blockSignals(False)
            logger.exception("月間シフトを読み込めませんでした。")
            self._months = ()
            self._targets = ()
            self.month_combo.clear()
            self.status_label.setText("月間シフトを読み込めません。")
            self.warning_label.clear()
            self.targets_table.setRowCount(0)
            self._update_enabled()
            QMessageBox.critical(self, "月間シフトを表示できません", "一覧を読み込めませんでした。")

    def has_unsaved_changes(self) -> bool:
        return False

    def _selected_month_id(self) -> str | None:
        value = self.month_combo.currentData()
        return None if value is None else str(value)

    def _selected_month(self) -> ShiftMonth | None:
        identifier = self._selected_month_id()
        return next((month for month in self._months if month.shift_month_id == identifier), None)

    def _selected_target(self) -> ShiftMonthTarget | None:
        row = self.targets_table.currentRow()
        if row < 0:
            return None
        item = self.targets_table.item(row, 0)
        if item is None:
            return None
        identifier = item.data(Qt.ItemDataRole.UserRole)
        return next(
            (target for target in self._targets if target.shift_month_target_id == identifier),
            None,
        )

    def _month_changed(self, *_: object) -> None:
        month = self._selected_month()
        month_service = self._service.months
        self.targets_table.setRowCount(0)
        self._targets = ()
        if month is None or month_service is None:
            self.status_label.setText("対象月がありません。")
            self.warning_label.clear()
            self.request_grid.clear_month()
            self._update_enabled()
            return
        try:
            self._targets = month_service.list_targets(month.shift_month_id)
            self.status_label.setText(_MONTH_STATUSES.get(month.status, "未対応"))
            self._show_targets()
            self._show_warnings(month)
            self._show_requests(month)
        except Exception:
            logger.exception("対象月の詳細を読み込めませんでした。")
            self.status_label.setText("対象月の詳細を読み込めません。")
            self.warning_label.clear()
            self.request_grid.clear_month()
            QMessageBox.critical(
                self, "対象月を表示できません", "対象月の詳細を読み込めませんでした。"
            )
        self._update_enabled()

    def _show_targets(self) -> None:
        staff_by_id = {
            staff.staff_id: staff for staff in self._service.list_staff(include_inactive=True)
        }
        self.targets_table.setRowCount(len(self._targets))
        for row, target in enumerate(self._targets):
            staff = staff_by_id.get(target.staff_id)
            display_name = staff.display_name if staff is not None else target.staff_name_snapshot
            warning = (
                "担当者が無効、または見つかりません。"
                if staff is None or not staff.is_active
                else ""
            )
            values = (
                display_name,
                warning,
                target.notes,
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setData(Qt.ItemDataRole.UserRole, target.shift_month_target_id)
                self.targets_table.setItem(row, column, item)
                if warning:
                    item.setToolTip("共通担当者が無効、または見つかりません。")
        self._selection_changed()

    def _show_requests(self, month: ShiftMonth) -> None:
        month_service = self._service.months
        if month_service is None:
            self.request_grid.clear_month()
            return
        snapshot = month_service.get_snapshot(month.shift_month_id)
        staff_by_id = {
            staff.staff_id: staff for staff in self._service.list_staff(include_inactive=True)
        }
        shift_types = {item.shift_type_id: item for item in snapshot.shift_types}
        request_labels = {
            "fixed_leave": "固定",
            "unavailable": "勤務不可",
            "part_available": "勤務可能",
            "day_off": "休み",
            "shift_type_want": "希望",
            "shift_type_avoid": "回避",
        }
        cell_texts: dict[tuple[str, str], str] = {}
        for target in self._targets:
            for request in month_service.list_requests(target.shift_month_target_id):
                details = [request_labels[request.request_type]]
                shift_type = shift_types.get(request.shift_type_id or "")
                if shift_type is not None:
                    details.append(shift_type.abbreviation)
                elif request.request_type == "unavailable" and request.start_time is None:
                    details.append("終日")
                elif request.start_time is not None:
                    details.append(f"{request.start_time}〜{request.end_time}")
                    if request.ends_next_day:
                        details.append("翌日")
                if request.priority is not None:
                    details.append({"high": "高", "medium": "中", "low": "低"}[request.priority])
                key = (target.shift_month_target_id, request.request_date)
                cell_texts[key] = "\n".join(
                    filter(
                        None,
                        (
                            cell_texts.get(key),
                            " ".join(details),
                        ),
                    )
                )
        self.request_grid.set_month(
            self._targets,
            snapshot.calendar_days,
            {item.day_type_id: item.name for item in snapshot.day_types},
            {
                target.shift_month_target_id: (
                    staff_by_id[target.staff_id].display_name
                    if target.staff_id in staff_by_id
                    else target.staff_name_snapshot
                )
                for target in self._targets
            },
            {
                target_row.shift_month_target_id: (
                    snapshot_target.employment_start_date,
                    snapshot_target.employment_end_date,
                )
                for target_row in self._targets
                for snapshot_target in snapshot.targets
                if snapshot_target.shift_target_id == target_row.shift_target_id
            },
            cell_texts,
        )

    def _reload_request_staff(self) -> None:
        current_id = self.request_staff_combo.currentData()
        selected_id = current_id if isinstance(current_id, str) else None
        available = self._service.list_staff()
        available_ids = {item.staff_id for item in available}
        preferred_id = (
            selected_id
            if selected_id in available_ids
            else self._service.get_last_request_staff_id()
        )
        self.request_staff_combo.blockSignals(True)
        self.request_staff_combo.clear()
        for staff in available:
            self.request_staff_combo.addItem(staff.display_name, staff.staff_id)
        self.request_staff_combo.setCurrentIndex(self.request_staff_combo.findData(preferred_id))
        self.request_staff_combo.blockSignals(False)

    def _request_staff_changed(self, *_args: object) -> None:
        staff_id = self.request_staff_combo.currentData()
        if not isinstance(staff_id, str):
            return
        try:
            self._service.set_last_request_staff_id(staff_id)
        except ValueError as error:
            QMessageBox.warning(self, "入力者を選択できません", str(error))
            self._reload_request_staff()
        except Exception:
            logger.exception("希望の入力者の記憶に失敗しました。")
            QMessageBox.critical(self, "入力者を記憶できません", "設定を保存できませんでした。")
            self._reload_request_staff()

    def _show_warnings(self, month: ShiftMonth) -> None:
        month_service = self._service.months
        if month_service is None:
            self.warning_label.clear()
            return
        warnings: list[str] = []
        staff_by_id = {
            staff.staff_id: staff for staff in self._service.list_staff(include_inactive=True)
        }
        if any(
            target.staff_id not in staff_by_id or not staff_by_id[target.staff_id].is_active
            for target in self._targets
        ):
            warnings.append("無効化された担当者が月に含まれています。")
        year, month_number = (int(value) for value in month.target_month.split("-"))
        previous = date(year, month_number, 1) - timedelta(days=1)
        prior_month = f"{previous.year:04d}-{previous.month:02d}"
        if not any(
            item.target_month == prior_month and item.status == "confirmed"
            for item in month_service.list_months()
        ):
            warnings.append("前月の確定版がありません。")
        if any(
            slot.status == "unconfirmed"
            for slot in self._service.support_slots.list_month(month.target_month)
        ):
            warnings.append("未確定の受入応援枠を含みます。")
        self.warning_label.setText("　".join(f"⚠ {warning}" for warning in warnings))

    def _update_enabled(self) -> None:
        month = self._selected_month()
        editable = month is not None and month.status in {"preparing", "drafting"}
        available = self._service.months is not None
        self.create_button.setEnabled(available)
        self.delete_button.setEnabled(editable)
        self.add_target_button.setEnabled(editable)
        self.refresh_button.setEnabled(editable)
        self.remove_target_button.setEnabled(editable and self._selected_target() is not None)
        self.edit_notes_button.setEnabled(editable and self._selected_target() is not None)
        self.month_combo.setEnabled(available and bool(self._months))

    def _selection_changed(self) -> None:
        month = self._selected_month()
        self.remove_target_button.setEnabled(
            self._service.months is not None
            and month is not None
            and month.status in {"preparing", "drafting"}
            and self._selected_target() is not None
        )
        self.edit_notes_button.setEnabled(
            self._service.months is not None
            and month is not None
            and month.status in {"preparing", "drafting"}
            and self._selected_target() is not None
        )

    def _edit_notes(self) -> None:
        month_service = self._service.months
        month = self._selected_month()
        target = self._selected_target()
        if month_service is None or month is None or target is None:
            return
        dialog = MonthTargetNotesDialog(target, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            month_service.save_target_notes(
                month.shift_month_id, target.shift_month_target_id, dialog.value()
            )
            self.reload()
        except ValueError as error:
            QMessageBox.warning(self, "備考を保存できません", str(error))
        except Exception:
            logger.exception("月の備考保存に失敗しました。")
            QMessageBox.critical(self, "備考を保存できません", "予期しないエラーが発生しました。")

    def _edit_requests_for_cell(self, row: int, column: int) -> None:
        month_service = self._service.months
        month = self._selected_month()
        staff_id = self.request_staff_combo.currentData()
        target_id = self.request_grid.target_id_at(row)
        request_date = self.request_grid.date_at(column)
        if (
            month_service is None
            or month is None
            or target_id is None
            or request_date is None
            or month.status not in {"preparing", "drafting"}
        ):
            return
        if not isinstance(staff_id, str):
            QMessageBox.warning(self, "希望を編集できません", "入力者を選択してください。")
            return
        target = next(
            (item for item in self._targets if item.shift_month_target_id == target_id), None
        )
        if target is None:
            return
        try:
            snapshot = month_service.get_snapshot(month.shift_month_id)
            actor_id = staff_id

            def save_request(draft: RequestDraft, request_id: str | None) -> str:
                return month_service.save_request(
                    month.shift_month_id,
                    target_id,
                    request_date=draft.request_date,
                    request_type=draft.request_type,
                    shift_type_id=draft.shift_type_id,
                    start_time=draft.start_time,
                    end_time=draft.end_time,
                    ends_next_day=draft.ends_next_day,
                    priority=draft.priority,
                    entered_by_staff_id=actor_id,
                    request_id=request_id,
                )

            def list_day_requests() -> tuple[ShiftRequest, ...]:
                return tuple(
                    request
                    for request in month_service.list_requests(target_id)
                    if request.request_date == request_date
                )

            dialog = RequestsForDayDialog(
                target,
                request_date,
                list_day_requests(),
                snapshot.shift_types,
                save_request,
                lambda request_id: month_service.delete_request(
                    month.shift_month_id, target_id, request_id
                ),
                list_day_requests,
                self,
            )
            dialog.exec()
            self.reload()
        except ValueError as error:
            QMessageBox.warning(self, "希望を表示できません", str(error))
        except Exception:
            logger.exception("希望の編集画面を開けませんでした。")
            QMessageBox.critical(self, "希望を表示できません", "希望を読み込めませんでした。")

    def _create_month(self) -> None:
        month_service = self._service.months
        if month_service is None:
            return
        dialog = _MonthCreationDialog(self._service, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        target_month = dialog.target_month()
        target_ids = dialog.selected_target_ids()
        try:
            preview = month_service.preview_creation(target_month, target_ids)
            details = [f"{len(preview.preparation.days)} 日分、{len(target_ids)} 人で作成します。"]
            if preview.preparation.unconfigured_shift_types:
                names = "、".join(
                    item.name for item in preview.preparation.unconfigured_shift_types
                )
                details.append(f"割当に使えない勤務種類: {names}")
            if preview.result.excluded_rules:
                details.append(
                    f"写しに含まれない制約ルール: {len(preview.result.excluded_rules)} 件"
                )
            answer = QMessageBox.question(
                self,
                "対象月の作成",
                "\n".join(details),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
            month_id = month_service.create_month(target_month, target_ids)
            self.reload()
            index = self.month_combo.findData(month_id)
            if index >= 0:
                self.month_combo.setCurrentIndex(index)
        except MonthPreparationError as error:
            self._show_preparation_error(error)
        except ValueError as error:
            QMessageBox.warning(self, "対象月を作成できません", str(error))
        except Exception:
            logger.exception("対象月の作成に失敗しました。")
            QMessageBox.critical(self, "対象月を作成できません", "予期しないエラーが発生しました。")

    def _show_preparation_error(self, error: MonthPreparationError) -> None:
        if error.tab in _MASTER_TABS:
            main_window = self.window()
            tab_pages = getattr(main_window, "tab_pages", {})
            target_page = tab_pages.get(error.tab)
            if target_page is not None:
                tabs = getattr(main_window, "tabs", None)
                if tabs is not None:
                    tabs.setCurrentWidget(target_page)
            message = f"{error}\n「{error.tab}」タブを開きました。"
        else:
            message = str(error)
        QMessageBox.warning(self, "対象月を作成できません", message)

    def _delete_month(self) -> None:
        month_service = self._service.months
        month = self._selected_month()
        if month_service is None or month is None:
            return
        try:
            preview = month_service.deletion_preview(month.shift_month_id)
            message = (
                f"{month.target_month} を削除します。\n"
                f"対象者 {preview.target_count} 人、希望 {preview.request_count} 件、"
                f"割当 {preview.assignment_count} 件も削除されます。"
            )
            if (
                QMessageBox.question(
                    self,
                    "対象月の削除",
                    message,
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                != QMessageBox.StandardButton.Yes
            ):
                return
            month_service.delete_month(month.shift_month_id)
            self.reload()
        except ValueError as error:
            QMessageBox.warning(self, "対象月を削除できません", str(error))
        except Exception:
            logger.exception("対象月の削除に失敗しました。")
            QMessageBox.critical(self, "対象月を削除できません", "予期しないエラーが発生しました。")

    def _add_target(self) -> None:
        month_service = self._service.months
        month = self._selected_month()
        if month_service is None or month is None:
            return
        try:
            current_ids = {
                item.shift_target_id for item in month_service.list_targets(month.shift_month_id)
            }
            candidates = tuple(
                item
                for item in month_service.eligible_targets(month.target_month)
                if item.shift_target_id not in current_ids
            )
            if not candidates:
                QMessageBox.information(
                    self, "対象者を追加できません", "追加できる対象者がいません。"
                )
                return
            dialog = _MonthTargetDialog(candidates, self)
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return
            target_id = dialog.selected_target_id()
            if target_id is None:
                return
            month_service.add_target(month.shift_month_id, target_id)
            self.reload()
        except ValueError as error:
            QMessageBox.warning(self, "対象者を追加できません", str(error))
        except Exception:
            logger.exception("月の対象者追加に失敗しました。")
            QMessageBox.critical(self, "対象者を追加できません", "予期しないエラーが発生しました。")

    def _remove_target(self) -> None:
        month_service = self._service.months
        month = self._selected_month()
        target = self._selected_target()
        if month_service is None or month is None or target is None:
            return
        try:
            preview = month_service.removal_preview(
                month.shift_month_id, target.shift_month_target_id
            )
            message = (
                f"{target.staff_name_snapshot} を月から除外します。\n"
                f"希望 {preview.request_count} 件、"
                f"割当 {preview.assignment_count} 件も削除されます。"
            )
            if (
                QMessageBox.question(
                    self,
                    "対象者の除外",
                    message,
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                != QMessageBox.StandardButton.Yes
            ):
                return
            month_service.remove_target(month.shift_month_id, target.shift_month_target_id)
            self.reload()
        except ValueError as error:
            QMessageBox.warning(self, "対象者を除外できません", str(error))
        except Exception:
            logger.exception("月の対象者除外に失敗しました。")
            QMessageBox.critical(self, "対象者を除外できません", "予期しないエラーが発生しました。")

    def _refresh_month(self) -> None:
        month_service = self._service.months
        month = self._selected_month()
        if month_service is None or month is None:
            return
        try:
            preview = month_service.preview_refresh(month.shift_month_id)
            details: list[str] = []
            if preview.changed_sections:
                details.append(f"変更: {'、'.join(preview.changed_sections)}")
            else:
                details.append("写しに変更はありません。")
            if preview.excluded_rules:
                details.append(f"写しに含まれない制約ルール: {len(preview.excluded_rules)} 件")
            if preview.affected_cells:
                details.append(f"解除する希望・割当のあるセル: {len(preview.affected_cells)} 件")
                details.extend(
                    f"・{cell.date}: {'、'.join(cell.reasons)}"
                    for cell in preview.affected_cells[:10]
                )
                if len(preview.affected_cells) > 10:
                    details.append(f"ほか {len(preview.affected_cells) - 10} 件")
            message = "\n".join(details)
            if preview.affected_cells:
                message += "\n影響セルを解除して取り直します。続行しますか？"
            else:
                message += "\nこの内容で取り直しますか？"
            if (
                QMessageBox.question(
                    self,
                    "月の設定を取り直す",
                    message,
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                != QMessageBox.StandardButton.Yes
            ):
                return
            month_service.refresh_month(preview, clear_affected=bool(preview.affected_cells))
            self.reload()
        except MonthPreparationError as error:
            self._show_preparation_error(error)
        except ValueError as error:
            QMessageBox.warning(self, "設定を取り直せません", str(error))
        except Exception:
            logger.exception("月の設定取り直しに失敗しました。")
            QMessageBox.critical(self, "設定を取り直せません", "予期しないエラーが発生しました。")


class _MonthCreationDialog(QDialog):
    def __init__(self, service: ShiftService, parent: QWidget) -> None:
        super().__init__(parent)
        self._service = service
        self.setWindowTitle("対象月の作成")
        self.resize(520, 520)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.month_edit = QDateEdit(self)
        self.month_edit.setCalendarPopup(True)
        self.month_edit.setDisplayFormat("yyyy-MM")
        self.month_edit.setDate(QDate.currentDate().addMonths(1))
        form.addRow("対象月", self.month_edit)
        layout.addLayout(form)
        layout.addWidget(QLabel("対象者を選択してください。", self))
        self.target_table = QTableWidget(0, 3, self)
        self.target_table.setHorizontalHeaderLabels(("対象者", "雇用区分", "在籍期間"))
        self.target_table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.target_table)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            parent=self,
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.month_edit.dateChanged.connect(self._reload_candidates)
        self._reload_candidates()

    def target_month(self) -> str:
        return self.month_edit.date().toString("yyyy-MM")

    def selected_target_ids(self) -> tuple[str, ...]:
        selected: list[str] = []
        for row in range(self.target_table.rowCount()):
            item = self.target_table.item(row, 0)
            if item is not None and item.checkState() == Qt.CheckState.Checked:
                target_id = item.data(Qt.ItemDataRole.UserRole)
                if target_id is not None:
                    selected.append(str(target_id))
        return tuple(selected)

    def _reload_candidates(self) -> None:
        month_service = self._service.months
        self.target_table.setRowCount(0)
        if month_service is None:
            return
        try:
            candidates = month_service.eligible_targets(self.target_month())
        except ValueError as error:
            QMessageBox.warning(self, "対象者候補を表示できません", str(error))
            return
        categories = {
            item.employment_category_id: item for item in self._service.list_employment_categories()
        }
        self.target_table.setRowCount(len(candidates))
        for row, target in enumerate(candidates):
            category = categories.get(target.employment_category_id)
            values = (
                target.current_staff_name or target.staff_name_snapshot,
                category.name if category is not None else "不明",
                f"{target.employment_start_date or '開始日未設定'}〜"
                f"{target.employment_end_date or '終了日未設定'}",
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setData(Qt.ItemDataRole.UserRole, target.shift_target_id)
                self.target_table.setItem(row, column, item)
            name_item = self.target_table.item(row, 0)
            if name_item is None:
                raise RuntimeError("対象者候補のセルがありません。")
            name_item.setFlags(name_item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            name_item.setCheckState(Qt.CheckState.Checked)


class _MonthTargetDialog(QDialog):
    def __init__(self, candidates: tuple[ShiftTarget, ...], parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle("対象者の追加")
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.target_combo = QComboBox(self)
        for target in candidates:
            name = target.current_staff_name or target.staff_name_snapshot
            self.target_combo.addItem(name, target.shift_target_id)
        form.addRow("対象者", self.target_combo)
        layout.addLayout(form)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            parent=self,
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def selected_target_id(self) -> str | None:
        value = self.target_combo.currentData()
        return None if value is None else str(value)
