from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "src"
SHIFT = SOURCE / "shift_mini"
COMMUNICATION_MODULES = {
    "socket",
    "urllib",
    "http",
    "requests",
    "httpx",
    "ssl",
    "ftplib",
    "smtplib",
}


def _python_files(root: Path) -> tuple[Path, ...]:
    return tuple(sorted(root.rglob("*.py")))


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    imports: set[str] = set()
    package_parts = path.relative_to(SOURCE).parent.parts
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0:
                if node.module is not None:
                    imports.add(node.module)
                continue
            base = package_parts[: len(package_parts) - node.level + 1]
            imported_parts = (*base, *(node.module.split(".") if node.module else ()))
            if imported_parts:
                imports.add(".".join(imported_parts))
            if node.module is None:
                imports.update(".".join((*base, alias.name)) for alias in node.names)
    return imports


def _is_module_or_child(module: str, root: str) -> bool:
    return module == root or module.startswith(f"{root}.")


def test_shift_layers_follow_dependency_direction_and_use_only_allowed_dependencies() -> None:
    for path in _python_files(SHIFT):
        imports = _imports(path)
        relative = path.relative_to(SHIFT)
        if relative.parts[0] == "core":
            assert all(
                module.split(".", maxsplit=1)[0] in sys.stdlib_module_names
                or _is_module_or_child(module, "shift_mini.core")
                or _is_module_or_child(module, "building_manager_mini.core")
                or (module == "jpholiday" and path == SHIFT / "core" / "holiday_source.py")
                for module in imports
            ), path
            assert not any(
                _is_module_or_child(module, name)
                for module in imports
                for name in ("shift_mini.db", "shift_mini.ui")
            ), path
            assert not any(
                _is_module_or_child(module, name)
                for module in imports
                for name in ("building_manager_mini.db", "building_manager_mini.ui")
            ), path
        elif relative.parts[0] == "db":
            assert all(
                module.split(".", maxsplit=1)[0] in sys.stdlib_module_names
                or _is_module_or_child(module, "shift_mini.core")
                or _is_module_or_child(module, "shift_mini.db")
                or _is_module_or_child(module, "building_manager_mini.core")
                for module in imports
            ), path
            assert not any(_is_module_or_child(module, "shift_mini.ui") for module in imports), path
            assert not any(
                _is_module_or_child(module, name)
                for module in imports
                for name in ("building_manager_mini.db", "building_manager_mini.ui")
            ), path
        elif relative.parts[0] == "ui":
            assert not any(_is_module_or_child(module, "shift_mini.db") for module in imports), path
            assert not any(
                _is_module_or_child(module, "shift_mini.solver") for module in imports
            ), path
        elif relative.parts[0] == "solver":
            assert all(
                module.split(".", maxsplit=1)[0] in sys.stdlib_module_names
                or _is_module_or_child(module, "shift_mini.core")
                or _is_module_or_child(module, "shift_mini.solver")
                or _is_module_or_child(module, "ortools")
                for module in imports
            ), path
            assert not any(
                _is_module_or_child(module, root)
                for module in imports
                for root in (
                    "shift_mini.db",
                    "shift_mini.ui",
                    "shift_mini.core.service",
                    "shift_mini.core.month_service",
                    "PySide6",
                )
            ), path

        assert not any(
            _is_module_or_child(module, name)
            for module in imports
            for name in ("meter_reading_mini", "work_log_mini")
        ), path


def test_ortools_is_imported_only_from_the_solver_package() -> None:
    for path in _python_files(SHIFT):
        if any(_is_module_or_child(module, "ortools") for module in _imports(path)):
            assert path.relative_to(SHIFT).parts[0] == "solver", path


def test_shift_core_and_db_do_not_import_qt() -> None:
    for layer in ("core", "db"):
        for path in _python_files(SHIFT / layer):
            assert not any(
                _is_module_or_child(module, dependency)
                for module in _imports(path)
                for dependency in ("PySide6", "openpyxl", "weasyprint")
            ), path


