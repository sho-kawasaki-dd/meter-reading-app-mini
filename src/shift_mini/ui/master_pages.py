from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from dataclasses import replace

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from shift_mini.core.master_contracts import (
    Attribute,
    EmploymentCategory,
    MonthlyConditions,
    ShiftSettings,
    ShiftType,
    ShiftTypeBreak,
)
from shift_mini.core.service import ShiftService
from shift_mini.ui import ScrollableDialog, scrollable_layout

logger = logging.getLogger(__name__)

_CATEGORY_TYPES = (("regular", "正社員型"), ("part", "パート型"))
_ATTRIBUTE_TYPES = (
    ("position", "役職"),
    ("qualification", "資格"),
    ("label", "区分ラベル"),
)
_WEEKDAYS = ("月曜日", "火曜日", "水曜日", "木曜日", "金曜日", "土曜日", "日曜日")
_SHIFT_TYPE_CATEGORIES = (
    ("work", "勤務"),
    ("after_night", "明け"),
    ("day_off", "休日"),
    ("leave", "休暇"),
)


class ShiftTypesPage(QWidget):
    def __init__(
        self,
        service: ShiftService,
        parent: QWidget | None = None,
        *,
        open_constraint_rules: Callable[[str | None], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self._service = service
        self._constraint_rules_opener = open_constraint_rules
        layout = QVBoxLayout(self)
        self.table = QTableWidget(0, 7, self)
        self.table.setHorizontalHeaderLabels(
            ("名称", "略号", "分類", "拘束時間", "換算値", "既定の休日", "状態")
        )
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.table)

        buttons = QHBoxLayout()
        self.add_button = QPushButton("勤務種類を追加", self)
        self.edit_button = QPushButton("編集", self)
        self.toggle_button = QPushButton("有効/無効を切替", self)
        for button in (self.add_button, self.edit_button, self.toggle_button):
            buttons.addWidget(button)
        layout.addLayout(buttons)
        self.edit_button.setEnabled(False)
        self.toggle_button.setEnabled(False)
        self.table.itemSelectionChanged.connect(self._selection_changed)
        self.add_button.clicked.connect(self._add)
        self.edit_button.clicked.connect(self._edit)
        self.toggle_button.clicked.connect(self._toggle)

        layout.addWidget(
            QLabel(
                "勤務種類の設定が完了するまで「要設定」と表示します。"
                "必要人員は 30 分区間全体を覆う場合に算入します。"
            )
        )
        self.qualification_rules_button = QPushButton("資格要件を編集", self)
        self.qualification_rules_button.setEnabled(open_constraint_rules is not None)
        if open_constraint_rules is not None:
            self.qualification_rules_button.clicked.connect(self._open_qualification_rules)
        layout.addWidget(self.qualification_rules_button)
        self.intervals = QTableWidget(2, 48, self)
        self.intervals.setVerticalHeaderLabels(("開始日", "翌日"))
        self.intervals.setHorizontalHeaderLabels(
            tuple(f"{hour:02}:{minute:02}" for hour in range(24) for minute in (0, 30))
        )
        self.intervals.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.intervals.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self.intervals.horizontalHeader().setDefaultSectionSize(54)
        self.intervals.horizontalHeader().setMinimumSectionSize(40)
        layout.addWidget(self.intervals)
        self.reload()

    def reload(self) -> None:
        selected = self._selected_shift_type()
        selected_id = selected.shift_type_id if selected else None
        shift_types = self._service.list_shift_types()
        self.table.setRowCount(len(shift_types))
        for row, item in enumerate(shift_types):
            if item.start_time is not None and item.end_time is not None:
                duration = f"{item.start_time}〜{item.end_time}"
                if item.ends_next_day:
                    duration += " (翌日)"
            else:
                duration = "時刻未設定" if item.has_working_hours else "なし"
            values = (
                item.name,
                item.abbreviation,
                dict(_SHIFT_TYPE_CATEGORIES)[item.category],
                duration,
                item.conversion_value,
                "はい" if item.is_default_holiday else "",
                "有効" if item.is_active else "無効",
            )
            for column, value in enumerate(values):
                cell = QTableWidgetItem(value)
                cell.setData(Qt.ItemDataRole.UserRole, item.shift_type_id)
                self.table.setItem(row, column, cell)
            first_cell = self.table.item(row, 0)
            if first_cell is not None and not self._service.is_shift_type_configured(item):
                first_cell.setText(f"{item.name} (要設定)")
        if selected_id is not None:
            for row, item in enumerate(shift_types):
                if item.shift_type_id == selected_id:
                    self.table.selectRow(row)
                    break
        self._selection_changed()

    def has_unsaved_changes(self) -> bool:
        return False

    def _selected_shift_type(self) -> ShiftType | None:
        row = self.table.currentRow()
        if row < 0:
            return None
        cell = self.table.item(row, 0)
        if cell is None:
            return None
        identifier = cell.data(Qt.ItemDataRole.UserRole)
        return next(
            (item for item in self._service.list_shift_types() if item.shift_type_id == identifier),
            None,
        )

    def _selection_changed(self) -> None:
        shift_type = self._selected_shift_type()
        self.edit_button.setEnabled(shift_type is not None)
        self.toggle_button.setEnabled(shift_type is not None)
        self.qualification_rules_button.setEnabled(
            self._constraint_rules_opener is not None
            and (shift_type is None or shift_type.is_active)
        )
        if shift_type is None:
            for row in range(2):
                for column in range(48):
                    self.intervals.setItem(row, column, QTableWidgetItem(""))
            return
        coverage = self._service.shift_type_staffing_intervals(shift_type)
        for row, day in enumerate(coverage):
            for column, included in enumerate(day):
                item = QTableWidgetItem("算入" if included else "—")
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.intervals.setItem(row, column, item)

    def _open_qualification_rules(self) -> None:
        if self._constraint_rules_opener is None:
            return
        selected = self._selected_shift_type()
        self._constraint_rules_opener(None if selected is None else selected.shift_type_id)

    def _add(self) -> None:
        shift_type = ShiftType(
            shift_type_id=str(uuid.uuid4()),
            name="",
            abbreviation="",
            category="work",
            has_working_hours=True,
            start_time=None,
            end_time=None,
            ends_next_day=False,
            credited_hours_start=None,
            credited_hours_next_day="0",
            conversion_value="1",
            counts_consecutive_days=False,
            counts_as_legal_holiday=False,
            counts_as_day_off=False,
            counts_as_public_work=False,
            is_default_holiday=False,
            fixed_preference=False,
            counts_for_staffing=False,
            show_in_daily_report=False,
            display_color="#FFFFFF",
            display_order=len(self._service.list_shift_types()),
            is_active=True,
            auto_assignable=True,
        )
        self._show_dialog(shift_type, is_new=True)

    def _edit(self) -> None:
        shift_type = self._selected_shift_type()
        if shift_type is not None:
            self._show_dialog(shift_type, is_new=False)

    def _show_dialog(self, shift_type: ShiftType, *, is_new: bool) -> None:
        dialog = _ShiftTypeDialog(self._service, shift_type, is_new=is_new, parent=self)
        if dialog.exec():
            self.reload()

    def _toggle(self) -> None:
        selected = self._selected_shift_type()
        if selected is None:
            return
        updated = replace(selected, is_active=not selected.is_active)
        try:
            self._service.save_shift_type(updated)
            self.reload()
        except ValueError as error:
            QMessageBox.warning(self, "勤務種類を保存できません", str(error))
        except Exception:
            logger.exception("勤務種類の状態変更に失敗しました。")
            QMessageBox.critical(
                self, "勤務種類を保存できません", "予期しないエラーが発生しました。"
            )


class _ShiftTypeDialog(ScrollableDialog):
    def __init__(
        self,
        service: ShiftService,
        shift_type: ShiftType,
        *,
        is_new: bool,
        parent: QWidget,
    ) -> None:
        super().__init__(parent)
        self._service = service
        self._is_new = is_new
        self._shift_type = shift_type
        self._breaks = list(shift_type.breaks)
        self.setWindowTitle("勤務種類")
        self.resize(620, 760)
        layout = scrollable_layout(self)
        form = QFormLayout()
        self.name = QLineEdit(shift_type.name, self)
        self.abbreviation = QLineEdit(shift_type.abbreviation, self)
        self.category = QComboBox(self)
        for key, label in _SHIFT_TYPE_CATEGORIES:
            self.category.addItem(label, key)
        self.category.setCurrentIndex(self.category.findData(shift_type.category))
        self.has_working_hours = QCheckBox("拘束時間を持つ", self)
        self.has_working_hours.setChecked(shift_type.has_working_hours)
        self.start_time = QLineEdit(shift_type.start_time or "", self)
        self.end_time = QLineEdit(shift_type.end_time or "", self)
        self.ends_next_day = QCheckBox("終了は翌日", self)
        self.ends_next_day.setChecked(shift_type.ends_next_day)
        self.credited_start = QLineEdit(shift_type.credited_hours_start or "", self)
        self.credited_next_day = QLineEdit(shift_type.credited_hours_next_day, self)
        self.conversion_value = QLineEdit(shift_type.conversion_value, self)
        self.paid_leave_half_units = QComboBox(self)
        for value, label in ((0, "対象外"), (1, "0.5 日"), (2, "1 日")):
            self.paid_leave_half_units.addItem(label, value)
        self.paid_leave_half_units.setCurrentIndex(
            self.paid_leave_half_units.findData(shift_type.paid_leave_half_units)
        )
        self.counts_consecutive_days = QCheckBox("連勤に数える", self)
        self.counts_as_legal_holiday = QCheckBox("法定休日として数える", self)
        self.counts_as_day_off = QCheckBox("公休数に数える", self)
        self.counts_as_public_work = QCheckBox("公出として扱う", self)
        self.is_default_holiday = QCheckBox("既定の休日種別", self)
        self.fixed_preference = QCheckBox("固定希望に指定できる", self)
        self.counts_for_staffing = QCheckBox("必要人員に数える", self)
        self.show_in_daily_report = QCheckBox("日報に表示する", self)
        self.auto_assignable = QCheckBox("自動生成で割り当てる", self)
        self.auto_assignable.setChecked(shift_type.auto_assignable)
        self.display_color = QLineEdit(shift_type.display_color, self)
        self.display_order = QSpinBox(self)
        self.display_order.setRange(0, 9999)
        self.display_order.setValue(shift_type.display_order)
        self.is_active = QCheckBox("有効", self)
        self.is_active.setChecked(shift_type.is_active)
        for control, value in (
            (self.counts_consecutive_days, shift_type.counts_consecutive_days),
            (self.counts_as_legal_holiday, shift_type.counts_as_legal_holiday),
            (self.counts_as_day_off, shift_type.counts_as_day_off),
            (self.counts_as_public_work, shift_type.counts_as_public_work),
            (self.is_default_holiday, shift_type.is_default_holiday),
            (self.fixed_preference, shift_type.fixed_preference),
            (self.counts_for_staffing, shift_type.counts_for_staffing),
            (self.show_in_daily_report, shift_type.show_in_daily_report),
            (self.auto_assignable, shift_type.auto_assignable),
        ):
            control.setChecked(value)
        for label, control in (
            ("名称", self.name),
            ("略号 (1〜2 文字)", self.abbreviation),
            ("分類", self.category),
            ("", self.has_working_hours),
            ("開始時刻 (HH:MM)", self.start_time),
            ("終了時刻 (HH:MM)", self.end_time),
            ("", self.ends_next_day),
            ("開始日分の計上時間", self.credited_start),
            ("翌日分の計上時間", self.credited_next_day),
            ("勤務日数換算値", self.conversion_value),
            ("有休取得日数", self.paid_leave_half_units),
            ("", self.counts_consecutive_days),
            ("", self.counts_as_legal_holiday),
            ("", self.counts_as_day_off),
            ("", self.counts_as_public_work),
            ("", self.is_default_holiday),
            ("", self.fixed_preference),
            ("", self.counts_for_staffing),
            ("", self.show_in_daily_report),
            ("", self.auto_assignable),
            ("表示色 (#RRGGBB)", self.display_color),
            ("表示順", self.display_order),
            ("", self.is_active),
        ):
            form.addRow(label, control)
        layout.addLayout(form)
        layout.addWidget(QLabel("資格要件は制約ルールとして一元管理します。", self))
        self.has_working_hours.toggled.connect(self._update_time_controls)
        self._update_time_controls()

        layout.addWidget(QLabel("休憩・仮眠", self))
        self.break_table = QTableWidget(0, 5, self)
        self.break_table.setHorizontalHeaderLabels(("種別", "時間帯", "必要人員", "順序", "ID"))
        self.break_table.setColumnHidden(4, True)
        self.break_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.break_table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.break_table)
        break_buttons = QHBoxLayout()
        self.add_break_button = QPushButton("追加", self)
        self.edit_break_button = QPushButton("編集", self)
        self.remove_break_button = QPushButton("削除", self)
        for button in (self.add_break_button, self.edit_break_button, self.remove_break_button):
            break_buttons.addWidget(button)
        layout.addLayout(break_buttons)
        self.add_break_button.clicked.connect(self._add_break)
        self.edit_break_button.clicked.connect(self._edit_break)
        self.remove_break_button.clicked.connect(self._remove_break)
        self.break_table.itemSelectionChanged.connect(self._update_break_buttons)
        self._reload_breaks()

        save = QPushButton("保存", self)
        layout.addWidget(save)
        save.clicked.connect(self._save)

    def _save(self) -> None:
        try:
            self._service.save_shift_type(self.shift_type(), is_new=self._is_new)
            self.accept()
        except ValueError as error:
            QMessageBox.warning(self, "勤務種類を保存できません", str(error))
        except Exception:
            logger.exception("勤務種類の保存に失敗しました。")
            QMessageBox.critical(
                self, "勤務種類を保存できません", "予期しないエラーが発生しました。"
            )

    def shift_type(self) -> ShiftType:
        has_hours = self.has_working_hours.isChecked()
        return ShiftType(
            shift_type_id=self._shift_type.shift_type_id,
            name=self.name.text(),
            abbreviation=self.abbreviation.text(),
            category=str(self.category.currentData()),
            has_working_hours=has_hours,
            start_time=(self.start_time.text() or None) if has_hours else None,
            end_time=(self.end_time.text() or None) if has_hours else None,
            ends_next_day=self.ends_next_day.isChecked() if has_hours else False,
            credited_hours_start=self.credited_start.text() or None,
            credited_hours_next_day=self.credited_next_day.text() if has_hours else "0",
            conversion_value=self.conversion_value.text(),
            counts_consecutive_days=self.counts_consecutive_days.isChecked(),
            counts_as_legal_holiday=self.counts_as_legal_holiday.isChecked(),
            counts_as_day_off=self.counts_as_day_off.isChecked(),
            counts_as_public_work=self.counts_as_public_work.isChecked(),
            is_default_holiday=self.is_default_holiday.isChecked(),
            fixed_preference=self.fixed_preference.isChecked(),
            counts_for_staffing=self.counts_for_staffing.isChecked(),
            show_in_daily_report=self.show_in_daily_report.isChecked(),
            display_color=self.display_color.text(),
            display_order=self.display_order.value(),
            is_active=self.is_active.isChecked(),
            breaks=tuple(self._breaks),
            auto_assignable=self.auto_assignable.isChecked(),
            paid_leave_half_units=int(self.paid_leave_half_units.currentData()),
        )

    def _update_time_controls(self) -> None:
        has_hours = self.has_working_hours.isChecked()
        for widget in (
            self.start_time,
            self.end_time,
            self.ends_next_day,
            self.credited_next_day,
        ):
            widget.setEnabled(has_hours)

    def _reload_breaks(self) -> None:
        self.break_table.setRowCount(len(self._breaks))
        for row, item in enumerate(self._breaks):
            values = (
                "休憩" if item.break_type == "break" else "仮眠",
                f"{'翌日 ' if item.start_next_day else ''}{item.start_time}〜"
                f"{'翌日 ' if item.end_next_day else ''}{item.end_time}",
                "はい" if item.counts_for_staffing else "いいえ",
                str(item.display_order),
                item.shift_type_break_id or "",
            )
            for column, value in enumerate(values):
                self.break_table.setItem(row, column, QTableWidgetItem(value))
        self._update_break_buttons()

    def _selected_break(self) -> ShiftTypeBreak | None:
        row = self.break_table.currentRow()
        return self._breaks[row] if 0 <= row < len(self._breaks) else None

    def _update_break_buttons(self) -> None:
        selected = self._selected_break() is not None
        self.edit_break_button.setEnabled(selected)
        self.remove_break_button.setEnabled(selected)

    def _add_break(self) -> None:
        self._show_break_dialog(None)

    def _edit_break(self) -> None:
        self._show_break_dialog(self._selected_break())

    def _show_break_dialog(self, selected: ShiftTypeBreak | None) -> None:
        dialog = _ShiftTypeBreakDialog(selected, len(self._breaks), self)
        if not dialog.exec():
            return
        value = dialog.shift_type_break()
        if selected is None:
            self._breaks.append(value)
        else:
            self._breaks[self._breaks.index(selected)] = value
        self._reload_breaks()

    def _remove_break(self) -> None:
        selected = self._selected_break()
        if selected is not None:
            self._breaks.remove(selected)
            self._reload_breaks()


