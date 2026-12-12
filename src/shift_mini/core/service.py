from __future__ import annotations

import re
import uuid
from dataclasses import replace
from datetime import date
from decimal import Decimal, InvalidOperation

from shift_mini.core.common_settings import CommonSettingsReader, CommonStaff
from shift_mini.core.master_contracts import (
    Attribute,
    EmploymentCategory,
    MonthlyConditions,
    ShiftMasterRepository,
    ShiftSettings,
)

_ATTRIBUTE_TYPES = frozenset({"position", "qualification", "label"})
_PLAIN_DECIMAL = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?\Z")


class ShiftService:
    def __init__(
        self,
        common_settings: CommonSettingsReader,
        master_repository: ShiftMasterRepository,
    ) -> None:
        self._common_settings = common_settings
        self._masters = master_repository

    def list_staff(self, *, include_inactive: bool = False) -> tuple[CommonStaff, ...]:
        return self._common_settings.list_staff(include_inactive=include_inactive)

    def timezone(self) -> str:
        return self._common_settings.get_timezone()

    def get_settings(self) -> ShiftSettings:
        return self._masters.get_settings()

    def save_settings(self, settings: ShiftSettings) -> None:
        _validate_settings(settings)
        with self._masters.transaction():
            current = self._masters.get_settings()
            if (
                settings.fiscal_year_start_month != current.fiscal_year_start_month
                and self._masters.has_fiscal_years()
            ):
                raise ValueError("年度カレンダーがある場合、年度開始月は変更できません。")
            if settings.conversion_unit != current.conversion_unit:
                for value in self._masters.shift_conversion_values():
                    if Decimal(value) % Decimal(settings.conversion_unit) != 0:
                        raise ValueError("既存の換算値が新しい最小単位で割り切れません。")
            self._masters.save_settings(settings)

    def list_employment_categories(self) -> tuple[EmploymentCategory, ...]:
        return self._masters.list_employment_categories()

    def employment_category_type_in_use(self, category_id: str) -> bool:
        return self._masters.employment_category_type_in_use(category_id)

    def save_employment_category(
        self,
        *,
        category_id: str | None,
        name: str,
        condition_type: str,
        display_order: int,
        is_active: bool,
    ) -> str:
        _validate_name(name)
        if condition_type not in {"regular", "part"}:
            raise ValueError("月間条件の型が不正です。")
        if type(display_order) is not int or display_order < 0:
            raise ValueError("表示順は 0 以上の整数にしてください。")
        identifier = str(uuid.uuid4()) if category_id is None else category_id
        _validate_uuid(identifier)
        with self._masters.transaction():
            if category_id is None:
                self._masters.create_employment_category(
                    EmploymentCategory(identifier, name, condition_type, display_order, is_active)
                )
            else:
                existing = next(
                    (
                        item
                        for item in self._masters.list_employment_categories()
                        if item.employment_category_id == identifier
                    ),
                    None,
                )
                if existing is None:
                    raise ValueError("雇用区分が見つかりません。")
                if existing.condition_type != condition_type and (
                    self._masters.employment_category_type_in_use(identifier)
                ):
                    raise ValueError(
                        "対象者・月別値・制約ルールから参照されている雇用区分の型は変更できません。"
                    )
                self._masters.save_employment_category(
                    EmploymentCategory(identifier, name, condition_type, display_order, is_active)
                )
        return identifier

    def get_monthly_conditions(self, category_id: str) -> MonthlyConditions:
        return self._masters.get_monthly_conditions(category_id)

    def save_monthly_conditions(self, category_id: str, values: MonthlyConditions) -> None:
        _validate_monthly_conditions(values)
        values = _normalize_monthly_conditions(values)
        with self._masters.transaction():
            category = next(
                (
                    item
                    for item in self._masters.list_employment_categories()
                    if item.employment_category_id == category_id
                ),
                None,
            )
            if category is None:
                raise ValueError("雇用区分が見つかりません。")
            if category.condition_type != values.condition_type:
                raise ValueError("雇用区分の条件の型と月間条件が一致しません。")
            self._masters.save_monthly_conditions(category_id, values)

    def list_attributes(self, attribute_type: str) -> tuple[Attribute, ...]:
        if attribute_type not in _ATTRIBUTE_TYPES:
            raise ValueError("属性の種別が不正です。")
        return self._masters.list_attributes(attribute_type)

    def save_attribute(
        self,
        *,
        attribute_id: str | None,
        attribute_type: str,
        name: str,
        display_order: int,
        is_active: bool,
    ) -> str:
        if attribute_type not in _ATTRIBUTE_TYPES:
            raise ValueError("属性の種別が不正です。")
        _validate_name(name)
        if type(display_order) is not int or display_order < 0:
            raise ValueError("表示順は 0 以上の整数にしてください。")
        identifier = str(uuid.uuid4()) if attribute_id is None else attribute_id
        _validate_uuid(identifier)
        value = Attribute(identifier, attribute_type, name, display_order, is_active)
        with self._masters.transaction():
            if attribute_id is None:
                self._masters.create_attribute(value)
            else:
                if not any(
                    item.attribute_id == identifier
                    for item in self._masters.list_attributes(attribute_type)
                ):
                    raise ValueError("属性が見つかりません。")
                self._masters.save_attribute(value)
        return identifier


