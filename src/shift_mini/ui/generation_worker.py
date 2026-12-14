"""自動生成ソルバーを別スレッドで実行する。"""

from __future__ import annotations

from threading import Event

from PySide6.QtCore import QThread, Signal

from shift_mini.core.generation_contracts import (
    GenerationOutcome,
    GenerationProgress,
    PreparedGeneration,
    ShiftSolver,
)


class GenerationWorker(QThread):
    progress = Signal(object)
    completed = Signal(object)
    failed = Signal(object)

    def __init__(self, solver: ShiftSolver, prepared: PreparedGeneration) -> None:
        super().__init__()
        self._solver = solver
        self._prepared = prepared
        self._stop_requested = Event()
        self.outcome: GenerationOutcome | None = None
        self.error: Exception | None = None

    def is_stop_requested(self) -> bool:
        return self._stop_requested.is_set()

    def request_stop(self) -> None:
        self._stop_requested.set()

    def run(self) -> None:
        try:
            outcome = self._solver.solve(
                self._prepared.problem,
                self._prepared.options,
                self._prepared.parameters,
                self._emit_progress,
                self,
            )
        except Exception as error:
            self.error = error
            self.failed.emit(error)
        else:
            self.outcome = outcome
            self.completed.emit(outcome)

    def _emit_progress(self, progress: GenerationProgress) -> None:
        self.progress.emit(progress)


def outcome_from_signal(value: object) -> GenerationOutcome:
    if not isinstance(value, GenerationOutcome):
        raise TypeError("自動生成ワーカーの結果が不正です。")
    return value
