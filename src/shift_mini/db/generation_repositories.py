"""自動生成設定・履歴の SQLite Repository。"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Generator
from contextlib import contextmanager
from datetime import date
from typing import cast

from shift_mini.core.generation_contracts import (
    GenerationOptions,
    GenerationParameters,
    GenerationRun,
    InfeasibilityCandidate,
    InfeasibilityScope,
    SolverSettings,
)
from shift_mini.core.objective import ObjectiveTerm
from shift_mini.core.problem import ProblemAssignment
from shift_mini.db.connection import transaction


class SQLiteGenerationRepository:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    @contextmanager
    def transaction(self) -> Generator[None]:
        with transaction(self._connection):
            yield

    def get_settings(self) -> SolverSettings:
        row = self._connection.execute(
            "SELECT solver_time_limit_seconds, solver_worker_limit "
            "FROM shift_settings WHERE singleton = 1"
        ).fetchone()
        if row is None:
            raise RuntimeError("ソルバー設定が見つかりません。")
        weights = tuple(
            (ObjectiveTerm(str(term)), int(weight))
            for term, weight in self._connection.execute(
                "SELECT objective_term, weight FROM shift_objective_weights ORDER BY objective_term"
            )
        )
        return SolverSettings(int(row[0]), int(row[1]), weights)

    def save_settings(self, settings: SolverSettings) -> None:
        self._connection.execute(
            "UPDATE shift_settings SET solver_time_limit_seconds = ?, "
            "solver_worker_limit = ? WHERE singleton = 1",
            (settings.time_limit_seconds, settings.worker_limit),
        )
        self._connection.execute("DELETE FROM shift_objective_weights")
        self._connection.executemany(
            "INSERT INTO shift_objective_weights(objective_term, weight) VALUES (?, ?)",
            [(term.value, weight) for term, weight in settings.objective_weights],
        )

    def save_run(self, run: GenerationRun) -> None:
        values = (
            run.generation_run_id,
            run.shift_month_id,
            run.started_at,
            run.finished_at,
            run.input_sha256,
            run.input_format_version,
            run.snapshot_sha256,
            run.options.start_date.isoformat(),
            int(run.options.minimize_changes),
            run.parameters.time_limit_seconds,
            run.parameters.configured_worker_count,
            run.parameters.worker_count,
            run.parameters.random_seed,
            _json([(term.value, weight) for term, weight in run.parameters.objective_weights]),
            run.status,
            run.stop_reason,
            run.objective_value,
            None
            if run.objective_breakdown is None
            else _json([(term.value, value) for term, value in run.objective_breakdown]),
            None
            if not run.assignments
            else _json(
                [
                    (
                        item.shift_target_id,
                        item.assignment_date,
                        item.shift_type_id,
                        item.is_fixed,
                        item.is_boundary,
                    )
                    for item in run.assignments
                ]
            ),
            run.build_ms,
            run.solve_ms,
            run.changed_cells,
            int(run.previous_month_confirmed),
            None if run.evaluator_mismatch is None else int(run.evaluator_mismatch),
            None
            if run.infeasibility_candidates is None
            else _json(
                [
                    (
                        item.rule_type,
                        item.rule_id,
                        item.scope.value,
                        item.shift_target_id,
                        None if item.assignment_date is None else item.assignment_date.isoformat(),
                    )
                    for item in run.infeasibility_candidates
                ]
            ),
            run.adoption_status,
            run.adoption_decided_at,
            run.snapshot_json,
        )
        if self.get_run(run.generation_run_id) is None:
            self._connection.execute(
                "INSERT INTO shift_generation_runs VALUES (" + ", ".join("?" for _ in values) + ")",
                values,
            )
            return
        self._connection.execute(
            """
            UPDATE shift_generation_runs SET
                shift_month_id = ?, started_at = ?, finished_at = ?, input_sha256 = ?,
                input_format_version = ?, snapshot_sha256 = ?, start_date = ?,
                minimize_changes = ?, time_limit_seconds = ?, configured_worker_count = ?,
                worker_count = ?, random_seed = ?, objective_weights_json = ?, status = ?,
                stop_reason = ?, objective_value = ?, objective_breakdown_json = ?,
                assignments_json = ?, build_ms = ?, solve_ms = ?, changed_cells = ?,
                previous_month_confirmed = ?, evaluator_mismatch = ?,
                infeasibility_candidates_json = ?, adoption_status = ?,
                adoption_decided_at = ?, snapshot_json = ?
            WHERE generation_run_id = ?
            """,
            (*values[1:], values[0]),
        )

    def get_run(self, generation_run_id: str) -> GenerationRun | None:
        row = self._connection.execute(
            "SELECT * FROM shift_generation_runs WHERE generation_run_id = ?",
            (generation_run_id,),
        ).fetchone()
        return None if row is None else _generation_run(row)

    def list_runs(self, shift_month_id: str) -> tuple[GenerationRun, ...]:
        return tuple(
            _generation_run(row)
            for row in self._connection.execute(
                "SELECT * FROM shift_generation_runs WHERE shift_month_id = ? "
                "ORDER BY started_at DESC, generation_run_id DESC",
                (shift_month_id,),
            )
        )


def _generation_run(row: tuple[object, ...]) -> GenerationRun:
    weights = _objective_pairs(_load_json(_text(row[13])), "重み設定")
    options = GenerationOptions(
        _date(_text(row[7])),
        _boolean(row[8]),
    )
    parameters = GenerationParameters(
        _integer(row[9]),
        _integer(row[10]),
        _integer(row[11]),
        _integer(row[12]),
        weights,
    )
    breakdown = (
        None if row[17] is None else _objective_pairs(_load_json(_text(row[17])), "評価内訳")
    )
    assignments = (
        ()
        if row[18] is None
        else tuple(_assignment(item) for item in _array(_load_json(_text(row[18])), "割当結果"))
    )
    candidates = (
        None
        if row[24] is None
        else tuple(_candidate(item) for item in _array(_load_json(_text(row[24])), "矛盾候補"))
    )
    return GenerationRun(
        _text(row[0]),
        _text(row[1]),
        _text(row[2]),
        _optional_text(row[3]),
        _text(row[4]),
        _integer(row[5]),
        _text(row[6]),
        options,
        parameters,
        _text(row[14]),
        _optional_text(row[15]),
        _optional_integer(row[16]),
        breakdown,
        _optional_integer(row[19]),
        _optional_integer(row[20]),
        _optional_integer(row[21]),
        _boolean(row[22]),
        None if row[23] is None else _boolean(row[23]),
        candidates,
        _text(row[25]),
        _optional_text(row[26]),
        assignments,
        _optional_text(row[27]),
    )


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _load_json(value: str) -> object:
    try:
        return json.loads(value)
    except (json.JSONDecodeError, RecursionError) as error:
        raise ValueError("生成履歴の JSON が不正です。") from error


def _array(value: object, field: str) -> list[object]:
    if not isinstance(value, list):
        raise ValueError(f"生成履歴の {field} が不正です。")
    return cast(list[object], value)


def _record(value: object, length: int, field: str) -> list[object]:
    values = _array(value, field)
    if len(values) != length:
        raise ValueError(f"生成履歴の {field} が不正です。")
    return values


def _objective_pairs(value: object, field: str) -> tuple[tuple[ObjectiveTerm, int], ...]:
    pairs: list[tuple[ObjectiveTerm, int]] = []
    for item in _array(value, field):
        record = _record(item, 2, field)
        try:
            term = ObjectiveTerm(_text(record[0]))
        except ValueError as error:
            raise ValueError(f"生成履歴の {field} が不正です。") from error
        pairs.append((term, _integer(record[1])))
    return tuple(pairs)


def _assignment(value: object) -> ProblemAssignment:
    item = _record(value, 5, "割当結果")
    return ProblemAssignment(
        _text(item[0]),
        _text(item[1]),
        _text(item[2]),
        _boolean(item[3]),
        _boolean(item[4]),
    )


def _candidate(value: object) -> InfeasibilityCandidate:
    item = _record(value, 5, "矛盾候補")
    try:
        scope = InfeasibilityScope(_text(item[2]))
    except ValueError as error:
        raise ValueError("生成履歴の矛盾候補が不正です。") from error
    return InfeasibilityCandidate(
        _text(item[0]),
        _optional_text(item[1]),
        scope,
        _optional_text(item[3]),
        None if item[4] is None else _date(_text(item[4])),
    )


def _text(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("生成履歴の文字列列が不正です。")
    return value


def _optional_text(value: object) -> str | None:
    return None if value is None else _text(value)


def _integer(value: object) -> int:
    if type(value) is not int:
        raise ValueError("生成履歴の整数列が不正です。")
    return value


def _optional_integer(value: object) -> int | None:
    return None if value is None else _integer(value)


def _boolean(value: object) -> bool:
    if type(value) is bool:
        return value
    if type(value) is not int or value not in (0, 1):
        raise ValueError("生成履歴の真偽値列が不正です。")
    return bool(value)


def _date(value: str) -> date:
    try:
        parsed = date.fromisoformat(value)
    except ValueError as error:
        raise ValueError("生成履歴の日付が不正です。") from error
    if parsed.isoformat() != value:
        raise ValueError("生成履歴の日付が不正です。")
    return parsed
