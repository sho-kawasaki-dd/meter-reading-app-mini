from __future__ import annotations

import json
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QPlainTextEdit,
    QTableWidget,
    QTableWidgetItem,
    QWidget,
)

from shift_mini.core.common_settings import CommonStaff
from shift_mini.core.confirmation_contracts import (
    ConfirmationPreview,
    VersionHistoryEntry,
    VersionReference,
)
from shift_mini.core.master_contracts import ShiftType
from shift_mini.core.month_contracts import ShiftMonthTarget
from shift_mini.core.support_contracts import SupportSlot
from shift_mini.ui import ScrollableDialog, scrollable_layout

_CATEGORY_LABELS = {
    "integrity": "データ整合性",
    "required": "必須条件",
    "preferred": "努力目標",
    "effort": "努力目標",
    "warning": "警告",
}
_CHANGE_LABELS = {"added": "追加", "updated": "変更", "cancelled": "中止"}


class ConfirmationDialog(ScrollableDialog):
    integrity_issue_selected = Signal(int)

    def __init__(
        self,
        preview: ConfirmationPreview,
        *,
        staff: tuple[CommonStaff, ...],
        preferred_staff_id: str | None,
        targets: tuple[ShiftMonthTarget, ...],
        shift_types: tuple[ShiftType, ...],
        attribute_names: dict[str, str],
        support_slots: tuple[SupportSlot, ...],
        is_revision: bool,
        parent: QWidget,
    ) -> None:
        super().__init__(parent)
        self._preview = preview
        self._is_revision = is_revision
        self.setWindowTitle("変更の確定" if is_revision else "月間シフトの確定")
        layout = scrollable_layout(self)
        layout.addWidget(self._summary_label(preview))
        layout.addWidget(QLabel("問題の一覧", self))
        self.issue_table = QTableWidget(0, 5, self)
        self.issue_table.setHorizontalHeaderLabels(("区分", "ルール", "対象", "日付", "内容"))
        self.issue_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.issue_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.issue_table.horizontalHeader().setStretchLastSection(True)
        for index, issue in enumerate(preview.evaluation.issues):
            row = self.issue_table.rowCount()
            self.issue_table.insertRow(row)
            values = (
                _CATEGORY_LABELS.get(issue.category, issue.category),
                issue.rule_id or "—",
                issue.target_id or "全体",
                issue.date or "—",
                issue.message,
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setData(Qt.ItemDataRole.UserRole, index)
                self.issue_table.setItem(row, column, item)
        self.issue_table.cellClicked.connect(self._issue_clicked)
        layout.addWidget(self.issue_table)

        shortage_points = tuple(item for item in preview.evaluation.staffing if item.shortage > 0)
        layout.addWidget(QLabel(f"不足区間: {len(shortage_points)} 件", self))
        self.shortage_table = QTableWidget(len(shortage_points), 4, self)
        self.shortage_table.setHorizontalHeaderLabels(("日付", "区間", "対象", "不足人数"))
        self.shortage_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.shortage_table.horizontalHeader().setStretchLastSection(True)
        for row, point in enumerate(shortage_points):
            start_minute = point.interval_index * 30
            end_minute = start_minute + 30
            values = (
                point.date,
                f"{start_minute // 60:02}:{start_minute % 60:02}〜"
                f"{end_minute // 60:02}:{end_minute % 60:02}",
                "一般"
                if point.attribute_id is None
                else attribute_names.get(point.attribute_id, point.attribute_id),
                str(point.shortage),
            )
            for column, value in enumerate(values):
                self.shortage_table.setItem(row, column, QTableWidgetItem(value))
        layout.addWidget(self.shortage_table)

        unconfirmed_slots = tuple(item for item in support_slots if item.status == "unconfirmed")
        if unconfirmed_slots:
            layout.addWidget(QLabel("未確定の受入応援枠と対象区間", self))
            self.unconfirmed_table = QTableWidget(len(unconfirmed_slots), 3, self)
            self.unconfirmed_table.setHorizontalHeaderLabels(
                ("日付・時間帯", "人数・派遣元", "対象区間")
            )
            self.unconfirmed_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
            self.unconfirmed_table.horizontalHeader().setStretchLastSection(True)
            for row, slot in enumerate(unconfirmed_slots):
                slot_start = _time_minutes(slot.start_time)
                slot_end = _time_minutes(slot.end_time)
                intervals = {
                    point.interval_index
                    for point in preview.evaluation.staffing
                    if point.date == slot.slot_date
                    and point.unconfirmed_support > 0
                    and max(slot_start, point.interval_index * 30)
                    < min(slot_end, (point.interval_index + 1) * 30)
                }
                interval_text = "、".join(_interval_label(index) for index in sorted(intervals))
                values = (
                    f"{slot.slot_date} {slot.start_time}〜{slot.end_time}",
                    f"{slot.staff_count} 人・{slot.source_name}",
                    interval_text or "基準必要人数がない区間",
                )
                for column, value in enumerate(values):
                    self.unconfirmed_table.setItem(row, column, QTableWidgetItem(value))
            layout.addWidget(self.unconfirmed_table)

        shift_names = {item.shift_type_id: item.name for item in shift_types}
        staff_names = {item.staff_id: item.display_name for item in staff}
        target_names_by_month_id = {
            item.shift_month_target_id: staff_names.get(item.staff_id, item.staff_name_snapshot)
            for item in targets
        }
        if is_revision:
            layout.addWidget(QLabel("割当の変更", self))
            self.assignment_changes = QTableWidget(len(preview.assignment_changes), 4, self)
            self.assignment_changes.setHorizontalHeaderLabels(
                ("対象者", "日付", "変更前", "変更後")
            )
            self.assignment_changes.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
            self.assignment_changes.horizontalHeader().setStretchLastSection(True)
            for row, change in enumerate(preview.assignment_changes):
                target_id = str(change["shift_month_target_id"])
                before = change["before_shift_type_id"]
                after = change["after_shift_type_id"]
                values = (
                    target_names_by_month_id.get(target_id, target_id),
                    str(change["assignment_date"]),
                    _shift_label(before, shift_names),
                    _shift_label(after, shift_names),
                )
                for column, value in enumerate(values):
                    self.assignment_changes.setItem(row, column, QTableWidgetItem(value))
            layout.addWidget(self.assignment_changes)
            layout.addWidget(QLabel("受入応援枠の変更", self))
            self.support_changes = QTableWidget(len(preview.support_changes), 3, self)
            self.support_changes.setHorizontalHeaderLabels(("枠", "変更", "変更前 → 変更後"))
            self.support_changes.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
            self.support_changes.horizontalHeader().setStretchLastSection(True)
            for row, change in enumerate(preview.support_changes):
                values = (
                    str(change["support_slot_id"]),
                    _CHANGE_LABELS.get(str(change["change_type"]), str(change["change_type"])),
                    f"{_format_support(change.get('before'))} → "
                    f"{_format_support(change.get('after'))}",
                )
                for column, value in enumerate(values):
                    self.support_changes.setItem(row, column, QTableWidgetItem(value))
            layout.addWidget(self.support_changes)

        form = QFormLayout()
        self.staff_combo = QComboBox(self)
        self.staff_combo.addItem("操作者を選択してください", None)
        for member in staff:
            self.staff_combo.addItem(member.display_name, member.staff_id)
        self.staff_combo.setCurrentIndex(max(0, self.staff_combo.findData(preferred_staff_id)))
        form.addRow("操作者", self.staff_combo)
        self.change_reason = QPlainTextEdit(self)
        self.required_reason = QPlainTextEdit(self)
        self.unconfirmed_reason = QPlainTextEdit(self)
        if is_revision:
            form.addRow("変更理由", self.change_reason)
        else:
            self.change_reason.hide()
        if preview.required_violation_count:
            form.addRow("必須条件違反の理由", self.required_reason)
        else:
            self.required_reason.hide()
        if preview.unconfirmed_support_count:
            form.addRow("未確定応援を含める理由", self.unconfirmed_reason)
        else:
            self.unconfirmed_reason.hide()
        layout.addLayout(form)
        layout.addWidget(QLabel("労働基準法の警告は、法的な適合を保証しません。", self))
        self.validation_label = QLabel(self)
        self.validation_label.setWordWrap(True)
        layout.addWidget(self.validation_label)
        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            parent=self,
        )
        self.confirm_button = self.buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.confirm_button.setText("変更を確定" if is_revision else "確定")
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("戻る")
        self.buttons.accepted.connect(self._accept_if_valid)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        self.staff_combo.currentIndexChanged.connect(self._update_validation)
        self.change_reason.textChanged.connect(self._update_validation)
        self.required_reason.textChanged.connect(self._update_validation)
        self.unconfirmed_reason.textChanged.connect(self._update_validation)
        self._update_validation()

    def confirmed_by_staff_id(self) -> str | None:
        value = self.staff_combo.currentData()
        return value if isinstance(value, str) else None

    def change_reason_value(self) -> str | None:
        return self.change_reason.toPlainText().strip() if self._is_revision else None

    def required_reason_value(self) -> str | None:
        return (
            self.required_reason.toPlainText().strip()
            if self._preview.required_violation_count
            else None
        )

    def unconfirmed_reason_value(self) -> str | None:
        return (
            self.unconfirmed_reason.toPlainText().strip()
            if self._preview.unconfirmed_support_count
            else None
        )

    def _summary_label(self, preview: ConfirmationPreview) -> QLabel:
        lines = [
            f"必須条件違反: {preview.required_violation_count} 件",
            f"警告: {preview.warning_count} 件",
            f"不足区間: {preview.shortage_interval_count} 件",
            f"未確定の受入応援: {preview.unconfirmed_support_count} 件",
        ]
        if preview.previous_month_unconfirmed:
            lines.append("前月未確定です。")
        if preview.integrity_issues:
            lines.append(
                "データ整合性違反があるため確定できません。該当行を選ぶと対象へ移動します。"
            )
        if self._is_revision:
            lines.extend(
                (
                    f"割当変更: {len(preview.assignment_changes)} 件",
                    f"受入応援枠変更: {len(preview.support_changes)} 件",
                )
            )
        label = QLabel("　".join(lines), self)
        label.setWordWrap(True)
        return label

    def _issue_clicked(self, row: int, _column: int) -> None:
        item = self.issue_table.item(row, 0)
        if item is None:
            return
        index = item.data(Qt.ItemDataRole.UserRole)
        if type(index) is int:
            self.integrity_issue_selected.emit(index)

    def _update_validation(self, *_args: object) -> None:
        missing: list[str] = []
        if self.confirmed_by_staff_id() is None:
            missing.append("操作者")
        if self._preview.integrity_issues:
            missing.append("データ整合性違反の解消")
        if (
            self._is_revision
            and not self._preview.assignment_changes
            and not self._preview.support_changes
        ):
            missing.append("確定版からの割当または受入応援枠の変更")
        for label, required, editor in (
            ("変更理由", self._is_revision, self.change_reason),
            (
                "必須条件違反の理由",
                bool(self._preview.required_violation_count),
                self.required_reason,
            ),
            (
                "未確定応援を含める理由",
                bool(self._preview.unconfirmed_support_count),
                self.unconfirmed_reason,
            ),
        ):
            if not required:
                continue
            value = editor.toPlainText().strip()
            if not 1 <= len(value) <= 2000:
                missing.append(f"{label} (1〜2,000 文字)")
        self.validation_label.setText("入力してください: " + "、".join(missing) if missing else "")
        self.confirm_button.setEnabled(not missing)

    def _accept_if_valid(self) -> None:
        self._update_validation()
        if self.confirm_button.isEnabled():
            self.accept()


