from __future__ import annotations

import re
import uuid
from collections.abc import Callable
from dataclasses import replace
from decimal import Decimal, InvalidOperation

from shift_mini.core.constraint_contracts import (
    ConstraintRule,
    LaborLawWarningRule,
    sequence_pattern_steps,
)
from shift_mini.core.master_contracts import (
    Attribute,
    EmploymentCategory,
    ShiftMasterRepository,
    ShiftTarget,
    ShiftType,
)

_RULE_TYPES = frozenset(
    {
        "max_consecutive_days",
        "sequence",
        "sequence_forbidden",
        "max_consecutive_shift_type",
        "qualification",
        "combination_exclude",
        "combination_include",
        "work_hours_balance",
        "preference_fulfillment_balance",
        "preference",
    }
)
_WARNING_TYPES = frozenset(
    {
        "variable_working_hours_total",
        "weekly_legal_holiday",
        "part_weekly_hours",
    }
)
_SCOPES = frozenset({"all", "employment_category", "attribute", "individual"})
_STRENGTHS = frozenset({"required", "preferred"})
_DECIMAL = re.compile(r"(?:0|[1-9][0-9]*)(?:\.[0-9]+)?\Z")


class ShiftConstraintService:
    def __init__(
        self,
        repository: ShiftMasterRepository,
        *,
        list_categories: Callable[[], tuple[EmploymentCategory, ...]],
        list_attributes: Callable[[str], tuple[Attribute, ...]],
        list_targets: Callable[[], tuple[ShiftTarget, ...]],
        list_shift_types: Callable[[], tuple[ShiftType, ...]],
    ) -> None:
        self._repository = repository
        self._list_categories = list_categories
        self._list_attributes = list_attributes
        self._list_targets = list_targets
        self._list_shift_types = list_shift_types

    def list_rules(self) -> tuple[ConstraintRule, ...]:
        return self._repository.list_constraint_rules()

    def save_rule(self, rule: ConstraintRule, *, is_new: bool = False) -> str:
        if rule.rule_type not in _RULE_TYPES:
            raise ValueError("制約ルールの種類が不正です。")
        _validate_uuid(rule.constraint_rule_id)
        if rule.target_scope not in _SCOPES:
            raise ValueError("制約ルールの対象が不正です。")
        if type(rule.is_active) is not bool:
            raise ValueError("制約ルールの有効状態が不正です。")
        if type(rule.display_order) is not int or rule.display_order < 0:
            raise ValueError("表示順は 0 以上の整数にしてください。")
        if rule.strength not in _STRENGTHS:
            raise ValueError("制約ルールの強さが不正です。")
        if rule.strength == "required":
            if rule.priority is not None:
                raise ValueError("必須ルールに優先度は設定できません。")
        elif type(rule.priority) is not int or not 1 <= rule.priority <= 3:
            raise ValueError("努力目標の優先度は 1〜3 にしてください。")
        if rule.rule_type == "qualification" and rule.strength != "required":
            raise ValueError("資格要件は必須ルールにしてください。")
        if (
            rule.rule_type
            in {
                "work_hours_balance",
                "preference_fulfillment_balance",
                "preference",
            }
            and rule.strength != "preferred"
        ):
            raise ValueError("平準化と選好は努力目標にしてください。")
        if len(set(rule.shift_type_refs)) != len(rule.shift_type_refs):
            raise ValueError("同じ勤務種類を重複して指定できません。")
        if len(set(rule.attribute_refs)) != len(rule.attribute_refs):
            raise ValueError("同じ属性を重複して指定できません。")
        for role, identifier in (*rule.shift_type_refs, *rule.attribute_refs):
            if not role:
                raise ValueError("参照の役割が未指定です。")
            _validate_uuid(identifier)

        with self._repository.transaction():
            categories = {item.employment_category_id: item for item in self._list_categories()}
            attributes = {
                item.attribute_id: item
                for kind in ("position", "qualification", "label")
                for item in self._list_attributes(kind)
            }
            targets = {item.shift_target_id: item for item in self._list_targets()}
            shift_types = {item.shift_type_id: item for item in self._list_shift_types()}
            existing_rules = {
                item.constraint_rule_id: item for item in self._repository.list_constraint_rules()
            }
            existing = existing_rules.get(rule.constraint_rule_id)
            if is_new and existing is not None:
                raise ValueError("制約ルールの識別子が既に使われています。")
            if not is_new and existing is None:
                raise ValueError("制約ルールが見つかりません。")
            legacy_nullable_target = (
                existing is not None
                and existing.rule_type == rule.rule_type
                and rule.rule_type in {"work_hours_balance", "preference_fulfillment_balance"}
                and existing.target_scope == "employment_category"
                and existing.target_id is None
                and rule.target_scope == "employment_category"
                and rule.target_id is None
            )
            _validate_target(
                rule,
                set(categories),
                set(attributes),
                set(targets),
                allow_legacy_nullable_category=legacy_nullable_target,
            )
            _validate_active_target(
                rule, categories, attributes, targets, existing, legacy_nullable_target
            )
            prior_shift_ids: set[str] = (
                set()
                if existing is None
                else {identifier for _role, identifier in existing.shift_type_refs}
            )
            prior_attribute_ids: set[str] = (
                set()
                if existing is None
                else {identifier for _role, identifier in existing.attribute_refs}
            )
            for _role, identifier in rule.shift_type_refs:
                item = shift_types.get(identifier)
                if item is None:
                    raise ValueError("制約ルールが存在しない勤務種類を参照しています。")
                if not item.is_active and identifier not in prior_shift_ids:
                    raise ValueError("無効な勤務種類は新しい制約ルールに指定できません。")
            for _role, identifier in rule.attribute_refs:
                item = attributes.get(identifier)
                if item is None:
                    raise ValueError("制約ルールが存在しない属性を参照しています。")
                if not item.is_active and identifier not in prior_attribute_ids:
                    raise ValueError("無効な属性は新しい制約ルールに指定できません。")
            validate_rule_shape(rule, attributes, set(shift_types))
            self._repository.save_constraint_rule(rule, is_new=is_new)
        return rule.constraint_rule_id

    def move_rule(self, constraint_rule_id: str, direction: int) -> None:
        _validate_uuid(constraint_rule_id)
        if direction not in {-1, 1}:
            raise ValueError("移動方向が不正です。")
        with self._repository.transaction():
            rules = list(self._repository.list_constraint_rules())
            index = next(
                (
                    position
                    for position, item in enumerate(rules)
                    if item.constraint_rule_id == constraint_rule_id
                ),
                None,
            )
            if index is None:
                raise ValueError("制約ルールが見つかりません。")
            other_index = index + direction
            if not 0 <= other_index < len(rules):
                return
            current, other = rules[index], rules[other_index]
            self._repository.save_constraint_rule(
                replace(current, display_order=other.display_order),
                is_new=False,
            )
            self._repository.save_constraint_rule(
                replace(other, display_order=current.display_order),
                is_new=False,
            )

    def list_warning_rules(self) -> tuple[LaborLawWarningRule, ...]:
        return self._repository.list_labor_law_warning_rules()

    def save_warning_rules(self, rules: tuple[LaborLawWarningRule, ...]) -> None:
        if frozenset(item.rule_type for item in rules) != _WARNING_TYPES or len(rules) != len(
            _WARNING_TYPES
        ):
            raise ValueError("労働基準法の警告ルールは 3 種類すべて指定してください。")
        for rule in rules:
            if type(rule.is_active) is not bool:
                raise ValueError("警告ルールの有効状態が不正です。")
            if rule.rule_type == "weekly_legal_holiday":
                if rule.threshold_decimal is not None:
                    raise ValueError("週の法定休日に時間の基準値は設定できません。")
            else:
                _validate_warning_threshold(rule.threshold_decimal)
        with self._repository.transaction():
            self._repository.save_labor_law_warning_rules(rules)


