from __future__ import annotations

import logging
from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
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
)
from shift_mini.core.service import ShiftService

logger = logging.getLogger(__name__)

_CATEGORY_TYPES = (("regular", "正社員型"), ("part", "パート型"))
_ATTRIBUTE_TYPES = (
    ("position", "役職"),
    ("qualification", "資格"),
    ("label", "区分ラベル"),
)
_WEEKDAYS = ("月曜日", "火曜日", "水曜日", "木曜日", "金曜日", "土曜日", "日曜日")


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
        form.addRow("年度開始月", self.fiscal_year_start_month)
        form.addRow("週の起算曜日", self.week_start_day)
        form.addRow("日付またぎ勤務の計上方式", self.accounting_method)
        form.addRow("法定休日の判定", self.legal_holiday_mode)
        form.addRow("4 週 4 日の起算日", self.four_week_start_date)
        form.addRow("勤務日数換算値の最小単位", self.conversion_unit)
        layout.addLayout(form)
        layout.addWidget(
            QLabel("計上方式は未選択にできます。最初の対象月を作成した後は変更できません。")
        )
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
        self.save_button.clicked.connect(self._save)
        self.reload()

    def reload(self) -> None:
        self._settings = self._service.get_settings()
        self.timezone_summary.setText(f"業務タイムゾーン: {self._service.timezone()}")
        self.fiscal_year_start_month.setValue(self._settings.fiscal_year_start_month)
        self.week_start_day.setCurrentIndex(self._settings.week_start_day)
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
                preference_weight_high=self._settings.preference_weight_high,
                preference_weight_medium=self._settings.preference_weight_medium,
                preference_weight_low=self._settings.preference_weight_low,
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
        dialog = QDialog(self)
        dialog.setWindowTitle("雇用区分")
        layout = QVBoxLayout(dialog)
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
        dialog = QDialog(self)
        dialog.setWindowTitle("属性")
        layout = QVBoxLayout(dialog)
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


class _MonthlyConditionsDialog(QDialog):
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
        layout = QVBoxLayout(self)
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