class _ShiftTypeBreakDialog(ScrollableDialog):
    def __init__(self, item: ShiftTypeBreak | None, display_order: int, parent: QWidget) -> None:
        super().__init__(parent)
        self._item = item
        self.setWindowTitle("休憩・仮眠")
        layout = scrollable_layout(self)
        form = QFormLayout()
        self.break_type = QComboBox(self)
        self.break_type.addItem("休憩", "break")
        self.break_type.addItem("仮眠", "nap")
        self.start_time = QLineEdit(item.start_time if item else "", self)
        self.start_next_day = QCheckBox("開始は翌日", self)
        self.start_next_day.setChecked(item.start_next_day if item else False)
        self.end_time = QLineEdit(item.end_time if item else "", self)
        self.end_next_day = QCheckBox("終了は翌日", self)
        self.end_next_day.setChecked(item.end_next_day if item else False)
        self.counts_for_staffing = QCheckBox("休憩・仮眠中も必要人員に数える", self)
        self.counts_for_staffing.setChecked(item.counts_for_staffing if item else False)
        self.display_order = QSpinBox(self)
        self.display_order.setRange(0, 9999)
        self.display_order.setValue(item.display_order if item else display_order)
        if item is not None:
            self.break_type.setCurrentIndex(self.break_type.findData(item.break_type))
        for label, control in (
            ("種別", self.break_type),
            ("開始時刻 (HH:MM)", self.start_time),
            ("", self.start_next_day),
            ("終了時刻 (HH:MM)", self.end_time),
            ("", self.end_next_day),
            ("", self.counts_for_staffing),
            ("表示順", self.display_order),
        ):
            form.addRow(label, control)
        layout.addLayout(form)
        save = QPushButton("保存", self)
        layout.addWidget(save)
        save.clicked.connect(self.accept)

    def shift_type_break(self) -> ShiftTypeBreak:
        return ShiftTypeBreak(
            shift_type_break_id=(self._item.shift_type_break_id if self._item else None),
            break_type=str(self.break_type.currentData()),
            start_time=self.start_time.text(),
            start_next_day=self.start_next_day.isChecked(),
            end_time=self.end_time.text(),
            end_next_day=self.end_next_day.isChecked(),
            counts_for_staffing=self.counts_for_staffing.isChecked(),
            display_order=self.display_order.value(),
        )


