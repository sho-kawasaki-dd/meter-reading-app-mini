from __future__ import annotations

import ast
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORK_LOG = ROOT / "src" / "work_log_mini"
COMMON = ROOT / "src" / "building_manager_mini"
METER_READING = ROOT / "src" / "meter_reading_mini"
METER_PUBLIC_API = METER_READING / "public_api"
METER_PUBLIC_API_MODULE = "meter_reading_mini.public_api"
METER_PUBLIC_API_CONTRACTS_MODULE = f"{METER_PUBLIC_API_MODULE}.contracts"
METER_PUBLIC_API_FACTORY_NAMES = {"create_reader"}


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


def _meter_reading_imports(path: Path) -> list[tuple[str, ast.AST]]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    imports: list[tuple[str, ast.AST]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.extend(
                (alias.name, node)
                for alias in node.names
                if alias.name == "meter_reading_mini"
                or alias.name.startswith("meter_reading_mini.")
            )
        elif (
            isinstance(node, ast.ImportFrom)
            and node.level == 0
            and node.module is not None
            and (
                node.module == "meter_reading_mini" or node.module.startswith("meter_reading_mini.")
            )
        ):
            imports.append((node.module, node))
    return imports


def test_work_log_layers_do_not_import_qt_meter_or_common_implementation() -> None:
    for layer in ("core", "db"):
        for path in _python_files(WORK_LOG / layer):
            imports = _imports(path)
            assert not any(name == "PySide6" or name.startswith("PySide6.") for name in imports)
            if layer == "db":
                assert not any(
                    name == "meter_reading_mini" or name.startswith("meter_reading_mini.")
                    for name in imports
                )
            else:
                assert not any(
                    name == "meter_reading_mini"
                    or (
                        name.startswith("meter_reading_mini.")
                        and name != METER_PUBLIC_API_CONTRACTS_MODULE
                    )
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


def test_meter_public_api_contract_uses_only_standard_library_imports() -> None:
    path = METER_PUBLIC_API / "contracts.py"
    for module in _imports(path):
        assert module.split(".", maxsplit=1)[0] in sys.stdlib_module_names, module


def test_importing_public_contract_does_not_load_meter_implementation() -> None:
    script = (
        "import sys; "
        "import meter_reading_mini.public_api.contracts; "
        "assert not any(name.startswith(('meter_reading_mini.core', "
        "'meter_reading_mini.db', 'PySide6')) for name in sys.modules)"
    )
    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(ROOT / "src")
    subprocess.run(
        [sys.executable, "-c", script],
        cwd=ROOT,
        env=environment,
        check=True,
        capture_output=True,
        text=True,
    )


def test_meter_public_api_does_not_import_qt() -> None:
    for path in _python_files(METER_PUBLIC_API):
        imports = _imports(path)
        assert not any(name == "PySide6" or name.startswith("PySide6.") for name in imports)


def test_work_log_meter_imports_use_only_contracts_or_runtime_factory() -> None:
    for path in _python_files(WORK_LOG):
        is_core = path.is_relative_to(WORK_LOG / "core")
        is_runtime_assembly = path == WORK_LOG / "runtime.py"
        for module, node in _meter_reading_imports(path):
            if is_core:
                assert module == METER_PUBLIC_API_CONTRACTS_MODULE, path
            elif is_runtime_assembly:
                assert isinstance(node, ast.ImportFrom), path
                assert module == METER_PUBLIC_API_MODULE, path
                assert {alias.name for alias in node.names} <= METER_PUBLIC_API_FACTORY_NAMES, path
                assert len(node.names) > 0, path
            else:
                raise AssertionError(
                    f"業務日誌の境界外モジュールから検針を import しています: {path}"
                )


def test_meter_reading_does_not_import_work_log() -> None:
    for path in _python_files(METER_READING):
        for module in _imports(path):
            assert module != "work_log_mini" and not module.startswith("work_log_mini."), path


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
