from __future__ import annotations

import logging
from datetime import date

from PySide6.QtCore import Qt
from PySide6.QtGui import QStandardItemModel
from PySide6.QtWidgets import (
    QComboBox,
    QFormLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from shift_mini.core.calendar_contracts import (
    CalendarMonthValue,
    CalendarWeekdayRule,
    StaffingAttributeRequirement,
    StaffingRequirement,
)
from shift_mini.core.service import ShiftService

logger = logging.getLogger(__name__)
_WEEKDAYS = ("月曜日", "火曜日", "水曜日", "木曜日", "金曜日", "土曜日", "日曜日")


class ShiftCalendarPage(QWidget):
    def __init__(self, service: ShiftService, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._service = service
        self._dirty = False
        layout = QVBoxLayout(self)
        self.tabs = QTabWidget(self)
        self.days_tab = QWidget(self.tabs)
        days_layout = QVBoxLayout(self.days_tab)
        top = QHBoxLayout()
        self.year_combo = QComboBox(self.days_tab)
        self.create_year_button = QPushButton("年度を作成", self.days_tab)
        self.create_year_button.clicked.connect(self._create_year)
        self.year_combo.currentIndexChanged.connect(self._year_changed)
        top.addWidget(QLabel("年度", self.days_tab))
        top.addWidget(self.year_combo)
        top.addWidget(self.create_year_button)
        days_layout.addLayout(top)
        self.warning_label = QLabel(self.days_tab)
        self.warning_label.setWordWrap(True)
        days_layout.addWidget(self.warning_label)

        self.days_table = QTableWidget(0, 4, self.days_tab)
        self.days_table.setHorizontalHeaderLabels(("日付", "日区分", "祝日", "日区分上書き"))
        self.days_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.days_table.horizontalHeader().setStretchLastSection(True)
        days_layout.addWidget(self.days_table)
        actions = QHBoxLayout()
        self.day_type_combo = QComboBox(self.days_tab)
        self.manage_day_type_combo = QComboBox(self.days_tab)
        self.add_day_type_button = QPushButton("日区分を追加", self.days_tab)
        self.edit_day_type_button = QPushButton("名称・順序を編集", self.days_tab)
        self.toggle_day_type_button = QPushButton("有効/無効を切替", self.days_tab)
        self.set_day_type_button = QPushButton("選択日の日区分を上書き", self.days_tab)
        self.reset_day_type_button = QPushButton("曜日規則に戻す", self.days_tab)
        self.set_holiday_button = QPushButton("祝日を設定・改名", self.days_tab)
        self.remove_holiday_button = QPushButton("祝日を解除", self.days_tab)
        for widget in (
            self.day_type_combo,
            self.manage_day_type_combo,
            self.add_day_type_button,
            self.edit_day_type_button,
            self.toggle_day_type_button,
            self.set_day_type_button,
            self.reset_day_type_button,
            self.set_holiday_button,
            self.remove_holiday_button,
        ):
            actions.addWidget(widget)
        days_layout.addLayout(actions)
        self.set_day_type_button.clicked.connect(self._set_day_type)
        self.add_day_type_button.clicked.connect(self._add_day_type)
        self.edit_day_type_button.clicked.connect(self._edit_day_type)
        self.toggle_day_type_button.clicked.connect(self._toggle_day_type)
        self.reset_day_type_button.clicked.connect(self._reset_day_type)
        self.set_holiday_button.clicked.connect(self._set_holiday)
        self.remove_holiday_button.clicked.connect(self._remove_holiday)

        rules_form = QFormLayout()
        self.rule_combos: dict[tuple[str, int], QComboBox] = {}
        for weekday, label in enumerate(_WEEKDAYS):
            combo = QComboBox(self.days_tab)
            self.rule_combos[("weekday", weekday)] = combo
            rules_form.addRow(f"{label}の規則", combo)
        holiday_combo = QComboBox(self.days_tab)
        self.rule_combos[("holiday", -1)] = holiday_combo
        rules_form.addRow("祝日の規則", holiday_combo)
        days_layout.addLayout(rules_form)
        self.save_rules_button = QPushButton("曜日・祝日規則を保存", self.days_tab)
        self.save_rules_button.clicked.connect(self._save_rules)
        days_layout.addWidget(self.save_rules_button)
        self.tabs.addTab(self.days_tab, "年度カレンダー・日区分")

        self.monthly_tab = QWidget(self.tabs)
        monthly_layout = QVBoxLayout(self.monthly_tab)
        self.monthly_table = QTableWidget(0, 4, self.monthly_tab)
        self.monthly_table.setHorizontalHeaderLabels(
            ("月", "正社員型の雇用区分", "所定公休数", "所定労働時間")
        )
        self.monthly_table.horizontalHeader().setStretchLastSection(True)
        self.monthly_table.itemChanged.connect(self._mark_dirty)
        monthly_layout.addWidget(self.monthly_table)
        self.save_monthly_button = QPushButton("月別値を保存", self.monthly_tab)
        self.save_monthly_button.clicked.connect(self._save_monthly_values)
        monthly_layout.addWidget(self.save_monthly_button)
        self.tabs.addTab(self.monthly_tab, "月別値")
        layout.addWidget(self.tabs)
        self.reload()

    def has_unsaved_changes(self) -> bool:
        return self._dirty

    def reload(self) -> None:
        if self._dirty:
            return
        selected_year = self.year_combo.currentData()
        selected_day = self._selected_calendar_day_id()
        self.year_combo.blockSignals(True)
        self.year_combo.clear()
        years = self._service.calendar.list_fiscal_years()
        for year in years:
            label = f"{year.identification_year}年度 ({year.start_date}〜{year.end_date})"
            self.year_combo.addItem(label, year.fiscal_year_id)
        index = self.year_combo.findData(selected_year)
        self.year_combo.setCurrentIndex(index if index >= 0 else (0 if years else -1))
        self.year_combo.blockSignals(False)
        self._reload_day_types()
        self._reload_year(selected_day)

    def _reload_day_types(self) -> None:
        day_types = self._service.calendar.list_day_types()
        selected = self.day_type_combo.currentData()
        selected_manage = self.manage_day_type_combo.currentData()
        self.day_type_combo.clear()
        for item in day_types:
            if item.is_active:
                self.day_type_combo.addItem(item.name, item.day_type_id)
        index = self.day_type_combo.findData(selected)
        if index >= 0:
            self.day_type_combo.setCurrentIndex(index)
        self.manage_day_type_combo.clear()
        for item in day_types:
            label = item.name if item.is_active else f"{item.name} (無効)"
            self.manage_day_type_combo.addItem(label, item.day_type_id)
        index = self.manage_day_type_combo.findData(selected_manage)
        self.manage_day_type_combo.setCurrentIndex(
            index if index >= 0 else (0 if day_types else -1)
        )
        for combo in self.rule_combos.values():
            current = combo.currentData()
            combo.clear()
            for item in day_types:
                _add_reference_option(combo, item.name, item.day_type_id, item.is_active)
            index = combo.findData(current)
            if index >= 0:
                combo.setCurrentIndex(index)

    def _year_changed(self) -> None:
        if not self._dirty:
            self._reload_year(None)

    def _reload_year(self, selected_day_id: str | None) -> None:
        year_id = self.year_combo.currentData()
        self.days_table.setRowCount(0)
        self.warning_label.setText("")
        if year_id is None:
            self._reload_monthly_values(None)
            return
        year = next(
            item
            for item in self._service.calendar.list_fiscal_years()
            if item.fiscal_year_id == year_id
        )
        if year.has_unannounced_equinox_warning:
            self.warning_label.setText(
                "この年度には計算値の春分・秋分の日が含まれます。"
                "公表前の可能性があるため、祝日を確認してください。"
            )
        day_types = {
            item.day_type_id: item.name if item.is_active else f"{item.name} (無効)"
            for item in self._service.calendar.list_day_types()
        }
        days = self._service.calendar.list_calendar_days(year_id)
        self.days_table.setRowCount(len(days))
        selected_row = -1
        for row, day in enumerate(days):
            values = (
                day.calendar_date,
                day_types.get(day.day_type_id, "無効な日区分"),
                day.holiday_name or "",
                "はい" if day.is_day_type_overridden else "",
            )
            for column, value in enumerate(values):
                cell = QTableWidgetItem(value)
                cell.setData(Qt.ItemDataRole.UserRole, day.calendar_day_id)
                self.days_table.setItem(row, column, cell)
            if day.calendar_day_id == selected_day_id:
                selected_row = row
        if selected_row >= 0:
            self.days_table.selectRow(selected_row)
        rules = self._service.calendar.list_calendar_rules(year_id)
        for rule in rules:
            combo = self.rule_combos[(rule.rule_type, rule.weekday)]
            combo.setCurrentIndex(combo.findData(rule.day_type_id))
        self._reload_monthly_values(year_id)

    def _reload_monthly_values(self, year_id: str | None) -> None:
        self.monthly_table.blockSignals(True)
        self.monthly_table.setRowCount(0)
        if year_id is not None:
            year = self._service.calendar.get_fiscal_year(year_id)
            if year is not None:
                months = _months_in_period(year.start_date, year.end_date)
                categories = tuple(
                    item
                    for item in self._service.list_employment_categories()
                    if item.condition_type == "regular"
                )
                values = {
                    (item.month, item.employment_category_id): item
                    for item in self._service.calendar.list_calendar_month_values(year_id)
                }
                self.monthly_table.setRowCount(len(months) * len(categories))
                row = 0
                for month in months:
                    for category in categories:
                        value = values.get((month, category.employment_category_id))
                        cells = (
                            str(month),
                            category.name,
                            "" if value is None else str(value.prescribed_days_off),
                            "" if value is None else value.prescribed_work_hours,
                        )
                        for column, text in enumerate(cells):
                            cell = QTableWidgetItem(text)
                            if column < 2:
                                cell.setFlags(cell.flags() & ~Qt.ItemFlag.ItemIsEditable)
                            self.monthly_table.setItem(row, column, cell)
                        _table_item(self.monthly_table, row, 0).setData(
                            Qt.ItemDataRole.UserRole, (month, category.employment_category_id)
                        )
                        row += 1
        self.monthly_table.blockSignals(False)

    def _create_year(self) -> None:
        year, accepted = QInputDialog.getInt(self, "年度カレンダーを作成", "開始年", 2027, 1, 9998)
        if not accepted:
            return
        try:
            created = self._service.calendar.create_fiscal_year(year)
            self.reload()
            self.year_combo.setCurrentIndex(self.year_combo.findData(created.fiscal_year_id))
            if created.has_unannounced_equinox_warning:
                QMessageBox.warning(
                    self,
                    "祝日の確認",
                    "この年度には計算値の春分・秋分の日が含まれます。"
                    "公表前の可能性があるため、祝日を確認してください。",
                )
        except ValueError as error:
            QMessageBox.warning(self, "年度を作成できません", str(error))
        except Exception:
            logger.exception("年度カレンダーの作成に失敗しました。")
            QMessageBox.critical(self, "年度を作成できません", "予期しないエラーが発生しました。")

    def _add_day_type(self) -> None:
        name, accepted = QInputDialog.getText(self, "日区分を追加", "名称")
        if not accepted:
            return
        order = len(self._service.calendar.list_day_types())
        self._run_calendar_action(
            lambda: self._service.calendar.save_day_type(
                day_type_id=None, name=name, display_order=order, is_active=True
            )
        )

    def _edit_day_type(self) -> None:
        day_type_id = self.manage_day_type_combo.currentData()
        day_type = next(
            (
                item
                for item in self._service.calendar.list_day_types()
                if item.day_type_id == day_type_id
            ),
            None,
        )
        if day_type is None:
            return
        name, accepted = QInputDialog.getText(self, "日区分を編集", "名称", text=day_type.name)
        if not accepted:
            return
        order, accepted = QInputDialog.getInt(
            self, "日区分を編集", "表示順", day_type.display_order, 0
        )
        if accepted:
            self._run_calendar_action(
                lambda: self._service.calendar.save_day_type(
                    day_type_id=day_type.day_type_id,
                    name=name,
                    display_order=order,
                    is_active=day_type.is_active,
                )
            )

    def _toggle_day_type(self) -> None:
        day_type_id = self.manage_day_type_combo.currentData()
        day_type = next(
            (
                item
                for item in self._service.calendar.list_day_types()
                if item.day_type_id == day_type_id
            ),
            None,
        )
        if day_type is not None:
            self._run_calendar_action(
                lambda: self._service.calendar.save_day_type(
                    day_type_id=day_type.day_type_id,
                    name=day_type.name,
                    display_order=day_type.display_order,
                    is_active=not day_type.is_active,
                )
            )

    def _selected_calendar_day_id(self) -> str | None:
        row = self.days_table.currentRow()
        item = self.days_table.item(row, 0) if row >= 0 else None
        return None if item is None else str(item.data(Qt.ItemDataRole.UserRole))

    def _set_day_type(self) -> None:
        day_id = self._selected_calendar_day_id()
        day_type_id = self.day_type_combo.currentData()
        if day_id is None or day_type_id is None:
            return
        self._run_calendar_action(
            lambda: self._service.calendar.set_calendar_day_type(day_id, day_type_id)
        )

    def _reset_day_type(self) -> None:
        day_id = self._selected_calendar_day_id()
        if day_id is not None:
            self._run_calendar_action(
                lambda: self._service.calendar.set_calendar_day_type(day_id, None)
            )

    def _set_holiday(self) -> None:
        day_id = self._selected_calendar_day_id()
        if day_id is None:
            return
        current_row = self.days_table.currentRow()
        current = _table_item(self.days_table, current_row, 2).text()
        name, accepted = QInputDialog.getText(self, "祝日名", "祝日名", text=current)
        if accepted:
            self._run_calendar_action(
                lambda: self._service.calendar.set_calendar_holiday(day_id, name)
            )

    def _remove_holiday(self) -> None:
        day_id = self._selected_calendar_day_id()
        if day_id is not None:
            self._run_calendar_action(
                lambda: self._service.calendar.set_calendar_holiday(day_id, None)
            )

    def _save_rules(self) -> None:
        year_id = self.year_combo.currentData()
        if year_id is None:
            return
        rules = tuple(
            CalendarWeekdayRule(kind, weekday, str(combo.currentData()))
            for (kind, weekday), combo in self.rule_combos.items()
            if combo.currentData() is not None
        )
        self._run_calendar_action(
            lambda: self._service.calendar.save_calendar_rules(str(year_id), rules)
        )

    def _run_calendar_action(self, action) -> None:
        try:
            action()
            self.reload()
        except ValueError as error:
            QMessageBox.warning(self, "カレンダーを保存できません", str(error))
        except Exception:
            logger.exception("カレンダーの保存に失敗しました。")
            QMessageBox.critical(
                self, "カレンダーを保存できません", "予期しないエラーが発生しました。"
            )

    def _mark_dirty(self, *_args) -> None:
        self._dirty = True

    def _save_monthly_values(self) -> None:
        year_id = self.year_combo.currentData()
        if year_id is None:
            return
        try:
            values: list[CalendarMonthValue] = []
            for row in range(self.monthly_table.rowCount()):
                key = _table_item(self.monthly_table, row, 0).data(Qt.ItemDataRole.UserRole)
                days_off_text = _table_item(self.monthly_table, row, 2).text().strip()
                hours_text = _table_item(self.monthly_table, row, 3).text().strip()
                if days_off_text or hours_text:
                    values.append(
                        CalendarMonthValue(
                            key[0],
                            key[1],
                            int(days_off_text),
                            hours_text,
                        )
                    )
            self._service.calendar.replace_calendar_month_values(str(year_id), tuple(values))
            self._dirty = False
            self.reload()
        except ValueError as error:
            QMessageBox.warning(self, "月別値を保存できません", str(error))
        except Exception:
            logger.exception("月別値の保存に失敗しました。")
            QMessageBox.critical(self, "月別値を保存できません", "予期しないエラーが発生しました。")


class StaffingRequirementsPage(QWidget):
    def __init__(self, service: ShiftService, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._service = service
        self._dirty = False
        layout = QVBoxLayout(self)
        selectors = QHBoxLayout()
        self.year_combo = QComboBox(self)
        self.day_type_combo = QComboBox(self)
        self.attribute_combo = QComboBox(self)
        selectors.addWidget(QLabel("年度", self))
        selectors.addWidget(self.year_combo)
        selectors.addWidget(QLabel("日区分", self))
        selectors.addWidget(self.day_type_combo)
        selectors.addWidget(QLabel("対象", self))
        selectors.addWidget(self.attribute_combo)
        layout.addLayout(selectors)
        self.day_type_combo.currentIndexChanged.connect(self._reload_values)
        self.attribute_combo.currentIndexChanged.connect(self._reload_values)
        self.year_combo.currentIndexChanged.connect(self._reload_year_dates)
        self.requirements_table = QTableWidget(2, 48, self)
        self.requirements_table.setVerticalHeaderLabels(("最低人数", "上限人数"))
        self.requirements_table.setHorizontalHeaderLabels(
            tuple(f"{hour:02}:{minute:02}" for hour in range(24) for minute in (0, 30))
        )
        self.requirements_table.itemChanged.connect(self._mark_dirty)
        self.requirements_table.horizontalHeader().setDefaultSectionSize(54)
        self.requirements_table.horizontalHeader().setMinimumSectionSize(40)
        layout.addWidget(self.requirements_table)
        bulk = QHBoxLayout()
        self.bulk_minimum = QSpinBox(self)
        self.bulk_minimum.setRange(0, 99)
        self.bulk_maximum = QSpinBox(self)
        self.bulk_maximum.setRange(0, 99)
        self.apply_range_button = QPushButton("選択区間に一括入力", self)
        self.save_button = QPushButton("基準必要人員を保存", self)
        bulk.addWidget(QLabel("最低", self))
        bulk.addWidget(self.bulk_minimum)
        bulk.addWidget(QLabel("上限 (空欄=なし)", self))
        bulk.addWidget(self.bulk_maximum)
        bulk.addWidget(self.apply_range_button)
        bulk.addWidget(self.save_button)
        layout.addLayout(bulk)
        self.apply_range_button.clicked.connect(self._apply_bulk_values)
        self.save_button.clicked.connect(self._save_values)

        date_controls = QHBoxLayout()
        self.override_date_combo = QComboBox(self)
        self.load_override_button = QPushButton("日付上書きを読み込む", self)
        self.save_override_button = QPushButton("日付上書きを保存", self)
        self.delete_override_button = QPushButton("日付上書きを削除", self)
        date_controls.addWidget(QLabel("日付上書き", self))
        date_controls.addWidget(self.override_date_combo)
        date_controls.addWidget(self.load_override_button)
        date_controls.addWidget(self.save_override_button)
        date_controls.addWidget(self.delete_override_button)
        layout.addLayout(date_controls)
        self.load_override_button.clicked.connect(self._load_date_override)
        self.save_override_button.clicked.connect(self._save_date_override)
        self.delete_override_button.clicked.connect(self._delete_date_override)
        layout.addWidget(
            QLabel("選択した区間に範囲入力できます。属性別は最低人数のみを編集します。", self)
        )
        self.reload()

    def has_unsaved_changes(self) -> bool:
        return self._dirty

    def reload(self) -> None:
        if self._dirty:
            return
        selected_day_type = self.day_type_combo.currentData()
        selected_attribute = self.attribute_combo.currentData()
        self.day_type_combo.blockSignals(True)
        self.day_type_combo.clear()
        for item in self._service.calendar.list_day_types():
            _add_reference_option(self.day_type_combo, item.name, item.day_type_id, item.is_active)
        selected_index = self.day_type_combo.findData(selected_day_type)
        if selected_index < 0:
            selected_index = next(
                (
                    index
                    for index, item in enumerate(self._service.calendar.list_day_types())
                    if item.is_active
                ),
                -1,
            )
        self.day_type_combo.setCurrentIndex(selected_index)
        self.day_type_combo.blockSignals(False)
        self.year_combo.blockSignals(True)
        self.year_combo.clear()
        for year in self._service.calendar.list_fiscal_years():
            self.year_combo.addItem(f"{year.identification_year}年度", year.fiscal_year_id)
        self.year_combo.blockSignals(False)
        self.attribute_combo.blockSignals(True)
        self.attribute_combo.clear()
        self.attribute_combo.addItem("全体", None)
        for attribute_type in ("position", "qualification", "label"):
            for item in self._service.list_attributes(attribute_type):
                _add_reference_option(
                    self.attribute_combo, item.name, item.attribute_id, item.is_active
                )
        self.attribute_combo.setCurrentIndex(
            max(0, self.attribute_combo.findData(selected_attribute))
        )
        self.attribute_combo.blockSignals(False)
        self._reload_year_dates()
        self._reload_values()

    def _reload_year_dates(self) -> None:
        current = self.override_date_combo.currentData()
        self.override_date_combo.clear()
        year_id = self.year_combo.currentData()
        if year_id is None:
            return
        for day in self._service.calendar.list_calendar_days(str(year_id)):
            self.override_date_combo.addItem(day.calendar_date, day.calendar_day_id)
        index = self.override_date_combo.findData(current)
        self.override_date_combo.setCurrentIndex(index if index >= 0 else 0)

    @property
    def year_id(self) -> str | None:
        value = self.year_combo.currentData()
        return None if value is None else str(value)

    def _reload_values(self, *_args) -> None:
        if self._dirty:
            return
        day_type_id = self.day_type_combo.currentData()
        attribute_id = self.attribute_combo.currentData()
        self.requirements_table.blockSignals(True)
        for row in range(2):
            for index in range(48):
                self.requirements_table.setItem(row, index, QTableWidgetItem(""))
        for column in range(48):
            item = _table_item(self.requirements_table, 1, column)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsEditable)
        if day_type_id is not None:
            if attribute_id is None:
                for item in self._service.calendar.list_staffing_requirements(str(day_type_id)):
                    _table_item(self.requirements_table, 0, item.interval_index).setText(
                        str(item.minimum_staff)
                    )
                    _table_item(self.requirements_table, 1, item.interval_index).setText(
                        "" if item.maximum_staff is None else str(item.maximum_staff)
                    )
            else:
                for item in self._service.calendar.list_staffing_attribute_requirements(
                    str(day_type_id), str(attribute_id)
                ):
                    _table_item(self.requirements_table, 0, item.interval_index).setText(
                        str(item.minimum_staff)
                    )
                for column in range(48):
                    item = _table_item(self.requirements_table, 1, column)
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
        for row in range(2):
            for column in range(48):
                if self.requirements_table.item(row, column) is None:
                    self.requirements_table.setItem(row, column, QTableWidgetItem(""))
        self.requirements_table.blockSignals(False)

    def _apply_bulk_values(self) -> None:
        selected = self.requirements_table.selectedIndexes()
        if not selected:
            return
        attribute_mode = self.attribute_combo.currentData() is not None
        for index in selected:
            if attribute_mode and index.row() != 0:
                continue
            item = _table_item(self.requirements_table, index.row(), index.column())
            item.setText(
                str(self.bulk_minimum.value())
                if index.row() == 0
                else str(self.bulk_maximum.value())
            )

    def _save_values(self) -> None:
        day_type_id = self.day_type_combo.currentData()
        if day_type_id is None:
            return
        try:
            if self.attribute_combo.currentData() is None:
                values = tuple(
                    StaffingRequirement(
                        index,
                        _integer_cell(
                            _table_item(self.requirements_table, 0, index).text(), "最低人数"
                        ),
                        _optional_integer_cell(
                            _table_item(self.requirements_table, 1, index).text(), "上限人数"
                        ),
                    )
                    for index in range(48)
                )
                self._service.calendar.save_staffing_requirements(str(day_type_id), values)
            else:
                attribute_id = str(self.attribute_combo.currentData())
                values = tuple(
                    StaffingAttributeRequirement(
                        attribute_id,
                        index,
                        _integer_cell(
                            _table_item(self.requirements_table, 0, index).text(), "最低人数"
                        ),
                    )
                    for index in range(48)
                )
                self._service.calendar.save_staffing_attribute_requirements(
                    str(day_type_id), attribute_id, values
                )
            self._dirty = False
            self.reload()
        except ValueError as error:
            QMessageBox.warning(self, "必要人員を保存できません", str(error))
        except Exception:
            logger.exception("必要人員の保存に失敗しました。")
            QMessageBox.critical(
                self, "必要人員を保存できません", "予期しないエラーが発生しました。"
            )

    def _load_date_override(self) -> None:
        calendar_day_id = self.override_date_combo.currentData()
        year_id = self.year_id
        if calendar_day_id is None or year_id is None:
            return
        override = next(
            (
                item
                for item in self._service.calendar.list_staffing_date_overrides(year_id)
                if item.calendar_day_id == calendar_day_id
            ),
            None,
        )
        if override is None:
            return
        self._dirty = False
        self.requirements_table.blockSignals(True)
        for item in override.requirements:
            _table_item(self.requirements_table, 0, item.interval_index).setText(
                str(item.minimum_staff)
            )
            _table_item(self.requirements_table, 1, item.interval_index).setText(
                "" if item.maximum_staff is None else str(item.maximum_staff)
            )
        attribute_id = self.attribute_combo.currentData()
        if attribute_id is not None:
            rows = {
                item.interval_index: item.minimum_staff
                for item in override.attribute_requirements
                if item.attribute_id == attribute_id
            }
            for index in range(48):
                _table_item(self.requirements_table, 0, index).setText(str(rows.get(index, 0)))
        self.requirements_table.blockSignals(False)

    def _save_date_override(self) -> None:
        calendar_day_id = self.override_date_combo.currentData()
        year_id = self.year_id
        if calendar_day_id is None or year_id is None:
            return
        try:
            requirements = tuple(
                StaffingRequirement(
                    index,
                    _integer_cell(
                        _table_item(self.requirements_table, 0, index).text(), "最低人数"
                    ),
                    _optional_integer_cell(
                        _table_item(self.requirements_table, 1, index).text(), "上限人数"
                    ),
                )
                for index in range(48)
            )
            existing = next(
                (
                    item
                    for item in self._service.calendar.list_staffing_date_overrides(year_id)
                    if item.calendar_day_id == calendar_day_id
                ),
                None,
            )
            attrs = list(() if existing is None else existing.attribute_requirements)
            selected_attribute = self.attribute_combo.currentData()
            if selected_attribute is not None:
                if existing is None:
                    requirements = self._service.calendar.list_staffing_requirements(
                        str(self.day_type_combo.currentData())
                    )
                else:
                    requirements = existing.requirements
                attrs = [item for item in attrs if item.attribute_id != selected_attribute]
                attrs.extend(
                    StaffingAttributeRequirement(
                        str(selected_attribute),
                        index,
                        _integer_cell(
                            _table_item(self.requirements_table, 0, index).text(), "最低人数"
                        ),
                    )
                    for index in range(48)
                )
            self._service.calendar.save_staffing_date_override(
                str(calendar_day_id), tuple(requirements), tuple(attrs)
            )
            self._dirty = False
            self.reload()
        except ValueError as error:
            QMessageBox.warning(self, "日付上書きを保存できません", str(error))
        except Exception:
            logger.exception("日付別必要人員の保存に失敗しました。")
            QMessageBox.critical(
                self, "日付上書きを保存できません", "予期しないエラーが発生しました。"
            )

    def _delete_date_override(self) -> None:
        calendar_day_id = self.override_date_combo.currentData()
        if calendar_day_id is None:
            return
        try:
            self._service.calendar.delete_staffing_date_override(str(calendar_day_id))
            self._dirty = False
            self.reload()
        except ValueError as error:
            QMessageBox.warning(self, "日付上書きを削除できません", str(error))
        except Exception:
            logger.exception("日付別必要人員の削除に失敗しました。")
            QMessageBox.critical(
                self, "日付上書きを削除できません", "予期しないエラーが発生しました。"
            )

    def _mark_dirty(self, *_args) -> None:
        self._dirty = True


def _add_reference_option(combo: QComboBox, label: str, identifier: str, is_active: bool) -> None:
    combo.addItem(label if is_active else f"{label} (無効)", identifier)
    model = combo.model()
    if not is_active and isinstance(model, QStandardItemModel):
        item = model.item(combo.count() - 1)
        if item is not None:
            item.setEnabled(False)


def _table_item(table: QTableWidget, row: int, column: int) -> QTableWidgetItem:
    item = table.item(row, column)
    if item is None:
        raise RuntimeError(f"表のセルがありません: row={row}, column={column}")
    return item


def _integer_cell(value: str, label: str) -> int:
    try:
        result = int(value)
    except ValueError as error:
        raise ValueError(f"{label}は 0〜99 人で指定してください。") from error
    if not 0 <= result <= 99:
        raise ValueError(f"{label}は 0〜99 人で指定してください。")
    return result


def _optional_integer_cell(value: str, label: str) -> int | None:
    return None if not value.strip() else _integer_cell(value, label)


def _months_in_period(start_value: str, end_value: str) -> tuple[int, ...]:
    current = date.fromisoformat(start_value)
    end = date.fromisoformat(end_value)
    months: list[int] = []
    while current <= end:
        months.append(current.month)
        current = date(current.year + (current.month == 12), current.month % 12 + 1, 1)
    return tuple(months)