def test_openpyxl_is_confined_to_the_xlsx_export_boundary() -> None:
    for path in _python_files(SHIFT):
        if path == SHIFT / "xlsx_export" / "writer.py":
            continue
        assert not any(
            _is_module_or_child(module, name)
            for module in _imports(path)
            for name in ("openpyxl", "et_xmlfile")
        ), path


def test_evaluator_contracts_do_not_depend_on_service_solver_or_adapters() -> None:
    for name in (
        "problem.py",
        "evaluator.py",
        "staffing.py",
        "confirmation_contracts.py",
        "confirmation_service.py",
        "version_content.py",
    ):
        path = SHIFT / "core" / name
        imports = _imports(path)
        assert not any(
            _is_module_or_child(module, root)
            for module in imports
            for root in (
                "shift_mini.core.service",
                "shift_mini.core.month_service",
                "shift_mini.db",
                "shift_mini.ui",
                "shift_mini.solver",
                "PySide6",
                "ortools",
            )
        ), path


def test_jpholiday_is_confined_to_holiday_source() -> None:
    for path in _python_files(SHIFT):
        if "jpholiday" in _imports(path):
            assert path == SHIFT / "core" / "holiday_source.py"


def test_public_api_contracts_use_only_the_standard_library() -> None:
    contracts = SHIFT / "public_api" / "contracts.py"
    assert all(
        module.split(".", maxsplit=1)[0] in sys.stdlib_module_names
        for module in _imports(contracts)
    )
    for path in _python_files(SHIFT / "public_api"):
        imports = _imports(path)
        assert not any(
            _is_module_or_child(module, root)
            for module in imports
            for root in ("PySide6", "ortools", "openpyxl", "weasyprint", "work_log_mini")
        ), path


def test_importing_public_api_contracts_does_not_load_shift_core_or_db() -> None:
    import os
    import subprocess

    script = (
        "import sys\n"
        "import shift_mini.public_api.contracts\n"
        "assert not any(name == 'shift_mini.core' or name.startswith('shift_mini.core.') "
        "for name in sys.modules)\n"
        "assert not any(name == 'shift_mini.db' or name.startswith('shift_mini.db.') "
        "for name in sys.modules)\n"
    )
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join((str(SOURCE), environment.get("PYTHONPATH", "")))

    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        check=False,
        text=True,
        timeout=60,
    )

    assert result.returncode == 0, result.stderr


def test_common_and_other_apps_do_not_import_shift() -> None:
    for package in ("building_manager_mini", "meter_reading_mini"):
        for path in _python_files(SOURCE / package):
            assert not any(
                _is_module_or_child(module, "shift_mini") for module in _imports(path)
            ), path
    work_log = SOURCE / "work_log_mini"
    adapter = work_log / "shift_adapter.py"
    for path in _python_files(work_log):
        imports = {module for module in _imports(path) if _is_module_or_child(module, "shift_mini")}
        if path == adapter:
            assert imports
            assert all(
                module == "shift_mini.public_api" or module.startswith("shift_mini.public_api.")
                for module in imports
            )
        else:
            assert not imports, path