def _validate_target(
    rule: ConstraintRule,
    categories: set[str],
    attributes: set[str],
    targets: set[str],
    *,
    allow_legacy_nullable_category: bool = False,
) -> None:
    if rule.target_scope == "all":
        if rule.target_id is not None:
            raise ValueError("全員対象のルールに対象 ID は指定できません。")
        return
    if rule.target_id is None:
        if allow_legacy_nullable_category and rule.target_scope == "employment_category":
            return
        raise ValueError("制約ルールの対象を指定してください。")
    _validate_uuid(rule.target_id)
    available = {
        "employment_category": categories,
        "attribute": attributes,
        "individual": targets,
    }[rule.target_scope]
    if rule.target_id not in available:
        raise ValueError("制約ルールが存在しない対象を参照しています。")


def _validate_active_target(
    rule: ConstraintRule,
    categories: dict[str, EmploymentCategory],
    attributes: dict[str, Attribute],
    targets: dict[str, ShiftTarget],
    existing: ConstraintRule | None,
    allow_legacy_nullable_category: bool,
) -> None:
    if rule.target_scope == "all":
        return
    if allow_legacy_nullable_category:
        return
    was_already_targeted = (
        existing is not None
        and existing.target_scope == rule.target_scope
        and existing.target_id == rule.target_id
    )
    is_active = {
        "employment_category": lambda: categories[rule.target_id or ""].is_active,
        "attribute": lambda: attributes[rule.target_id or ""].is_active,
        "individual": lambda: targets[rule.target_id or ""].is_active,
    }[rule.target_scope]()
    if not is_active and not was_already_targeted:
        raise ValueError("無効な対象は新しい制約ルールに指定できません。")