class VersionHistoryDialog(ScrollableDialog):
    def __init__(
        self,
        history: tuple[VersionHistoryEntry, ...],
        *,
        timezone_name: str,
        month_labels: dict[str, str],
        shift_types: tuple[ShiftType, ...],
        parent: QWidget,
    ) -> None:
        super().__init__(parent)
        self._history = history
        self._timezone = ZoneInfo(timezone_name)
        self._month_labels = month_labels
        self._shift_names = {item.shift_type_id: item.name for item in shift_types}
        self.setWindowTitle("版の履歴")
        layout = scrollable_layout(self)
        self.table = QTableWidget(len(history), 6, self)
        self.table.setHorizontalHeaderLabels(
            ("版", "確定日時", "操作者", "割当変更", "応援枠変更", "必須違反")
        )
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.horizontalHeader().setStretchLastSection(True)
        for row, entry in enumerate(history):
            values = (
                str(entry.version),
                _local_timestamp(entry.confirmed_at, self._timezone),
                entry.confirmed_by_name_snapshot,
                str(len(entry.assignment_changes)),
                str(len(entry.support_changes)),
                str(entry.required_violation_count),
            )
            for column, value in enumerate(values):
                self.table.setItem(row, column, QTableWidgetItem(value))
        layout.addWidget(self.table)
        self.details = QPlainTextEdit(self)
        self.details.setReadOnly(True)
        layout.addWidget(self.details)
        self.table.cellClicked.connect(self._show_version)
        if history:
            self._show_version(0, 0)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, parent=self)
        buttons.rejected.connect(self.reject)
        buttons.button(QDialogButtonBox.StandardButton.Close).setText("閉じる")
        layout.addWidget(buttons)

    def _show_version(self, row: int, _column: int) -> None:
        if not 0 <= row < len(self._history):
            return
        entry = self._history[row]
        lines = [
            f"版 {entry.version}",
            f"確定日時: {_local_timestamp(entry.confirmed_at, self._timezone)}",
            f"操作者: {entry.confirmed_by_name_snapshot}",
            f"変更理由: {entry.change_reason or '—'}",
            f"必須条件違反の理由: {entry.required_violation_reason or '—'}",
            f"未確定応援の理由: {entry.unconfirmed_support_reason or '—'}",
            f"前月参照: {_reference_label(entry.previous_reference, self._month_labels)}",
            f"翌月参照: {_reference_label(entry.next_reference, self._month_labels)}",
            "",
            "割当の変更:",
        ]
        if entry.assignment_changes:
            for change in entry.assignment_changes:
                lines.append(
                    f"- {change.staff_name_snapshot} {change.assignment_date}: "
                    f"{_shift_label(change.before_shift_type_id, self._shift_names)} → "
                    f"{_shift_label(change.after_shift_type_id, self._shift_names)}"
                )
        else:
            lines.append("- なし")
        lines.extend(("", "受入応援枠の変更:"))
        if entry.support_changes:
            for change in entry.support_changes:
                lines.append(
                    f"- {_CHANGE_LABELS.get(change.change_type, change.change_type)} "
                    f"{change.support_slot_id}: {_format_support_json(change.before_json)} → "
                    f"{_format_support_json(change.after_json)}"
                )
        else:
            lines.append("- なし")
        lines.extend(("", "確定時の評価結果 (記録):"))
        try:
            evaluation = json.loads(entry.evaluation_json)
        except json.JSONDecodeError:
            evaluation = {}
        if isinstance(evaluation, dict):
            issues = evaluation.get("issues")
            if isinstance(issues, dict):
                for category in ("required", "preferred", "warning"):
                    values = issues.get(category)
                    if not isinstance(values, list):
                        continue
                    for issue in values:
                        if isinstance(issue, dict):
                            lines.append(
                                f"- {_CATEGORY_LABELS.get(category, category)}: "
                                f"{issue.get('date') or '—'} {issue.get('message', '')}"
                            )
        self.details.setPlainText("\n".join(lines))


