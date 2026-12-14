"""CP-SAT の実行条件と評価項目の重みを編集する画面。"""

from __future__ import annotations

import logging
import os

from PySide6.QtWidgets import (
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from shift_mini.core.generation_service import GenerationService
from shift_mini.core.objective import (
    OBJECTIVE_DEFINITIONS,
    default_objective_weights,
    effective_worker_count,
)

logger = logging.getLogger(__name__)


class SolverSettingsPage(QWidget):
    def __init__(
        self,
        service: GenerationService,
        *,
        logical_cpu_count: int | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._service = service
        self._logical_cpu_count = os.cpu_count() if logical_cpu_count is None else logical_cpu_count
        self._dirty = False
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.time_limit = QSpinBox(self)
        self.time_limit.setRange(1, 2_147_483_647)
        self.worker_limit = QSpinBox(self)
        self.worker_limit.setRange(1, 2_147_483_647)
        self.effective_workers = QLabel(self)
        form.addRow("生成時間上限 (秒)", self.time_limit)
        form.addRow("ワーカー数上限", self.worker_limit)
        form.addRow("実際のワーカー数", self.effective_workers)
        self.weight_inputs: dict[str, QLineEdit] = {}
        self._weight_forms: list[tuple[str, QLineEdit]] = []
        for definition in OBJECTIVE_DEFINITIONS:
            editor = QLineEdit(self)
            editor.setInputMask("")
            self.weight_inputs[definition.term.value] = editor
            self._weight_forms.append((definition.label, editor))
            form.addRow(f"{definition.label} ({definition.unit})", editor)
            editor.textChanged.connect(self._mark_dirty)
        layout.addLayout(form)
        notice = QLabel(
            "重みの大小は優先順を保証しません。重み付け和の最小化により、"
            "実質的な優先順を設定します。",
            self,
        )
        notice.setWordWrap(True)
        layout.addWidget(notice)
        controls = QHBoxLayout()
        self.restore_defaults_button = QPushButton("重みを既定に戻す", self)
        self.save_button = QPushButton("設定を保存", self)
        controls.addWidget(self.restore_defaults_button)
        controls.addWidget(self.save_button)
        layout.addLayout(controls)
        layout.addStretch()
        self.time_limit.valueChanged.connect(self._mark_dirty)
        self.worker_limit.valueChanged.connect(self._mark_dirty)
        self.worker_limit.valueChanged.connect(self._update_worker_count)
        self.restore_defaults_button.clicked.connect(self.restore_default_weights)
        self.save_button.clicked.connect(self.save)
        self.reload()

    def has_unsaved_changes(self) -> bool:
        return self._dirty

    def reload(self) -> None:
        settings = self._service.get_settings()
        self.time_limit.setValue(settings.time_limit_seconds)
        self.worker_limit.setValue(settings.worker_limit)
        for term, weight in settings.objective_weights:
            editor = self.weight_inputs[term.value]
            editor.setText(str(weight))
        self._update_worker_count()
        self._dirty = False

    def restore_default_weights(self) -> None:
        for term, weight in default_objective_weights():
            self.weight_inputs[term.value].setText(str(weight))

    def save(self) -> bool:
        from shift_mini.core.generation_contracts import SolverSettings
        from shift_mini.core.objective import ObjectiveTerm

        try:
            weights = tuple(
                (ObjectiveTerm(key), _parse_positive_integer(editor.text(), key))
                for key, editor in self.weight_inputs.items()
            )
            self._service.save_settings(
                SolverSettings(self.time_limit.value(), self.worker_limit.value(), weights)
            )
            self.reload()
            return True
        except ValueError as error:
            QMessageBox.warning(self, "ソルバー設定を保存できません", str(error))
        except Exception:
            logger.exception("ソルバー設定の保存に失敗しました。")
            QMessageBox.critical(
                self, "ソルバー設定を保存できません", "予期しないエラーが発生しました。"
            )
        return False

    def _mark_dirty(self, *_args: object) -> None:
        self._dirty = True

    def _update_worker_count(self, *_args: object) -> None:
        count = effective_worker_count(self.worker_limit.value(), self._logical_cpu_count)
        self.effective_workers.setText(str(count))


def _parse_positive_integer(value: str, label: str) -> int:
    if not value.isascii() or not value.isdecimal():
        raise ValueError(f"{label}の重みは正の整数にしてください。")
    result = int(value)
    if result <= 0:
        raise ValueError(f"{label}の重みは正の整数にしてください。")
    return result
