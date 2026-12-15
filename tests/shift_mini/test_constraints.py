from __future__ import annotations

import uuid
from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication, QGroupBox, QLabel, QMessageBox

from shift_mini.core.common_settings import CommonStaff
from shift_mini.core.constraint_contracts import ConstraintRule, LaborLawWarningRule
from shift_mini.core.master_contracts import TargetMonthlyConditionOverrides
from shift_mini.core.service import ShiftService
from shift_mini.db.integrity import validate_database
from shift_mini.db.migrations import open_database
from shift_mini.db.repositories import SQLiteShiftMasterRepository
from shift_mini.ui.constraint_pages import ConstraintRulesPage, _ConstraintRuleDialog
from shift_mini.ui.main_window import ShiftMainWindow


class _CommonSettings:
    def __init__(self) -> None:
        self.staff_id = str(uuid.uuid4())

    def list_staff(self, *, include_inactive: bool = False) -> tuple[CommonStaff, ...]:
        return (CommonStaff(self.staff_id, "対象者", True),)

    def get_timezone(self) -> str:
        return "Asia/Tokyo"


@pytest.fixture
def constraint_database(tmp_path: Path):
    path = tmp_path / "shift.db"
    connection = open_database(path)
    common = _CommonSettings()
    service = ShiftService(common, SQLiteShiftMasterRepository(connection))
    target_id = service.save_shift_target(
        target_id=None,
        staff_id=common.staff_id,
        employment_category_id=next(
            item.employment_category_id for item in service.list_employment_categories()
        ),
        employment_start_date=None,
        employment_end_date=None,
        display_order=0,
        is_active=True,
        attribute_ids=(),
        shift_type_preferences=(),
        monthly_overrides=TargetMonthlyConditionOverrides(condition_type="regular"),
        availability=(),
    )
    qualification_id = service.save_attribute(
        attribute_id=None,
        attribute_type="qualification",
        name="介護福祉士",
        display_order=0,
        is_active=True,
    )
    label_ids = tuple(
        service.save_attribute(
            attribute_id=None,
            attribute_type="label",
            name=name,
            display_order=index,
            is_active=True,
        )
        for index, name in enumerate(("新人", "指導担当"))
    )
    try:
        yield connection, path, service, target_id, qualification_id, label_ids
    finally:
        connection.close()


def _rule(
    rule_type: str,
    *,
    scope: str = "all",
    target_id: str | None = None,
    strength: str = "required",
    priority: int | None = None,
    argument: int | None = None,
    shift_refs: tuple[tuple[str, str], ...] = (),
    attribute_refs: tuple[tuple[str, str], ...] = (),
) -> ConstraintRule:
    return ConstraintRule(
        str(uuid.uuid4()),
        rule_type,
        scope,
        target_id,
        strength,
        priority,
        True,
        10,
        argument,
        shift_refs,
        attribute_refs,
    )


