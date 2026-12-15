from __future__ import annotations

import calendar
import hashlib
import json
import re
import types
from collections.abc import Callable
from dataclasses import asdict, dataclass, fields, is_dataclass, replace
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from typing import Union, cast, get_args, get_origin, get_type_hints

from shift_mini.core.calendar_contracts import (
    CalendarDay,
    CalendarMonthValue,
    DayType,
    StaffingAttributeRequirement,
    StaffingRequirement,
)
from shift_mini.core.constraint_contracts import ConstraintRule, LaborLawWarningRule
from shift_mini.core.constraint_service import validate_rule_shape
from shift_mini.core.master_contracts import (
    Attribute,
    EmploymentCategory,
    MonthlyConditions,
    ShiftMasterRepository,
    ShiftSettings,
    ShiftTarget,
    ShiftType,
    TargetAvailability,
    TargetMonthlyConditionOverrides,
    TargetShiftTypePreference,
    is_shift_type_configured,
)

_PLAIN_DECIMAL = re.compile(r"(?:0|[1-9][0-9]*)(?:\.[0-9]+)?\Z")
_CLOCK = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]\Z")


class MissingMonthValueError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class ResolvedMonthlyConditions:
    conditions: MonthlyConditions
    prescribed_days_off: int | None
    prescribed_work_hours: str | None
    effective_days_off: int | None
    effective_work_hours: str | None


@dataclass(frozen=True, slots=True)
class SnapshotTarget:
    shift_target_id: str
    staff_id: str
    staff_name_snapshot: str
    employment_category_id: str
    employment_start_date: str | None
    employment_end_date: str | None
    display_order: int
    attribute_ids: tuple[str, ...]
    shift_type_preferences: tuple[TargetShiftTypePreference, ...]
    availability: tuple[TargetAvailability, ...]
    monthly_conditions: ResolvedMonthlyConditions


@dataclass(frozen=True, slots=True)
class SnapshotDay:
    calendar_date: str
    day_type_id: str
    is_holiday: bool
    holiday_name: str | None
    requirements: tuple[StaffingRequirement, ...]
    attribute_requirements: tuple[StaffingAttributeRequirement, ...]


@dataclass(frozen=True, slots=True)
class MonthSnapshot:
    format_version: int
    target_month: str
    settings: ShiftSettings
    shift_types: tuple[ShiftType, ...]
    employment_categories: tuple[EmploymentCategory, ...]
    attributes: tuple[Attribute, ...]
    day_types: tuple[DayType, ...]
    targets: tuple[SnapshotTarget, ...]
    calendar_days: tuple[SnapshotDay, ...]
    monthly_values: tuple[CalendarMonthValue, ...]
    constraint_rules: tuple[ConstraintRule, ...]
    labor_law_warning_rules: tuple[LaborLawWarningRule, ...]


@dataclass(frozen=True, slots=True)
class SnapshotBuildResult:
    snapshot: MonthSnapshot
    excluded_rules: tuple[ConstraintRule, ...]


def build_snapshot_target(
    masters: ShiftMasterRepository,
    target: ShiftTarget,
    conditions: ResolvedMonthlyConditions,
    staff_name: str,
    shift_ids: set[str],
) -> SnapshotTarget:
    return SnapshotTarget(
        target.shift_target_id,
        target.staff_id,
        staff_name,
        target.employment_category_id,
        target.employment_start_date,
        target.employment_end_date,
        target.display_order,
        tuple(sorted(masters.list_target_attributes(target.shift_target_id))),
        tuple(
            sorted(
                (
                    item
                    for item in masters.list_target_shift_types(target.shift_target_id)
                    if item.shift_type_id in shift_ids
                ),
                key=lambda item: item.shift_type_id,
            )
        ),
        tuple(
            sorted(
                masters.list_target_availability(target.shift_target_id),
                key=lambda item: (
                    item.weekday,
                    item.display_order,
                    item.start_time,
                    item.availability_id,
                ),
            )
        ),
        conditions,
    )


