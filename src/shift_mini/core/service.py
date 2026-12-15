from __future__ import annotations

import re
import uuid
from collections.abc import Callable
from dataclasses import replace
from datetime import date
from decimal import Decimal, InvalidOperation

from shift_mini.core.calendar_service import ShiftCalendarService
from shift_mini.core.common_settings import CommonSettingsReader, CommonStaff
from shift_mini.core.confirmation_contracts import (
    BoundaryImpact,
    ConfirmationRepository,
    VersionEvaluationInputs,
    VersionReference,
)
from shift_mini.core.confirmation_service import ConfirmationService
from shift_mini.core.constraint_contracts import ConstraintRule, LaborLawWarningRule
from shift_mini.core.constraint_service import ShiftConstraintService
from shift_mini.core.evaluator import EvaluationResult, evaluate
from shift_mini.core.generation_contracts import (
    ConfirmedAssignmentsReader,
    ConfirmedBoundaryAssignments,
)
from shift_mini.core.master_contracts import (
    Attribute,
    EmploymentCategory,
    MonthlyConditions,
    ShiftMasterRepository,
    ShiftSettings,
    ShiftTarget,
    ShiftType,
    ShiftTypeBreak,
    TargetAvailability,
    TargetMonthlyConditionOverrides,
    TargetShiftTypePreference,
    is_shift_type_configured,
)
from shift_mini.core.month_contracts import MonthRepository
from shift_mini.core.month_service import ShiftMonthService
from shift_mini.core.problem import ShiftProblem, build_problem
from shift_mini.core.staffing import shift_type_staffing_intervals
from shift_mini.core.support_service import ShiftSupportService
from shift_mini.core.version_content import canonical_json

_ATTRIBUTE_TYPES = frozenset({"position", "qualification", "label"})
_PLAIN_DECIMAL = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?\Z")
_TIME = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]\Z")
_COLOR = re.compile(r"#[0-9A-Fa-f]{6}\Z")
_SHIFT_CATEGORIES = frozenset({"work", "after_night", "day_off", "leave"})
_BREAK_TYPES = frozenset({"break", "nap"})