def test_constraint_rule_types_are_saved_and_candidate_integrity_checks_references(
    constraint_database,
) -> None:
    connection, path, service, target_id, qualification_id, labels = constraint_database
    category_id = service.list_employment_categories()[0].employment_category_id
    shift_ids = {item.name: item.shift_type_id for item in service.list_shift_types()}
    rules = (
        _rule("max_consecutive_days", argument=6),
        _rule(
            "sequence",
            shift_refs=(
                ("previous", shift_ids["宿直"]),
                ("following", shift_ids["明休"]),
                ("following", shift_ids["明残"]),
            ),
        ),
        _rule(
            "sequence_forbidden",
            strength="preferred",
            priority=2,
            shift_refs=(
                ("previous", shift_ids["夜勤"]),
                ("following", shift_ids["日勤"]),
            ),
        ),
        _rule(
            "max_consecutive_shift_type",
            argument=3,
            shift_refs=(("shift_type", shift_ids["日勤"]),),
        ),
        _rule(
            "qualification",
            shift_refs=(("shift_type", shift_ids["宿直"]),),
            attribute_refs=(("attribute", qualification_id),),
        ),
        _rule(
            "combination_exclude",
            argument=1,
            attribute_refs=(("member", labels[0]), ("member", labels[1])),
        ),
        _rule(
            "combination_include",
            strength="preferred",
            priority=3,
            attribute_refs=(("source", labels[0]), ("required", labels[1])),
        ),
        _rule(
            "work_hours_balance",
            scope="employment_category",
            target_id=category_id,
            strength="preferred",
            priority=2,
        ),
        _rule("preference_fulfillment_balance", strength="preferred", priority=2),
        _rule(
            "preference", scope="individual", target_id=target_id, strength="preferred", priority=1
        ),
    )
    for rule in rules:
        service.save_constraint_rule(rule, is_new=True)

    saved = service.list_constraint_rules()
    assert len(saved) == 15
    assert next(item for item in saved if item.rule_type == "qualification").attribute_refs == (
        ("attribute", qualification_id),
    )
    assert connection.execute("SELECT COUNT(*) FROM constraint_rule_attributes").fetchone() == (5,)
    validate_database(path)


def test_combination_exclude_accepts_one_attribute(constraint_database, qapp) -> None:
    _connection, path, service, _target_id, _qualification_id, labels = constraint_database
    rule = _rule("combination_exclude", argument=2, attribute_refs=(("member", labels[0]),))
    page = ConstraintRulesPage(service)
    dialog = _ConstraintRuleDialog(service, rule, is_new=False, parent=page)
    assert dialog.value().attribute_refs == rule.attribute_refs
    service.save_constraint_rule(dialog.value(), is_new=True)
    assert rule in service.list_constraint_rules()
    validate_database(path)
    with pytest.raises(ValueError, match="属性を 1 つ以上"):
        service.save_constraint_rule(_rule("combination_exclude", argument=2), is_new=True)


def test_max_consecutive_argument_is_visible(constraint_database, qapp) -> None:
    _connection, _path, service, *_ = constraint_database
    page = ConstraintRulesPage(service)
    rule = _rule(
        "max_consecutive_days",
        argument=5,
        strength="preferred",
        priority=3,
    )

    dialog = _ConstraintRuleDialog(service, rule, is_new=False, parent=page)
    dialog.show()
    qapp.processEvents()

    assert dialog.argument_row.isVisible()
    assert dialog.argument.isVisible()
    assert dialog.argument.value() == 5
    assert dialog.value().argument_integer == 5


def test_sequence_dialog_saves_and_restores_multi_day_pattern(constraint_database, qapp) -> None:
    _connection, path, service, *_ = constraint_database
    shift_types = {item.name: item.shift_type_id for item in service.list_shift_types()}
    rule = _rule(
        "sequence_forbidden",
        strength="preferred",
        priority=3,
        shift_refs=(
            ("step_0", shift_types["宿直"]),
            ("step_1", shift_types["明休"]),
            ("step_2", shift_types["宿直"]),
            ("step_3", shift_types["明休"]),
            ("step_4", shift_types["日勤"]),
            ("step_4", shift_types["宿直"]),
        ),
    )
    page = ConstraintRulesPage(service)
    dialog = _ConstraintRuleDialog(service, rule, is_new=False, parent=page)
    dialog.show()
    qapp.processEvents()

    assert dialog.sequence_pattern_group.isVisible()
    assert dialog.sequence_pattern.steps() == (
        (shift_types["宿直"],),
        (shift_types["明休"],),
        (shift_types["宿直"],),
        (shift_types["明休"],),
        (shift_types["日勤"], shift_types["宿直"]),
    )
    assert dialog.value().shift_type_refs == rule.shift_type_refs

    dialog.sequence_pattern.add_step_button.click()
    qapp.processEvents()
    assert len(dialog.sequence_pattern.steps()) == 6
    with pytest.raises(ValueError, match="各日に勤務種類"):
        dialog.value()
    dialog.sequence_pattern.set_steps(
        (*dialog.sequence_pattern.steps()[:5], (shift_types["公休"],))
    )
    service.save_constraint_rule(dialog.value(), is_new=True)
    saved = next(
        item
        for item in service.list_constraint_rules()
        if item.constraint_rule_id == rule.constraint_rule_id
    )
    assert len(saved.shift_type_refs) == 7
    validate_database(path)