class ShiftSettingsPage(QWidget):
    def __init__(self, service: ShiftService, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._service = service
        self._settings = service.get_settings()
        self._dirty = False
        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.fiscal_year_start_month = QSpinBox(self)
        self.fiscal_year_start_month.setRange(1, 12)
        self.week_start_day = QComboBox(self)
        for day in _WEEKDAYS:
            self.week_start_day.addItem(day)
        self.accounting_method = QComboBox(self)
        self.accounting_method.addItem("未選択", None)
        self.accounting_method.addItem("開始日に一括計上", "start_day")
        self.accounting_method.addItem("暦日ごとに按分", "split")
        self.legal_holiday_mode = QComboBox(self)
        self.legal_holiday_mode.addItem("週 1 日", "weekly_one")
        self.legal_holiday_mode.addItem("4 週 4 日", "four_in_four_weeks")
        self.four_week_start_date = QLineEdit(self)
        self.four_week_start_date.setPlaceholderText("YYYY-MM-DD")
        self.conversion_unit = QComboBox(self)
        self.conversion_unit.addItem("0.5 日", "0.5")
        self.conversion_unit.addItem("1 日", "1")
        self.preference_weight_high = QSpinBox(self)
        self.preference_weight_medium = QSpinBox(self)
        self.preference_weight_low = QSpinBox(self)
        for weight in (
            self.preference_weight_high,
            self.preference_weight_medium,
            self.preference_weight_low,
        ):
            weight.setRange(1, 2147483647)
        form.addRow("年度開始月", self.fiscal_year_start_month)
        form.addRow("週の起算曜日", self.week_start_day)
        form.addRow("日付またぎ勤務の計上方式", self.accounting_method)
        form.addRow("法定休日の判定", self.legal_holiday_mode)
        form.addRow("4 週 4 日の起算日", self.four_week_start_date)
        form.addRow("勤務日数換算値の最小単位", self.conversion_unit)
        form.addRow("希望の重み (高)", self.preference_weight_high)
        form.addRow("希望の重み (中)", self.preference_weight_medium)
        form.addRow("希望の重み (低)", self.preference_weight_low)
        layout.addLayout(form)
        self.accounting_method_notice = QLabel(self)
        layout.addWidget(self.accounting_method_notice)
        self.timezone_summary = QLabel(self)
        layout.addWidget(self.timezone_summary)
        self.save_button = QPushButton("設定を保存", self)
        layout.addWidget(self.save_button)
        layout.addStretch()

        self.fiscal_year_start_month.valueChanged.connect(self._mark_dirty)
        self.week_start_day.currentIndexChanged.connect(self._mark_dirty)
        self.accounting_method.currentIndexChanged.connect(self._mark_dirty)
        self.legal_holiday_mode.currentIndexChanged.connect(self._mark_dirty)
        self.four_week_start_date.textChanged.connect(self._mark_dirty)
        self.conversion_unit.currentIndexChanged.connect(self._mark_dirty)
        self.preference_weight_high.valueChanged.connect(self._mark_dirty)
        self.preference_weight_medium.valueChanged.connect(self._mark_dirty)
        self.preference_weight_low.valueChanged.connect(self._mark_dirty)
        self.save_button.clicked.connect(self._save)
        self.reload()

    def reload(self) -> None:
        self._settings = self._service.get_settings()
        self.timezone_summary.setText(f"業務タイムゾーン: {self._service.timezone()}")
        has_months = self._service.has_months()
        self.fiscal_year_start_month.setValue(self._settings.fiscal_year_start_month)
        self.week_start_day.setCurrentIndex(self._settings.week_start_day)
        self.accounting_method.setEnabled(not has_months)
        self.accounting_method_notice.setText(
            "対象月があるため、日付またぎ勤務の計上方式は変更できません。"
            if has_months
            else "計上方式は未選択にできます。最初の対象月を作成した後は変更できません。"
        )
        self.accounting_method.setCurrentIndex(
            self.accounting_method.findData(self._settings.accounting_method)
        )
        self.legal_holiday_mode.setCurrentIndex(
            self.legal_holiday_mode.findData(self._settings.legal_holiday_mode)
        )
        self.four_week_start_date.setText(self._settings.four_week_start_date or "")
        self.conversion_unit.setCurrentIndex(
            self.conversion_unit.findData(self._settings.conversion_unit)
        )
        self.preference_weight_high.setValue(self._settings.preference_weight_high)
        self.preference_weight_medium.setValue(self._settings.preference_weight_medium)
        self.preference_weight_low.setValue(self._settings.preference_weight_low)
        self._dirty = False

    def has_unsaved_changes(self) -> bool:
        return self._dirty

    def _mark_dirty(self, *_args: object) -> None:
        self._dirty = True

    def _save(self) -> None:
        try:
            settings = ShiftSettings(
                fiscal_year_start_month=self.fiscal_year_start_month.value(),
                week_start_day=self.week_start_day.currentIndex(),
                accounting_method=self.accounting_method.currentData(),
                legal_holiday_mode=str(self.legal_holiday_mode.currentData()),
                four_week_start_date=self.four_week_start_date.text().strip() or None,
                conversion_unit=str(self.conversion_unit.currentData()),
                solver_time_limit_seconds=self._settings.solver_time_limit_seconds,
                solver_worker_limit=self._settings.solver_worker_limit,
                preference_weight_high=self.preference_weight_high.value(),
                preference_weight_medium=self.preference_weight_medium.value(),
                preference_weight_low=self.preference_weight_low.value(),
            )
            self._service.save_settings(settings)
            self._settings = settings
            self._dirty = False
        except ValueError as error:
            QMessageBox.warning(self, "設定を保存できません", str(error))
        except Exception:
            logger.exception("シフト設定の保存に失敗しました。")
            QMessageBox.critical(self, "設定を保存できません", "予期しないエラーが発生しました。")


class EmploymentAndAttributesPage(QWidget):
    def __init__(self, service: ShiftService, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._service = service
        layout = QVBoxLayout(self)
        self.tabs = QTabWidget(self)
        self.category_table = QTableWidget(0, 4, self)
        self.category_table.setHorizontalHeaderLabels(("名称", "条件の型", "表示順", "状態"))
        self.category_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.category_table.horizontalHeader().setStretchLastSection(True)
        category_page = QWidget(self.tabs)
        category_layout = QVBoxLayout(category_page)
        category_layout.addWidget(self.category_table)
        category_buttons = QHBoxLayout()
        self.add_category_button = QPushButton("雇用区分を追加", category_page)
        self.edit_category_button = QPushButton("編集", category_page)
        self.edit_conditions_button = QPushButton("月間条件を編集", category_page)
        self.toggle_category_button = QPushButton("有効/無効を切替", category_page)
        for button in (
            self.add_category_button,
            self.edit_category_button,
            self.edit_conditions_button,
            self.toggle_category_button,
        ):
            category_buttons.addWidget(button)
        category_layout.addLayout(category_buttons)
        self.tabs.addTab(category_page, "雇用区分")
        self.add_category_button.clicked.connect(self._add_category)
        self.edit_category_button.clicked.connect(self._edit_category)
        self.edit_conditions_button.clicked.connect(self._edit_conditions)
        self.toggle_category_button.clicked.connect(self._toggle_category)
        self.category_table.itemSelectionChanged.connect(self._update_category_buttons)

        self.attribute_type = QComboBox(self)
        for key, label in _ATTRIBUTE_TYPES:
            self.attribute_type.addItem(label, key)
        attribute_page = QWidget(self.tabs)
        attribute_layout = QVBoxLayout(attribute_page)
        attribute_layout.addWidget(self.attribute_type)
        self.attribute_table = QTableWidget(0, 3, attribute_page)
        self.attribute_table.setHorizontalHeaderLabels(("名称", "表示順", "状態"))
        self.attribute_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.attribute_table.horizontalHeader().setStretchLastSection(True)
        attribute_layout.addWidget(self.attribute_table)
        attribute_buttons = QHBoxLayout()
        self.add_attribute_button = QPushButton("属性を追加", attribute_page)
        self.edit_attribute_button = QPushButton("編集", attribute_page)
        self.toggle_attribute_button = QPushButton("有効/無効を切替", attribute_page)
        for button in (
            self.add_attribute_button,
            self.edit_attribute_button,
            self.toggle_attribute_button,
        ):
            attribute_buttons.addWidget(button)
        attribute_layout.addLayout(attribute_buttons)
        self.tabs.addTab(attribute_page, "属性")
        self.attribute_type.currentIndexChanged.connect(self.reload_attributes)
        self.attribute_table.itemSelectionChanged.connect(self._update_attribute_buttons)
        self.add_attribute_button.clicked.connect(self._add_attribute)
        self.edit_attribute_button.clicked.connect(self._edit_attribute)
        self.toggle_attribute_button.clicked.connect(self._toggle_attribute)
        layout.addWidget(self.tabs)
        self.reload()

    def reload(self) -> None:
        self.reload_categories()
        self.reload_attributes()

    def reload_categories(self) -> None:
        categories = self._service.list_employment_categories()
        self.category_table.setRowCount(len(categories))
        for row, category in enumerate(categories):
            values = (
                category.name,
                dict(_CATEGORY_TYPES)[category.condition_type],
                str(category.display_order),
                "有効" if category.is_active else "無効",
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setData(Qt.ItemDataRole.UserRole, category.employment_category_id)
                self.category_table.setItem(row, column, item)
        self._update_category_buttons()

    def reload_attributes(self, *_args: object) -> None:
        attributes = self._service.list_attributes(str(self.attribute_type.currentData()))
        self.attribute_table.setRowCount(len(attributes))
        for row, attribute in enumerate(attributes):
            values = (
                attribute.name,
                str(attribute.display_order),
                "有効" if attribute.is_active else "無効",
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setData(Qt.ItemDataRole.UserRole, attribute.attribute_id)
                self.attribute_table.setItem(row, column, item)
        self._update_attribute_buttons()

    def has_unsaved_changes(self) -> bool:
        return False

    def _selected_category(self) -> EmploymentCategory | None:
        row = self.category_table.currentRow()
        if row < 0:
            return None
        item = self.category_table.item(row, 0)
        if item is None:
            return None
        identifier = item.data(Qt.ItemDataRole.UserRole)
        return next(
            (
                item
                for item in self._service.list_employment_categories()
                if item.employment_category_id == identifier
            ),
            None,
        )

    def _selected_attribute(self) -> Attribute | None:
        row = self.attribute_table.currentRow()
        if row < 0:
            return None
        item = self.attribute_table.item(row, 0)
        if item is None:
            return None
        identifier = item.data(Qt.ItemDataRole.UserRole)
        return next(
            (
                item
                for item in self._service.list_attributes(str(self.attribute_type.currentData()))
                if item.attribute_id == identifier
            ),
            None,
        )

    def _update_category_buttons(self) -> None:
        selected = self._selected_category()
        for button in (
            self.edit_category_button,
            self.edit_conditions_button,
            self.toggle_category_button,
        ):
            button.setEnabled(selected is not None)

    def _update_attribute_buttons(self) -> None:
        selected = self._selected_attribute()
        for button in (
            self.edit_attribute_button,
            self.toggle_attribute_button,
        ):
            button.setEnabled(selected is not None)

    def _add_category(self) -> None:
        self._show_category_dialog(None)

    def _edit_category(self) -> None:
        self._show_category_dialog(self._selected_category())

    def _show_category_dialog(self, category: EmploymentCategory | None) -> None:
        dialog = ScrollableDialog(self)
        dialog.setWindowTitle("雇用区分")
        layout = scrollable_layout(dialog)
        form = QFormLayout()
        name = QLineEdit(category.name if category else "", dialog)
        condition_type = QComboBox(dialog)
        for key, label in _CATEGORY_TYPES:
            condition_type.addItem(label, key)
        order = QSpinBox(dialog)
        order.setRange(0, 9999)
        active = QCheckBox("有効", dialog)
        active.setChecked(category.is_active if category else True)
        if category:
            condition_type.setCurrentIndex(condition_type.findData(category.condition_type))
            order.setValue(category.display_order)
            if self._service.employment_category_type_in_use(category.employment_category_id):
                condition_type.setEnabled(False)
        form.addRow("名称", name)
        form.addRow("条件の型", condition_type)
        form.addRow("表示順", order)
        form.addRow("状態", active)
        layout.addLayout(form)
        save = QPushButton("保存", dialog)
        layout.addWidget(save)

        def persist() -> None:
            try:
                self._service.save_employment_category(
                    category_id=category.employment_category_id if category else None,
                    name=name.text(),
                    condition_type=str(condition_type.currentData()),
                    display_order=order.value(),
                    is_active=active.isChecked(),
                )
                dialog.accept()
            except ValueError as error:
                QMessageBox.warning(dialog, "雇用区分を保存できません", str(error))
            except Exception:
                logger.exception("雇用区分の保存に失敗しました。")
                QMessageBox.critical(
                    dialog, "雇用区分を保存できません", "予期しないエラーが発生しました。"
                )

        save.clicked.connect(persist)
        if dialog.exec():
            self.reload_categories()

    def _toggle_category(self) -> None:
        category = self._selected_category()
        if category is None:
            return
        self._run(
            lambda: self._service.save_employment_category(
                category_id=category.employment_category_id,
                name=category.name,
                condition_type=category.condition_type,
                display_order=category.display_order,
                is_active=not category.is_active,
            ),
            self.reload_categories,
        )

    def _edit_conditions(self) -> None:
        category = self._selected_category()
        if category is None:
            return
        dialog = _MonthlyConditionsDialog(
            self._service,
            category,
            self,
        )
        if dialog.exec():
            self.reload_categories()

    def _add_attribute(self) -> None:
        self._show_attribute_dialog(None)

    def _edit_attribute(self) -> None:
        self._show_attribute_dialog(self._selected_attribute())

    def _show_attribute_dialog(self, attribute: Attribute | None) -> None:
        dialog = ScrollableDialog(self)
        dialog.setWindowTitle("属性")
        layout = scrollable_layout(dialog)
        form = QFormLayout()
        name = QLineEdit(attribute.name if attribute else "", dialog)
        order = QSpinBox(dialog)
        order.setRange(0, 9999)
        order.setValue(attribute.display_order if attribute else 0)
        active = QCheckBox("有効", dialog)
        active.setChecked(attribute.is_active if attribute else True)
        form.addRow("名称", name)
        form.addRow("表示順", order)
        form.addRow("状態", active)
        layout.addLayout(form)
        save = QPushButton("保存", dialog)
        layout.addWidget(save)

        def persist() -> None:
            try:
                self._service.save_attribute(
                    attribute_id=attribute.attribute_id if attribute else None,
                    attribute_type=str(self.attribute_type.currentData()),
                    name=name.text(),
                    display_order=order.value(),
                    is_active=active.isChecked(),
                )
                dialog.accept()
            except ValueError as error:
                QMessageBox.warning(dialog, "属性を保存できません", str(error))
            except Exception:
                logger.exception("属性の保存に失敗しました。")
                QMessageBox.critical(
                    dialog, "属性を保存できません", "予期しないエラーが発生しました。"
                )

        save.clicked.connect(persist)
        if dialog.exec():
            self.reload_attributes()

    def _toggle_attribute(self) -> None:
        attribute = self._selected_attribute()
        if attribute is None:
            return
        self._run(
            lambda: self._service.save_attribute(
                attribute_id=attribute.attribute_id,
                attribute_type=attribute.attribute_type,
                name=attribute.name,
                display_order=attribute.display_order,
                is_active=not attribute.is_active,
            ),
            self.reload_attributes,
        )

    def _run(self, operation: Callable[[], object], after: Callable[[], None]) -> None:
        try:
            operation()
            after()
        except ValueError as error:
            QMessageBox.warning(self, "保存できません", str(error))
        except Exception:
            logger.exception("シフトマスタの保存に失敗しました。")
            QMessageBox.critical(self, "保存できません", "予期しないエラーが発生しました。")


class _MonthlyConditionsDialog(ScrollableDialog):
    def __init__(
        self,
        service: ShiftService,
        category: EmploymentCategory,
        parent: QWidget,
    ) -> None:
        super().__init__(parent)
        self._service = service
        self._category = category
        self.setWindowTitle(f"{category.name}の月間条件")
        self.resize(520, 600)
        layout = scrollable_layout(self)
        self._form = QFormLayout()
        self.controls: dict[str, QWidget] = {}
        self._add_boolean("regular_hours_range_enabled", "就業時間の下限〜上限を使用")
        self._add_text("regular_hours_min", "就業時間の下限")
        self._add_text("regular_hours_max", "就業時間の上限")
        self._add_boolean("regular_hours_target_enabled", "就業時間の目標値と許容幅を使用")
        self._add_text("regular_hours_target", "就業時間の目標値")
        self._add_text("regular_hours_tolerance", "就業時間の許容幅")
        self._add_boolean("regular_days_range_enabled", "就業日数の下限〜上限を使用")
        self._add_text("regular_days_min", "就業日数の下限")
        self._add_text("regular_days_max", "就業日数の上限")
        self._add_boolean("fixed_days_off_enabled", "公休数の固定値を使用")
        self._add_text("fixed_days_off", "固定公休数")
        self._add_choice(
            "days_off_source",
            "公休数固定値",
            (("calendar", "年度カレンダーの月別値"), ("fixed", "固定値")),
        )
        self._add_choice(
            "hours_target_source",
            "就業時間目標",
            (("calendar", "年度カレンダーの月別値"), ("fixed", "固定値")),
        )
        self._add_choice(
            "condition_strength",
            "下限・上限条件の強制力",
            (("required", "必須"), ("preferred", "努力目標")),
        )
        self._add_boolean("public_work_auto_assignment", "公出の自動割当を許可")
        self._add_text("monthly_public_work_limit", "月間公出上限 (空欄で上限なし)")
        self._add_choice(
            "part_method",
            "パートの勤務方式",
            (("regular", "常設の勤務可能時間帯"), ("requested_days_only", "希望日のみ")),
        )
        self._add_text("part_monthly_hours_limit", "月間上限時間 (任意)")
        self._add_text("part_weekly_hours_limit", "週間上限時間 (任意)")
        layout.addLayout(self._form)
        layout.addWidget(QLabel("時間は 0 以上、分単位に割り切れる数値で入力してください。"))
        save = QPushButton("保存", self)
        layout.addWidget(save)
        self._values = service.get_monthly_conditions(category.employment_category_id)
        self._load_values(self._values)
        save.clicked.connect(self._save)

    def _add_boolean(self, key: str, label: str) -> None:
        control = QCheckBox(self)
        self.controls[key] = control
        self._form.addRow(label, control)

    def _add_text(self, key: str, label: str) -> None:
        control = QLineEdit(self)
        self.controls[key] = control
        self._form.addRow(label, control)

    def _add_choice(
        self,
        key: str,
        label: str,
        values: tuple[tuple[str, str], ...],
    ) -> None:
        control = QComboBox(self)
        for value, text in values:
            control.addItem(text, value)
        self.controls[key] = control
        self._form.addRow(label, control)

    def _load_values(self, values: MonthlyConditions) -> None:
        for key, control in self.controls.items():
            value = getattr(values, key)
            if isinstance(control, QCheckBox):
                control.setChecked(bool(value))
            elif isinstance(control, QComboBox):
                control.setCurrentIndex(control.findData(value))
            elif isinstance(control, QLineEdit):
                control.setText("" if value is None else str(value))
            visible = (
                values.condition_type == "regular"
                if key.startswith("regular_")
                or key
                in {
                    "fixed_days_off_enabled",
                    "fixed_days_off",
                    "days_off_source",
                    "hours_target_source",
                    "condition_strength",
                    "public_work_auto_assignment",
                    "monthly_public_work_limit",
                }
                else values.condition_type == "part"
            )
            control.setVisible(visible)
            label = self._form.labelForField(control)
            if label is not None:
                label.setVisible(visible)
        self._values = values

    def _save(self) -> None:
        try:
            values = self._read_values()
            self._service.save_monthly_conditions(
                self._category.employment_category_id,
                values,
            )
            self.accept()
        except ValueError as error:
            QMessageBox.warning(self, "月間条件を保存できません", str(error))
        except Exception:
            logger.exception("月間条件の保存に失敗しました。")
            QMessageBox.critical(
                self, "月間条件を保存できません", "予期しないエラーが発生しました。"
            )

    def _read_values(self) -> MonthlyConditions:
        def line_edit(key: str) -> QLineEdit:
            control = self.controls[key]
            if not isinstance(control, QLineEdit):
                raise TypeError(f"{key} の入力部品が不正です。")
            return control

        def combo_box(key: str) -> QComboBox:
            control = self.controls[key]
            if not isinstance(control, QComboBox):
                raise TypeError(f"{key} の選択部品が不正です。")
            return control

        def check_box(key: str) -> QCheckBox:
            control = self.controls[key]
            if not isinstance(control, QCheckBox):
                raise TypeError(f"{key} のチェック部品が不正です。")
            return control

        def text(key: str) -> str | None:
            value = line_edit(key).text().strip()
            return value or None

        def integer(key: str) -> int | None:
            value = text(key)
            if value is None:
                return None
            try:
                return int(value)
            except ValueError as error:
                raise ValueError(f"{key}は整数で入力してください。") from error

        if self._values.condition_type == "regular":
            hours_range = check_box("regular_hours_range_enabled").isChecked()
            hours_target = check_box("regular_hours_target_enabled").isChecked()
            days_range = check_box("regular_days_range_enabled").isChecked()
            days_off = check_box("fixed_days_off_enabled").isChecked()
            return MonthlyConditions(
                condition_type="regular",
                regular_hours_range_enabled=hours_range,
                regular_hours_min=text("regular_hours_min") if hours_range else None,
                regular_hours_max=text("regular_hours_max") if hours_range else None,
                regular_hours_target_enabled=hours_target,
                regular_hours_target=text("regular_hours_target") if hours_target else None,
                regular_hours_tolerance=text("regular_hours_tolerance") if hours_target else None,
                regular_days_range_enabled=days_range,
                regular_days_min=integer("regular_days_min") if days_range else None,
                regular_days_max=integer("regular_days_max") if days_range else None,
                fixed_days_off_enabled=days_off,
                fixed_days_off=integer("fixed_days_off") if days_off else None,
                days_off_source=str(combo_box("days_off_source").currentData()),
                hours_target_source=str(combo_box("hours_target_source").currentData()),
                condition_strength=str(combo_box("condition_strength").currentData()),
                public_work_auto_assignment=check_box("public_work_auto_assignment").isChecked(),
                monthly_public_work_limit=integer("monthly_public_work_limit"),
            )
        return MonthlyConditions(
            condition_type="part",
            days_off_source="calendar",
            hours_target_source="calendar",
            condition_strength="preferred",
            public_work_auto_assignment=False,
            part_method=str(combo_box("part_method").currentData()),
            part_monthly_hours_limit=text("part_monthly_hours_limit"),
            part_weekly_hours_limit=text("part_weekly_hours_limit"),
        )