class ShiftService:
    def __init__(
        self,
        common_settings: CommonSettingsReader,
        master_repository: ShiftMasterRepository,
        month_repository: MonthRepository | None = None,
        *,
        boundary_reader: ConfirmedAssignmentsReader | None = None,
        confirmation_repository: ConfirmationRepository | None = None,
        last_request_staff_id: str | None = None,
        save_last_request_staff_id: Callable[[str | None], None] | None = None,
        last_confirmation_staff_id: str | None = None,
        save_last_confirmation_staff_id: Callable[[str | None], None] | None = None,
    ) -> None:
        self._common_settings = common_settings
        self._masters = master_repository
        self._boundary_reader = boundary_reader
        self._confirmation_repository = confirmation_repository
        self._last_request_staff_id = last_request_staff_id
        self._save_last_request_staff_id = save_last_request_staff_id or _ignore_staff_selection
        self._last_confirmation_staff_id = last_confirmation_staff_id
        self._save_last_confirmation_staff_id = (
            save_last_confirmation_staff_id or _ignore_staff_selection
        )
        self.months = (
            None
            if month_repository is None
            else ShiftMonthService(month_repository, master_repository, common_settings)
        )
        self.confirmations = (
            None
            if month_repository is None or confirmation_repository is None
            else ConfirmationService(
                month_repository,
                confirmation_repository,
                common_settings,
                self._confirmation_evaluation,
            )
        )
        self.calendar = ShiftCalendarService(
            master_repository,
            get_settings=self.get_settings,
            list_employment_categories=self.list_employment_categories,
            list_attributes=self.list_attributes,
            timezone=self.timezone,
        )
        self.support_slots = ShiftSupportService(
            master_repository,
            self.calendar,
            self.list_attributes,
            month_repository=month_repository,
            confirmation_repository=confirmation_repository,
        )
        self.constraints = ShiftConstraintService(
            master_repository,
            list_categories=self.list_employment_categories,
            list_attributes=self.list_attributes,
            list_targets=self.list_shift_targets,
            list_shift_types=self.list_shift_types,
        )

    def list_staff(self, *, include_inactive: bool = False) -> tuple[CommonStaff, ...]:
        return self._common_settings.list_staff(include_inactive=include_inactive)

    def timezone(self) -> str:
        return self._common_settings.get_timezone()

    def evaluate_month(self, shift_month_id: str) -> EvaluationResult:
        return self._evaluate_month(shift_month_id)

    def build_export_problem(
        self,
        shift_month_id: str,
        *,
        version_inputs: VersionEvaluationInputs | None = None,
        references: tuple[VersionReference | None, VersionReference | None] | None = None,
    ) -> ShiftProblem:
        if references is None:
            return self._problem_month(shift_month_id, version_inputs=version_inputs)
        if references == (None, None):
            boundary = ConfirmedBoundaryAssignments(False, False, (), (), ())
        else:
            months = self.months
            if months is None:
                raise RuntimeError("月間シフトの実行情報がありません。")
            boundary = self._boundary_for_references(
                references,
                tuple(item.shift_target_id for item in months.list_targets(shift_month_id)),
            )
        return self._problem_month(
            shift_month_id,
            boundary_override=boundary,
            version_inputs=version_inputs,
        )

    def boundary_impacts(self, shift_month_id: str) -> tuple[BoundaryImpact, ...]:
        if self._confirmation_repository is None or self._boundary_reader is None:
            raise RuntimeError("隣接月の版を比較する実行情報がありません。")
        months = self.months
        if months is None:
            raise RuntimeError("月間シフトの実行情報がありません。")
        month = next(
            (item for item in months.list_months() if item.shift_month_id == shift_month_id),
            None,
        )
        if month is None:
            raise ValueError("対象月が見つかりません。")
        if month.status not in {"confirmed", "revising"}:
            return ()
        latest_version = self._confirmation_repository.latest_version(shift_month_id)
        if latest_version < 1:
            raise ValueError("確定版がありません。")
        recorded = self._confirmation_repository.version_references(shift_month_id, latest_version)
        latest = self._confirmation_repository.adjacent_references(month.target_month)
        targets = months.list_targets(shift_month_id)
        target_ids = tuple(item.shift_target_id for item in targets)
        baseline = self._boundary_for_references(recorded, target_ids)
        version_inputs = self._confirmation_repository.version_evaluation_inputs(
            shift_month_id, latest_version
        )
        baseline_evaluation = evaluate(
            self._problem_month(shift_month_id, baseline, version_inputs)
        )
        impacts: list[BoundaryImpact] = []
        for index, side in enumerate(("previous", "next")):
            recorded_reference = recorded[index]
            latest_reference = latest[index]
            if recorded_reference == latest_reference:
                continue
            references = (
                (latest_reference, recorded[1]) if index == 0 else (recorded[0], latest_reference)
            )
            changed_boundary = self._boundary_for_references(references, target_ids)
            changed_evaluation = evaluate(
                self._problem_month(shift_month_id, changed_boundary, version_inputs)
            )
            before = {canonical_json(item): item for item in baseline_evaluation.issues}
            after = {canonical_json(item): item for item in changed_evaluation.issues}
            impacts.append(
                BoundaryImpact(
                    side,
                    recorded_reference,
                    latest_reference,
                    tuple(after[key] for key in sorted(after.keys() - before.keys())),
                    tuple(before[key] for key in sorted(before.keys() - after.keys())),
                )
            )
        return tuple(impacts)

    def _boundary_for_references(
        self,
        references: tuple[VersionReference | None, VersionReference | None],
        target_ids: tuple[str, ...],
    ) -> ConfirmedBoundaryAssignments:
        reader = self._boundary_reader
        if reader is None:
            raise RuntimeError("月境界の確定版読込が設定されていません。")
        previous = reader.load_reference(references[0], target_ids)
        following = reader.load_reference(references[1], target_ids)
        shift_types = {
            item.shift_type_id: item
            for item in (*previous.boundary_shift_types, *following.boundary_shift_types)
        }
        return ConfirmedBoundaryAssignments(
            references[0] is not None,
            references[1] is not None,
            previous.previous_assignments,
            following.previous_assignments,
            tuple(shift_types[key] for key in sorted(shift_types)),
        )

    def _evaluate_month(
        self,
        shift_month_id: str,
        boundary_override: ConfirmedBoundaryAssignments | None = None,
    ) -> EvaluationResult:
        return evaluate(self._problem_month(shift_month_id, boundary_override))

    def _confirmation_evaluation(
        self, shift_month_id: str
    ) -> tuple[ShiftProblem, EvaluationResult]:
        problem = self._problem_month(shift_month_id)
        return problem, evaluate(problem)

    def _problem_month(
        self,
        shift_month_id: str,
        boundary_override: ConfirmedBoundaryAssignments | None = None,
        version_inputs: VersionEvaluationInputs | None = None,
    ) -> ShiftProblem:
        months = self.months
        if months is None:
            raise RuntimeError("月間シフトの実行情報がありません。")
        month = next(
            (item for item in months.list_months() if item.shift_month_id == shift_month_id),
            None,
        )
        if month is None:
            raise ValueError("対象月が見つかりません。")
        targets = months.list_targets(shift_month_id)
        requests = tuple(
            request
            for target in targets
            for request in months.list_requests(target.shift_month_target_id)
        )
        assignments = tuple(
            assignment
            for target in targets
            for assignment in months.list_assignments(target.shift_month_target_id)
        )
        if version_inputs is not None:
            requests = version_inputs.requests
            assignments = version_inputs.assignments
        inactive_staff_ids = frozenset(
            item.staff_id
            for item in self._common_settings.list_staff(include_inactive=True)
            if not item.is_active
        )
        boundary = boundary_override
        if boundary is None and self._boundary_reader is not None:
            boundary = self._boundary_reader.load(
                month.target_month, tuple(item.shift_target_id for item in targets)
            )
        problem = build_problem(
            month,
            targets,
            requests,
            assignments,
            self.support_slots.list_month(month.target_month)
            if version_inputs is None
            else version_inputs.support_slots,
            () if boundary is None else boundary.previous_assignments,
            () if boundary is None else boundary.next_assignments,
            timezone_name=self.timezone(),
            inactive_staff_ids=inactive_staff_ids,
            previous_month_confirmed=(
                False if boundary is None else boundary.previous_month_confirmed
            ),
            next_month_confirmed=False if boundary is None else boundary.next_month_confirmed,
            boundary_shift_types=() if boundary is None else boundary.boundary_shift_types,
        )
        return problem

    def get_last_request_staff_id(self) -> str | None:
        if self._last_request_staff_id is not None and not any(
            item.staff_id == self._last_request_staff_id and item.is_active
            for item in self._common_settings.list_staff(include_inactive=True)
        ):
            self._save_last_request_staff_id(None)
            self._last_request_staff_id = None
        return self._last_request_staff_id

    def set_last_request_staff_id(self, staff_id: str) -> None:
        _validate_uuid(staff_id)
        staff = next(
            (
                item
                for item in self._common_settings.list_staff(include_inactive=True)
                if item.staff_id == staff_id and item.is_active
            ),
            None,
        )
        if staff is None:
            raise ValueError("希望の入力者には有効な担当者を選択してください。")
        self._save_last_request_staff_id(staff.staff_id)
        self._last_request_staff_id = staff.staff_id

    def get_last_confirmation_staff_id(self) -> str | None:
        if self._last_confirmation_staff_id is not None and not any(
            item.staff_id == self._last_confirmation_staff_id and item.is_active
            for item in self._common_settings.list_staff(include_inactive=True)
        ):
            self._save_last_confirmation_staff_id(None)
            self._last_confirmation_staff_id = None
        return self._last_confirmation_staff_id

    def set_last_confirmation_staff_id(self, staff_id: str) -> None:
        _validate_uuid(staff_id)
        staff = next(
            (
                item
                for item in self._common_settings.list_staff(include_inactive=True)
                if item.staff_id == staff_id and item.is_active
            ),
            None,
        )
        if staff is None:
            raise ValueError("確定操作者には有効な担当者を選択してください。")
        self._save_last_confirmation_staff_id(staff.staff_id)
        self._last_confirmation_staff_id = staff.staff_id

    def list_shift_targets(self) -> tuple[ShiftTarget, ...]:
        staff_by_id = {
            item.staff_id: item for item in self._common_settings.list_staff(include_inactive=True)
        }
        return tuple(
            replace(
                target,
                current_staff_name=(
                    staff_by_id[target.staff_id].display_name
                    if target.staff_id in staff_by_id
                    else None
                ),
                staff_is_active=(
                    staff_by_id[target.staff_id].is_active
                    if target.staff_id in staff_by_id
                    else None
                ),
            )
            for target in self._masters.list_shift_targets()
        )

    def save_shift_target(
        self,
        *,
        target_id: str | None,
        staff_id: str,
        employment_category_id: str,
        employment_start_date: str | None,
        employment_end_date: str | None,
        display_order: int,
        is_active: bool,
        attribute_ids: tuple[str, ...],
        shift_type_preferences: tuple[TargetShiftTypePreference, ...],
        monthly_overrides: TargetMonthlyConditionOverrides,
        availability: tuple[TargetAvailability, ...],
    ) -> str:
        is_new = target_id is None
        identifier = str(uuid.uuid4()) if is_new else target_id
        _validate_uuid(identifier)
        _validate_uuid(staff_id)
        _validate_uuid(employment_category_id)
        if employment_start_date is not None:
            _validate_date(employment_start_date, "在籍開始日")
        if employment_end_date is not None:
            _validate_date(employment_end_date, "在籍終了日")
        if (
            employment_start_date is not None
            and employment_end_date is not None
            and employment_start_date > employment_end_date
        ):
            raise ValueError("在籍開始日は在籍終了日以前にしてください。")
        if type(display_order) is not int or display_order < 0:
            raise ValueError("表示順は 0 以上の整数にしてください。")
        if type(is_active) is not bool:
            raise ValueError("対象者の状態が不正です。")
        staff = next(
            (
                item
                for item in self._common_settings.list_staff(include_inactive=True)
                if item.staff_id == staff_id
            ),
            None,
        )
        if staff is None:
            raise ValueError("共通設定に担当者が存在しません。")
        if is_new and not staff.is_active:
            raise ValueError("無効化された担当者は新しい対象者に追加できません。")
        if len(set(attribute_ids)) != len(attribute_ids):
            raise ValueError("同じ属性を重複して指定できません。")
        for attribute_id in attribute_ids:
            _validate_uuid(attribute_id)
        if len({item.shift_type_id for item in shift_type_preferences}) != len(
            shift_type_preferences
        ):
            raise ValueError("同じ勤務種類を重複して指定できません。")
        for item in shift_type_preferences:
            _validate_uuid(item.shift_type_id)
            if item.preference not in {"preferred", "normal", "avoid"}:
                raise ValueError("勤務種類の選好が不正です。")
        _validate_target_availability(availability)
        if (
            monthly_overrides.condition_type == "regular"
            and monthly_overrides.monthly_public_work_limit_mode is None
        ):
            monthly_overrides = replace(monthly_overrides, monthly_public_work_limit_mode="inherit")
        _validate_target_monthly_overrides(monthly_overrides)
        monthly_overrides = _normalize_target_monthly_overrides(monthly_overrides)

        with self._masters.transaction():
            categories = {
                item.employment_category_id: item
                for item in self._masters.list_employment_categories()
            }
            category = categories.get(employment_category_id)
            if category is None:
                raise ValueError("雇用区分が見つかりません。")
            if is_new and not category.is_active:
                raise ValueError("無効化された雇用区分は新しい対象者に指定できません。")
            if monthly_overrides.condition_type != category.condition_type:
                raise ValueError("個人の月間条件上書きの型が雇用区分と一致しません。")
            if category.condition_type != "part" and availability:
                raise ValueError("勤務可能時間帯はパート型の対象者だけに設定できます。")
            if category.condition_type == "part":
                conditions = self._masters.get_monthly_conditions(employment_category_id)
                effective_part_method = monthly_overrides.part_method or conditions.part_method
                if effective_part_method != "regular" and availability:
                    raise ValueError(
                        "常設の勤務可能時間帯は「常設」方式のパートだけに設定できます。"
                    )
            existing = next(
                (
                    item
                    for item in self._masters.list_shift_targets()
                    if item.shift_target_id == identifier
                ),
                None,
            )
            if is_new and existing is not None:
                raise ValueError("対象者の識別子が既に使われています。")
            if not is_new and existing is None:
                raise ValueError("対象者が見つかりません。")
            if existing is not None and existing.staff_id != staff_id:
                raise ValueError("対象者に紐づく担当者は変更できません。")
            self._masters.save_shift_target(
                ShiftTarget(
                    identifier,
                    staff_id,
                    staff.display_name,
                    employment_category_id,
                    employment_start_date,
                    employment_end_date,
                    display_order,
                    is_active,
                ),
                is_new=is_new,
            )
            self._validate_target_assignments(identifier, attribute_ids, shift_type_preferences)
            self._masters.save_target_attributes(identifier, attribute_ids)
            self._masters.save_target_shift_types(identifier, shift_type_preferences)
            self._masters.save_target_monthly_overrides(identifier, monthly_overrides)
            self._masters.save_target_availability(identifier, availability)
        return identifier

    def get_target_attributes(self, target_id: str) -> tuple[str, ...]:
        return self._masters.list_target_attributes(target_id)

    def get_target_shift_type_preferences(
        self, target_id: str
    ) -> tuple[TargetShiftTypePreference, ...]:
        return self._masters.list_target_shift_types(target_id)

    def get_target_monthly_overrides(self, target_id: str) -> TargetMonthlyConditionOverrides:
        return self._masters.get_target_monthly_overrides(target_id)

    def get_target_availability(self, target_id: str) -> tuple[TargetAvailability, ...]:
        return self._masters.list_target_availability(target_id)

    def set_shift_target_active(self, target_id: str, is_active: bool) -> None:
        _validate_uuid(target_id)
        if type(is_active) is not bool:
            raise ValueError("対象者の状態が不正です。")
        target = next(
            (
                item
                for item in self._masters.list_shift_targets()
                if item.shift_target_id == target_id
            ),
            None,
        )
        if target is None:
            raise ValueError("対象者が見つかりません。")
        staff = next(
            (
                item
                for item in self._common_settings.list_staff(include_inactive=True)
                if item.staff_id == target.staff_id
            ),
            None,
        )
        if staff is None:
            raise ValueError("共通設定に担当者が存在しません。")
        with self._masters.transaction():
            self._masters.set_shift_target_active(target_id, is_active, staff.display_name)

    def _validate_target_assignments(
        self,
        target_id: str,
        attribute_ids: tuple[str, ...],
        shift_type_preferences: tuple[TargetShiftTypePreference, ...],
    ) -> None:
        attributes = {
            item.attribute_id: item
            for kind in _ATTRIBUTE_TYPES
            for item in self._masters.list_attributes(kind)
        }
        selected_attributes: list[Attribute] = []
        prior_attributes = set(self._masters.list_target_attributes(target_id))
        for attribute_id in attribute_ids:
            attribute = attributes.get(attribute_id)
            if attribute is None or (
                not attribute.is_active and attribute_id not in prior_attributes
            ):
                raise ValueError("無効または存在しない属性は新しい割当に指定できません。")
            selected_attributes.append(attribute)
        if sum(item.attribute_type == "position" for item in selected_attributes) > 1:
            raise ValueError("役職は 1 人につき 1 つまで指定できます。")
        shift_types = {item.shift_type_id: item for item in self._masters.list_shift_types()}
        prior_shift_types = {
            item.shift_type_id for item in self._masters.list_target_shift_types(target_id)
        }
        for preference in shift_type_preferences:
            shift_type = shift_types.get(preference.shift_type_id)
            if shift_type is None or (
                not shift_type.is_active and preference.shift_type_id not in prior_shift_types
            ):
                raise ValueError("無効または存在しない勤務種類は割当可能にできません。")

    def get_settings(self) -> ShiftSettings:
        return self._masters.get_settings()

    def has_months(self) -> bool:
        return self._masters.has_months()

    def save_settings(self, settings: ShiftSettings) -> None:
        _validate_settings(settings)
        with self._masters.transaction():
            current = self._masters.get_settings()
            if (
                settings.fiscal_year_start_month != current.fiscal_year_start_month
                and self._masters.has_fiscal_years()
            ):
                raise ValueError("年度カレンダーがある場合、年度開始月は変更できません。")
            if (
                settings.accounting_method != current.accounting_method
                and self._masters.has_months()
            ):
                raise ValueError("対象月がある場合、日付またぎ勤務の計上方式は変更できません。")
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

    def list_shift_types(self) -> tuple[ShiftType, ...]:
        return self._masters.list_shift_types()

    def save_shift_type(self, shift_type: ShiftType, *, is_new: bool = False) -> str:
        with self._masters.transaction():
            _validate_shift_type(shift_type, self._masters.get_settings().conversion_unit)
            if shift_type.is_default_holiday and not shift_type.auto_assignable:
                raise ValueError("既定の休日種別は自動生成の割当対象から外せません。")
            normalized = _normalize_shift_type(shift_type)
            existing = next(
                (
                    item
                    for item in self._masters.list_shift_types()
                    if item.shift_type_id == normalized.shift_type_id
                ),
                None,
            )
            if is_new and existing is not None:
                raise ValueError("勤務種類の識別子が既に使われています。")
            if not is_new and existing is None:
                raise ValueError("勤務種類が見つかりません。")
            other_default = any(
                item.is_default_holiday
                and item.is_active
                and item.shift_type_id != normalized.shift_type_id
                for item in self._masters.list_shift_types()
            )
            if normalized.is_default_holiday:
                if not normalized.is_active:
                    raise ValueError("既定の休日種別は有効にしてください。")
                self._masters.clear_other_default_holiday_shift_types(normalized.shift_type_id)
            elif (
                existing is not None
                and existing.is_default_holiday
                and existing.is_active
                and not other_default
            ):
                raise ValueError("既定の休日種別は無効化または解除できません。")
            if is_new:
                self._masters.create_shift_type(normalized)
            else:
                self._masters.save_shift_type(normalized)
            active_defaults = sum(
                item.is_default_holiday and item.is_active
                for item in self._masters.list_shift_types()
            )
            if active_defaults != 1:
                raise ValueError("有効な既定の休日種別を 1 件にしてください。")
        return normalized.shift_type_id

    def shift_type_staffing_intervals(
        self, shift_type: ShiftType
    ) -> tuple[tuple[bool, ...], tuple[bool, ...]]:
        return shift_type_staffing_intervals(shift_type)

    def is_shift_type_configured(self, shift_type: ShiftType) -> bool:
        return is_shift_type_configured(shift_type)

    def list_constraint_rules(self) -> tuple[ConstraintRule, ...]:
        return self.constraints.list_rules()

    def save_constraint_rule(self, rule: ConstraintRule, *, is_new: bool = False) -> str:
        return self.constraints.save_rule(rule, is_new=is_new)

    def move_constraint_rule(self, constraint_rule_id: str, direction: int) -> None:
        self.constraints.move_rule(constraint_rule_id, direction)

    def list_labor_law_warning_rules(self) -> tuple[LaborLawWarningRule, ...]:
        return self.constraints.list_warning_rules()

    def save_labor_law_warning_rules(self, rules: tuple[LaborLawWarningRule, ...]) -> None:
        self.constraints.save_warning_rules(rules)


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


