from __future__ import annotations

import pytest

from shift_mini.core.objective import (
    OBJECTIVE_DEFINITIONS,
    ObjectiveTerm,
    default_objective_weights,
    effective_worker_count,
)


def test_objective_definitions_cover_each_term_and_keep_provisional_weights_positive() -> None:
    assert {item.term for item in OBJECTIVE_DEFINITIONS} == set(ObjectiveTerm)
    assert {item.term: item.default_weight for item in OBJECTIVE_DEFINITIONS} == dict(
        default_objective_weights()
    )
    assert all(item.default_weight > 0 for item in OBJECTIVE_DEFINITIONS)
    assert [item.priority_order for item in OBJECTIVE_DEFINITIONS] == sorted(
        item.priority_order for item in OBJECTIVE_DEFINITIONS
    )


@pytest.mark.parametrize(
    ("configured", "logical_cpus", "expected"),
    [
        (4, 16, 4),
        (4, 8, 4),
        (4, 4, 2),
        (4, 1, 1),
        (4, None, 1),
        (2, 8, 2),
    ],
)
def test_effective_worker_count_respects_configuration_and_cpu_limit(
    configured: int,
    logical_cpus: int | None,
    expected: int,
) -> None:
    assert effective_worker_count(configured, logical_cpus) == expected


@pytest.mark.parametrize("configured", [0, -1])
def test_effective_worker_count_rejects_non_positive_setting(configured: int) -> None:
    with pytest.raises(ValueError, match="ワーカー数"):
        effective_worker_count(configured, 8)


def test_objective_order_matches_the_phase_plan() -> None:
    terms_by_priority: dict[int, set[ObjectiveTerm]] = {}
    for item in OBJECTIVE_DEFINITIONS:
        terms_by_priority.setdefault(item.priority_order, set()).add(item.term)

    assert terms_by_priority[1] == {ObjectiveTerm.STAFFING_SHORTAGE}
    assert terms_by_priority[2] == {ObjectiveTerm.CHANGED_CELLS}
    assert terms_by_priority[3] == {ObjectiveTerm.PUBLIC_WORK}
    assert terms_by_priority[4] == {
        ObjectiveTerm.MONTHLY_CONDITION_DEVIATION,
        ObjectiveTerm.SOFT_RULE_VIOLATION,
    }
    assert terms_by_priority[9] == {ObjectiveTerm.STAFFING_EXCESS}