def build_month_snapshot(
    masters: ShiftMasterRepository,
    target_month: str,
    days: tuple[CalendarDay, ...],
    shift_types: tuple[ShiftType, ...],
    targets: tuple[tuple[ShiftTarget, ResolvedMonthlyConditions, str], ...],
) -> SnapshotBuildResult:
    if not days or not targets:
        raise ValueError("写しには対象月の日付と対象者が必要です。")
    all_attributes = tuple(
        item
        for kind in ("position", "qualification", "label")
        for item in masters.list_attributes(kind)
    )
    all_categories = masters.list_employment_categories()
    shift_ids = {item.shift_type_id for item in shift_types}
    snapshot_targets = tuple(
        build_snapshot_target(masters, target, conditions, name, shift_ids)
        for target, conditions, name in targets
    )
    category_ids = {item.employment_category_id for item in snapshot_targets}
    categories = tuple(
        sorted(
            (
                item
                for item in all_categories
                if item.is_active or item.employment_category_id in category_ids
            ),
            key=lambda item: (item.display_order, item.employment_category_id),
        )
    )
    overrides = {
        item.calendar_day_id: item
        for item in masters.list_staffing_date_overrides(days[0].fiscal_year_id)
    }
    day_type_ids = {day.day_type_id for day in days}
    general_by_type = {
        identifier: {
            item.interval_index: item for item in masters.list_staffing_requirements(identifier)
        }
        for identifier in day_type_ids
    }
    attributes_by_type = {
        identifier: tuple(
            item
            for attribute in all_attributes
            for item in masters.list_staffing_attribute_requirements(
                identifier, attribute.attribute_id
            )
        )
        for identifier in day_type_ids
    }
    referenced_attributes = {
        identifier for target in snapshot_targets for identifier in target.attribute_ids
    }
    calendar_days: list[SnapshotDay] = []
    for day in sorted(days, key=lambda item: item.calendar_date):
        override = overrides.get(day.calendar_day_id)
        if override is None:
            general_rows = general_by_type[day.day_type_id]
            requirements = tuple(
                general_rows.get(index, StaffingRequirement(index, 0, None)) for index in range(48)
            )
            attribute_rows = attributes_by_type[day.day_type_id]
        else:
            requirements = tuple(
                sorted(override.requirements, key=lambda item: item.interval_index)
            )
            attribute_rows = override.attribute_requirements
        referenced_attributes.update(
            item.attribute_id for item in attribute_rows if item.minimum_staff > 0
        )
        calendar_days.append(
            SnapshotDay(
                day.calendar_date,
                day.day_type_id,
                day.is_holiday,
                day.holiday_name,
                requirements,
                tuple(
                    sorted(
                        attribute_rows, key=lambda item: (item.attribute_id, item.interval_index)
                    )
                ),
            )
        )
    attributes = tuple(
        sorted(
            (
                item
                for item in all_attributes
                if item.is_active or item.attribute_id in referenced_attributes
            ),
            key=lambda item: (item.attribute_type, item.display_order, item.attribute_id),
        )
    )
    attribute_ids = {item.attribute_id for item in attributes}
    for index, day in enumerate(calendar_days):
        rows = {
            (item.attribute_id, item.interval_index): item.minimum_staff
            for item in day.attribute_requirements
        }
        calendar_days[index] = replace(
            day,
            attribute_requirements=tuple(
                StaffingAttributeRequirement(
                    attribute.attribute_id,
                    interval,
                    rows.get((attribute.attribute_id, interval), 0),
                )
                for attribute in sorted(attributes, key=lambda item: item.attribute_id)
                for interval in range(48)
            ),
        )
    target_ids = {item.shift_target_id for item in snapshot_targets}
    category_ids = {item.employment_category_id for item in categories}
    included: list[ConstraintRule] = []
    excluded: list[ConstraintRule] = []
    for rule in masters.list_constraint_rules():
        if not rule.is_active:
            continue
        scope_ids = {
            "individual": target_ids,
            "employment_category": category_ids,
            "attribute": attribute_ids,
        }
        scope_ok = (
            rule.target_scope == "all"
            or (rule.target_scope == "employment_category" and rule.target_id is None)
            or (rule.target_scope in scope_ids and rule.target_id in scope_ids[rule.target_scope])
        )
        refs_ok = all(identifier in shift_ids for _, identifier in rule.shift_type_refs) and all(
            identifier in attribute_ids for _, identifier in rule.attribute_refs
        )
        normalized = replace(
            rule,
            shift_type_refs=tuple(sorted(rule.shift_type_refs)),
            attribute_refs=tuple(sorted(rule.attribute_refs)),
        )
        (included if scope_ok and refs_ok else excluded).append(normalized)
    used_day_types = {item.day_type_id for item in days}
    snapshot = MonthSnapshot(
        3,
        target_month,
        masters.get_settings(),
        tuple(
            replace(
                item,
                breaks=tuple(
                    sorted(
                        item.breaks,
                        key=lambda part: (
                            part.display_order,
                            part.start_time,
                            part.shift_type_break_id or "",
                        ),
                    )
                ),
            )
            for item in sorted(
                shift_types, key=lambda item: (item.display_order, item.shift_type_id)
            )
        ),
        categories,
        attributes,
        tuple(
            sorted(
                (item for item in masters.list_day_types() if item.day_type_id in used_day_types),
                key=lambda item: (item.display_order, item.day_type_id),
            )
        ),
        tuple(
            sorted(snapshot_targets, key=lambda item: (item.display_order, item.shift_target_id))
        ),
        tuple(calendar_days),
        tuple(
            sorted(
                (
                    value
                    for value in masters.list_calendar_month_values(days[0].fiscal_year_id)
                    if value.month == int(target_month[5:7])
                    and value.employment_category_id in category_ids
                ),
                key=lambda item: item.employment_category_id,
            )
        ),
        tuple(sorted(included, key=lambda item: (item.display_order, item.constraint_rule_id))),
        tuple(sorted(masters.list_labor_law_warning_rules(), key=lambda item: item.rule_type)),
    )
    _validate_snapshot(snapshot)
    return SnapshotBuildResult(snapshot, tuple(excluded))