def _validate_target_monthly_overrides(values: TargetMonthlyConditionOverrides) -> None:
    if values.condition_type == "regular":
        for flag in (
            values.regular_hours_target_enabled,
            values.fixed_days_off_enabled,
        ):
            if flag is not None and type(flag) is not bool:
                raise ValueError("月間条件の上書きフラグが不正です。")
        if any(
            value is not None
            for value in (
                values.part_method,
                values.part_monthly_hours_limit,
                values.part_weekly_hours_limit,
            )
        ):
            raise ValueError("正社員型の対象者にパート型の上書きは設定できません。")
        _validate_optional_override_range(
            values.regular_hours_range_enabled,
            values.regular_hours_min,
            values.regular_hours_max,
            "就業時間の下限・上限",
            allow_decimal=True,
        )
        _validate_optional_override_range(
            values.regular_days_range_enabled,
            values.regular_days_min,
            values.regular_days_max,
            "就業日数の下限・上限",
            allow_decimal=False,
        )
        if values.regular_hours_target_enabled is None:
            if (
                values.regular_hours_target is not None
                or values.regular_hours_tolerance is not None
            ):
                raise ValueError("就業時間目標は使用設定と一緒に上書きしてください。")
        elif values.regular_hours_target_enabled:
            _validate_nonnegative_decimal(values.regular_hours_target, "就業時間の目標")
            _validate_nonnegative_decimal(values.regular_hours_tolerance, "就業時間の許容幅")
        elif values.regular_hours_target is not None or values.regular_hours_tolerance is not None:
            raise ValueError("無効な就業時間目標の上書き値があります。")
        if values.fixed_days_off_enabled is None:
            if values.fixed_days_off is not None:
                raise ValueError("固定公休数は使用設定と一緒に上書きしてください。")
        elif values.fixed_days_off_enabled:
            if type(values.fixed_days_off) is not int or values.fixed_days_off < 0:
                raise ValueError("固定公休数は 0 以上の整数にしてください。")
        elif values.fixed_days_off is not None:
            raise ValueError("無効な固定公休数の上書き値があります。")
        if values.days_off_source not in {None, "calendar", "fixed"}:
            raise ValueError("公休数の参照方法が不正です。")
        if values.days_off_source == "fixed" and values.fixed_days_off_enabled is False:
            raise ValueError("固定公休数を参照する場合は固定値方式を有効にしてください。")
        if values.hours_target_source not in {None, "calendar", "fixed"}:
            raise ValueError("就業時間目標の参照方法が不正です。")
        if values.hours_target_source == "fixed" and values.regular_hours_target_enabled is False:
            raise ValueError("固定値を参照する場合は就業時間目標方式を有効にしてください。")
        if values.condition_strength not in {None, "required", "preferred"}:
            raise ValueError("月間条件の強制力が不正です。")
        if (
            values.public_work_auto_assignment is not None
            and type(values.public_work_auto_assignment) is not bool
        ):
            raise ValueError("公出の自動割当の上書きが不正です。")
        if values.monthly_public_work_limit_mode not in {
            None,
            "inherit",
            "unlimited",
            "fixed",
        }:
            raise ValueError("個人の月間公出上限の上書き方法が不正です。")
        if values.monthly_public_work_limit_mode == "fixed":
            if (
                type(values.monthly_public_work_limit) is not int
                or values.monthly_public_work_limit < 0
            ):
                raise ValueError("個人の月間公出上限は 0 以上の整数にしてください。")
        elif values.monthly_public_work_limit is not None:
            raise ValueError("継承または上限なしの上書きに数値は設定できません。")
    elif values.condition_type == "part":
        if any(
            value is not None
            for value in (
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
                values.days_off_source,
                values.hours_target_source,
                values.condition_strength,
                values.public_work_auto_assignment,
                values.monthly_public_work_limit,
                values.monthly_public_work_limit_mode,
            )
        ):
            raise ValueError("パート型の対象者に正社員型の上書きは設定できません。")
        if values.part_method not in {None, "regular", "requested_days_only"}:
            raise ValueError("パートの勤務方式が不正です。")
        for value, label in (
            (values.part_monthly_hours_limit, "月間上限時間"),
            (values.part_weekly_hours_limit, "週間上限時間"),
        ):
            if value is not None:
                _validate_nonnegative_decimal(value, label)
    else:
        raise ValueError("個人の月間条件上書きの型が不正です。")


