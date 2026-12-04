"""測定定義の連動設定・解除をプレビューして確定する。"""

from __future__ import annotations

from datetime import tzinfo

from PySide6.QtCore import QSignalBlocker, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDateEdit,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from meter_reading_mini.app_context import AppContext
from meter_reading_mini.core.contract_models import ReadingCycle
from meter_reading_mini.core.errors import DomainError, ValidationError
from meter_reading_mini.core.measurement_definition_link_service import (
    MeasurementDefinitionLinkChange,
    MeasurementDefinitionLinkPreview,
)
from meter_reading_mini.core.meter_reading_sync_repositories import (
    MeasurementDefinitionLinkRecord,
    MeasurementDefinitionRecord,
)
from meter_reading_mini.ui.error_handling import run_guarded
from meter_reading_mini.ui.staff_selection_memory import StaffSelectionMemory
from meter_reading_mini.ui.widgets.form_helpers import python_date, qdate, selected_value
from meter_reading_mini.ui.widgets.master_common import confirm
from meter_reading_mini.ui.widgets.staff_combo import StaffComboBox

_DAILY_CYCLES = {
    ReadingCycle.DAILY_1X,
    ReadingCycle.DAILY_2X,
    ReadingCycle.DAILY_3X,
}
_ACTION_LABELS = {
    "copy_source_to_linked": "主定義の結果を連動定義へ書き写す",
    "mark_linked_source": "一致する既存結果に連動元を記録する",
    "copy_linked_to_source": "連動定義の結果を主定義へ移して両方を連動させる",
    "none": "両方に結果がないため変更しない",
}


