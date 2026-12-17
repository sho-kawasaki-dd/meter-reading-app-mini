from __future__ import annotations

import ast
import re
from dataclasses import fields
from pathlib import Path

import pytest

from meter_reading_mini.core.meter_reading_sync_repositories import (
    MeasurementDefinitionUpdateRequest,
    PlannedReadingCloseReason,
    ReplacementBoundaryRecord,
    ResultSource,
    UpsertDisposition,
    UpsertOutcome,
)
from meter_reading_mini.core.mobile_reading import ASSET_FILENAMES, read_sheet_asset

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
PACKAGE_ROOT = REPOSITORY_ROOT / "src" / "meter_reading_mini"
BUILDING_MANAGER_ROOT = REPOSITORY_ROOT / "src" / "building_manager_mini"
CORE_ROOT = PACKAGE_ROOT / "core"
DB_ROOT = PACKAGE_ROOT / "db"
UI_ROOT = PACKAGE_ROOT / "ui"
CONTRACT_FILES = (
    "aggregation_contracts.py",
    "aggregation_export_contracts.py",
    "contract_models.py",
    "errors.py",
    "meter_reading_sync_repositories.py",
    "reading_comparison.py",
    "reading_history_contracts.py",
    "reading_cycle.py",
    "reading_values.py",
    "schedule_containment.py",
)
CONTRACT_MODULES = {
    "meter_reading_mini.core.aggregation_contracts",
    "meter_reading_mini.core.aggregation_export_contracts",
    "meter_reading_mini.core.contract_models",
    "meter_reading_mini.core.errors",
    "meter_reading_mini.core.meter_reading_sync_repositories",
    "meter_reading_mini.core.reading_comparison",
    "meter_reading_mini.core.reading_cycle",
    "meter_reading_mini.core.reading_history_contracts",
    "meter_reading_mini.core.reading_values",
    "meter_reading_mini.core.schedule_containment",
}
DATABASE_CORE_IMPORTS = CONTRACT_MODULES | {"meter_reading_mini.core.timeutil"}
LOCALTIME_LITERAL = re.compile(r"""(?i)(['"])localtime\1""")
EXTERNAL_URL = re.compile(r"(?i)https?://")


def _python_files(root: Path) -> list[Path]:
    return sorted(root.rglob("*.py"))


def _sql_files(root: Path) -> list[Path]:
    return sorted(root.rglob("*.sql"))


def _imported_modules(tree: ast.AST, path: Path) -> list[str]:
    modules: list[str] = []
    source_module = ("meter_reading_mini", *path.relative_to(PACKAGE_ROOT).with_suffix("").parts)
    package_parts = source_module[:-1]
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0:
                module = node.module or ""
                modules.append(module)
                if module == "meter_reading_mini" or _is_module_or_submodule(
                    module, "building_manager_mini"
                ):
                    modules.extend(f"{module}.{alias.name}" for alias in node.names)
            else:
                base_parts = package_parts[: len(package_parts) - node.level + 1]
                if node.module:
                    modules.append(".".join((*base_parts, *node.module.split("."))))
                else:
                    modules.extend(".".join((*base_parts, alias.name)) for alias in node.names)
    return modules


def _absolute_imported_modules(tree: ast.AST) -> list[str]:
    modules: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            modules.append(node.module or "")
    return modules


def _is_module_or_submodule(module: str, root: str) -> bool:
    return module == root or module.startswith(f"{root}.")


def _attribute_chain(node: ast.expr) -> tuple[str, ...]:
    if isinstance(node, ast.Name):
        return (node.id,)
    if isinstance(node, ast.Attribute):
        return (*_attribute_chain(node.value), node.attr)
    return ()


def _uses_direct_wall_clock(tree: ast.AST) -> bool:
    direct_imports: dict[str, str] = {}
    module_imports: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "datetime":
            for alias in node.names:
                if alias.name in {"date", "datetime"}:
                    direct_imports[alias.asname or alias.name] = alias.name
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "datetime":
                    module_imports[alias.asname or alias.name] = alias.name

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        chain = _attribute_chain(node.func)
        if not chain:
            continue
        if chain[0] in direct_imports:
            normalized = (direct_imports[chain[0]], *chain[1:])
        elif chain[0] in module_imports:
            normalized = (module_imports[chain[0]], *chain[1:])
        else:
            continue
        if normalized[-2:] in {("datetime", "now"), ("datetime", "utcnow"), ("date", "today")}:
            return True
    return False