def validate_rule_shape(
    rule: ConstraintRule,
    attributes: dict[str, Attribute],
    shift_types: set[str],
) -> None:
    if rule.rule_type not in _RULE_TYPES:
        raise ValueError("制約ルールの種類が不正です。")
    shifts: dict[str, list[str]] = {}
    attrs: dict[str, list[str]] = {}
    for role, identifier in rule.shift_type_refs:
        if identifier not in shift_types:
            raise ValueError("制約ルールが存在しない勤務種類を参照しています。")
        shifts.setdefault(role, []).append(identifier)
    for role, identifier in rule.attribute_refs:
        if identifier not in attributes:
            raise ValueError("制約ルールが存在しない属性を参照しています。")
        attrs.setdefault(role, []).append(identifier)
    integer = rule.argument_integer
    if integer is not None and type(integer) is not int:
        raise ValueError("制約ルールの数値引数は整数にしてください。")

    if rule.rule_type == "max_consecutive_days":
        _require_integer(integer)
        _require_refs(shifts, attrs)
    elif rule.rule_type in {"sequence", "sequence_forbidden"}:
        step_roles = {
            int(role.removeprefix("step_")): identifiers
            for role, identifiers in shifts.items()
            if role.startswith("step_") and role.removeprefix("step_").isdigit()
        }
        legacy_roles = set(shifts) == {"previous", "following"}
        valid_steps = (
            2 <= len(step_roles) <= 31
            and set(step_roles) == set(range(len(step_roles)))
            and len(shifts) == len(step_roles)
            and all(step_roles.values())
        )
        valid_legacy = (
            legacy_roles and len(shifts.get("previous", ())) == 1 and bool(shifts.get("following"))
        )
        if attrs or not (valid_steps or valid_legacy):
            raise ValueError(
                "並びのルールには 2〜31 日分の勤務種類を順番に 1 種類以上指定してください。"
            )
        steps = sequence_pattern_steps(rule)
        if len(steps) < 2 or len(steps) > 31 or any(not step for step in steps):
            raise ValueError("並びのルールには 2〜31 日分の勤務種類を順番に指定してください。")
        if integer is not None:
            raise ValueError("並びのルールに整数引数は設定できません。")
    elif rule.rule_type == "max_consecutive_shift_type":
        _require_integer(integer)
        if len(shifts.get("shift_type", ())) != 1 or set(shifts) != {"shift_type"} or attrs:
            raise ValueError("同一勤務種類の最大連続数には勤務種類を 1 つ指定してください。")
    elif rule.rule_type == "qualification":
        _require_refs(shifts, {}, expected_roles={"shift_type": 1})
        if (
            set(attrs) != {"attribute"}
            or len(attrs["attribute"]) != 1
            or integer is not None
            or attributes[attrs["attribute"][0]].attribute_type != "qualification"
        ):
            raise ValueError("資格要件には勤務種類と属性を 1 つずつ指定してください。")
    elif rule.rule_type == "combination_exclude":
        if not attrs.get("member") or set(attrs) != {"member"} or shifts:
            raise ValueError("同席禁止には属性を 1 つ以上指定してください。")
        _require_integer(integer)
    elif rule.rule_type == "combination_include":
        if (
            shifts
            or set(attrs) != {"source", "required"}
            or len(attrs["source"]) != 1
            or len(attrs["required"]) != 1
            or attrs["source"][0] == attrs["required"][0]
            or integer is not None
        ):
            raise ValueError("同席必須には異なる属性を 1 つずつ指定してください。")
    else:
        _require_refs(shifts, attrs)
        if integer is not None:
            raise ValueError("この種類の制約ルールに整数引数は設定できません。")


def _require_integer(value: int | None) -> None:
    if type(value) is not int or not 1 <= value <= 99:
        raise ValueError("日数・人数は 1〜99 の整数にしてください。")


def _require_refs(
    shifts: dict[str, list[str]],
    attrs: dict[str, list[str]],
    *,
    expected_roles: dict[str, int] | None = None,
) -> None:
    if attrs or expected_roles is None and shifts:
        raise ValueError("この種類の制約ルールには参照項目を設定できません。")
    if expected_roles is not None:
        if shifts and set(shifts) != set(expected_roles):
            raise ValueError("制約ルールの勤務種類の役割が不正です。")
        for role, count in expected_roles.items():
            if len(shifts.get(role, ())) != count:
                raise ValueError("制約ルールの勤務種類の参照数が不正です。")


def _validate_warning_threshold(value: str | None) -> None:
    if not isinstance(value, str) or _DECIMAL.fullmatch(value) is None:
        raise ValueError("警告の基準値は正の十進数で入力してください。")
    try:
        number = Decimal(value)
    except InvalidOperation as error:
        raise ValueError("警告の基準値が不正です。") from error
    if not number.is_finite() or not 0 < number <= 168 or number * 60 % 1:
        raise ValueError("警告の基準値は 0 より大きく 168 時間以下にしてください。")


def _validate_uuid(value: str) -> None:
    try:
        if str(uuid.UUID(value)) != value:
            raise ValueError
    except (ValueError, AttributeError) as error:
        raise ValueError("識別子が UUID 形式ではありません。") from error