def snapshot_json(snapshot: MonthSnapshot) -> str:
    _validate_snapshot(snapshot)
    value = asdict(snapshot)
    if snapshot.format_version == 1:
        for shift in value["shift_types"]:
            shift.pop("auto_assignable")
    if snapshot.format_version < 3:
        for shift in value["shift_types"]:
            shift.pop("paid_leave_half_units")
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def snapshot_sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def parse_month_snapshot(value: str) -> MonthSnapshot:
    def reject_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, item in pairs:
            if key in result:
                raise ValueError("写しの JSON に重複したキーがあります。")
            result[key] = item
        return result

    try:
        raw: object = json.loads(value, object_pairs_hook=reject_duplicate_keys)
    except (json.JSONDecodeError, RecursionError) as error:
        raise ValueError("月の写しの JSON 形式が不正です。") from error
    if isinstance(raw, dict):
        snapshot_data = cast(dict[str, object], raw)
        snapshot_format = snapshot_data.get("format_version")
        shift_types = snapshot_data.get("shift_types")
        if type(snapshot_format) is int and snapshot_format in {1, 2, 3}:
            if not isinstance(shift_types, list):
                raise ValueError("月の写しの勤務種類が不正です。")
            for raw_shift in cast(list[object], shift_types):
                if not isinstance(raw_shift, dict):
                    raise ValueError("月の写しの勤務種類が不正です。")
                shift = cast(dict[str, object], raw_shift)
                if snapshot_format == 1:
                    shift["auto_assignable"] = not (
                        shift.get("fixed_preference") is True
                        or (
                            shift.get("category") == "work"
                            and shift.get("counts_for_staffing") is False
                        )
                    )
                if snapshot_format in {1, 2}:
                    shift["paid_leave_half_units"] = 0
    decoded = _decode_snapshot_value(cast(object, raw), MonthSnapshot)
    if not isinstance(decoded, MonthSnapshot):
        raise ValueError("月の写しの JSON 形式が不正です。")
    snapshot = decoded
    _validate_snapshot(snapshot)
    return snapshot


@lru_cache
def _snapshot_field_types(cls: type[object]) -> tuple[tuple[str, object], ...]:
    if not is_dataclass(cls):
        raise TypeError("写しの構造が不正です。")
    hints = get_type_hints(cls)
    return tuple((item.name, hints[item.name]) for item in fields(cls))


