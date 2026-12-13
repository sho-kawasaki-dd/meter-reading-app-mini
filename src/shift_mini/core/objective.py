"""自動生成の評価項目と、実行環境に応じたワーカー数の純関数。"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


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
    ObjectiveDefinition(ObjectiveTerm.STAFFING_SHORTAGE, "必要人員の不足", "人・30 分区間", 1, 1),
    ObjectiveDefinition(ObjectiveTerm.CHANGED_CELLS, "変更セル", "セル", 2, 1),
    ObjectiveDefinition(ObjectiveTerm.PUBLIC_WORK, "公出", "件", 3, 1),
    ObjectiveDefinition(
        ObjectiveTerm.MONTHLY_CONDITION_DEVIATION, "月間条件の逸脱", "分・換算単位", 4, 1
    ),
    ObjectiveDefinition(
        ObjectiveTerm.SOFT_RULE_VIOLATION, "努力目標の制約ルール違反", "違反量", 4, 1
    ),
    ObjectiveDefinition(ObjectiveTerm.DAY_OFF_PREFERENCE_HIGH, "休み希望 (高)", "件", 5, 1),
    ObjectiveDefinition(
        ObjectiveTerm.WORK_HOUR_BALANCE_RANGE, "就業時間の平準化レンジ", "千分率", 6, 1
    ),
    ObjectiveDefinition(ObjectiveTerm.DAY_OFF_PREFERENCE_MEDIUM, "休み希望 (中)", "件", 7, 1),
    ObjectiveDefinition(ObjectiveTerm.DAY_OFF_PREFERENCE_LOW, "休み希望 (低)", "件", 7, 1),
    ObjectiveDefinition(ObjectiveTerm.SHIFT_TYPE_WANT_HIGH, "勤務種類希望 (高)", "件", 7, 1),
    ObjectiveDefinition(ObjectiveTerm.SHIFT_TYPE_WANT_MEDIUM, "勤務種類希望 (中)", "件", 7, 1),
    ObjectiveDefinition(ObjectiveTerm.SHIFT_TYPE_WANT_LOW, "勤務種類希望 (低)", "件", 7, 1),
    ObjectiveDefinition(ObjectiveTerm.SHIFT_TYPE_AVOID_HIGH, "勤務種類回避希望 (高)", "件", 7, 1),
    ObjectiveDefinition(ObjectiveTerm.SHIFT_TYPE_AVOID_MEDIUM, "勤務種類回避希望 (中)", "件", 7, 1),
    ObjectiveDefinition(ObjectiveTerm.SHIFT_TYPE_AVOID_LOW, "勤務種類回避希望 (低)", "件", 7, 1),
    ObjectiveDefinition(ObjectiveTerm.SHIFT_AVOIDANCE, "避けたい勤務種類", "件", 8, 1),
    ObjectiveDefinition(ObjectiveTerm.STAFFING_EXCESS, "必要人員の上限超過", "人・30 分区間", 9, 1),
)

OBJECTIVE_DEFINITIONS: tuple[ObjectiveDefinition, ...] = _DEFINITIONS


def default_objective_weights() -> tuple[tuple[ObjectiveTerm, int], ...]:
    """PR ② で標準試料により確定するまでの仮の既定重みを返す。"""
    return tuple((item.term, item.default_weight) for item in OBJECTIVE_DEFINITIONS)


def effective_worker_count(
    configured_worker_count: int,
    logical_cpu_count: int | None,
) -> int:
    """設定上限と論理 CPU 数から、実際に使うワーカー数を決める。"""
    if configured_worker_count < 1:
        raise ValueError("設定上のワーカー数は 1 以上で指定してください。")
    available_workers = max(1, (logical_cpu_count or 1) // 2)
    return min(configured_worker_count, available_workers)