def test_sequence_editor_hides_old_day_labels_when_rebuilding(constraint_database, qapp) -> None:
    _connection, _path, service, *_ = constraint_database
    shift_types = {item.name: item.shift_type_id for item in service.list_shift_types()}
    dialog = _ConstraintRuleDialog(
        service,
        _rule(
            "sequence_forbidden",
            shift_refs=(("step_0", shift_types["宿直"]), ("step_1", shift_types["明休"])),
        ),
        is_new=False,
        parent=ConstraintRulesPage(service),
    )
    dialog.show()
    qapp.processEvents()

    old_day_groups = dialog.sequence_pattern.findChildren(QGroupBox)
    dialog.sequence_pattern.set_steps(((shift_types["公休"],), (shift_types["日勤"],)))

    assert old_day_groups
    assert all(group.isHidden() for group in old_day_groups)


@pytest.mark.parametrize(
    ("rule", "message"),
    (
        (_rule("max_consecutive_days", argument=0), "1〜99"),
        (
            _rule(
                "qualification",
                strength="preferred",
                priority=2,
                shift_refs=(("shift_type", str(uuid.uuid4())),),
                attribute_refs=(("attribute", str(uuid.uuid4())),),
            ),
            "必須",
        ),
        (
            _rule(
                "sequence",
                shift_refs=(("previous", str(uuid.uuid4())),),
            ),
            "存在しない勤務種類",
        ),
        (
            _rule(
                "work_hours_balance",
                scope="employment_category",
                strength="preferred",
                priority=2,
            ),
            "対象を指定",
        ),
    ),
)
def test_constraint_rules_reject_invalid_values(constraint_database, rule, message: str) -> None:
    _connection, _path, service, _target_id, _qualification_id, _label_ids = constraint_database
    with pytest.raises(ValueError, match=message):
        service.save_constraint_rule(rule, is_new=True)


@pytest.mark.parametrize("positions", ((0, 2), tuple(range(32))))
def test_constraint_rules_reject_discontinuous_or_too_long_patterns(
    constraint_database, positions: tuple[int, ...]
) -> None:
    _connection, _path, service, *_ = constraint_database
    shift_type_id = service.list_shift_types()[0].shift_type_id
    rule = _rule(
        "sequence_forbidden",
        shift_refs=tuple((f"step_{position}", shift_type_id) for position in positions),
    )

    with pytest.raises(ValueError, match="2〜31 日"):
        service.save_constraint_rule(rule, is_new=True)


@pytest.mark.parametrize(
    ("changes", "message"),
    (
        ({"rule_type": "unknown"}, "種類"),
        ({"constraint_rule_id": "bad-id"}, "UUID"),
        ({"target_scope": "unknown"}, "対象"),
        ({"is_active": 1}, "有効状態"),
        ({"display_order": -1}, "表示順"),
        ({"strength": "unknown"}, "強さ"),
        ({"strength": "required", "priority": 1}, "必須ルール"),
        ({"strength": "preferred", "priority": 0}, "優先度"),
        ({"rule_type": "preference", "strength": "required"}, "努力目標"),
        (
            {
                "shift_type_refs": (
                    ("shift_type", "11111111-1111-4111-8111-111111111111"),
                    ("shift_type", "11111111-1111-4111-8111-111111111111"),
                )
            },
            "重複",
        ),
        (
            {
                "attribute_refs": (
                    ("member", "11111111-1111-4111-8111-111111111111"),
                    ("member", "11111111-1111-4111-8111-111111111111"),
                )
            },
            "重複",
        ),
        (
            {"shift_type_refs": (("", "11111111-1111-4111-8111-111111111111"),)},
            "役割",
        ),
    ),
)
def test_constraint_rule_input_guards(constraint_database, changes, message: str) -> None:
    _connection, _path, service, *_ = constraint_database
    with pytest.raises(ValueError, match=message):
        service.save_constraint_rule(replace(_rule("max_consecutive_days", argument=5), **changes))