def _decode_snapshot_value(value: object, annotation: object) -> object:
    origin = get_origin(annotation)
    args = get_args(annotation)
    if origin in (types.UnionType, Union):
        last_error: ValueError | None = None
        for option in args:
            try:
                return _decode_snapshot_value(value, option)
            except ValueError as error:
                last_error = error
        raise ValueError("月の写しの値の型が不正です。") from last_error
    if origin is tuple:
        if not isinstance(value, list):
            raise ValueError("月の写しの配列が不正です。")
        items = cast(list[object], value)
        if len(args) == 2 and args[1] is Ellipsis:
            return tuple(_decode_snapshot_value(item, args[0]) for item in items)
        if len(items) != len(args):
            raise ValueError("月の写しの配列の要素数が不正です。")
        return tuple(
            _decode_snapshot_value(item, item_type)
            for item, item_type in zip(items, args, strict=True)
        )
    if isinstance(annotation, type) and is_dataclass(annotation):
        if not isinstance(value, dict):
            raise ValueError("月の写しの JSON 形式が不正です。")
        values = cast(dict[str, object], value)
        field_types = _snapshot_field_types(annotation)
        if set(values) != {name for name, _ in field_types}:
            raise ValueError("月の写しの JSON 形式が不正です。")
        constructor = cast(Callable[..., object], annotation)
        return constructor(
            **{
                name: _decode_snapshot_value(values[name], field_type)
                for name, field_type in field_types
            }
        )
    if annotation in (str, int, bool, type(None)) and type(value) is annotation:
        return value
    raise ValueError("月の写しの値の型が不正です。")


