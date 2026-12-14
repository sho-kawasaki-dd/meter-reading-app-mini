from __future__ import annotations

import logging
import uuid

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

from shift_mini.core.common_settings import CommonStaff
from shift_mini.core.master_contracts import (
    ShiftTarget,
    TargetAvailability,
    TargetMonthlyConditionOverrides,
    TargetShiftTypePreference,
)
from shift_mini.core.service import ShiftService
from shift_mini.ui import ScrollableDialog, scrollable_layout

logger = logging.getLogger(__name__)

_WEEKDAYS = ("月曜日", "火曜日", "水曜日", "木曜日", "金曜日", "土曜日", "日曜日")
_PREFERENCES = (("preferred", "好む"), ("normal", "普通"), ("avoid", "避けたい"))
_MONTHLY_DECIMAL_FIELDS = (
    "regular_hours_min",
    "regular_hours_max",
    "regular_hours_target",
    "regular_hours_tolerance",
    "part_monthly_hours_limit",
    "part_weekly_hours_limit",
)


class ShiftTargetsPage(QWidget):
    def __init__(self, service: ShiftService, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._service = service
        self._active_dialog: _ShiftTargetDialog | None = None
        layout = QVBoxLayout(self)
        self.table = QTableWidget(0, 5, self)
        self.table.setHorizontalHeaderLabels(("担当者", "雇用区分", "在籍期間", "状態", "共通設定"))
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.table)
        buttons = QHBoxLayout()
        self.add_button = QPushButton("対象者を追加", self)
        self.edit_button = QPushButton("編集", self)
        self.toggle_button = QPushButton("対象から除外/再追加", self)
        for button in (self.add_button, self.edit_button, self.toggle_button):
            buttons.addWidget(button)
        layout.addLayout(buttons)
        self.edit_button.setEnabled(False)
        self.toggle_button.setEnabled(False)
        self.add_button.clicked.connect(self._add)
        self.edit_button.clicked.connect(self._edit)
        self.toggle_button.clicked.connect(self._toggle)
        self.table.itemSelectionChanged.connect(self._selection_changed)
        self.reload()

    def reload(self) -> None:
        categories = {
            item.employment_category_id: item for item in self._service.list_employment_categories()
        }
        targets = self._service.list_shift_targets()
        selected_id = self._selected_target_id()
        self.table.setRowCount(len(targets))
        for row, target in enumerate(targets):
            category = categories.get(target.employment_category_id)
            name = target.current_staff_name or target.staff_name_snapshot
            warning = (
                "担当者が無効"
                if target.staff_is_active is False
                else "共通設定に担当者なし"
                if target.staff_is_active is None
                else ""
            )
            employment = (
                f"{target.employment_start_date or '開始日未設定'}〜"
                f"{target.employment_end_date or '終了日未設定'}"
            )
            values = (
                name,
                category.name if category is not None else "不明な雇用区分",
                employment,
                "対象" if target.is_active else "除外",
                warning,
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setData(Qt.ItemDataRole.UserRole, target.shift_target_id)
                self.table.setItem(row, column, item)
            if target.staff_is_active is False or target.staff_is_active is None:
                name_item = self.table.item(row, 0)
                if name_item is None:
                    raise RuntimeError("対象者一覧の担当者セルがありません。")
                name_item.setToolTip("共通設定で担当者が無効、または見つかりません。")
        if selected_id is not None:
            for row, target in enumerate(targets):
                if target.shift_target_id == selected_id:
                    self.table.selectRow(row)
                    break
        self._selection_changed()
        if self._active_dialog is not None:
            self._active_dialog.refresh_common_settings()

    def has_unsaved_changes(self) -> bool:
        return False

    def _selected_target_id(self) -> str | None:
        row = self.table.currentRow()
        if row < 0:
            return None
        item = self.table.item(row, 0)
        return None if item is None else str(item.data(Qt.ItemDataRole.UserRole))

    def _selected_target(self) -> ShiftTarget | None:
        target_id = self._selected_target_id()
        return next(
            (
                item
                for item in self._service.list_shift_targets()
                if item.shift_target_id == target_id
            ),
            None,
        )

    def _selection_changed(self) -> None:
        selected = self._selected_target() is not None
        self.edit_button.setEnabled(selected)
        self.toggle_button.setEnabled(selected)

    def _add(self) -> None:
        registered_ids = {item.staff_id for item in self._service.list_shift_targets()}
        available = tuple(
            item for item in self._service.list_staff() if item.staff_id not in registered_ids
        )
        if not available:
            QMessageBox.information(self, "対象者を追加できません", "追加できる担当者がいません。")
            return
        self._show_dialog(None, available)

    def _edit(self) -> None:
        target = self._selected_target()
        if target is not None:
            self._show_dialog(target, ())

    def _show_dialog(
        self, target: ShiftTarget | None, available_staff: tuple[CommonStaff, ...]
    ) -> None:
        dialog = _ShiftTargetDialog(self._service, target, available_staff, self)
        self._active_dialog = dialog
        try:
            if dialog.exec():
                self.reload()
        finally:
            self._active_dialog = None

    def _toggle(self) -> None:
        target = self._selected_target()
        if target is None:
            return
        try:
            self._service.set_shift_target_active(target.shift_target_id, not target.is_active)
            self.reload()
        except ValueError as error:
            QMessageBox.warning(self, "対象者の状態を変更できません", str(error))
        except Exception:
            logger.exception("対象者の状態変更に失敗しました。")
            QMessageBox.critical(
                self, "対象者の状態を変更できません", "予期しないエラーが発生しました。"
            )


class _ShiftTargetDialog(ScrollableDialog):
    def __init__(
        self,
        service: ShiftService,
        target: ShiftTarget | None,
        available_staff: tuple[CommonStaff, ...],
        parent: QWidget,
    ) -> None:
        super().__init__(parent)
        self._service = service
        self._target = target
        self.setWindowTitle("シフト対象者")
        self.resize(760, 700)
        layout = scrollable_layout(self)
        self.tabs = QTabWidget(self)
        self._build_profile_tab(available_staff)
        self._build_attributes_tab()
        self._build_shift_types_tab()
        self._build_monthly_tab()
        self._build_availability_tab()
        layout.addWidget(self.tabs)
        self.staff_status = QLabel(self)
        layout.addWidget(self.staff_status)
        save = QPushButton("保存", self)
        layout.addWidget(save)
        save.clicked.connect(self._save)
        self.category_combo.currentIndexChanged.connect(self._category_changed)
        self._update_monthly_visibility(self._category_type_from_combo())
        self._load_current_values()
        self.refresh_common_settings()

    def _build_profile_tab(self, available_staff: tuple[CommonStaff, ...]) -> None:
        page = QWidget(self.tabs)
        form = QFormLayout(page)
        self.staff_combo = QComboBox(page)
        if self._target is None:
            for staff in available_staff:
                self.staff_combo.addItem(staff.display_name, staff.staff_id)
        else:
            self.staff_combo.addItem(
                self._target.current_staff_name or self._target.staff_name_snapshot,
                self._target.staff_id,
            )
            self.staff_combo.setEnabled(False)
        self.category_combo = QComboBox(page)
        categories = self._service.list_employment_categories()
        target_category_id = self._target.employment_category_id if self._target else None
        for category in categories:
            if category.is_active or category.employment_category_id == target_category_id:
                label = category.name if category.is_active else f"{category.name} (無効)"
                self.category_combo.addItem(label, category.employment_category_id)
        self.start_date = QLineEdit(page)
        self.end_date = QLineEdit(page)
        self.order = QSpinBox(page)
        self.order.setRange(0, 9999)
        self.active = QCheckBox("対象者として有効", page)
        self.active.setChecked(self._target.is_active if self._target else True)
        form.addRow("共通担当者", self.staff_combo)
        form.addRow("雇用区分", self.category_combo)
        form.addRow("在籍開始日 (任意)", self.start_date)
        form.addRow("在籍終了日 (任意)", self.end_date)
        form.addRow("表示順", self.order)
        form.addRow("状態", self.active)
        self.tabs.addTab(page, "基本情報")

    def _build_attributes_tab(self) -> None:
        page = QWidget(self.tabs)
        layout = QVBoxLayout(page)
        layout.addWidget(QLabel("役職は 1 つまで、資格と区分ラベルは複数選択できます。"))
        self.attribute_table = QTableWidget(0, 3, page)
        self.attribute_table.setHorizontalHeaderLabels(("割当", "属性", "種別"))
        self.attribute_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.attribute_table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.attribute_table)
        self.tabs.addTab(page, "属性")

    def _build_shift_types_tab(self) -> None:
        page = QWidget(self.tabs)
        layout = QVBoxLayout(page)
        self.shift_type_table = QTableWidget(0, 3, page)
        self.shift_type_table.setHorizontalHeaderLabels(("割当可", "勤務種類", "選好"))
        self.shift_type_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.shift_type_table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.shift_type_table)
        self.tabs.addTab(page, "勤務種類")

    def _build_monthly_tab(self) -> None:
        page = QWidget(self.tabs)
        self.monthly_form = QFormLayout(page)
        self.monthly_flags: dict[str, QCheckBox] = {}
        self.monthly_inputs: dict[str, QLineEdit] = {}
        self.monthly_choices: dict[str, QComboBox] = {}
        self._add_monthly_flag("regular_hours_range_enabled", "就業時間の下限〜上限を上書き")
        self._add_monthly_text("regular_hours_min", "就業時間の下限")
        self._add_monthly_text("regular_hours_max", "就業時間の上限")
        self._add_monthly_flag("regular_hours_target_enabled", "就業時間目標と許容幅を上書き")
        self._add_monthly_text("regular_hours_target", "就業時間の目標")
        self._add_monthly_text("regular_hours_tolerance", "就業時間の許容幅")
        self._add_monthly_flag("regular_days_range_enabled", "就業日数の下限〜上限を上書き")
        self._add_monthly_text("regular_days_min", "就業日数の下限")
        self._add_monthly_text("regular_days_max", "就業日数の上限")
        self._add_monthly_flag("fixed_days_off_enabled", "固定公休数を上書き")
        self._add_monthly_text("fixed_days_off", "固定公休数")
        self._add_monthly_choice(
            "days_off_source",
            "公休数の値",
            ((None, "継承"), ("calendar", "年度カレンダー"), ("fixed", "個人の固定値")),
        )
        self._add_monthly_choice(
            "hours_target_source",
            "就業時間目標の値",
            ((None, "継承"), ("calendar", "年度カレンダー"), ("fixed", "個人の固定値")),
        )
        self._add_monthly_choice(
            "condition_strength",
            "条件の強制力",
            ((None, "継承"), ("required", "必須"), ("preferred", "努力目標")),
        )
        self._add_monthly_flag("public_work_auto_assignment", "公出の自動割当を上書き")
        self._add_monthly_choice(
            "monthly_public_work_limit_mode",
            "月間公出上限",
            (("inherit", "雇用区分から継承"), ("unlimited", "上限なし"), ("fixed", "上限を指定")),
        )
        self._add_monthly_text("monthly_public_work_limit", "上限値")
        self._add_monthly_choice(
            "part_method",
            "パートの勤務方式",
            ((None, "継承"), ("regular", "常設"), ("requested_days_only", "希望日のみ")),
        )
        self._add_monthly_text("part_monthly_hours_limit", "月間上限時間 (空欄は継承)")
        self._add_monthly_text("part_weekly_hours_limit", "週間上限時間 (空欄は継承)")
        self.tabs.addTab(page, "月間条件")

    def _add_monthly_flag(self, key: str, label: str) -> None:
        control = QCheckBox(label, self)
        control.setTristate(True)
        control.setCheckState(Qt.CheckState.PartiallyChecked)
        self.monthly_flags[key] = control
        self.monthly_form.addRow(control)

    def _add_monthly_text(self, key: str, label: str) -> None:
        control = QLineEdit(self)
        self.monthly_inputs[key] = control
        self.monthly_form.addRow(label, control)

    def _add_monthly_choice(
        self, key: str, label: str, values: tuple[tuple[str | None, str], ...]
    ) -> None:
        control = QComboBox(self)
        for value, text in values:
            control.addItem(text, value)
        self.monthly_choices[key] = control
        self.monthly_form.addRow(label, control)

    def _build_availability_tab(self) -> None:
        page = QWidget(self.tabs)
        layout = QVBoxLayout(page)
        layout.addWidget(
            QLabel("常設方式のパート向けです。曜日ごとに重複しない 1 分〜24 時間の枠を登録します。")
        )
        self.availability_table = QTableWidget(0, 4, page)
        self.availability_table.setHorizontalHeaderLabels(("曜日", "開始", "終了", "翌日"))
        self.availability_table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.availability_table)
        buttons = QHBoxLayout()
        add = QPushButton("時間帯を追加", page)
        remove = QPushButton("選択行を削除", page)
        buttons.addWidget(add)
        buttons.addWidget(remove)
        layout.addLayout(buttons)
        add.clicked.connect(self._add_availability_row)
        remove.clicked.connect(self._remove_availability_row)
        self.tabs.addTab(page, "勤務可能時間帯")

    def _load_current_values(self) -> None:
        if self._target is None:
            return
        self.start_date.setText(self._target.employment_start_date or "")
        self.end_date.setText(self._target.employment_end_date or "")
        self.order.setValue(self._target.display_order)
        self.category_combo.setCurrentIndex(
            self.category_combo.findData(self._target.employment_category_id)
        )
        self._load_attributes()
        self._load_shift_types()
        overrides = self._service.get_target_monthly_overrides(self._target.shift_target_id)
        self._load_monthly_overrides(overrides)
        for item in self._service.get_target_availability(self._target.shift_target_id):
            self._add_availability_row(item)

    def _load_attributes(self) -> None:
        assert self._target is not None
        selected = set(self._service.get_target_attributes(self._target.shift_target_id))
        attributes = tuple(
            attribute
            for kind in ("position", "qualification", "label")
            for attribute in self._service.list_attributes(kind)
        )
        self.attribute_table.setRowCount(len(attributes))
        for row, attribute in enumerate(attributes):
            check = QTableWidgetItem()
            check.setFlags(
                Qt.ItemFlag.ItemIsEnabled
                | Qt.ItemFlag.ItemIsSelectable
                | Qt.ItemFlag.ItemIsUserCheckable
            )
            check.setCheckState(
                Qt.CheckState.Checked
                if attribute.attribute_id in selected
                else Qt.CheckState.Unchecked
            )
            check.setData(Qt.ItemDataRole.UserRole, attribute.attribute_id)
            self.attribute_table.setItem(row, 0, check)
            name = f"{attribute.name}{'' if attribute.is_active else ' (無効)'}"
            self.attribute_table.setItem(row, 1, QTableWidgetItem(name))
            self.attribute_table.setItem(
                row,
                2,
                QTableWidgetItem(
                    {"position": "役職", "qualification": "資格", "label": "区分"}[
                        attribute.attribute_type
                    ]
                ),
            )
            if not attribute.is_active and attribute.attribute_id not in selected:
                check.setFlags(Qt.ItemFlag.NoItemFlags)

    def _load_shift_types(self) -> None:
        assert self._target is not None
        selected = {
            item.shift_type_id: item.preference
            for item in self._service.get_target_shift_type_preferences(
                self._target.shift_target_id
            )
        }
        shift_types = self._service.list_shift_types()
        self.shift_type_table.setRowCount(len(shift_types))
        for row, shift_type in enumerate(shift_types):
            check = QTableWidgetItem()
            check.setFlags(
                Qt.ItemFlag.ItemIsEnabled
                | Qt.ItemFlag.ItemIsSelectable
                | Qt.ItemFlag.ItemIsUserCheckable
            )
            check.setCheckState(
                Qt.CheckState.Checked
                if shift_type.shift_type_id in selected
                else Qt.CheckState.Unchecked
            )
            check.setData(Qt.ItemDataRole.UserRole, shift_type.shift_type_id)
            self.shift_type_table.setItem(row, 0, check)
            self.shift_type_table.setItem(
                row,
                1,
                QTableWidgetItem(
                    shift_type.name if shift_type.is_active else f"{shift_type.name} (無効)"
                ),
            )
            preference = QComboBox(self.shift_type_table)
            for key, label in _PREFERENCES:
                preference.addItem(label, key)
            preference.setCurrentIndex(
                preference.findData(selected.get(shift_type.shift_type_id, "normal"))
            )
            preference.setEnabled(shift_type.is_active or shift_type.shift_type_id in selected)
            self.shift_type_table.setCellWidget(row, 2, preference)
            if not shift_type.is_active and shift_type.shift_type_id not in selected:
                check.setFlags(Qt.ItemFlag.NoItemFlags)

    def _load_monthly_overrides(self, values: TargetMonthlyConditionOverrides) -> None:
        flag_keys = (
            "regular_hours_range_enabled",
            "regular_hours_target_enabled",
            "regular_days_range_enabled",
            "fixed_days_off_enabled",
            "public_work_auto_assignment",
        )
        for key in flag_keys:
            value = getattr(values, key)
            check = self.monthly_flags[key]
            check.setCheckState(
                Qt.CheckState.PartiallyChecked
                if value is None
                else Qt.CheckState.Checked
                if value
                else Qt.CheckState.Unchecked
            )
        for key in _MONTHLY_DECIMAL_FIELDS + (
            "regular_days_min",
            "regular_days_max",
            "fixed_days_off",
            "monthly_public_work_limit",
        ):
            value = getattr(values, key)
            self.monthly_inputs[key].setText("" if value is None else str(value))
        for key, combo in self.monthly_choices.items():
            combo.setCurrentIndex(combo.findData(getattr(values, key)))
        self._update_monthly_visibility(values.condition_type)

    def _category_type_from_combo(self) -> str:
        category_id = self.category_combo.currentData()
        return "regular" if category_id is None else self._category_type(str(category_id))

    def _category_changed(self, _index: int) -> None:
        self._update_monthly_visibility(self._category_type_from_combo())

    def _update_monthly_visibility(self, condition_type: str) -> None:
        for key, control in self.monthly_flags.items():
            visible = condition_type == "regular"
            control.setVisible(visible if key != "public_work_auto_assignment" else visible)
            parent_label = self.monthly_form.labelForField(control)
            if parent_label is not None:
                parent_label.setVisible(visible)
        for key, control in self.monthly_inputs.items():
            visible = (
                condition_type == "regular"
                if key.startswith("regular_")
                or key in {"fixed_days_off", "monthly_public_work_limit"}
                else condition_type == "part"
            )
            control.setVisible(visible)
            label = self.monthly_form.labelForField(control)
            if label is not None:
                label.setVisible(visible)
        for key, control in self.monthly_choices.items():
            visible = (
                condition_type == "regular" if key != "part_method" else condition_type == "part"
            )
            control.setVisible(visible)
            label = self.monthly_form.labelForField(control)
            if label is not None:
                label.setVisible(visible)

    def _add_availability_row(self, item: TargetAvailability | None = None) -> None:
        row = self.availability_table.rowCount()
        self.availability_table.insertRow(row)
        weekday = QComboBox(self.availability_table)
        for index, name in enumerate(_WEEKDAYS):
            weekday.addItem(name, index)
        weekday.setCurrentIndex(item.weekday if item else 0)
        self.availability_table.setCellWidget(row, 0, weekday)
        start = QTableWidgetItem(item.start_time if item else "09:00")
        end = QTableWidgetItem(item.end_time if item else "17:00")
        self.availability_table.setItem(row, 1, start)
        self.availability_table.setItem(row, 2, end)
        overnight = QTableWidgetItem()
        overnight.setFlags(
            Qt.ItemFlag.ItemIsEnabled
            | Qt.ItemFlag.ItemIsSelectable
            | Qt.ItemFlag.ItemIsUserCheckable
        )
        overnight.setCheckState(
            Qt.CheckState.Checked if item and item.ends_next_day else Qt.CheckState.Unchecked
        )
        if item is not None:
            overnight.setData(Qt.ItemDataRole.UserRole, item.availability_id)
        self.availability_table.setItem(row, 3, overnight)

    def _remove_availability_row(self) -> None:
        row = self.availability_table.currentRow()
        if row >= 0:
            self.availability_table.removeRow(row)

    def refresh_common_settings(self) -> None:
        staff_id = str(self.staff_combo.currentData())
        staff = next(
            (
                item
                for item in self._service.list_staff(include_inactive=True)
                if item.staff_id == staff_id
            ),
            None,
        )
        if staff is None:
            self.staff_status.setText("警告: 共通設定に担当者が見つかりません。")
            return
        self.staff_status.setText(
            f"共通設定の現在の氏名: {staff.display_name}"
            + (" (警告: 担当者は無効です)" if not staff.is_active else "")
        )

    def _category_type(self, category_id: str) -> str:
        category = next(
            (
                item
                for item in self._service.list_employment_categories()
                if item.employment_category_id == category_id
            ),
            None,
        )
        if category is None:
            raise ValueError("雇用区分が見つかりません。")
        return category.condition_type

    def _read_monthly_overrides(self, condition_type: str) -> TargetMonthlyConditionOverrides:
        if condition_type == "part":
            return TargetMonthlyConditionOverrides(
                condition_type="part",
                part_method=self.monthly_choices["part_method"].currentData(),
                part_monthly_hours_limit=self.monthly_inputs["part_monthly_hours_limit"]
                .text()
                .strip()
                or None,
                part_weekly_hours_limit=self.monthly_inputs["part_weekly_hours_limit"]
                .text()
                .strip()
                or None,
            )

        def tri_state(key: str) -> bool | None:
            state = self.monthly_flags[key].checkState()
            if state == Qt.CheckState.PartiallyChecked:
                return None
            return state == Qt.CheckState.Checked

        def text(key: str) -> str | None:
            return self.monthly_inputs[key].text().strip() or None

        def integer(key: str) -> int | None:
            value = text(key)
            if value is None:
                return None
            try:
                return int(value)
            except ValueError as error:
                raise ValueError(f"{key}は整数で入力してください。") from error

        return TargetMonthlyConditionOverrides(
            condition_type="regular",
            regular_hours_range_enabled=tri_state("regular_hours_range_enabled"),
            regular_hours_min=text("regular_hours_min")
            if tri_state("regular_hours_range_enabled") is True
            else None,
            regular_hours_max=text("regular_hours_max")
            if tri_state("regular_hours_range_enabled") is True
            else None,
            regular_hours_target_enabled=tri_state("regular_hours_target_enabled"),
            regular_hours_target=text("regular_hours_target")
            if tri_state("regular_hours_target_enabled") is True
            else None,
            regular_hours_tolerance=text("regular_hours_tolerance")
            if tri_state("regular_hours_target_enabled") is True
            else None,
            regular_days_range_enabled=tri_state("regular_days_range_enabled"),
            regular_days_min=integer("regular_days_min")
            if tri_state("regular_days_range_enabled") is True
            else None,
            regular_days_max=integer("regular_days_max")
            if tri_state("regular_days_range_enabled") is True
            else None,
            fixed_days_off_enabled=tri_state("fixed_days_off_enabled"),
            fixed_days_off=integer("fixed_days_off")
            if tri_state("fixed_days_off_enabled") is True
            else None,
            days_off_source=self.monthly_choices["days_off_source"].currentData(),
            hours_target_source=self.monthly_choices["hours_target_source"].currentData(),
            condition_strength=self.monthly_choices["condition_strength"].currentData(),
            public_work_auto_assignment=tri_state("public_work_auto_assignment"),
            monthly_public_work_limit_mode=str(
                self.monthly_choices["monthly_public_work_limit_mode"].currentData()
            ),
            monthly_public_work_limit=integer("monthly_public_work_limit")
            if self.monthly_choices["monthly_public_work_limit_mode"].currentData() == "fixed"
            else None,
        )

    def _read_attributes(self) -> tuple[str, ...]:
        values = []
        for row in range(self.attribute_table.rowCount()):
            item = self.attribute_table.item(row, 0)
            if item is not None and item.checkState() == Qt.CheckState.Checked:
                values.append(str(item.data(Qt.ItemDataRole.UserRole)))
        return tuple(values)

    def _read_shift_types(self) -> tuple[TargetShiftTypePreference, ...]:
        values = []
        for row in range(self.shift_type_table.rowCount()):
            item = self.shift_type_table.item(row, 0)
            if item is None or item.checkState() != Qt.CheckState.Checked:
                continue
            control = self.shift_type_table.cellWidget(row, 2)
            if not isinstance(control, QComboBox):
                raise TypeError("勤務種類の選好入力が不正です。")
            values.append(
                TargetShiftTypePreference(
                    str(item.data(Qt.ItemDataRole.UserRole)),
                    str(control.currentData()),
                )
            )
        return tuple(values)

    def _read_availability(self) -> tuple[TargetAvailability, ...]:
        values = []
        for row in range(self.availability_table.rowCount()):
            weekday = self.availability_table.cellWidget(row, 0)
            start = self.availability_table.item(row, 1)
            end = self.availability_table.item(row, 2)
            overnight = self.availability_table.item(row, 3)
            if (
                not isinstance(weekday, QComboBox)
                or start is None
                or end is None
                or overnight is None
            ):
                raise TypeError("勤務可能時間帯の入力部品が不正です。")
            values.append(
                TargetAvailability(
                    str(overnight.data(Qt.ItemDataRole.UserRole) or uuid.uuid4()),
                    int(weekday.currentData()),
                    start.text().strip(),
                    end.text().strip(),
                    overnight.checkState() == Qt.CheckState.Checked,
                    row,
                )
            )
        return tuple(values)

    def _save(self) -> None:
        try:
            staff_id = str(self.staff_combo.currentData())
            category_id = str(self.category_combo.currentData())
            category_type = self._category_type(category_id)
            self._service.save_shift_target(
                target_id=self._target.shift_target_id if self._target else None,
                staff_id=staff_id,
                employment_category_id=category_id,
                employment_start_date=self.start_date.text().strip() or None,
                employment_end_date=self.end_date.text().strip() or None,
                display_order=self.order.value(),
                is_active=self.active.isChecked(),
                attribute_ids=self._read_attributes(),
                shift_type_preferences=self._read_shift_types(),
                monthly_overrides=self._read_monthly_overrides(category_type),
                availability=self._read_availability(),
            )
            self.accept()
        except ValueError as error:
            QMessageBox.warning(self, "対象者を保存できません", str(error))
        except Exception:
            logger.exception("対象者の保存に失敗しました。")
            QMessageBox.critical(self, "対象者を保存できません", "予期しないエラーが発生しました。")