class MeasurementDefinitionLinkDialog(QDialog):
    saved = Signal()

    def __init__(
        self,
        services: AppContext,
        linked_definition: MeasurementDefinitionRecord,
        staff_memory: StaffSelectionMemory,
        parent: QWidget | None = None,
        *,
        unlink: bool = False,
    ) -> None:
        super().__init__(parent)
        if linked_definition.generation_start_date is None:
            raise ValidationError("連動定義の生成開始日がありません。")
        self._services = services
        self._linked_definition = linked_definition
        self._unlink = unlink
        self._previewed: (
            tuple[MeasurementDefinitionLinkChange, MeasurementDefinitionLinkPreview] | None
        ) = None
        self.setWindowTitle("連動の解除" if unlink else "連動の設定")
        self.resize(760, 620)

        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.definition_label = QLabel(
            f"{linked_definition.display_name or linked_definition.measurement_definition_id} "
            f"[{linked_definition.measurement_definition_id}]"
        )
        self.definition_label.setWordWrap(True)
        form.addRow("連動定義", self.definition_label)
        self.source_combo = QComboBox()
        self.source_combo.setObjectName("definitionLinkSource")
        self.source_combo.addItem("主定義を選択してください", "")
        self.source_combo.setVisible(not unlink)
        if not unlink:
            form.addRow("主定義", self.source_combo)
        self.effective_date = QDateEdit()
        self.effective_date.setObjectName("definitionLinkEffectiveDate")
        self.effective_date.setCalendarPopup(True)
        self.effective_date.setDisplayFormat("yyyy/MM/dd")
        self.effective_date.setDate(
            qdate(max(linked_definition.generation_start_date, services.current_datetime().date()))
        )
        form.addRow("適用開始日", self.effective_date)
        self.staff_combo = StaffComboBox(services.staff, staff_memory)
        self.staff_combo.setObjectName("definitionLinkStaff")
        form.addRow("担当者", self.staff_combo)
        self.reason_edit = QLineEdit()
        self.reason_edit.setObjectName("definitionLinkReason")
        form.addRow("理由（任意）", self.reason_edit)
        layout.addLayout(form)

        self.excluded_text = QPlainTextEdit()
        self.excluded_text.setObjectName("definitionLinkExcludedCandidates")
        self.excluded_text.setReadOnly(True)
        self.excluded_text.setMaximumHeight(120)
        if not unlink:
            layout.addWidget(QLabel("候補外の測定定義と理由"))
            layout.addWidget(self.excluded_text)

        self.preview_button = QPushButton("プレビュー")
        self.apply_button = QPushButton("プレビューを確定")
        self.apply_button.setEnabled(False)
        self.preview_text = QPlainTextEdit()
        self.preview_text.setObjectName("definitionLinkPreview")
        self.preview_text.setReadOnly(True)
        self.preview_text.setMinimumHeight(180)
        layout.addWidget(self.preview_text)
        buttons = QHBoxLayout()
        buttons.addWidget(self.preview_button)
        buttons.addWidget(self.apply_button)
        buttons.addStretch()
        close_button = QPushButton("閉じる")
        buttons.addWidget(close_button)
        layout.addLayout(buttons)
        self.source_combo.currentIndexChanged.connect(self._invalidate_preview)
        self.effective_date.dateChanged.connect(self._inputs_changed)
        self.staff_combo.currentIndexChanged.connect(self._inputs_changed)
        self.reason_edit.textChanged.connect(self._invalidate_preview)
        self.preview_button.clicked.connect(lambda: run_guarded(self, self._preview))
        self.apply_button.clicked.connect(lambda: run_guarded(self, self._apply))
        close_button.clicked.connect(self.reject)
        if not unlink:
            self._refresh_candidates()

    def _change(self, source_id: str | None = None) -> MeasurementDefinitionLinkChange:
        return MeasurementDefinitionLinkChange(
            linked_definition_id=self._linked_definition.measurement_definition_id,
            source_definition_id=source_id,
            effective_from_date=python_date(self.effective_date.date()),
            staff_id=selected_value(self.staff_combo, "担当者"),
            reason=self.reason_edit.text() or None,
        )

    def _inputs_changed(self, *_args: object) -> None:
        self._invalidate_preview()
        if not self._unlink:
            self._refresh_candidates()

    def _invalidate_preview(self) -> None:
        self._previewed = None
        self.apply_button.setEnabled(False)
        self.preview_text.clear()

    def _refresh_candidates(self) -> None:
        try:
            staff_id = selected_value(self.staff_combo, "担当者")
        except ValidationError:
            staff_id = ""
        on_date = python_date(self.effective_date.date())
        definitions = self._services.measurement_definitions.list_measurement_definitions(
            show_inactive=True
        )
        candidates: list[MeasurementDefinitionRecord] = []
        excluded: list[str] = []
        for definition in definitions:
            definition_id = definition.measurement_definition_id
            if definition_id == self._linked_definition.measurement_definition_id:
                excluded.append(
                    f"{definition.display_name or definition_id} [{definition_id}]: 同じ定義です"
                )
                continue
            if not definition.is_active:
                excluded.append(
                    f"{definition.display_name or definition_id} [{definition_id}]: 無効です"
                )
                continue
            if definition.reading_cycle not in _DAILY_CYCLES:
                excluded.append(
                    f"{definition.display_name or definition_id} [{definition_id}]: "
                    "日次定義ではありません"
                )
                continue
            if not staff_id:
                excluded.append(
                    f"{definition.display_name or definition_id} [{definition_id}]: "
                    "担当者を選択してください"
                )
                continue
            try:
                preview = self._services.measurement_definition_links.preview(
                    MeasurementDefinitionLinkChange(
                        self._linked_definition.measurement_definition_id,
                        definition_id,
                        on_date,
                        staff_id,
                        self.reason_edit.text() or None,
                    )
                )
            except DomainError as exc:
                excluded.append(
                    f"{definition.display_name or definition_id} [{definition_id}]: {exc.message}"
                )
                continue
            if preview.can_apply:
                candidates.append(definition)
            else:
                detail = " / ".join(preview.issues) or next(
                    (item.error for item in preview.actions if item.error), "設定条件を満たしません"
                )
                excluded.append(
                    f"{definition.display_name or definition_id} [{definition_id}]: {detail}"
                )
        selected = self.source_combo.currentData()
        with QSignalBlocker(self.source_combo):
            self.source_combo.clear()
            self.source_combo.addItem("主定義を選択してください", "")
            for definition in candidates:
                self.source_combo.addItem(
                    f"{definition.display_name or definition.measurement_definition_id} "
                    f"[{definition.measurement_definition_id}]",
                    definition.measurement_definition_id,
                )
            self.source_combo.setCurrentIndex(max(self.source_combo.findData(selected), 0))
        self.excluded_text.setPlainText(
            "\n".join(excluded) if excluded else "候補外の定義はありません。"
        )

    def _preview(self) -> None:
        self._invalidate_preview()
        source_id = None if self._unlink else selected_value(self.source_combo, "主定義")
        change = self._change(source_id)
        preview = self._services.measurement_definition_links.preview(change)
        lines: list[str] = []
        if self._unlink:
            lines.append("指定日以降を単独の測定定義として扱います。既存結果は変更しません。")
        else:
            definitions = {
                item.measurement_definition_id: item
                for item in self._services.measurement_definitions.list_measurement_definitions(
                    show_inactive=True
                )
            }
            source = definitions.get(source_id or "")
            lines.append(f"連動元: {source.display_name if source else source_id} [{source_id}]")
            for action in preview.actions:
                lines.append(
                    f"{action.source_planned_reading_id} → {action.linked_planned_reading_id}: "
                    f"{_ACTION_LABELS.get(action.action, action.action)}"
                )
                if action.error:
                    lines.append(f"  エラー: {action.error}")
            if not preview.actions:
                lines.append("遡及対象の枠はありません。以後の入力から連動します。")
        lines.extend(f"設定不可: {issue}" for issue in preview.issues)
        if not lines:
            lines.append("対象枠はありません。以後の入力から連動します。")
        self.preview_text.setPlainText("\n".join(lines))
        if preview.can_apply:
            self._previewed = change, preview
            self.apply_button.setEnabled(True)

    def _apply(self) -> None:
        if self._previewed is None:
            raise ValidationError("先にプレビューしてください。")
        change, preview = self._previewed
        if not confirm(self, self.windowTitle(), "表示した内容を確認して確定しますか？"):
            return
        if self._previewed != (change, preview):
            raise ValidationError("プレビューの対象が変わりました。再度プレビューしてください。")
        self._invalidate_preview()
        if self._unlink:
            self._services.measurement_definition_links.unlink(change, expected_preview=preview)
        else:
            self._services.measurement_definition_links.configure(change, expected_preview=preview)
        self.saved.emit()
        self.accept()


def link_history_line(
    record: MeasurementDefinitionLinkRecord,
    definitions: dict[str, MeasurementDefinitionRecord],
    timezone: tzinfo,
) -> str:
    if record.source_definition_id is None:
        source = "解除"
    else:
        definition = definitions.get(record.source_definition_id)
        source = (
            f"{definition.display_name or record.source_definition_id} "
            f"[{record.source_definition_id}]"
            if definition is not None
            else record.source_definition_id
        )
    recorded = record.recorded_at.astimezone(timezone).strftime("%Y/%m/%d %H:%M:%S")
    return (
        f"{record.effective_from_date:%Y/%m/%d} / {source} / {record.staff_name} / "
        f"理由: {record.reason or 'なし'} / 記録: {recorded}"
    )


__all__ = ["MeasurementDefinitionLinkDialog", "link_history_line"]
