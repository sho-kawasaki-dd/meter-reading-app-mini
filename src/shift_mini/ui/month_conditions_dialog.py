from __future__ import annotations

import logging
from collections.abc import Callable

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QWidget,
)

from shift_mini.core.master_contracts import MonthlyConditions
from shift_mini.ui import ScrollableDialog, scrollable_layout

logger = logging.getLogger(__name__)
SaveMonthlyConditions = Callable[[MonthlyConditions], None]


class MonthConditionsDialog(ScrollableDialog):
    def __init__(
        self,
        target_name: str,
        values: MonthlyConditions,
        on_save: SaveMonthlyConditions,
        parent: QWidget,
    ) -> None:
        super().__init__(parent)
        self._values = values
        self._on_save = on_save
        self.setWindowTitle(f"{target_name}の月間条件")
        self.resize(560, 700)
        layout = scrollable_layout(self)
        self._form = QFormLayout()
        form = self._form
        self.controls: dict[str, QWidget] = {}
        self._add_boolean("regular_hours_range_enabled", "就業時間の下限〜上限を使用")
        self._add_text("regular_hours_min", "就業時間の下限")
        self._add_text("regular_hours_max", "就業時間の上限")
        self._add_boolean("regular_hours_target_enabled", "就業時間の目標値と許容幅を使用")
        self._add_choice(
            "hours_target_source",
            "就業時間目標",
            (("calendar", "年度カレンダーの月別値"), ("fixed", "この月の固定値")),
        )
        self._add_text("regular_hours_target", "この月の就業時間目標")
        self._add_text("regular_hours_tolerance", "就業時間の許容幅")
        self._add_boolean("regular_days_range_enabled", "就業日数の下限〜上限を使用")
        self._add_text("regular_days_min", "就業日数の下限")
        self._add_text("regular_days_max", "就業日数の上限")
        self._add_boolean("fixed_days_off_enabled", "公休数の固定値を使用")
        self._add_choice(
            "days_off_source",
            "公休数",
            (("calendar", "年度カレンダーの月別値"), ("fixed", "この月の固定値")),
        )
        self._add_text("fixed_days_off", "この月の公休数")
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
        layout.addLayout(form)
        layout.addWidget(QLabel("時間は 0 以上、分単位に割り切れる数値で入力してください。"))
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel,
            parent=self,
        )
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._load_values(values)
        self._check_box("regular_hours_range_enabled").toggled.connect(self._update_fields)
        self._check_box("regular_hours_target_enabled").toggled.connect(self._update_fields)
        self._check_box("regular_days_range_enabled").toggled.connect(self._update_fields)
        self._check_box("fixed_days_off_enabled").toggled.connect(self._update_fields)
        self._combo_box("hours_target_source").currentIndexChanged.connect(self._update_fields)
        self._combo_box("days_off_source").currentIndexChanged.connect(self._update_fields)
        self._update_fields()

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

    def _update_fields(self, *_: object) -> None:
        regular = self._values.condition_type == "regular"
        regular_keys = {
            "regular_hours_range_enabled",
            "regular_hours_min",
            "regular_hours_max",
            "regular_hours_target_enabled",
            "hours_target_source",
            "regular_hours_target",
            "regular_hours_tolerance",
            "regular_days_range_enabled",
            "regular_days_min",
            "regular_days_max",
            "fixed_days_off_enabled",
            "days_off_source",
            "fixed_days_off",
            "condition_strength",
            "public_work_auto_assignment",
            "monthly_public_work_limit",
        }
        for key, control in self.controls.items():
            visible = regular if key in regular_keys else not regular
            control.setVisible(visible)
            label = self._form.labelForField(control)
            if label is not None:
                label.setVisible(visible)

        enabled = {
            "regular_hours_min": self._checked("regular_hours_range_enabled"),
            "regular_hours_max": self._checked("regular_hours_range_enabled"),
            "hours_target_source": self._checked("regular_hours_target_enabled"),
            "regular_hours_target": self._checked("regular_hours_target_enabled")
            and self._choice("hours_target_source") == "fixed",
            "regular_hours_tolerance": self._checked("regular_hours_target_enabled"),
            "regular_days_min": self._checked("regular_days_range_enabled"),
            "regular_days_max": self._checked("regular_days_range_enabled"),
            "days_off_source": self._checked("fixed_days_off_enabled"),
            "fixed_days_off": self._checked("fixed_days_off_enabled")
            and self._choice("days_off_source") == "fixed",
        }
        for key, is_enabled in enabled.items():
            self.controls[key].setEnabled(is_enabled)

    def _checked(self, key: str) -> bool:
        return self._check_box(key).isChecked()

    def _check_box(self, key: str) -> QCheckBox:
        control = self.controls[key]
        if not isinstance(control, QCheckBox):
            raise TypeError(f"{key} の入力部品が不正です。")
        return control

    def _choice(self, key: str) -> str:
        control = self._combo_box(key)
        value = control.currentData()
        if not isinstance(value, str):
            raise ValueError(f"{key} の選択値が不正です。")
        return value

    def _combo_box(self, key: str) -> QComboBox:
        control = self.controls[key]
        if not isinstance(control, QComboBox):
            raise TypeError(f"{key} の入力部品が不正です。")
        return control

    def _text(self, key: str) -> str | None:
        control = self.controls[key]
        if not isinstance(control, QLineEdit):
            raise TypeError(f"{key} の入力部品が不正です。")
        return control.text().strip() or None

    def _integer(self, key: str, label: str) -> int | None:
        value = self._text(key)
        if value is None:
            return None
        try:
            return int(value)
        except ValueError as error:
            raise ValueError(f"{label}は整数で入力してください。") from error

    def _read_values(self) -> MonthlyConditions:
        if self._values.condition_type == "regular":
            hours_range = self._checked("regular_hours_range_enabled")
            hours_target = self._checked("regular_hours_target_enabled")
            days_range = self._checked("regular_days_range_enabled")
            days_off = self._checked("fixed_days_off_enabled")
            return MonthlyConditions(
                condition_type="regular",
                regular_hours_range_enabled=hours_range,
                regular_hours_min=self._text("regular_hours_min") if hours_range else None,
                regular_hours_max=self._text("regular_hours_max") if hours_range else None,
                regular_hours_target_enabled=hours_target,
                regular_hours_target=self._text("regular_hours_target")
                if hours_target and self._choice("hours_target_source") == "fixed"
                else None,
                regular_hours_tolerance=self._text("regular_hours_tolerance")
                if hours_target
                else None,
                regular_days_range_enabled=days_range,
                regular_days_min=self._integer("regular_days_min", "就業日数の下限")
                if days_range
                else None,
                regular_days_max=self._integer("regular_days_max", "就業日数の上限")
                if days_range
                else None,
                fixed_days_off_enabled=days_off,
                fixed_days_off=self._integer("fixed_days_off", "公休数")
                if days_off and self._choice("days_off_source") == "fixed"
                else None,
                days_off_source=self._choice("days_off_source"),
                hours_target_source=self._choice("hours_target_source"),
                condition_strength=self._choice("condition_strength"),
                public_work_auto_assignment=self._checked("public_work_auto_assignment"),
                monthly_public_work_limit=self._integer(
                    "monthly_public_work_limit", "月間公出上限"
                ),
            )
        return MonthlyConditions(
            condition_type="part",
            days_off_source="calendar",
            hours_target_source="calendar",
            condition_strength="preferred",
            public_work_auto_assignment=False,
            part_method=self._choice("part_method"),
            part_monthly_hours_limit=self._text("part_monthly_hours_limit"),
            part_weekly_hours_limit=self._text("part_weekly_hours_limit"),
        )

    def _save(self) -> None:
        try:
            self._on_save(self._read_values())
            self.accept()
        except ValueError as error:
            QMessageBox.warning(self, "月間条件を保存できません", str(error))
        except Exception:
            logger.exception("月の月間条件保存に失敗しました。")
            QMessageBox.critical(
                self, "月間条件を保存できません", "予期しないエラーが発生しました。"
            )
