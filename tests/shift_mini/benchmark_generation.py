"""標準試料の CP-SAT 生成時間と Qt イベントループ応答性を計測する。"""

from __future__ import annotations

import json
import platform
import sys
import time
from dataclasses import replace
from datetime import date

import ortools
from PySide6.QtCore import QCoreApplication, QEventLoop, QTimer

from shift_mini.core.evaluator import evaluate
from shift_mini.core.generation_contracts import (
    GenerationOptions,
    GenerationParameters,
    GenerationProgress,
    GenerationStage,
    PreparedGeneration,
)
from shift_mini.core.objective import default_objective_weights
from shift_mini.solver.cp_sat import CpSatShiftSolver
from shift_mini.ui.generation_worker import GenerationWorker
from tests.shift_mini.scenario import STANDARD_SEED, build_standard_problem


def main() -> None:
    application = QCoreApplication.instance() or QCoreApplication([])
    problem = build_standard_problem()
    prepared = PreparedGeneration(
        "benchmark",
        problem,
        GenerationOptions(date(2027, 1, 1), False),
        GenerationParameters(10, 4, 4, STANDARD_SEED, default_objective_weights()),
        "0" * 64,
        False,
    )
    worker = GenerationWorker(CpSatShiftSolver(), prepared)
    loop = QEventLoop()
    started = time.perf_counter()
    first_feasible_progress: list[float] = []
    progress_stages: list[str] = []
    last_tick = [started]
    max_timer_lag = [0.0]
    timer = QTimer()
    timer.setInterval(10)

    def record_timer_tick() -> None:
        now = time.perf_counter()
        max_timer_lag[0] = max(max_timer_lag[0], now - last_tick[0] - 0.010)
        last_tick[0] = now

    def record_progress(value: object) -> None:
        if not isinstance(value, GenerationProgress):
            return
        progress_stages.append(value.stage.value)
        if value.stage == GenerationStage.FEASIBILITY_SEARCH and not first_feasible_progress:
            first_feasible_progress.append(time.perf_counter() - started)

    timer.timeout.connect(record_timer_tick)
    worker.progress.connect(record_progress)
    worker.completed.connect(lambda _outcome: loop.quit())
    worker.failed.connect(lambda _error: loop.quit())
    timer.start()
    worker.start()
    loop.exec()
    timer.stop()
    worker.wait()
    wall_ms = round((time.perf_counter() - started) * 1000)

    if worker.error is not None:
        raise worker.error
    outcome = worker.outcome
    if outcome is None:
        raise RuntimeError("ベンチマークの生成結果を取得できませんでした。")
    evaluation = evaluate(replace(problem, assignments=outcome.assignments))
    shortage_points = tuple(point for point in evaluation.staffing if point.shortage > 0)
    print(
        json.dumps(
            {
                "platform": platform.platform(),
                "python": sys.version.split()[0],
                "ortools": ortools.__version__,
                "targets": len(problem.targets),
                "days": len(problem.days),
                "shift_types": len(problem.shift_types),
                "seed": prepared.parameters.random_seed,
                "workers": prepared.parameters.worker_count,
                "time_limit_seconds": prepared.parameters.time_limit_seconds,
                "status": outcome.status.value,
                "objective_value": outcome.objective_value,
                "model_build_ms": outcome.model_build_ms,
                "solve_ms": outcome.solve_ms,
                "wall_ms": wall_ms,
                "first_feasible_progress_seconds": (
                    round(first_feasible_progress[0], 3) if first_feasible_progress else None
                ),
                "shortage_intervals": len(shortage_points),
                "shortage_units": sum(point.shortage for point in shortage_points),
                "max_10ms_timer_lag_ms": round(max_timer_lag[0] * 1000, 3),
                "progress_stages": progress_stages,
            },
            ensure_ascii=False,
        )
    )
    application.quit()


if __name__ == "__main__":
    main()