def _validate_optional_override_range(
    enabled: bool | None,
    minimum: str | int | None,
    maximum: str | int | None,
    label: str,
    *,
    allow_decimal: bool,
) -> None:
    if enabled is not None and type(enabled) is not bool:
        raise ValueError(f"{label}の上書き設定が不正です。")
    if enabled is None:
        if minimum is not None or maximum is not None:
            raise ValueError(f"{label}は使用設定と一緒に上書きしてください。")
        return
    if enabled is False:
        if minimum is not None or maximum is not None:
            raise ValueError(f"無効な{label}の上書き値があります。")
        return
    if allow_decimal:
        low = _validate_nonnegative_decimal(minimum, f"{label}の下限")
        high = _validate_nonnegative_decimal(maximum, f"{label}の上限")
    else:
        if type(minimum) is not int or type(maximum) is not int or minimum < 0 or maximum < 0:
            raise ValueError(f"{label}は 0 以上の整数にしてください。")
        low, high = Decimal(minimum), Decimal(maximum)
    if low > high:
        raise ValueError(f"{label}は下限を上限以下にしてください。")


def _normalize_target_monthly_overrides(
    values: TargetMonthlyConditionOverrides,
) -> TargetMonthlyConditionOverrides:
    fields = (
        "regular_hours_min",
        "regular_hours_max",
        "regular_hours_target",
        "regular_hours_tolerance",
        "part_monthly_hours_limit",
        "part_weekly_hours_limit",
    )
    return replace(
        values,
        **{
            field: _format_decimal(value)
            for field in fields
            if (value := getattr(values, field)) is not None
        },
    )


