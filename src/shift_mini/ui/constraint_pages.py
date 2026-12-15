from __future__ import annotations

import logging
import uuid
from collections.abc import Iterable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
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

from shift_mini.core.constraint_contracts import (
    ConstraintRule,
    LaborLawWarningRule,
    sequence_pattern_steps,
)
from shift_mini.core.master_contracts import Attribute, ShiftType
from shift_mini.core.service import ShiftService
from shift_mini.ui import ScrollableDialog, scrollable_layout

logger = logging.getLogger(__name__)

_RULE_TYPES = (
    ("max_consecutive_days", "最大連勤日数"),
    ("sequence", "必須の続き"),
    ("sequence_forbidden", "禁止の並び"),
    ("max_consecutive_shift_type", "同一勤務種類の最大連続数"),
    ("qualification", "資格要件"),
    ("combination_exclude", "同じ勤務に入れない組合せ"),
    ("combination_include", "同じ勤務に入れる組合せ"),
    ("work_hours_balance", "平準化: 就業時間"),
    ("preference_fulfillment_balance", "平準化: 希望の充足率"),
    ("preference", "勤務種類の選好"),
)
_SCOPES = (
    ("all", "全員"),
    ("employment_category", "雇用区分"),
    ("attribute", "属性"),
    ("individual", "個人"),
)
_STRENGTHS = (("required", "必須"), ("preferred", "努力目標"))
_ATTRIBUTES = (("position", "役職"), ("qualification", "資格"), ("label", "区分ラベル"))
_WARNING_LABELS = {
    "variable_working_hours_total": "変形労働時間制の法定労働時間総枠",
    "weekly_legal_holiday": "週の法定休日",
    "part_weekly_hours": "パートの週上限時間",
}