def test_shift_has_no_wall_clock_or_external_communication_imports() -> None:
    for path in _python_files(SHIFT):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        imports = _imports(path)
        forbidden = {
            module
            for module in imports
            if any(_is_module_or_child(module, root) for root in COMMUNICATION_MODULES)
        }
        assert not forbidden, f"通信モジュールを import しています: {path}: {forbidden}"

        time_modules = {
            alias.asname or alias.name.split(".", maxsplit=1)[0]
            for node in ast.walk(tree)
            if isinstance(node, ast.Import)
            for alias in node.names
            if alias.name == "time"
        }
        datetime_modules = {
            alias.asname or alias.name.split(".", maxsplit=1)[0]
            for node in ast.walk(tree)
            if isinstance(node, ast.Import)
            for alias in node.names
            if alias.name == "datetime"
        }
        datetime_names = {
            alias.asname or alias.name
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.module == "datetime"
            for alias in node.names
            if alias.name in {"date", "datetime"}
        }
        time_functions = {
            alias.asname or alias.name
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.module == "time"
            for alias in node.names
            if alias.name in {"time", "time_ns"}
        }
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            if isinstance(node.func, ast.Name):
                assert node.func.id not in time_functions, f"壁時計の直接呼出し: {path}"
                continue
            if not isinstance(node.func, ast.Attribute):
                continue
            if node.func.attr in {"now", "today", "utcnow"}:
                if isinstance(node.func.value, ast.Name):
                    assert node.func.value.id not in datetime_names, f"壁時計の直接呼出し: {path}"
                    assert node.func.value.id not in datetime_modules, f"壁時計の直接呼出し: {path}"
                elif (
                    isinstance(node.func.value, ast.Attribute)
                    and node.func.value.attr in {"date", "datetime"}
                    and isinstance(node.func.value.value, ast.Name)
                ):
                    assert node.func.value.value.id not in datetime_modules, (
                        f"壁時計の直接呼出し: {path}"
                    )
            if (
                node.func.attr in {"time", "time_ns"}
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id in time_modules
            ):
                raise AssertionError(f"壁時計の直接呼出し: {path}")


def test_shift_application_and_screens_import_without_loading_ortools() -> None:
    import os
    import subprocess

    modules = (
        "shift_mini.app",
        "shift_mini.runtime",
        "shift_mini.ui.calendar_pages",
        "shift_mini.ui.constraint_pages",
        "shift_mini.ui.generation_dialogs",
        "shift_mini.ui.generation_worker",
        "shift_mini.ui.main_window",
        "shift_mini.ui.master_pages",
        "shift_mini.ui.month_grid",
        "shift_mini.ui.month_pages",
        "shift_mini.ui.request_dialogs",
        "shift_mini.ui.solver_settings_page",
        "shift_mini.ui.support_pages",
        "shift_mini.ui.target_page",
    )
    script = (
        "import importlib, sys\n"
        f"modules = {modules!r}\n"
        "for name in modules:\n"
        "    importlib.import_module(name)\n"
        "    assert 'ortools' not in sys.modules, name\n"
    )
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join((str(SOURCE), environment.get("PYTHONPATH", "")))

    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        check=False,
        text=True,
        timeout=60,
    )

    assert result.returncode == 0, result.stderr


def test_runtime_solver_loader_imports_ortools_only_when_called() -> None:
    import os
    import subprocess

    script = (
        "import sys\n"
        "import shift_mini.runtime\n"
        "assert 'ortools' not in sys.modules\n"
        "backend = shift_mini.runtime.load_solver_backend()\n"
        "assert 'ortools' in sys.modules\n"
        "model = backend.create_model()\n"
        "solver = backend.create_solver()\n"
        "assert backend.status_name(solver, backend.solve(model, solver)) == 'OPTIMAL'\n"
    )
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join((str(SOURCE), environment.get("PYTHONPATH", "")))

    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        check=False,
        text=True,
        timeout=60,
    )

    assert result.returncode == 0, result.stderr


def test_runtime_solver_factory_imports_cpsat_only_when_called() -> None:
    import os
    import subprocess

    script = (
        "import sys\n"
        "import shift_mini.runtime\n"
        "assert 'ortools' not in sys.modules\n"
        "solver = shift_mini.runtime.create_shift_solver()\n"
        "assert type(solver).__name__ == 'CpSatShiftSolver'\n"
        "assert 'ortools' in sys.modules\n"
    )
    environment = os.environ.copy()
    environment["PYTHONPATH"] = os.pathsep.join((str(SOURCE), environment.get("PYTHONPATH", "")))

    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        check=False,
        text=True,
        timeout=60,
    )

    assert result.returncode == 0, result.stderr