def _validate_target_availability(
    availability: tuple[TargetAvailability, ...],
) -> None:
    if len({item.availability_id for item in availability}) != len(availability):
        raise ValueError("勤務可能時間帯の識別子が重複しています。")
    segments: list[tuple[int, int]] = []
    week_minutes = 7 * 1440
    for item in availability:
        _validate_uuid(item.availability_id)
        if type(item.ends_next_day) is not bool:
            raise ValueError("勤務可能時間帯の日付またぎ設定が不正です。")
        if type(item.weekday) is not int or not 0 <= item.weekday <= 6:
            raise ValueError("勤務可能時間帯の曜日が不正です。")
        if type(item.display_order) is not int or item.display_order < 0:
            raise ValueError("勤務可能時間帯の表示順は 0 以上にしてください。")
        start = _time_minutes(item.start_time, "勤務可能時間帯の開始時刻")
        end = _time_minutes(item.end_time, "勤務可能時間帯の終了時刻")
        duration = end + (1440 if item.ends_next_day else 0) - start
        if not 1 <= duration <= 1440:
            raise ValueError("勤務可能時間帯は 1 分以上 24 時間以下にしてください。")
        absolute_start = item.weekday * 1440 + start
        absolute_end = absolute_start + duration
        if absolute_end <= week_minutes:
            segments.append((absolute_start, absolute_end))
        else:
            segments.extend(((absolute_start, week_minutes), (0, absolute_end - week_minutes)))
    segments.sort()
    if any(
        current[0] < previous[1] for previous, current in zip(segments, segments[1:], strict=False)
    ):
        raise ValueError("勤務可能時間帯が重複しています。")