def test_constraint_rule_reordering_and_status_changes(constraint_database) -> None:
    _connection, path, service, _target_id, _qualification_id, _labels = constraint_database
    rules = service.list_constraint_rules()
    first, second = rules[:2]
    service.move_constraint_rule(second.constraint_rule_id, -1)
    moved = service.list_constraint_rules()
    assert moved[0].constraint_rule_id == second.constraint_rule_id
    moved_second = moved[0]
    service.save_constraint_rule(
        ConstraintRule(
            moved_second.constraint_rule_id,
            moved_second.rule_type,
            moved_second.target_scope,
            moved_second.target_id,
            moved_second.strength,
            moved_second.priority,
            False,
            moved_second.display_order,
            moved_second.argument_integer,
            moved_second.shift_type_refs,
            moved_second.attribute_refs,
        )
    )
    assert service.list_constraint_rules()[0].is_active is False
    validate_database(path)
    with pytest.raises(ValueError, match="見つかりません"):
        service.move_constraint_rule(str(uuid.uuid4()), -1)
    assert first.constraint_rule_id in {item.constraint_rule_id for item in moved}


def test_labor_law_warning_rules_save_and_validate_thresholds(constraint_database) -> None:
    _connection, path, service, *_ = constraint_database
    rules = service.list_labor_law_warning_rules()
    assert {item.rule_type for item in rules} == {
        "variable_working_hours_total",
        "weekly_legal_holiday",
        "part_weekly_hours",
    }
    service.save_labor_law_warning_rules(
        (
            LaborLawWarningRule("variable_working_hours_total", True, "38"),
            LaborLawWarningRule("weekly_legal_holiday", False, None),
            LaborLawWarningRule("part_weekly_hours", True, "36.5"),
        )
    )
    assert (
        next(
            item
            for item in service.list_labor_law_warning_rules()
            if item.rule_type == "weekly_legal_holiday"
        ).is_active
        is False
    )
    validate_database(path)
    with pytest.raises(ValueError, match="基準値"):
        service.save_labor_law_warning_rules(
            (
                LaborLawWarningRule("variable_working_hours_total", True, "0"),
                LaborLawWarningRule("weekly_legal_holiday", True, None),
                LaborLawWarningRule("part_weekly_hours", True, "40"),
            )
        )


@pytest.mark.parametrize(
    ("rule_type", "active", "threshold", "message"),
    (
        ("variable_working_hours_total", 1, "40", "有効状態"),
        ("weekly_legal_holiday", True, "1", "法定休日"),
        ("part_weekly_hours", True, "1e2", "正の十進数"),
        ("part_weekly_hours", True, "1.001", "168 時間以下"),
        ("part_weekly_hours", True, "169", "168 時間以下"),
    ),
)
def test_warning_rule_guards(constraint_database, rule_type, active, threshold, message) -> None:
    _connection, _path, service, *_ = constraint_database
    rules = tuple(
        replace(rule, is_active=active, threshold_decimal=threshold)
        if rule.rule_type == rule_type
        else rule
        for rule in service.list_labor_law_warning_rules()
    )
    with pytest.raises(ValueError, match=message):
        service.save_labor_law_warning_rules(rules)