def _validate_snapshot(snapshot: MonthSnapshot) -> None:
    if snapshot.format_version not in {1, 2, 3}:
        raise ValueError("月の写しの形式版が不正です。")
    if re.fullmatch(r"[0-9]{4}-(?:0[1-9]|1[0-2])", snapshot.target_month) is None:
        raise ValueError("月の写しの対象月が不正です。")
    try:
        year, month = (int(value) for value in snapshot.target_month.split("-"))
        first = date(year, month, 1)
        last_day = calendar.monthrange(year, month)[1]
    except ValueError as error:
        raise ValueError("月の写しの対象月が不正です。") from error
    settings = snapshot.settings
    if settings.accounting_method not in {"start_day", "split"}:
        raise ValueError("月の写しの計上方式が不正です。")
    if settings.conversion_unit not in {"0.5", "1"}:
        raise ValueError("月の写しの換算値の最小単位が不正です。")
    if (
        not 0 <= settings.week_start_day <= 6
        or settings.legal_holiday_mode not in {"weekly_one", "four_in_four_weeks"}
        or (
            settings.legal_holiday_mode == "four_in_four_weeks"
            and settings.four_week_start_date is None
        )
        or min(
            settings.preference_weight_high,
            settings.preference_weight_medium,
            settings.preference_weight_low,
        )
        <= 0
    ):
        raise ValueError("月の写しのアプリ設定が不正です。")
    if settings.four_week_start_date is not None:
        _validate_date(settings.four_week_start_date)
    shifts = {item.shift_type_id for item in snapshot.shift_types}
    categories = {item.employment_category_id for item in snapshot.employment_categories}
    attributes = {item.attribute_id for item in snapshot.attributes}
    day_types = {item.day_type_id for item in snapshot.day_types}
    targets = {item.shift_target_id for item in snapshot.targets}
    for identifiers, items in (
        (shifts, snapshot.shift_types),
        (categories, snapshot.employment_categories),
        (attributes, snapshot.attributes),
        (day_types, snapshot.day_types),
        (targets, snapshot.targets),
    ):
        if len(identifiers) != len(items) or "" in identifiers:
            raise ValueError("月の写しの識別子が重複または未指定です。")
    if sum(item.is_default_holiday for item in snapshot.shift_types) != 1:
        raise ValueError("月の写しに既定の休日種別がありません。")
    for shift in snapshot.shift_types:
        if type(shift.auto_assignable) is not bool:
            raise ValueError("月の写しの自動生成割当設定が不正です。")
        if (
            type(shift.paid_leave_half_units) is not int
            or shift.paid_leave_half_units not in {0, 1, 2}
            or (snapshot.format_version < 3 and shift.paid_leave_half_units != 0)
        ):
            raise ValueError("勤務種類の有休取得日数の設定が不正です。")
        if not shift.is_active or not is_shift_type_configured(shift):
            raise ValueError("月の写しに使用できない勤務種類があります。")
        _validate_hours(shift.credited_hours_start, "計上時間")
        _validate_hours(shift.credited_hours_next_day, "翌日分の計上時間")
        if _PLAIN_DECIMAL.fullmatch(shift.conversion_value) is None:
            raise ValueError("勤務日数換算値が不正です。")
        try:
            conversion = Decimal(shift.conversion_value)
            valid_conversion = (
                conversion <= 2 and conversion % Decimal(settings.conversion_unit) == 0
            )
        except InvalidOperation as error:
            raise ValueError("勤務日数換算値が不正です。") from error
        if not valid_conversion:
            raise ValueError("勤務日数換算値が最小単位で割り切れません。")
        if shift.has_working_hours:
            if shift.start_time is None or shift.end_time is None:
                raise ValueError("勤務時刻が不正です。")
            start = _clock_minutes(shift.start_time)
            end = _clock_minutes(shift.end_time) + (1440 if shift.ends_next_day else 0)
            if not 1 <= end - start <= 1440:
                raise ValueError("勤務の拘束時間が不正です。")
            intervals: list[tuple[int, int]] = []
            for item in shift.breaks:
                break_start = _clock_minutes(item.start_time) + (1440 if item.start_next_day else 0)
                break_end = _clock_minutes(item.end_time) + (1440 if item.end_next_day else 0)
                if (
                    item.break_type not in {"break", "nap"}
                    or not start <= break_start < break_end <= end
                ):
                    raise ValueError("休憩・仮眠の時間帯が不正です。")
                intervals.append((break_start, break_end))
            intervals.sort()
            if any(
                right[0] < left[1] for left, right in zip(intervals, intervals[1:], strict=False)
            ):
                raise ValueError("休憩・仮眠の時間帯が重複しています。")
        elif (
            shift.start_time is not None
            or shift.end_time is not None
            or shift.ends_next_day
            or shift.breaks
        ):
            raise ValueError("拘束時間のない勤務種類の時刻が不正です。")
        if (not shift.ends_next_day and Decimal(shift.credited_hours_next_day) != 0) or (
            Decimal(shift.credited_hours_start or "0") + Decimal(shift.credited_hours_next_day) > 24
        ):
            raise ValueError("勤務種類の計上時間が不正です。")
    categories_by_id = {
        item.employment_category_id: item for item in snapshot.employment_categories
    }
    if len({item.staff_id for item in snapshot.targets}) != len(snapshot.targets):
        raise ValueError("月の対象者の担当者が重複しています。")
    for target in snapshot.targets:
        if (
            target.employment_category_id not in categories
            or not set(target.attribute_ids) <= attributes
        ):
            raise ValueError("月の対象者が存在しない雇用区分または属性を参照しています。")
        preferences = [item.shift_type_id for item in target.shift_type_preferences]
        if len(set(preferences)) != len(preferences) or not set(preferences) <= shifts:
            raise ValueError("月の対象者の勤務種類の参照が不正です。")
        if len(set(target.attribute_ids)) != len(target.attribute_ids):
            raise ValueError("月の対象者の属性が重複しています。")
        if (
            not target.staff_id
            or not target.staff_name_snapshot.strip()
            or target.display_order < 0
        ):
            raise ValueError("月の対象者の担当者情報が不正です。")
        if any(
            item.preference not in {"preferred", "normal", "avoid"}
            for item in target.shift_type_preferences
        ):
            raise ValueError("月の対象者の勤務種類の選好が不正です。")
        start_date = (
            _validate_date(target.employment_start_date)
            if target.employment_start_date is not None
            else None
        )
        end_date = (
            _validate_date(target.employment_end_date)
            if target.employment_end_date is not None
            else None
        )
        if start_date and end_date and start_date > end_date:
            raise ValueError("月の対象者の在籍期間が不正です。")
        if start_date and start_date > date(year, month, last_day) or end_date and end_date < first:
            raise ValueError("月の対象者の在籍期間が対象月と重なりません。")
        for item in target.availability:
            start = _clock_minutes(item.start_time)
            end = _clock_minutes(item.end_time) + (1440 if item.ends_next_day else 0)
            if not 0 <= item.weekday <= 6 or not 1 <= end - start <= 1440:
                raise ValueError("勤務可能時間帯が不正です。")
        if len({item.availability_id for item in target.availability}) != len(target.availability):
            raise ValueError("勤務可能時間帯の識別子が重複しています。")
        conditions = target.monthly_conditions
        values = conditions.conditions
        if (conditions.prescribed_days_off is not None and conditions.prescribed_days_off < 0) or (
            conditions.effective_days_off is not None and conditions.effective_days_off < 0
        ):
            raise ValueError("月間条件の公休数が不正です。")
        if values.monthly_public_work_limit is not None and values.monthly_public_work_limit < 0:
            raise ValueError("月間公出上限が不正です。")
        if values.condition_type != categories_by_id[target.employment_category_id].condition_type:
            raise ValueError("対象者と雇用区分の月間条件の型が一致しません。")
        for hours in (
            values.regular_hours_min,
            values.regular_hours_max,
            values.regular_hours_target,
            values.regular_hours_tolerance,
            values.part_monthly_hours_limit,
            values.part_weekly_hours_limit,
            conditions.prescribed_work_hours,
            conditions.effective_work_hours,
        ):
            if hours is not None:
                _validate_hours(hours, "月間条件の時間")
        if values.condition_type == "regular":
            if values.condition_strength not in {"required", "preferred"}:
                raise ValueError("月間条件の強制力が不正です。")
            for enabled, minimum, maximum in (
                (
                    values.regular_hours_range_enabled,
                    values.regular_hours_min,
                    values.regular_hours_max,
                ),
                (
                    values.regular_days_range_enabled,
                    values.regular_days_min,
                    values.regular_days_max,
                ),
            ):
                if enabled:
                    if (
                        minimum is None
                        or maximum is None
                        or Decimal(minimum) < 0
                        or Decimal(minimum) > Decimal(maximum)
                    ):
                        raise ValueError("月間条件の下限・上限が不正です。")
                elif minimum is not None or maximum is not None:
                    raise ValueError("無効な月間条件に下限・上限があります。")
            expected_days = (
                (
                    conditions.prescribed_days_off
                    if values.days_off_source == "calendar"
                    else values.fixed_days_off
                )
                if values.fixed_days_off_enabled
                else None
            )
            expected_hours = (
                (
                    conditions.prescribed_work_hours
                    if values.hours_target_source == "calendar"
                    else values.regular_hours_target
                )
                if values.regular_hours_target_enabled
                else None
            )
            if (
                values.days_off_source not in {"calendar", "fixed"}
                or values.hours_target_source not in {"calendar", "fixed"}
                or conditions.effective_days_off != expected_days
                or conditions.effective_work_hours != expected_hours
                or values.fixed_days_off_enabled
                and expected_days is None
                or values.regular_hours_target_enabled
                and (expected_hours is None or values.regular_hours_tolerance is None)
            ):
                raise ValueError("解決済み月間条件が不正です。")
        elif (
            values.condition_type != "part"
            or values.part_method not in {"regular", "requested_days_only"}
            or conditions.effective_days_off is not None
            or conditions.effective_work_hours is not None
        ):
            raise ValueError("対象者の月間条件の型またはパート方式が不正です。")
    expected_dates = tuple((first + timedelta(days=index)).isoformat() for index in range(last_day))
    if tuple(item.calendar_date for item in snapshot.calendar_days) != expected_dates:
        raise ValueError("月の写しのカレンダーが不完全です。")
    for day in snapshot.calendar_days:
        if day.day_type_id not in day_types:
            raise ValueError("月の写しに存在しない日区分があります。")
        if day.is_holiday:
            if not day.holiday_name or day.holiday_name != day.holiday_name.strip():
                raise ValueError("月の写しの祝日名が不正です。")
        elif day.holiday_name is not None:
            raise ValueError("月の写しの祝日が不正です。")
        if tuple(item.interval_index for item in day.requirements) != tuple(range(48)):
            raise ValueError("月の写しの必要人員は 48 区間必要です。")
        if any(
            not 0 <= item.minimum_staff <= 99
            or (
                item.maximum_staff is not None
                and not item.minimum_staff <= item.maximum_staff <= 99
            )
            for item in day.requirements
        ):
            raise ValueError("月の写しの必要人員が不正です。")
        intervals_by_attribute: dict[str, set[int]] = {}
        for item in day.attribute_requirements:
            attribute_intervals = intervals_by_attribute.setdefault(item.attribute_id, set())
            if (
                item.interval_index in attribute_intervals
                or item.attribute_id not in attributes
                or not 0 <= item.interval_index < 48
                or not 0 <= item.minimum_staff <= 99
            ):
                raise ValueError("月の写しの属性別必要人員が不正です。")
            attribute_intervals.add(item.interval_index)
        if any(group != set(range(48)) for group in intervals_by_attribute.values()):
            raise ValueError("月の写しの属性別必要人員は 48 区間必要です。")
    if len({item.constraint_rule_id for item in snapshot.constraint_rules}) != len(
        snapshot.constraint_rules
    ):
        raise ValueError("月の写しの制約ルールが重複しています。")
    for rule in snapshot.constraint_rules:
        scope_ids = {
            "individual": targets,
            "employment_category": categories,
            "attribute": attributes,
        }
        scope_ok = (
            rule.target_scope == "all"
            and rule.target_id is None
            or (rule.target_scope == "employment_category" and rule.target_id is None)
            or (rule.target_scope in scope_ids and rule.target_id in scope_ids[rule.target_scope])
        )
        if (
            not rule.is_active
            or not scope_ok
            or any(identifier not in shifts for _, identifier in rule.shift_type_refs)
            or any(identifier not in attributes for _, identifier in rule.attribute_refs)
        ):
            raise ValueError("月の写しの制約ルールの参照が不正です。")
        if (
            rule.strength not in {"required", "preferred"}
            or (rule.strength == "required" and rule.priority is not None)
            or (
                rule.strength == "preferred"
                and (rule.priority is None or not 1 <= rule.priority <= 3)
            )
        ):
            raise ValueError("月の写しの制約ルールの強さが不正です。")
        validate_rule_shape(rule, {item.attribute_id: item for item in snapshot.attributes}, shifts)
    warning_types = {item.rule_type for item in snapshot.labor_law_warning_rules}
    if warning_types != {
        "variable_working_hours_total",
        "weekly_legal_holiday",
        "part_weekly_hours",
    } or len(snapshot.labor_law_warning_rules) != len(warning_types):
        raise ValueError("月の写しの労働基準法の警告ルールが不正です。")
    for warning in snapshot.labor_law_warning_rules:
        if warning.rule_type == "weekly_legal_holiday":
            if warning.threshold_decimal is not None:
                raise ValueError("法定休日の警告の基準値が不正です。")
        else:
            _validate_hours(warning.threshold_decimal, "労働基準法の警告の基準値")
            if (
                warning.threshold_decimal is None
                or not 0 < Decimal(warning.threshold_decimal) <= 168
            ):
                raise ValueError("労働基準法の警告の基準値が不正です。")
    seen_month_values: set[str] = set()
    for value in snapshot.monthly_values:
        if (
            value.employment_category_id not in categories
            or value.employment_category_id in seen_month_values
            or value.month != month
        ):
            raise ValueError("月の写しの月別値の参照が不正です。")
        seen_month_values.add(value.employment_category_id)
        if value.prescribed_days_off < 0:
            raise ValueError("月の写しの所定公休数が不正です。")
        _validate_hours(value.prescribed_work_hours, "所定労働時間")