def _time_minutes(value: object, label: str) -> int:
    if not isinstance(value, str) or _TIME.fullmatch(value) is None:
        raise ValueError(f"{label}は HH:MM 形式で入力してください。")
    hours, minutes = value.split(":")
    return int(hours) * 60 + int(minutes)


def _validate_name(name: str) -> None:
    if not name or name.strip() != name:
        raise ValueError("名称を入力してください (前後の空白は使用できません)。")


def _validate_uuid(value: str) -> None:
    try:
        if str(uuid.UUID(value)) != value:
            raise ValueError
    except ValueError as error:
        raise ValueError("識別子が正しい UUID ではありません。") from error


def _ignore_staff_selection(_staff_id: str | None) -> None:
    return


def _validate_shift_type(shift_type: ShiftType, conversion_unit: str) -> None:
    _validate_uuid(shift_type.shift_type_id)
    _validate_name(shift_type.name)
    if not shift_type.abbreviation or len(shift_type.abbreviation) > 2:
        raise ValueError("略号は 1〜2 文字にしてください。")
    if shift_type.abbreviation.strip() != shift_type.abbreviation:
        raise ValueError("略号の前後に空白は使用できません。")
    if shift_type.category not in _SHIFT_CATEGORIES:
        raise ValueError("勤務種類の分類が不正です。")
    for value, label in (
        (shift_type.has_working_hours, "拘束時間を持つ"),
        (shift_type.ends_next_day, "翌日終了"),
        (shift_type.counts_consecutive_days, "連勤に数える"),
        (shift_type.counts_as_legal_holiday, "法定休日として数える"),
        (shift_type.counts_as_day_off, "公休数に数える"),
        (shift_type.counts_as_public_work, "公出として扱う"),
        (shift_type.is_default_holiday, "既定の休日種別"),
        (shift_type.fixed_preference, "固定希望に指定できる"),
        (shift_type.counts_for_staffing, "必要人員に数える"),
        (shift_type.show_in_daily_report, "日報に表示する"),
        (shift_type.is_active, "有効状態"),
        (shift_type.auto_assignable, "自動生成で割り当てる"),
    ):
        if type(value) is not bool:
            raise ValueError(f"{label}の値が不正です。")
    if type(
        shift_type.paid_leave_half_units
    ) is not int or shift_type.paid_leave_half_units not in {0, 1, 2}:
        raise ValueError("有休取得日数は 0 日・0.5 日・1 日のいずれかにしてください。")
    if type(shift_type.display_order) is not int or shift_type.display_order < 0:
        raise ValueError("表示順は 0 以上の整数にしてください。")
    if _COLOR.fullmatch(shift_type.display_color) is None:
        raise ValueError("表示色は #RRGGBB 形式にしてください。")
    conversion = _decimal_value(shift_type.conversion_value, "勤務日数換算値")
    unit = Decimal(conversion_unit)
    if conversion > 2 or conversion % unit != 0:
        raise ValueError("勤務日数換算値は 0〜2 の範囲で最小単位の倍数にしてください。")
    next_day_credit = _decimal_value(shift_type.credited_hours_next_day, "翌日分の計上時間")
    if next_day_credit > 24:
        raise ValueError("翌日分の計上時間は 24 時間以下にしてください。")

    if not shift_type.has_working_hours:
        if (
            shift_type.start_time is not None
            or shift_type.end_time is not None
            or shift_type.ends_next_day
            or next_day_credit != 0
        ):
            raise ValueError("拘束時間なしの勤務種類に時刻・翌日分は設定できません。")
        if shift_type.breaks:
            raise ValueError("拘束時間なしの勤務種類に休憩・仮眠は設定できません。")
        if (
            shift_type.credited_hours_start is not None
            and _decimal_value(shift_type.credited_hours_start, "計上時間") > 24
        ):
            raise ValueError("計上時間は 24 時間以下にしてください。")
        return

    if (shift_type.start_time is None) != (shift_type.end_time is None):
        raise ValueError("開始・終了時刻は両方設定するか、両方未設定にしてください。")
    if shift_type.start_time is None:
        if shift_type.credited_hours_start is not None or shift_type.ends_next_day:
            raise ValueError("時刻未設定の場合は計上時間と翌日終了を未設定にしてください。")
        if next_day_credit != 0 or shift_type.breaks:
            raise ValueError("時刻未設定の場合は翌日分と休憩・仮眠を設定できません。")
        return

    if (
        _TIME.fullmatch(shift_type.start_time) is None
        or _TIME.fullmatch(shift_type.end_time or "") is None
    ):
        raise ValueError("勤務時刻は HH:MM (00:00〜23:59) で入力してください。")
    work_start = _minutes(shift_type.start_time)
    work_end = _minutes(shift_type.end_time or "") + (1440 if shift_type.ends_next_day else 0)
    duration = work_end - work_start
    if not 1 <= duration <= 1440:
        raise ValueError("拘束時間は 1 分以上 24 時間以下にしてください。")
    if shift_type.credited_hours_start is None:
        raise ValueError("開始日分の計上時間を入力してください。")
    start_credit = _decimal_value(shift_type.credited_hours_start, "開始日分の計上時間")
    if start_credit > 24:
        raise ValueError("開始日分の計上時間は 24 時間以下にしてください。")
    if shift_type.ends_next_day:
        if start_credit + next_day_credit > 24:
            raise ValueError("日付またぎ勤務の計上時間の合計は 24 時間以下にしてください。")
    elif next_day_credit != 0:
        raise ValueError("日付またぎでない勤務の翌日分は 0 にしてください。")

    _validate_shift_type_breaks(shift_type.breaks, work_start, work_end)


