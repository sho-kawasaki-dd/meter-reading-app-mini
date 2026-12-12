from __future__ import annotations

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