def _validate_settings(settings: ShiftSettings) -> None:
    if (
        type(settings.fiscal_year_start_month) is not int
        or not 1 <= settings.fiscal_year_start_month <= 12
    ):
        raise ValueError("年度開始月は 1〜12 月にしてください。")
    if type(settings.week_start_day) is not int or not 0 <= settings.week_start_day <= 6:
        raise ValueError("週の起算曜日が不正です。")
    if settings.accounting_method not in {None, "start_day", "split"}:
        raise ValueError("日付またぎ勤務の計上方式が不正です。")
    if settings.legal_holiday_mode not in {"weekly_one", "four_in_four_weeks"}:
        raise ValueError("法定休日の判定方式が不正です。")
    if (
        settings.legal_holiday_mode == "four_in_four_weeks"
        or settings.four_week_start_date is not None
    ):
        _validate_date(settings.four_week_start_date, "4 週 4 日の起算日")
    if settings.conversion_unit not in {"0.5", "1"}:
        raise ValueError("勤務日数換算値の最小単位が不正です。")
    for value, label in (
        (settings.solver_time_limit_seconds, "生成時間上限"),
        (settings.solver_worker_limit, "ワーカー数上限"),
        (settings.preference_weight_high, "希望の重み (高)"),
        (settings.preference_weight_medium, "希望の重み (中)"),
        (settings.preference_weight_low, "希望の重み (低)"),
    ):
        if type(value) is not int or value <= 0:
            raise ValueError(f"{label}は 1 以上の整数にしてください。")


def _validate_monthly_conditions(values: MonthlyConditions) -> None:
    if values.condition_type == "regular":
        part_values = (
            values.part_method,
            values.part_monthly_hours_limit,
            values.part_weekly_hours_limit,
        )
        if any(value is not None for value in part_values):
            raise ValueError("正社員型にパート型の項目は設定できません。")
        _validate_range(
            values.regular_hours_range_enabled,
            values.regular_hours_min,
            values.regular_hours_max,
            "就業時間の下限・上限",
            allow_decimal=True,
        )
        if values.regular_hours_target_enabled:
            _validate_nonnegative_decimal(values.regular_hours_target, "就業時間の目標")
            _validate_nonnegative_decimal(values.regular_hours_tolerance, "就業時間の許容幅")
        elif values.regular_hours_target is not None or values.regular_hours_tolerance is not None:
            raise ValueError("無効な就業時間目標の値を設定できません。")
        _validate_range(
            values.regular_days_range_enabled,
            values.regular_days_min,
            values.regular_days_max,
            "就業日数の下限・上限",
            allow_decimal=False,
        )
        if values.fixed_days_off_enabled:
            if type(values.fixed_days_off) is not int or values.fixed_days_off < 0:
                raise ValueError("固定公休数は 0 以上の整数にしてください。")
        elif values.fixed_days_off is not None:
            raise ValueError("無効な固定公休数を設定できません。")
        if values.days_off_source not in {"calendar", "fixed"}:
            raise ValueError("公休数の参照方法が不正です。")
        if values.days_off_source == "fixed" and not values.fixed_days_off_enabled:
            raise ValueError("固定値を参照する場合は公休数固定方式を有効にしてください。")
        if values.hours_target_source not in {"calendar", "fixed"}:
            raise ValueError("就業時間目標の参照方法が不正です。")
        if values.hours_target_source == "fixed" and not values.regular_hours_target_enabled:
            raise ValueError("固定値を参照する場合は就業時間目標方式を有効にしてください。")
        if values.condition_strength not in {"required", "preferred"}:
            raise ValueError("月間条件の強制力が不正です。")
        if values.public_work_auto_assignment is None:
            raise ValueError("公出の自動割当の許可を指定してください。")
        if values.monthly_public_work_limit is not None and (
            type(values.monthly_public_work_limit) is not int
            or values.monthly_public_work_limit < 0
        ):
            raise ValueError("月間公出上限は 0 以上の整数にしてください。")
    elif values.condition_type == "part":
        regular_values = (
            values.regular_hours_range_enabled,
            values.regular_hours_min,
            values.regular_hours_max,
            values.regular_hours_target_enabled,
            values.regular_hours_target,
            values.regular_hours_tolerance,
            values.regular_days_range_enabled,
            values.regular_days_min,
            values.regular_days_max,
            values.fixed_days_off_enabled,
            values.fixed_days_off,
        )
        if any(value is not None for value in regular_values):
            raise ValueError("パート型に正社員型の項目は設定できません。")
        if values.part_method not in {"regular", "requested_days_only"}:
            raise ValueError("パートの勤務方式が不正です。")
        if (
            values.days_off_source != "calendar"
            or values.hours_target_source != "calendar"
            or values.condition_strength != "preferred"
            or values.public_work_auto_assignment is not False
            or values.monthly_public_work_limit is not None
        ):
            raise ValueError("パート型に正社員型の月間条件項目は設定できません。")
        for value, label in (
            (values.part_monthly_hours_limit, "月間上限時間"),
            (values.part_weekly_hours_limit, "週間上限時間"),
        ):
            if value is not None:
                _validate_nonnegative_decimal(value, label)
    else:
        raise ValueError("月間条件の型が不正です。")