def _interval_label(index: int) -> str:
    start = index * 30
    end = start + 30
    return f"{start // 60:02}:{start % 60:02}〜{end // 60:02}:{end % 60:02}"


def _time_minutes(value: str) -> int:
    hour, minute = (int(part) for part in value.split(":"))
    return hour * 60 + minute


def _shift_label(identifier: object, names: dict[str, str]) -> str:
    if identifier is None:
        return "未割当"
    value = str(identifier)
    return names.get(value, value)


def _format_support(value: object) -> str:
    if value is None:
        return "なし"
    if not isinstance(value, dict):
        return "記録あり"
    slot = value.get("slot")
    if not isinstance(slot, dict):
        return "記録あり"
    return _format_support_fields(slot)


def _format_support_json(value: str | None) -> str:
    if value is None:
        return "なし"
    try:
        parsed: object = json.loads(value)
    except json.JSONDecodeError:
        return "記録あり"
    return _format_support(parsed)


def _format_support_fields(slot: dict[str, object]) -> str:
    return (
        f"{slot.get('slot_date', '日付不明')} "
        f"{slot.get('start_time', '')}〜{slot.get('end_time', '')} "
        f"{slot.get('staff_count', '?')} 人 "
        f"{slot.get('source_name', '')} ({slot.get('status', '')})"
    )


def _local_timestamp(value: str, timezone: ZoneInfo) -> str:
    normalized = value.replace("Z", "+00:00")
    parsed = datetime.fromisoformat(normalized)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(timezone).strftime("%Y-%m-%d %H:%M:%S")


def _reference_label(
    reference: VersionReference | None,
    month_labels: dict[str, str],
) -> str:
    if reference is None:
        return "未確定"
    month = month_labels.get(reference.shift_month_id, reference.shift_month_id)
    return f"{month} 版 {reference.version}"