class ConstraintRulesPage(QWidget):
    def __init__(self, service: ShiftService, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._service = service
        self._pending_shift_type_id: str | None = None
        self._filter_shift_type_id: str | None = None
        layout = QVBoxLayout(self)
        self.tabs = QTabWidget(self)

        self.rules_page = QWidget(self.tabs)
        rules_layout = QVBoxLayout(self.rules_page)
        rules_layout.addWidget(
            QLabel(
                "制約の評価・割当への適用は SH-Phase 2 以降で行います。"
                "資格要件は勤務種類と属性を 1 つずつ指定します。"
                "同席禁止は指定属性のいずれかに一致する人数が最大人数を超えると違反です。",
                self.rules_page,
            )
        )
        self.rules_table = QTableWidget(0, 6, self.rules_page)
        self.rules_table.setHorizontalHeaderLabels(
            ("種類・内容", "対象", "強さ", "優先度", "状態", "ID")
        )
        self.rules_table.setColumnHidden(5, True)
        self.rules_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.rules_table.horizontalHeader().setStretchLastSection(True)
        rules_layout.addWidget(self.rules_table)
        actions = QHBoxLayout()
        self.add_rule_button = QPushButton("追加", self.rules_page)
        self.edit_rule_button = QPushButton("編集", self.rules_page)
        self.toggle_rule_button = QPushButton("有効/無効を切替", self.rules_page)
        self.move_up_button = QPushButton("上へ", self.rules_page)
        self.move_down_button = QPushButton("下へ", self.rules_page)
        for button in (
            self.add_rule_button,
            self.edit_rule_button,
            self.toggle_rule_button,
            self.move_up_button,
            self.move_down_button,
        ):
            actions.addWidget(button)
        actions.addStretch()
        rules_layout.addLayout(actions)
        self.edit_rule_button.setEnabled(False)
        self.toggle_rule_button.setEnabled(False)
        self.move_up_button.setEnabled(False)
        self.move_down_button.setEnabled(False)
        self.add_rule_button.clicked.connect(self._add_rule)
        self.edit_rule_button.clicked.connect(self._edit_rule)
        self.toggle_rule_button.clicked.connect(self._toggle_rule)
        self.move_up_button.clicked.connect(lambda: self._move_rule(-1))
        self.move_down_button.clicked.connect(lambda: self._move_rule(1))
        self.rules_table.itemSelectionChanged.connect(self._update_rule_actions)
        self.tabs.addTab(self.rules_page, "制約ルール")

        self.warnings_page = QWidget(self.tabs)
        self._build_warning_settings(self.warnings_page)
        self.tabs.addTab(self.warnings_page, "労働基準法の警告")
        layout.addWidget(self.tabs)
        self.reload()

    def reload(self) -> None:
        self._load_rules()
        self._load_warnings()

    def has_unsaved_changes(self) -> bool:
        return False

    def open_for_shift_type(self, shift_type_id: str | None) -> None:
        self._pending_shift_type_id = shift_type_id
        self._filter_shift_type_id = shift_type_id
        self.tabs.setCurrentWidget(self.rules_page)
        self._load_rules()
        if shift_type_id is None:
            return
        for row, rule in enumerate(self._visible_rules):
            if rule.rule_type == "qualification" and any(
                role == "shift_type" and identifier == shift_type_id
                for role, identifier in rule.shift_type_refs
            ):
                self.rules_table.selectRow(row)
                return
        self.rules_table.clearSelection()

    def _load_rules(self) -> None:
        try:
            self._all_rules = self._service.list_constraint_rules()
            self._visible_rules = tuple(
                rule
                for rule in self._all_rules
                if self._filter_shift_type_id is None
                or (
                    rule.rule_type == "qualification"
                    and any(
                        role == "shift_type" and identifier == self._filter_shift_type_id
                        for role, identifier in rule.shift_type_refs
                    )
                )
            )
            self._shift_types = {
                item.shift_type_id: item for item in self._service.list_shift_types()
            }
            self._attribute_names = {
                item.attribute_id: item.name
                for kind, _label in _ATTRIBUTES
                for item in self._service.list_attributes(kind)
            }
            self._category_names = {
                item.employment_category_id: item.name
                for item in self._service.list_employment_categories()
            }
            self._target_names = {
                item.shift_target_id: item.current_staff_name or item.staff_name_snapshot
                for item in self._service.list_shift_targets()
            }
        except Exception:
            logger.exception("制約ルールの一覧を読み込めませんでした。")
            QMessageBox.critical(self, "制約ルールを表示できません", "一覧を読み込めませんでした。")
            return
        selected_id = self._selected_rule_id()
        self.rules_table.setRowCount(len(self._visible_rules))
        for row, rule in enumerate(self._visible_rules):
            values = (
                _rule_summary(rule, self._shift_types, self._attribute_names),
                self._target_label(rule),
                dict(_STRENGTHS).get(rule.strength, rule.strength),
                "" if rule.priority is None else str(rule.priority),
                "有効" if rule.is_active else "無効",
                rule.constraint_rule_id,
            )
            for column, value in enumerate(values):
                cell = QTableWidgetItem(value)
                if column == 5:
                    cell.setData(Qt.ItemDataRole.UserRole, rule.constraint_rule_id)
                self.rules_table.setItem(row, column, cell)
        if selected_id is not None:
            for row, rule in enumerate(self._visible_rules):
                if rule.constraint_rule_id == selected_id:
                    self.rules_table.selectRow(row)
                    break
        self._update_rule_actions()

    def _selected_rule_id(self) -> str | None:
        item = self.rules_table.item(self.rules_table.currentRow(), 5)
        if item is None:
            return None
        value = item.data(Qt.ItemDataRole.UserRole)
        return None if value is None else str(value)

    def _selected_rule(self) -> ConstraintRule | None:
        identifier = self._selected_rule_id()
        return next(
            (rule for rule in self._all_rules if rule.constraint_rule_id == identifier),
            None,
        )

    def _target_label(self, rule: ConstraintRule) -> str:
        if rule.target_scope == "all":
            return "全員"
        if rule.target_id is None and rule.target_scope == "employment_category":
            return "雇用区分: 旧設定 (対象未指定)"
        names = {
            "employment_category": self._category_names,
            "attribute": self._attribute_names,
            "individual": self._target_names,
        }
        scope_label = dict(_SCOPES).get(rule.target_scope, rule.target_scope)
        return f"{scope_label}: {names[rule.target_scope].get(rule.target_id or '', '不明')}"

    def _update_rule_actions(self) -> None:
        index = next(
            (
                index
                for index, rule in enumerate(self._visible_rules)
                if rule.constraint_rule_id == self._selected_rule_id()
            ),
            -1,
        )
        selected = index >= 0
        self.edit_rule_button.setEnabled(selected)
        self.toggle_rule_button.setEnabled(selected)
        self.move_up_button.setEnabled(index > 0)
        self.move_down_button.setEnabled(selected and index < len(self._visible_rules) - 1)

    def _add_rule(self) -> None:
        rules = self._all_rules
        is_qualification = self._pending_shift_type_id is not None
        rule = ConstraintRule(
            str(uuid.uuid4()),
            "qualification" if is_qualification else "max_consecutive_days",
            "all",
            None,
            "required",
            None,
            True,
            max((item.display_order for item in rules), default=-1) + 1,
            None if is_qualification else 7,
            () if not is_qualification else (("shift_type", self._pending_shift_type_id or ""),),
        )
        self._show_rule_dialog(rule, is_new=True)

    def _edit_rule(self) -> None:
        rule = self._selected_rule()
        if rule is not None:
            self._show_rule_dialog(rule, is_new=False)

    def _show_rule_dialog(self, rule: ConstraintRule, *, is_new: bool) -> None:
        dialog = _ConstraintRuleDialog(self._service, rule, is_new=is_new, parent=self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            self._service.save_constraint_rule(dialog.value(), is_new=is_new)
            self._pending_shift_type_id = None
            self.reload()
        except ValueError as error:
            QMessageBox.warning(self, "制約ルールを保存できません", str(error))
        except Exception:
            logger.exception("制約ルールの保存に失敗しました。")
            QMessageBox.critical(self, "制約ルールを保存できません", "保存に失敗しました。")

    def _toggle_rule(self) -> None:
        rule = self._selected_rule()
        if rule is None:
            return
        try:
            self._service.save_constraint_rule(
                ConstraintRule(
                    rule.constraint_rule_id,
                    rule.rule_type,
                    rule.target_scope,
                    rule.target_id,
                    rule.strength,
                    rule.priority,
                    not rule.is_active,
                    rule.display_order,
                    rule.argument_integer,
                    rule.shift_type_refs,
                    rule.attribute_refs,
                )
            )
            self.reload()
        except ValueError as error:
            QMessageBox.warning(self, "制約ルールを更新できません", str(error))
        except Exception:
            logger.exception("制約ルールの状態変更に失敗しました。")
            QMessageBox.critical(self, "制約ルールを更新できません", "状態を変更できませんでした。")

    def _move_rule(self, direction: int) -> None:
        identifier = self._selected_rule_id()
        if identifier is None:
            return
        try:
            self._service.move_constraint_rule(identifier, direction)
            self.reload()
        except ValueError as error:
            QMessageBox.warning(self, "制約ルールを移動できません", str(error))
        except Exception:
            logger.exception("制約ルールの並べ替えに失敗しました。")
            QMessageBox.critical(self, "制約ルールを移動できません", "並べ替えに失敗しました。")

    def _build_warning_settings(self, parent: QWidget) -> None:
        layout = QVBoxLayout(parent)
        layout.addWidget(
            QLabel(
                "変形労働時間制の総枠は週の基準時間 × 暦日数 ÷ 7 で算出します。"
                "警告は法的な適合を保証しません。",
                parent,
            )
        )
        self.warning_checks: dict[str, QCheckBox] = {}
        self.warning_thresholds: dict[str, QLineEdit] = {}
        form = QFormLayout()
        for rule_type in (
            "variable_working_hours_total",
            "weekly_legal_holiday",
            "part_weekly_hours",
        ):
            checkbox = QCheckBox(_WARNING_LABELS[rule_type], parent)
            self.warning_checks[rule_type] = checkbox
            threshold = QLineEdit(parent)
            threshold.setPlaceholderText("時間/週")
            self.warning_thresholds[rule_type] = threshold
            if rule_type == "weekly_legal_holiday":
                threshold.setReadOnly(True)
                threshold.setPlaceholderText("アプリ設定の判定方式を使用")
            form.addRow(checkbox, threshold)
        layout.addLayout(form)
        self.holiday_mode_label = QLabel(parent)
        layout.addWidget(self.holiday_mode_label)
        save = QPushButton("警告設定を保存", parent)
        save.clicked.connect(self._save_warnings)
        layout.addWidget(save)
        layout.addStretch()

    def _load_warnings(self) -> None:
        try:
            rules = {item.rule_type: item for item in self._service.list_labor_law_warning_rules()}
            settings = self._service.get_settings()
        except Exception:
            logger.exception("労働基準法警告の設定を読み込めませんでした。")
            QMessageBox.critical(self, "警告設定を表示できません", "設定を読み込めませんでした。")
            return
        for rule_type, checkbox in self.warning_checks.items():
            rule = rules.get(rule_type)
            if rule is None:
                continue
            checkbox.setChecked(rule.is_active)
            self.warning_thresholds[rule_type].setText(rule.threshold_decimal or "")
        mode = "週 1 日" if settings.legal_holiday_mode == "weekly_one" else "4 週 4 日"
        if settings.four_week_start_date:
            mode += f" (起算日: {settings.four_week_start_date})"
        self.holiday_mode_label.setText(f"週の法定休日判定はアプリ設定を使用: {mode}")

    def _save_warnings(self) -> None:
        rules = tuple(
            LaborLawWarningRule(
                rule_type,
                checkbox.isChecked(),
                None
                if rule_type == "weekly_legal_holiday"
                else self.warning_thresholds[rule_type].text().strip(),
            )
            for rule_type, checkbox in self.warning_checks.items()
        )
        try:
            self._service.save_labor_law_warning_rules(rules)
            QMessageBox.information(self, "警告設定", "警告設定を保存しました。")
        except ValueError as error:
            QMessageBox.warning(self, "警告設定を保存できません", str(error))
        except Exception:
            logger.exception("労働基準法警告の設定保存に失敗しました。")
            QMessageBox.critical(self, "警告設定を保存できません", "保存に失敗しました。")


class _ConstraintRuleDialog(ScrollableDialog):
    def __init__(
        self,
        service: ShiftService,
        rule: ConstraintRule,
        *,
        is_new: bool,
        parent: QWidget,
    ) -> None:
        super().__init__(parent)
        self._service = service
        self._rule = rule
        self.setWindowTitle("制約ルールの編集")
        layout = scrollable_layout(self)
        form = QFormLayout()
        self.rule_type = QComboBox(self)
        for code, label in _RULE_TYPES:
            self.rule_type.addItem(label, code)
        self.scope = QComboBox(self)
        for code, label in _SCOPES:
            self.scope.addItem(label, code)
        self.target = QComboBox(self)
        self.strength = QComboBox(self)
        for code, label in _STRENGTHS:
            self.strength.addItem(label, code)
        self.priority = QSpinBox(self)
        self.priority.setRange(1, 3)
        self.is_active = QCheckBox("有効", self)
        self.argument = QSpinBox(self)
        self.argument.setRange(1, 99)
        self.argument_row = QLabel("", self)
        self.previous_shift = QComboBox(self)
        self.single_shift = QComboBox(self)
        self.following_box = _CheckList(self)
        self.member_attribute_box = _CheckList(self)
        self.single_attribute = QComboBox(self)
        self.source_attribute = QComboBox(self)
        self.required_attribute = QComboBox(self)
        prior_shift_ids = (
            set() if is_new else {identifier for _role, identifier in rule.shift_type_refs}
        )
        prior_attribute_ids = (
            set() if is_new else {identifier for _role, identifier in rule.attribute_refs}
        )
        self._shift_types = tuple(
            item
            for item in service.list_shift_types()
            if item.is_active or item.shift_type_id in prior_shift_ids
        )
        all_attributes = tuple(
            item for kind, _label in _ATTRIBUTES for item in service.list_attributes(kind)
        )
        self._all_attributes = tuple(
            item
            for item in all_attributes
            if item.is_active or item.attribute_id in prior_attribute_ids
        )
        _fill_shift_combo(self.previous_shift, self._shift_types)
        _fill_shift_combo(self.single_shift, self._shift_types)
        _fill_check_list(self.following_box, self._shift_types)
        _fill_check_list(self.member_attribute_box, self._all_attributes)
        _fill_attribute_combo(
            self.single_attribute,
            tuple(item for item in self._all_attributes if item.attribute_type == "qualification"),
        )
        _fill_attribute_combo(self.source_attribute, self._all_attributes)
        _fill_attribute_combo(self.required_attribute, self._all_attributes)
        selected_target_ids = (
            {rule.target_id} if not is_new and rule.target_id is not None else set()
        )
        self._target_options: dict[str, tuple[tuple[str, str], ...]] = {
            "employment_category": tuple(
                (item.employment_category_id, _active_label(item.name, item.is_active))
                for item in service.list_employment_categories()
                if item.is_active or item.employment_category_id in selected_target_ids
            ),
            "attribute": tuple(
                (item.attribute_id, _active_label(item.name, item.is_active))
                for item in all_attributes
                if item.is_active or item.attribute_id in selected_target_ids
            ),
            "individual": tuple(
                (
                    item.shift_target_id,
                    _active_label(
                        item.current_staff_name or item.staff_name_snapshot, item.is_active
                    ),
                )
                for item in service.list_shift_targets()
                if item.is_active or item.shift_target_id in selected_target_ids
            ),
        }
        form.addRow("種類", self.rule_type)
        form.addRow("対象範囲", self.scope)
        form.addRow("対象", self.target)
        form.addRow("強さ", self.strength)
        form.addRow("優先度", self.priority)
        form.addRow("", self.is_active)
        layout.addLayout(form)
        layout.addWidget(self.argument_row)
        layout.addWidget(self.argument)
        self.previous_group = _group("前日の勤務種類", self.previous_shift, self)
        self.single_shift_group = _group("勤務種類", self.single_shift, self)
        self.following_group = _group("翌日の勤務種類", self.following_box, self)
        self.single_attribute_group = _group("属性", self.single_attribute, self)
        self.member_attribute_group = _group("対象属性", self.member_attribute_box, self)
        self.source_attribute_group = _group("条件となる属性", self.source_attribute, self)
        self.required_attribute_group = _group("必要な属性", self.required_attribute, self)
        self.sequence_pattern = _SequencePatternEditor(self._shift_types, self)
        self.sequence_pattern_group = _group(
            "勤務パターン (各日1種類以上)", self.sequence_pattern, self
        )
        for group in (
            self.previous_group,
            self.single_shift_group,
            self.following_group,
            self.single_attribute_group,
            self.member_attribute_group,
            self.source_attribute_group,
            self.required_attribute_group,
            self.sequence_pattern_group,
        ):
            layout.addWidget(group)
        self.rule_type.currentIndexChanged.connect(self._update_fields)
        self.scope.currentIndexChanged.connect(self._update_target_options)
        self.strength.currentIndexChanged.connect(self._update_strength)
        self.rule_type.setCurrentIndex(self.rule_type.findData(rule.rule_type))
        self.scope.setCurrentIndex(self.scope.findData(rule.target_scope))
        self.strength.setCurrentIndex(self.strength.findData(rule.strength))
        self.priority.setValue(rule.priority or 1)
        self.is_active.setChecked(rule.is_active)
        self.argument.setValue(rule.argument_integer or 1)
        _select_data(self.target, rule.target_id)
        _select_data(
            self.previous_shift,
            next(
                (identifier for role, identifier in rule.shift_type_refs if role == "previous"),
                None,
            ),
        )
        _select_data(
            self.single_shift,
            next(
                (
                    identifier
                    for role, identifier in rule.shift_type_refs
                    if role in {"shift_type", "previous"}
                ),
                None,
            ),
        )
        self.following_box.set_selected(
            identifier for role, identifier in rule.shift_type_refs if role == "following"
        )
        self.sequence_pattern.set_steps(sequence_pattern_steps(rule))
        _select_data(
            self.single_attribute,
            next(
                (
                    identifier
                    for role, identifier in rule.attribute_refs
                    if role in {"attribute", "source"}
                ),
                None,
            ),
        )
        _select_data(
            self.source_attribute,
            next(
                (identifier for role, identifier in rule.attribute_refs if role == "source"), None
            ),
        )
        _select_data(
            self.required_attribute,
            next(
                (identifier for role, identifier in rule.attribute_refs if role == "required"),
                None,
            ),
        )
        self.member_attribute_box.set_selected(
            identifier for role, identifier in rule.attribute_refs if role == "member"
        )
        self._update_target_options()
        self._update_fields()
        self._update_strength()
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel,
            parent=self,
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def value(self) -> ConstraintRule:
        rule_type = str(self.rule_type.currentData())
        scope = str(self.scope.currentData())
        target_id = None if scope == "all" else self.target.currentData()
        strength = str(self.strength.currentData())
        priority = self.priority.value() if strength == "preferred" else None
        shift_refs: tuple[tuple[str, str], ...] = ()
        attr_refs: tuple[tuple[str, str], ...] = ()
        if rule_type in {"sequence", "sequence_forbidden"}:
            steps = self.sequence_pattern.steps()
            if len(steps) < 2 or len(steps) > 31 or any(not step for step in steps):
                raise ValueError("勤務パターンは各日に勤務種類を 1 種類以上指定してください。")
            uses_legacy_roles = bool(self._rule.shift_type_refs) and any(
                role == "previous" for role, _identifier in self._rule.shift_type_refs
            )
            if len(steps) == 2 and len(steps[0]) == 1 and uses_legacy_roles:
                shift_refs = tuple(("previous", identifier) for identifier in steps[0]) + tuple(
                    ("following", identifier) for identifier in steps[1]
                )
            else:
                shift_refs = tuple(
                    (f"step_{position}", shift_type_id)
                    for position, step in enumerate(steps)
                    for shift_type_id in step
                )
        elif rule_type == "max_consecutive_shift_type":
            shift_refs = (("shift_type", _selected_text(self.single_shift)),)
        elif rule_type == "qualification":
            shift_refs = (("shift_type", _selected_text(self.single_shift)),)
            attr_refs = (("attribute", _selected_text(self.single_attribute)),)
        elif rule_type == "combination_exclude":
            attr_refs = tuple(("member", item) for item in self.member_attribute_box.selected_ids())
        elif rule_type == "combination_include":
            attr_refs = (
                ("source", _selected_text(self.source_attribute)),
                ("required", _selected_text(self.required_attribute)),
            )
        return ConstraintRule(
            self._rule.constraint_rule_id,
            rule_type,
            scope,
            None if target_id is None else str(target_id),
            strength,
            priority,
            self.is_active.isChecked(),
            self._rule.display_order,
            self.argument.value()
            if rule_type
            in {
                "max_consecutive_days",
                "max_consecutive_shift_type",
                "combination_exclude",
            }
            else None,
            shift_refs,
            attr_refs,
        )

    def _update_target_options(self) -> None:
        scope = str(self.scope.currentData())
        self.target.clear()
        if scope == "all":
            self.target.setEnabled(False)
            return
        self.target.setEnabled(True)
        for identifier, label in self._target_options[scope]:
            self.target.addItem(label, identifier)
        _select_data(self.target, self._rule.target_id)

    def _update_fields(self) -> None:
        rule_type = str(self.rule_type.currentData())
        has_argument = rule_type in {
            "max_consecutive_days",
            "max_consecutive_shift_type",
            "combination_exclude",
        }
        self.argument_row.setVisible(has_argument)
        labels = {
            "max_consecutive_days": "最大連勤日数 (1〜99)",
            "max_consecutive_shift_type": "最大連続数 (1〜99)",
            "combination_exclude": "同席できる最大人数 (1〜99)",
        }
        self.argument_row.setText(labels.get(rule_type, ""))
        self.argument.setVisible(has_argument)
        sequence_rule = rule_type in {"sequence", "sequence_forbidden"}
        self.previous_group.setVisible(False)
        self.following_group.setVisible(False)
        self.sequence_pattern_group.setVisible(sequence_rule)
        self.single_shift_group.setVisible(
            rule_type in {"max_consecutive_shift_type", "qualification"}
        )
        self.single_attribute_group.setVisible(rule_type == "qualification")
        self.member_attribute_group.setVisible(rule_type == "combination_exclude")
        self.source_attribute_group.setVisible(rule_type == "combination_include")
        self.required_attribute_group.setVisible(rule_type == "combination_include")
        self.strength.setEnabled(rule_type != "qualification")
        if rule_type == "qualification":
            self.strength.setCurrentIndex(self.strength.findData("required"))

    def _update_strength(self) -> None:
        preferred = self.strength.currentData() == "preferred"
        self.priority.setEnabled(preferred)


class _CheckList(QWidget):
    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self._checks: dict[str, QCheckBox] = {}
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)

    def add(self, identifier: str, label: str, checked: bool = False) -> None:
        check = QCheckBox(label, self)
        check.setChecked(checked)
        self._checks[identifier] = check
        self._layout.addWidget(check)

    def selected_ids(self) -> tuple[str, ...]:
        return tuple(identifier for identifier, check in self._checks.items() if check.isChecked())

    def set_selected(self, identifiers: Iterable[str]) -> None:
        selected = set(identifiers)
        for identifier, check in self._checks.items():
            check.setChecked(identifier in selected)


class _SequencePatternEditor(QWidget):
    def __init__(self, shift_types: tuple[ShiftType, ...], parent: QWidget) -> None:
        super().__init__(parent)
        self._shift_types = shift_types
        self._step_checks: list[_CheckList] = []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self._steps_layout = QVBoxLayout()
        self._steps_layout.setContentsMargins(0, 0, 0, 0)
        layout.addLayout(self._steps_layout)
        actions = QHBoxLayout()
        self.add_step_button = QPushButton("1日追加", self)
        self.remove_step_button = QPushButton("末尾を削除", self)
        self.add_step_button.clicked.connect(self._add_step)
        self.remove_step_button.clicked.connect(self._remove_step)
        actions.addWidget(self.add_step_button)
        actions.addWidget(self.remove_step_button)
        actions.addStretch()
        layout.addLayout(actions)
        self.set_steps(())

    def steps(self) -> tuple[tuple[str, ...], ...]:
        return tuple(checks.selected_ids() for checks in self._step_checks)

    def set_steps(self, steps: tuple[tuple[str, ...], ...]) -> None:
        while self._steps_layout.count():
            item = self._steps_layout.takeAt(0)
            widget = item.widget() if item is not None else None
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        self._step_checks = []
        source = steps or ((), ())
        for step in source:
            self._create_step(step)
        self._update_buttons()

    def _create_step(self, selected: tuple[str, ...]) -> None:
        checks = _CheckList(self)
        _fill_check_list(checks, self._shift_types)
        checks.set_selected(selected)
        group = QGroupBox(f"{len(self._step_checks) + 1} 日目", self)
        group_layout = QVBoxLayout(group)
        group_layout.addWidget(checks)
        self._steps_layout.addWidget(group)
        self._step_checks.append(checks)

    def _add_step(self) -> None:
        if len(self._step_checks) >= 31:
            return
        self._create_step(())
        self._update_buttons()

    def _remove_step(self) -> None:
        if len(self._step_checks) <= 2:
            return
        item = self._steps_layout.takeAt(self._steps_layout.count() - 1)
        widget = item.widget() if item is not None else None
        if widget is not None:
            widget.deleteLater()
        self._step_checks.pop()
        self._update_buttons()

    def _update_buttons(self) -> None:
        self.add_step_button.setEnabled(len(self._step_checks) < 31)
        self.remove_step_button.setEnabled(len(self._step_checks) > 2)


def _fill_shift_combo(combo: QComboBox, shift_types: tuple[ShiftType, ...]) -> None:
    for item in shift_types:
        combo.addItem(_active_label(item.name, item.is_active), item.shift_type_id)


def _fill_check_list(checks: _CheckList, values: tuple[ShiftType | Attribute, ...]) -> None:
    for item in values:
        checks.add(
            item.shift_type_id if isinstance(item, ShiftType) else item.attribute_id,
            _active_label(item.name, item.is_active),
        )


def _fill_attribute_combo(combo: QComboBox, attributes: tuple[Attribute, ...]) -> None:
    for item in attributes:
        combo.addItem(
            f"{dict(_ATTRIBUTES).get(item.attribute_type, item.attribute_type)}: "
            f"{_active_label(item.name, item.is_active)}",
            item.attribute_id,
        )


def _group(title: str, widget: QWidget, parent: QWidget) -> QGroupBox:
    group = QGroupBox(title, parent)
    layout = QVBoxLayout(group)
    layout.addWidget(widget)
    return group


def _select_data(combo: QComboBox, data: object) -> None:
    if data is not None:
        index = combo.findData(data)
        if index >= 0:
            combo.setCurrentIndex(index)


def _selected_text(combo: QComboBox) -> str:
    value = combo.currentData()
    return "" if value is None else str(value)


def _active_label(name: str, is_active: bool) -> str:
    return name if is_active else f"{name} (無効)"


def _rule_summary(
    rule: ConstraintRule,
    shift_types: dict[str, ShiftType],
    attribute_names: dict[str, str],
) -> str:
    labels = dict(_RULE_TYPES)
    if rule.rule_type in {"sequence", "sequence_forbidden"}:
        pattern = " → ".join(
            "/".join(
                shift_types[identifier].name for identifier in step if identifier in shift_types
            )
            for step in sequence_pattern_steps(rule)
        )
        shift_names = [pattern] if pattern else []
    else:
        shift_names = [
            shift_types[identifier].name
            for _role, identifier in rule.shift_type_refs
            if identifier in shift_types
        ]
    attrs = [
        attribute_names[identifier]
        for _role, identifier in rule.attribute_refs
        if identifier in attribute_names
    ]
    details = "、".join((*shift_names, *attrs))
    if rule.argument_integer is not None:
        details = f"{details} ({rule.argument_integer})" if details else str(rule.argument_integer)
    return labels.get(rule.rule_type, rule.rule_type) + (f": {details}" if details else "")