def _validate_date(value: str) -> date:
    try:
        parsed = date.fromisoformat(value)
        if parsed.isoformat() != value:
            raise ValueError
        return parsed
    except ValueError as error:
        raise ValueError("月の写しの日付が不正です。") from error


def _clock_minutes(value: str) -> int:
    if _CLOCK.fullmatch(value) is None:
        raise ValueError("月の写しの時刻が不正です。")
    hour, minute = value.split(":")
    return int(hour) * 60 + int(minute)


def resolve_monthly_conditions(
    defaults: MonthlyConditions,
    overrides: TargetMonthlyConditionOverrides,
    month_value: CalendarMonthValue | None,
) -> ResolvedMonthlyConditions:
    if defaults.condition_type != overrides.condition_type:
        raise ValueError("雇用区分と対象者の月間条件の型が一致しません。")

    changes: dict[str, object] = {}
    for flag, related_fields in (
        ("regular_hours_range_enabled", ("regular_hours_min", "regular_hours_max")),
        ("regular_hours_target_enabled", ("regular_hours_target", "regular_hours_tolerance")),
        ("regular_days_range_enabled", ("regular_days_min", "regular_days_max")),
        ("fixed_days_off_enabled", ("fixed_days_off",)),
    ):
        value = getattr(overrides, flag)
        if value is not None:
            changes[flag] = value
            for field in related_fields:
                changes[field] = getattr(overrides, field)
    for field in (
        "days_off_source",
        "hours_target_source",
        "condition_strength",
        "public_work_auto_assignment",
        "part_method",
        "part_monthly_hours_limit",
        "part_weekly_hours_limit",
    ):
        value = getattr(overrides, field)
        if value is not None:
            changes[field] = value
    if overrides.monthly_public_work_limit_mode == "fixed":
        if (
            type(overrides.monthly_public_work_limit) is not int
            or overrides.monthly_public_work_limit < 0
        ):
            raise ValueError("個人の月間公出上限は 0 以上の整数にしてください。")
        changes["monthly_public_work_limit"] = overrides.monthly_public_work_limit
    elif overrides.monthly_public_work_limit_mode == "unlimited":
        changes["monthly_public_work_limit"] = None
    elif overrides.monthly_public_work_limit_mode not in (None, "inherit"):
        raise ValueError("月間公出上限の上書き方法が不正です。")

    values = replace(defaults, **changes)
    prescribed_days_off = None if month_value is None else month_value.prescribed_days_off
    prescribed_work_hours = None if month_value is None else month_value.prescribed_work_hours
    if month_value is not None:
        if type(prescribed_days_off) is not int or prescribed_days_off < 0:
            raise ValueError("月別の所定公休数が不正です。")
        _validate_hours(prescribed_work_hours, "月別の所定労働時間")

    effective_days_off: int | None = None
    effective_work_hours: str | None = None
    if values.condition_type == "regular":
        if values.fixed_days_off_enabled:
            if values.days_off_source == "calendar":
                if prescribed_days_off is None:
                    raise MissingMonthValueError(
                        "カレンダーの所定公休数の月別値を設定してください。"
                    )
                effective_days_off = prescribed_days_off
            elif values.days_off_source == "fixed":
                if type(values.fixed_days_off) is not int or values.fixed_days_off < 0:
                    raise ValueError("固定公休数を設定してください。")
                effective_days_off = values.fixed_days_off
            else:
                raise ValueError("公休数の参照方法が不正です。")
        if values.regular_hours_target_enabled:
            _validate_hours(values.regular_hours_tolerance, "就業時間の許容幅")
            if values.hours_target_source == "calendar":
                if prescribed_work_hours is None:
                    raise MissingMonthValueError(
                        "カレンダーの所定労働時間の月別値を設定してください。"
                    )
                effective_work_hours = prescribed_work_hours
            elif values.hours_target_source == "fixed":
                _validate_hours(values.regular_hours_target, "就業時間の目標")
                effective_work_hours = values.regular_hours_target
            else:
                raise ValueError("就業時間目標の参照方法が不正です。")
    elif values.condition_type != "part":
        raise ValueError("月間条件の型が不正です。")
    return ResolvedMonthlyConditions(
        values,
        prescribed_days_off,
        prescribed_work_hours,
        effective_days_off,
        effective_work_hours,
    )


def _validate_hours(value: str | None, label: str) -> None:
    if not isinstance(value, str) or _PLAIN_DECIMAL.fullmatch(value) is None:
        raise ValueError(f"{label}は通常の十進数表記で入力してください。")
    try:
        minutes = Decimal(value) * 60
    except InvalidOperation as error:
        raise ValueError(f"{label}が不正です。") from error
    if not minutes.is_finite() or minutes != minutes.to_integral_value():
        raise ValueError(f"{label}は分単位に割り切れる数値にしてください。")
