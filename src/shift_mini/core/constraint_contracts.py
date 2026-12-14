from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ConstraintRule:
    constraint_rule_id: str
    rule_type: str
    target_scope: str
    target_id: str | None
    strength: str
    priority: int | None
    is_active: bool
    display_order: int
    argument_integer: int | None
    shift_type_refs: tuple[tuple[str, str], ...] = ()
    attribute_refs: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class LaborLawWarningRule:
    rule_type: str
    is_active: bool
    threshold_decimal: str | None


_SEQUENCE_STEP_ROLE = re.compile(r"step_(\d+)\Z")


def sequence_pattern_steps(rule: ConstraintRule) -> tuple[tuple[str, ...], ...]:
    indexed: dict[int, list[str]] = {}
    has_step_roles = False
    for role, identifier in rule.shift_type_refs:
        match = _SEQUENCE_STEP_ROLE.fullmatch(role)
        if match is None:
            continue
        has_step_roles = True
        indexed.setdefault(int(match.group(1)), []).append(identifier)
    if has_step_roles:
        return tuple(tuple(indexed[index]) for index in sorted(indexed))
    previous = tuple(identifier for role, identifier in rule.shift_type_refs if role == "previous")
    following = tuple(
        identifier for role, identifier in rule.shift_type_refs if role == "following"
    )
    if not previous or not following:
        return ()
    return previous, following