def _validate_shift_type_breaks(
    breaks: tuple[ShiftTypeBreak, ...], work_start: int, work_end: int
) -> None:
    intervals: list[tuple[int, int]] = []
    seen_ids: set[str] = set()
    for item in breaks:
        if item.break_type not in _BREAK_TYPES:
            raise ValueError("休憩・仮眠の種別が不正です。")
        for value, label in (
            (item.start_next_day, "開始日の翌日フラグ"),
            (item.end_next_day, "終了日の翌日フラグ"),
            (item.counts_for_staffing, "必要人員に数える"),
        ):
            if type(value) is not bool:
                raise ValueError(f"休憩・仮眠の{label}が不正です。")
        if type(item.display_order) is not int or item.display_order < 0:
            raise ValueError("休憩・仮眠の表示順は 0 以上の整数にしてください。")
        if item.shift_type_break_id is not None:
            _validate_uuid(item.shift_type_break_id)
            if item.shift_type_break_id in seen_ids:
                raise ValueError("休憩・仮眠の識別子が重複しています。")
            seen_ids.add(item.shift_type_break_id)
        if _TIME.fullmatch(item.start_time) is None or _TIME.fullmatch(item.end_time) is None:
            raise ValueError("休憩・仮眠の時刻は HH:MM (00:00〜23:59) で入力してください。")
        start = _minutes(item.start_time) + (1440 if item.start_next_day else 0)
        end = _minutes(item.end_time) + (1440 if item.end_next_day else 0)
        if not work_start <= start < end <= work_end:
            raise ValueError("休憩・仮眠は勤務時間内に設定してください。")
        intervals.append((start, end))
    intervals.sort()
    if any(
        current[0] < previous[1]
        for previous, current in zip(intervals, intervals[1:], strict=False)
    ):
        raise ValueError("休憩・仮眠の時間帯は重複できません。")


