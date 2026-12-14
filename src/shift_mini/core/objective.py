"""自動生成の評価項目と、実行環境に応じたワーカー数の純関数。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from enum import StrEnum

from shift_mini.core.evaluator import EvaluationResult
from shift_mini.core.problem import ShiftProblem


class ObjectiveTerm(StrEnum):
    STAFFING_SHORTAGE = "staffing_shortage"
    CHANGED_CELLS = "changed_cells"
    PUBLIC_WORK = "public_work"
    MONTHLY_CONDITION_DEVIATION = "monthly_condition_deviation"
    SOFT_RULE_VIOLATION = "soft_rule_violation"
    DAY_OFF_PREFERENCE_HIGH = "day_off_preference_high"
    WORK_HOUR_BALANCE_RANGE = "work_hour_balance_range"
    DAY_OFF_PREFERENCE_MEDIUM = "day_off_preference_medium"
    DAY_OFF_PREFERENCE_LOW = "day_off_preference_low"
    SHIFT_TYPE_WANT_HIGH = "shift_type_want_high"
    SHIFT_TYPE_WANT_MEDIUM = "shift_type_want_medium"
    SHIFT_TYPE_WANT_LOW = "shift_type_want_low"
    SHIFT_TYPE_AVOID_HIGH = "shift_type_avoid_high"
    SHIFT_TYPE_AVOID_MEDIUM = "shift_type_avoid_medium"
    SHIFT_TYPE_AVOID_LOW = "shift_type_avoid_low"
    SHIFT_AVOIDANCE = "shift_avoidance"
    STAFFING_EXCESS = "staffing_excess"


@dataclass(frozen=True, slots=True)
class ObjectiveDefinition:
    term: ObjectiveTerm
    label: str
    unit: str
    priority_order: int
    default_weight: int


_DEFINITIONS = (
    ObjectiveDefinition(
        ObjectiveTerm.STAFFING_SHORTAGE,
        "必要人員の不足",
        "人・30 分区間",
        1,
        500_000_000_000_000,
    ),
    ObjectiveDefinition(ObjectiveTerm.CHANGED_CELLS, "変更セル", "セル", 2, 500_000_000_000),
    ObjectiveDefinition(ObjectiveTerm.PUBLIC_WORK, "公出", "件", 3, 500_000_000),
    ObjectiveDefinition(
        ObjectiveTerm.MONTHLY_CONDITION_DEVIATION, "月間条件の逸脱", "分・換算単位", 4, 20_000
    ),
    ObjectiveDefinition(
        ObjectiveTerm.SOFT_RULE_VIOLATION, "努力目標の制約ルール違反", "違反量", 4, 20_000
    ),
    ObjectiveDefinition(ObjectiveTerm.DAY_OFF_PREFERENCE_HIGH, "休み希望 (高)", "件", 5, 10_000),
    ObjectiveDefinition(
        ObjectiveTerm.WORK_HOUR_BALANCE_RANGE, "就業時間の平準化レンジ", "千分率", 6, 20
    ),
    ObjectiveDefinition(ObjectiveTerm.DAY_OFF_PREFERENCE_MEDIUM, "休み希望 (中)", "件", 7, 300),
    ObjectiveDefinition(ObjectiveTerm.DAY_OFF_PREFERENCE_LOW, "休み希望 (低)", "件", 7, 300),
    ObjectiveDefinition(ObjectiveTerm.SHIFT_TYPE_WANT_HIGH, "勤務種類希望 (高)", "件", 7, 300),
    ObjectiveDefinition(ObjectiveTerm.SHIFT_TYPE_WANT_MEDIUM, "勤務種類希望 (中)", "件", 7, 300),
    ObjectiveDefinition(ObjectiveTerm.SHIFT_TYPE_WANT_LOW, "勤務種類希望 (低)", "件", 7, 300),
    ObjectiveDefinition(ObjectiveTerm.SHIFT_TYPE_AVOID_HIGH, "勤務種類回避希望 (高)", "件", 7, 300),
    ObjectiveDefinition(
        ObjectiveTerm.SHIFT_TYPE_AVOID_MEDIUM, "勤務種類回避希望 (中)", "件", 7, 300
    ),
    ObjectiveDefinition(ObjectiveTerm.SHIFT_TYPE_AVOID_LOW, "勤務種類回避希望 (低)", "件", 7, 300),
    ObjectiveDefinition(ObjectiveTerm.SHIFT_AVOIDANCE, "避けたい勤務種類", "件", 8, 4),
    ObjectiveDefinition(ObjectiveTerm.STAFFING_EXCESS, "必要人員の上限超過", "人・区間", 9, 1),
)

OBJECTIVE_DEFINITIONS: tuple[ObjectiveDefinition, ...] = _DEFINITIONS
_OBJECTIVE_QUANTITY_UPPER_BOUNDS = {
    ObjectiveTerm.STAFFING_SHORTAGE: 5_952,
    ObjectiveTerm.CHANGED_CELLS: 930,
    ObjectiveTerm.PUBLIC_WORK: 930,
    ObjectiveTerm.MONTHLY_CONDITION_DEVIATION: 55_800,
    ObjectiveTerm.SOFT_RULE_VIOLATION: 4_464_000,
    ObjectiveTerm.DAY_OFF_PREFERENCE_HIGH: 930,
    ObjectiveTerm.WORK_HOUR_BALANCE_RANGE: 90_000,
    ObjectiveTerm.DAY_OFF_PREFERENCE_MEDIUM: 930,
    ObjectiveTerm.DAY_OFF_PREFERENCE_LOW: 930,
    ObjectiveTerm.SHIFT_TYPE_WANT_HIGH: 930,
    ObjectiveTerm.SHIFT_TYPE_WANT_MEDIUM: 930,
    ObjectiveTerm.SHIFT_TYPE_WANT_LOW: 930,
    ObjectiveTerm.SHIFT_TYPE_AVOID_HIGH: 930,
    ObjectiveTerm.SHIFT_TYPE_AVOID_MEDIUM: 930,
    ObjectiveTerm.SHIFT_TYPE_AVOID_LOW: 930,
    ObjectiveTerm.SHIFT_AVOIDANCE: 930,
    ObjectiveTerm.STAFFING_EXCESS: 44_640,
}


def default_objective_weights() -> tuple[tuple[ObjectiveTerm, int], ...]:
    """生成で使用する既定重みを優先順に返す。"""
    return tuple((item.term, item.default_weight) for item in OBJECTIVE_DEFINITIONS)


def validate_objective_weights(
    weights: tuple[tuple[ObjectiveTerm, int], ...],
) -> None:
    """重みを固定設計上界で検証する。"""
    configured = dict(weights)
    if len(configured) != len(weights) or set(configured) != set(ObjectiveTerm):
        raise ValueError("評価項目ごとの重みを全て指定してください。")
    if any(type(weight) is not int or weight <= 0 for weight in configured.values()):
        raise ValueError("評価項目の重みは正の整数にしてください。")
    upper_bound = sum(
        _OBJECTIVE_QUANTITY_UPPER_BOUNDS[term] * configured[term] for term in ObjectiveTerm
    )
    if upper_bound >= 1 << 62:
        raise ValueError("評価値の設計上界が 2^62 以上になる重みは保存できません。")


def effective_worker_count(
    configured_worker_count: int,
    logical_cpu_count: int | None,
) -> int:
    """設定上限と論理 CPU 数から、実際に使うワーカー数を決める。"""
    if configured_worker_count < 1:
        raise ValueError("設定上のワーカー数は 1 以上で指定してください。")
    available_workers = max(1, (logical_cpu_count or 1) // 2)
    return min(configured_worker_count, available_workers)


def objective_breakdown(
    problem: ShiftProblem,
    evaluation: EvaluationResult,
    assignments: tuple[tuple[str, str, str], ...],
    *,
    minimize_changes: bool = False,
    changed_cells: int = 0,
) -> tuple[tuple[ObjectiveTerm, int], ...]:
    """評価器の結果を生成目的関数の項目別数量へ変換する。"""
    quantities = {item.term: 0 for item in OBJECTIVE_DEFINITIONS}
    quantities[ObjectiveTerm.STAFFING_SHORTAGE] = sum(item.shortage for item in evaluation.staffing)
    quantities[ObjectiveTerm.STAFFING_EXCESS] = sum(item.excess for item in evaluation.staffing)
    if minimize_changes:
        quantities[ObjectiveTerm.CHANGED_CELLS] = changed_cells

    shift_types = {item.shift_type_id: item for item in problem.shift_types}
    targets = {item.shift_target_id: item for item in problem.targets}
    for target_id, day, shift_id in assignments:
        shift = shift_types.get(shift_id)
        target = targets.get(target_id)
        assigned_day = date.fromisoformat(day)
        if (
            shift is not None
            and shift.counts_as_public_work
            and day.startswith(problem.target_month + "-")
            and target is not None
            and (
                target.employment_start_date is None
                or assigned_day >= date.fromisoformat(target.employment_start_date)
            )
            and (
                target.employment_end_date is None
                or assigned_day <= date.fromisoformat(target.employment_end_date)
            )
        ):
            quantities[ObjectiveTerm.PUBLIC_WORK] += 1

    for issue in evaluation.issues:
        if issue.objective_term is None:
            continue
        amount = (
            issue.objective_quantity if issue.objective_quantity is not None else issue.quantity
        )
        if issue.objective_term == "monthly_condition_deviation":
            quantities[ObjectiveTerm.MONTHLY_CONDITION_DEVIATION] += amount
        elif issue.objective_term == "soft_rule_violation":
            quantities[ObjectiveTerm.SOFT_RULE_VIOLATION] += amount * (issue.priority or 1)
        elif issue.objective_term == "shift_avoidance":
            quantities[ObjectiveTerm.SHIFT_AVOIDANCE] += amount * (issue.priority or 1)
        else:
            quantities[ObjectiveTerm(issue.objective_term)] += amount

    rules = {item.constraint_rule_id: item for item in problem.constraint_rules}
    for balance in evaluation.balances:
        if balance.range_per_mille is None:
            continue
        rule = rules.get(balance.rule_id)
        if rule is not None:
            quantities[ObjectiveTerm.WORK_HOUR_BALANCE_RANGE] += balance.range_per_mille * (
                rule.priority or 1
            )
    return tuple((term, quantities[term]) for term, _weight in default_objective_weights())


def weighted_objective_value(
    breakdown: tuple[tuple[ObjectiveTerm, int], ...],
    weights: tuple[tuple[ObjectiveTerm, int], ...],
) -> int:
    """目的関数の重み付き和を検証して返す。"""
    values = dict(breakdown)
    configured = dict(weights)
    if set(values) != set(ObjectiveTerm) or set(configured) != set(ObjectiveTerm):
        raise ValueError("評価項目が不足または重複しています。")
    if any(type(value) is not int or value < 0 for value in values.values()):
        raise ValueError("評価項目の値は 0 以上の整数にしてください。")
    if any(type(value) is not int or value <= 0 for value in configured.values()):
        raise ValueError("評価項目の重みは正の整数にしてください。")
    result = sum(values[term] * configured[term] for term in ObjectiveTerm)
    if result >= 1 << 62:
        raise ValueError("目的関数の上界が 2^62 以上です。")
    return result