def test_contract_modules_do_not_import_services_ui_or_database() -> None:
    for filename in CONTRACT_FILES:
        path = CORE_ROOT / filename
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for module in _imported_modules(tree, path):
            assert not _is_module_or_submodule(module, "api")
            assert not _is_module_or_submodule(module, "application")
            assert not _is_module_or_submodule(module, "core")
            assert not _is_module_or_submodule(module, "core.database")
            assert not _is_module_or_submodule(module, "db")
            assert not _is_module_or_submodule(module, "ui")
            assert not _is_module_or_submodule(module, "meter_reading_mini.db")
            assert not _is_module_or_submodule(module, "meter_reading_mini.ui")
            if _is_module_or_submodule(module, "meter_reading_mini.core"):
                assert module in CONTRACT_MODULES


def test_core_and_db_do_not_import_pyside6() -> None:
    for path in (*_python_files(CORE_ROOT), *_python_files(DB_ROOT)):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        assert not any(
            _is_module_or_submodule(module, qt_module)
            for module in _imported_modules(tree, path)
            for qt_module in ("PySide6", "shiboken6")
        ), path


def test_shared_package_does_not_import_meter_reading_or_qt() -> None:
    for path in _python_files(BUILDING_MANAGER_ROOT):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for module in _absolute_imported_modules(tree):
            assert not _is_module_or_submodule(module, "meter_reading_mini"), path
            if "ui" not in path.relative_to(BUILDING_MANAGER_ROOT).parts:
                assert not _is_module_or_submodule(module, "PySide6"), path
                assert not _is_module_or_submodule(module, "shiboken6"), path


def test_application_registration_contract_does_not_import_qt_or_meter_reading() -> None:
    path = BUILDING_MANAGER_ROOT / "core" / "application_contracts.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for module in _absolute_imported_modules(tree):
        assert not _is_module_or_submodule(module, "PySide6")
        assert not _is_module_or_submodule(module, "meter_reading_mini")


@pytest.mark.parametrize("filename", ["backup_bundle.py", "legacy_restore.py"])
def test_restore_contracts_do_not_import_sqlite_or_qt(filename: str) -> None:
    path = BUILDING_MANAGER_ROOT / "core" / filename
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for module in _absolute_imported_modules(tree):
        assert not _is_module_or_submodule(module, "sqlite3")
        assert not _is_module_or_submodule(module, "PySide6")
        assert not _is_module_or_submodule(module, "meter_reading_mini")


def test_shared_layers_preserve_dependencies() -> None:
    for layer in ("core", "db", "ui"):
        for path in _python_files(BUILDING_MANAGER_ROOT / layer):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            modules = _absolute_imported_modules(tree)
            package = ("building_manager_mini", *path.relative_to(BUILDING_MANAGER_ROOT).parts[:-1])
            for node in ast.walk(tree):
                if not isinstance(node, ast.ImportFrom):
                    continue
                if node.level:
                    base = package[: len(package) - node.level + 1]
                    module = ".".join((*base, *(node.module or "").split("."))).rstrip(".")
                else:
                    module = node.module or ""
                modules.extend(f"{module}.{alias.name}" for alias in node.names)
                modules.append(module)
            for module in modules:
                if layer == "core":
                    assert not _is_module_or_submodule(module, "building_manager_mini.db"), path
                    assert not _is_module_or_submodule(module, "building_manager_mini.ui"), path
                elif layer == "db":
                    assert not _is_module_or_submodule(module, "building_manager_mini.ui"), path
                else:
                    assert not _is_module_or_submodule(module, "building_manager_mini.db"), path
                    assert not _is_module_or_submodule(module, "sqlite3"), path


def test_meter_core_and_db_do_not_import_shared_launcher() -> None:
    for path in (*_python_files(CORE_ROOT), *_python_files(DB_ROOT)):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for module in _imported_modules(tree, path):
            assert not _is_module_or_submodule(module, "building_manager_mini"), path


def test_database_does_not_import_services_or_ui() -> None:
    for path in _python_files(DB_ROOT):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for module in _imported_modules(tree, path):
            assert not _is_module_or_submodule(module, "ui")
            assert not _is_module_or_submodule(module, "meter_reading_mini.ui")
            assert not _is_module_or_submodule(module, "api")
            assert not _is_module_or_submodule(module, "application")
            assert not _is_module_or_submodule(module, "core")
            assert not _is_module_or_submodule(module, "core.database")
            if _is_module_or_submodule(module, "meter_reading_mini.core"):
                assert module in DATABASE_CORE_IMPORTS


def test_ui_does_not_import_database_or_sqlite() -> None:
    for path in _python_files(UI_ROOT):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for module in _imported_modules(tree, path):
            assert not _is_module_or_submodule(module, "sqlite3"), path
            assert not _is_module_or_submodule(module, "db"), path
            assert not _is_module_or_submodule(module, "meter_reading_mini.db"), path


