from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORK_LOG = ROOT / "src" / "work_log_mini"
COMMON = ROOT / "src" / "building_manager_mini"


def _python_files(root: Path) -> tuple[Path, ...]:
    return tuple(sorted(root.rglob("*.py")))


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    imports: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            imports.add(node.module)
    return imports


def test_work_log_layers_do_not_import_qt_meter_or_common_implementation() -> None:
    for layer in ("core", "db"):
        for path in _python_files(WORK_LOG / layer):
            imports = _imports(path)
            assert not any(name == "PySide6" or name.startswith("PySide6.") for name in imports)
            assert not any(
                name == "meter_reading_mini" or name.startswith("meter_reading_mini.")
                for name in imports
            )
    for path in _python_files(WORK_LOG / "core"):
        assert not any(
            name.startswith("building_manager_mini.db")
            or name.startswith("building_manager_mini.ui")
            for name in _imports(path)
        )


def test_common_base_does_not_import_work_log() -> None:
    for path in _python_files(COMMON):
        assert not any(
            name == "work_log_mini" or name.startswith("work_log_mini.") for name in _imports(path)
        )


def test_work_log_wall_clock_access_is_confined_to_time_helpers() -> None:
    for layer in ("core", "db", "ui"):
        for path in _python_files(WORK_LOG / layer):
            if path.name in {"timeutil.py", "timezone_settings.py"}:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            time_modules = {"time"}
            time_functions = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    time_modules.update(
                        alias.asname or alias.name for alias in node.names if alias.name == "time"
                    )
                elif isinstance(node, ast.ImportFrom) and node.module == "time":
                    time_functions.update(
                        alias.asname or alias.name for alias in node.names if alias.name == "time"
                    )
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                if isinstance(node.func, ast.Name):
                    is_time_function_clock = node.func.id in time_functions
                    assert not is_time_function_clock, f"壁時計の直接呼出し: {path}"
                    continue
                if not isinstance(node.func, ast.Attribute):
                    continue
                is_datetime_clock = node.func.attr in {"now", "today", "utcnow"}
                is_time_module_clock = (
                    node.func.attr == "time"
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id in time_modules
                )
                assert not (is_datetime_clock or is_time_module_clock), (
                    f"壁時計の直接呼出し: {path}"
                )