def _normalize_shift_type(shift_type: ShiftType) -> ShiftType:
    start_credit = (
        _format_decimal(shift_type.credited_hours_start)
        if shift_type.credited_hours_start is not None
        else None
    )
    return replace(
        shift_type,
        credited_hours_start=start_credit,
        credited_hours_next_day=_format_decimal(shift_type.credited_hours_next_day),
        conversion_value=_format_decimal(shift_type.conversion_value),
        breaks=tuple(
            replace(
                item,
                shift_type_break_id=item.shift_type_break_id or str(uuid.uuid4()),
            )
            for item in shift_type.breaks
        ),
    )


def _decimal_value(value: str, label: str) -> Decimal:
    if _PLAIN_DECIMAL.fullmatch(value) is None:
        raise ValueError(f"{label}は通常の十進数表記で入力してください。")
    try:
        number = Decimal(value)
    except InvalidOperation as error:
        raise ValueError(f"{label}は数値で入力してください。") from error
    if not number.is_finite() or number < 0 or number * 60 != (number * 60).to_integral_value():
        raise ValueError(f"{label}は 0 以上で分単位に割り切れる数値にしてください。")
    return number


def _minutes(value: str) -> int:
    hours, minutes = value.split(":")
    return int(hours) * 60 + int(minutes)