def test_legacy_seeded_balance_rules_remain_editable_and_restorable(
    constraint_database,
) -> None:
    connection, path, service, *_ = constraint_database
    connection.execute(
        """
        UPDATE constraint_rules SET target_id = NULL
        WHERE rule_type IN ('work_hours_balance', 'preference_fulfillment_balance')
        """
    )
    validate_database(path)
    legacy_rule = next(
        item for item in service.list_constraint_rules() if item.rule_type == "work_hours_balance"
    )
    assert legacy_rule.target_id is None
    service.save_constraint_rule(replace(legacy_rule, is_active=False))
    validate_database(path)


def test_integrity_checks_constraint_attribute_references_and_warning_values(
    constraint_database,
) -> None:
    connection, path, service, _target_id, _qualification_id, label_ids = constraint_database
    rule_id = service.list_constraint_rules()[0].constraint_rule_id
    connection.execute(
        "INSERT INTO constraint_rule_attributes VALUES (?, ?, 'member')",
        (rule_id, label_ids[0]),
    )
    with pytest.raises(ValueError, match="制約ルール"):
        validate_database(path)


@pytest.mark.parametrize(
    ("column", "value", "message"),
    (
        ("rule_type", "invalid", "種類"),
        ("target_scope", "invalid", "対象"),
        ("target_id", "invalid-id", "対象"),
        ("strength", "invalid", "状態・優先度・引数"),
        ("priority", 0, "状態・優先度・引数"),
        ("is_active", "2", "状態・優先度・引数"),
        ("display_order", "-1", "状態・優先度・引数"),
        ("argument_decimal", "1", "状態・優先度・引数"),
    ),
)
def test_integrity_rejects_malformed_constraint_rule_columns(
    constraint_database, column: str, value: object, message: str
) -> None:
    connection, path, *_ = constraint_database
    connection.execute("PRAGMA ignore_check_constraints = ON")
    connection.execute(
        f"UPDATE constraint_rules SET {column} = ? WHERE display_order = 0", (value,)
    )
    connection.execute("PRAGMA ignore_check_constraints = OFF")
    with pytest.raises(ValueError, match=message):
        validate_database(path)


def test_integrity_rejects_invalid_constraint_reference_roles(constraint_database) -> None:
    connection, path, *_ = constraint_database
    connection.execute(
        """
        UPDATE constraint_rule_shift_types SET role = 'unexpected'
        WHERE constraint_rule_id = (
            SELECT constraint_rule_id FROM constraint_rules WHERE rule_type = 'sequence' LIMIT 1
        )
        """,
    )
    with pytest.raises(ValueError, match="続き"):
        validate_database(path)


def test_constraint_and_warning_pages_are_wired_to_main_window(
    constraint_database,
    qapp: QApplication,
) -> None:
    _connection, _path, service, _target_id, _qualification_id, _labels = constraint_database
    window = ShiftMainWindow(
        service,
        open_common_settings=lambda: None,
        open_backup_restore=lambda: None,
    )
    assert isinstance(window.constraint_page, ConstraintRulesPage)
    assert window.tab_pages["制約ルール"] is window.constraint_page
    assert any(
        "法的な適合を保証しません" in label.text()
        for label in window.constraint_page.findChildren(QLabel)
    )


def test_rule_dialog_round_trips_supported_rule_shapes(constraint_database, qapp) -> None:
    _connection, _path, service, target_id, qualification_id, labels = constraint_database
    shift_types = {item.name: item.shift_type_id for item in service.list_shift_types()}
    category_id = service.list_employment_categories()[0].employment_category_id
    page = ConstraintRulesPage(service)
    rules = (
        _rule("max_consecutive_days", argument=5),
        _rule(
            "sequence",
            shift_refs=(
                ("previous", shift_types["宿直"]),
                ("following", shift_types["明休"]),
                ("following", shift_types["明残"]),
            ),
        ),
        _rule(
            "sequence_forbidden",
            shift_refs=(("previous", shift_types["夜勤"]), ("following", shift_types["日勤"])),
        ),
        _rule(
            "max_consecutive_shift_type",
            argument=3,
            shift_refs=(("shift_type", shift_types["日勤"]),),
        ),
        _rule(
            "qualification",
            shift_refs=(("shift_type", shift_types["宿直"]),),
            attribute_refs=(("attribute", qualification_id),),
        ),
        _rule(
            "combination_exclude",
            argument=2,
            attribute_refs=(("member", labels[0]), ("member", labels[1])),
        ),
        _rule(
            "combination_include",
            attribute_refs=(("source", labels[0]), ("required", labels[1])),
        ),
        _rule(
            "work_hours_balance",
            scope="employment_category",
            target_id=category_id,
            strength="preferred",
            priority=2,
        ),
        _rule("preference_fulfillment_balance", strength="preferred", priority=2),
        _rule(
            "preference",
            scope="individual",
            target_id=target_id,
            strength="preferred",
            priority=1,
        ),
    )
    for rule in rules:
        dialog = _ConstraintRuleDialog(service, rule, is_new=False, parent=page)
        assert dialog.value() == rule