def test_meter_ui_uses_host_callbacks_for_common_settings_and_backup_restore() -> None:
    forbidden = (
        "building_manager_mini.db",
        "building_manager_mini.core.backup_bundle",
        "building_manager_mini.core.backup_restore_service",
        "building_manager_mini.core.legacy_restore",
        "building_manager_mini.core.settings_service",
        "building_manager_mini.settings_context",
        "building_manager_mini.ui.backup_restore_dialog",
        "building_manager_mini.ui.common_settings_dialog",
    )
    for path in _python_files(UI_ROOT):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for module in _imported_modules(tree, path):
            for root in forbidden:
                assert not _is_module_or_submodule(module, root), path


def test_app_context_does_not_import_ui() -> None:
    path = PACKAGE_ROOT / "app_context.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for module in _imported_modules(tree, path):
        assert not _is_module_or_submodule(module, "ui")
        assert not _is_module_or_submodule(module, "meter_reading_mini.ui")
        assert not _is_module_or_submodule(module, "PySide6")


def test_initial_migration_assembly_does_not_import_ui_or_qt() -> None:
    path = PACKAGE_ROOT / "initial_migration.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for module in _imported_modules(tree, path):
        assert not _is_module_or_submodule(module, "meter_reading_mini.ui"), path
        assert not _is_module_or_submodule(module, "PySide6"), path
        assert not _is_module_or_submodule(module, "building_manager_mini.ui"), path


def test_direct_wall_clock_access_is_limited_to_timeutil() -> None:
    for package in (PACKAGE_ROOT, BUILDING_MANAGER_ROOT):
        for path in _python_files(package):
            if path == package / "core" / "timeutil.py":
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            assert not _uses_direct_wall_clock(tree), path


def test_sql_does_not_use_localtime_modifier() -> None:
    for path in (*_python_files(CORE_ROOT), *_python_files(DB_ROOT), *_sql_files(DB_ROOT)):
        assert LOCALTIME_LITERAL.search(path.read_text(encoding="utf-8")) is None, path


def test_mobile_reading_assets_load_and_have_no_external_dependencies() -> None:
    asset_root = CORE_ROOT / "mobile_reading_assets"
    assert sorted(path.name for path in asset_root.iterdir()) == sorted(ASSET_FILENAMES)

    for name in ASSET_FILENAMES:
        text = read_sheet_asset(name)
        assert text == (asset_root / name).read_text(encoding="utf-8")
        assert EXTERNAL_URL.search(text) is None, name
        assert "localStorage" not in text, name
        assert "<script" not in text.lower() or name == "sheet.html"
        assert "</script" not in text.lower() or name == "sheet.html"
        assert "</style" not in text.lower() or name == "sheet.html"

    template = read_sheet_asset("sheet.html")
    for placeholder in ("STYLE", "SCRIPT", "DATA"):
        assert template.count(f"<!--MRM:{placeholder}-->") == 1
    assert "Chrome" in template
    assert "<noscript>" in template
    assert "<!--MRM:" not in read_sheet_asset("sheet.css")
    assert "<!--" not in read_sheet_asset("sheet.js")


def test_sheet_script_does_not_use_floating_point_for_business_numbers() -> None:
    script = read_sheet_asset("sheet.js")

    # 予定日の年月日は Date.UTC のための整数であり、業務数値ではない。
    for part in (
        "year = Number(dateParts[1])",
        "month = Number(dateParts[2])",
        "day = Number(dateParts[3])",
    ):
        assert script.count(part) == 1
        script = script.replace(part, "")

    for forbidden in ("parseFloat", "parseInt", "Number(", "toFixed", "Math.round"):
        assert forbidden not in script, forbidden


def test_measurement_definition_update_contract_exposes_immutable_fields_for_rejection() -> None:
    update_fields = {field.name for field in fields(MeasurementDefinitionUpdateRequest)}

    assert {
        "reading_cycle",
        "value_schema",
        "calculation_method",
        "location_id",
    } <= update_fields


def test_contract_vocabularies_cover_replacement_and_duplicate_outcomes() -> None:
    assert {reason.value for reason in PlannedReadingCloseReason} == {
        "cutoff_elapsed",
        "meter_replaced",
        "schedule_recomposed",
        "definition_deactivated",
    }
    assert {source.value for source in ResultSource} == {"mobile_html", "manual"}
    assert UpsertDisposition.IGNORED_DUPLICATE.value == "ignored_duplicate"
    assert UpsertOutcome(UpsertDisposition.IGNORED_DUPLICATE).accepted is False


def test_replacement_boundary_contract_keeps_missing_initial_reading_explicit() -> None:
    boundary = ReplacementBoundaryRecord(
        replacement_event_id="replacement-001",
        measurement_definition_id="definition-001",
        new_initial_reading=None,
        new_meter_id="meter-002",
    )

    assert boundary.new_initial_reading is None
    assert boundary.new_meter_id == "meter-002"