def _validate_range(
    enabled: bool | None,
    minimum: str | int | None,
    maximum: str | int | None,
    label: str,
    *,
    allow_decimal: bool,
) -> None:
    if enabled:
        if allow_decimal:
            low = _validate_nonnegative_decimal(minimum, f"{label}の下限")
            high = _validate_nonnegative_decimal(maximum, f"{label}の上限")
        else:
            if type(minimum) is not int or type(maximum) is not int or minimum < 0 or maximum < 0:
                raise ValueError(f"{label}は 0 以上の整数にしてください。")
            low, high = Decimal(minimum), Decimal(maximum)
        if low > high:
            raise ValueError(f"{label}は下限を上限以下にしてください。")
    elif minimum is not None or maximum is not None:
        raise ValueError(f"無効な{label}の値を設定できません。")


def _validate_nonnegative_decimal(value: str | int | None, label: str) -> Decimal:
    if value is None:
        raise ValueError(f"{label}を入力してください。")
    try:
        number = Decimal(str(value))
    except InvalidOperation as error:
        raise ValueError(f"{label}は数値で入力してください。") from error
    if isinstance(value, str) and _PLAIN_DECIMAL.fullmatch(value) is None:
        raise ValueError(f"{label}は通常の十進数表記で入力してください。")
    if not number.is_finite() or number < 0 or number * 60 != (number * 60).to_integral_value():
        raise ValueError(f"{label}は 0 以上で分単位に割り切れる数値にしてください。")
    return number


def _normalize_monthly_conditions(values: MonthlyConditions) -> MonthlyConditions:
    decimal_fields = (
        "regular_hours_min",
        "regular_hours_max",
        "regular_hours_target",
        "regular_hours_tolerance",
        "part_monthly_hours_limit",
        "part_weekly_hours_limit",
    )
    normalized = {
        key: _format_decimal(value)
        for key in decimal_fields
        if (value := getattr(values, key)) is not None
    }
    return replace(values, **normalized)


def _format_decimal(value: str) -> str:
    number = Decimal(value)
    formatted = format(number, "f")
    if "." in formatted:
        formatted = formatted.rstrip("0").rstrip(".")
    return formatted or "0"


def _validate_date(value: str | None, label: str) -> None:
    if value is None:
        raise ValueError(f"{label}を入力してください。")
    try:
        if date.fromisoformat(value).isoformat() != value:
            raise ValueError
    except ValueError as error:
        raise ValueError(f"{label}は YYYY-MM-DD 形式の実在日付にしてください。") from error


def _validate_name(name: str) -> None:
    if not name or name.strip() != name:
        raise ValueError("名称を入力してください (前後の空白は使用できません)。")


def _validate_uuid(value: str) -> None:
    try:
        if str(uuid.UUID(value)) != value:
            raise ValueError
    except ValueError as error:
        raise ValueError("識別子が正しい UUID ではありません。") from error