def test_rule_page_actions_and_warning_save(constraint_database, qapp, monkeypatch) -> None:
    _connection, _path, service, *_ = constraint_database
    window = ShiftMainWindow(
        service,
        open_common_settings=lambda: None,
        open_backup_restore=lambda: None,
    )
    page = window.constraint_page
    captured: list[tuple[ConstraintRule, bool]] = []
    monkeypatch.setattr(
        page,
        "_show_rule_dialog",
        lambda rule, *, is_new: captured.append((rule, is_new)),
    )
    page._add_rule()
    assert captured[-1][0].rule_type == "max_consecutive_days"
    assert captured[-1][1] is True
    shift_type_id = service.list_shift_types()[0].shift_type_id
    page.open_for_shift_type(shift_type_id)
    page._add_rule()
    assert captured[-1][0].rule_type == "qualification"
    assert captured[-1][0].shift_type_refs == (("shift_type", shift_type_id),)

    page.open_for_shift_type(None)
    page.rules_table.selectRow(0)
    page._edit_rule()
    assert (
        captured[-1][0].constraint_rule_id == service.list_constraint_rules()[0].constraint_rule_id
    )
    assert captured[-1][1] is False
    page._toggle_rule()
    page.rules_table.selectRow(1)
    page._move_rule(-1)

    monkeypatch.setattr(QMessageBox, "information", lambda *args: None)
    for rule_type, checkbox in page.warning_checks.items():
        checkbox.setChecked(rule_type != "weekly_legal_holiday")
    page.warning_thresholds["variable_working_hours_total"].setText("39.5")
    page.warning_thresholds["part_weekly_hours"].setText("36")
    page._save_warnings()
    saved = {item.rule_type: item for item in service.list_labor_law_warning_rules()}
    assert saved["variable_working_hours_total"].threshold_decimal == "39.5"
    assert saved["weekly_legal_holiday"].is_active is False
    assert saved["part_weekly_hours"].threshold_decimal == "36"


def test_integrity_rejects_bad_warning_threshold_from_restore(constraint_database) -> None:
    connection, path, _service, *_ = constraint_database
    connection.execute(
        """
        UPDATE labor_law_warning_rules SET threshold_decimal = '0'
        WHERE rule_type = 'part_weekly_hours'
        """
    )
    with pytest.raises(ValueError, match="範囲外"):
        validate_database(path)


def test_database_constraints_can_be_opened_in_ui(qapp: QApplication, constraint_database) -> None:
    _connection, _path, service, _target_id, _qualification_id, _labels = constraint_database
    window = ShiftMainWindow(
        service,
        open_common_settings=lambda: None,
        open_backup_restore=lambda: None,
    )
    shift_type = service.list_shift_types()[0]
    window.shift_types_page.table.selectRow(0)
    window.shift_types_page.qualification_rules_button.click()
    assert window.tabs.currentWidget() is window.constraint_page
    window.constraint_page.open_for_shift_type(shift_type.shift_type_id)
    assert window.constraint_page.rules_table.rowCount() == 0
