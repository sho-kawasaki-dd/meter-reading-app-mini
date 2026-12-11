"""試作の依存境界と契約を検査する。"""

import ast
import tomllib
from decimal import Decimal
from pathlib import Path

import pytest

from prototypes.sh_phase0.problem import decimal_hours_to_minutes, decimal_to_units
from prototypes.sh_phase0.scenario import build_small_scenario, build_standard_scenario

ROOT = Path(__file__).resolve().parents[3]
PROTOTYPE = ROOT / "prototypes" / "sh_phase0"


def test_only_solver_module_imports_ortools() -> None:
    violations = []
    for path in PROTOTYPE.rglob("*.py"):
        if path.name == "solver_spike.py" or "out" in path.relative_to(PROTOTYPE).parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module is not None:
                names = [node.module]
            if any(name == "ortools" or name.startswith("ortools.") for name in names):
                violations.append(f"{path.relative_to(ROOT)}:{node.lineno}")
    assert violations == []


def test_decimal_conversion_requires_exact_units() -> None:
    assert decimal_hours_to_minutes("8.5", Decimal("30"), label="拘束時間") == 510
    assert decimal_to_units("1.25", Decimal("0.25"), label="換算値") == 5
    with pytest.raises(ValueError, match="割り切れません"):
        decimal_to_units("1.1", Decimal("0.25"), label="換算値")


def test_standard_scenario_is_reproducible_and_uses_fictional_names() -> None:
    first = build_standard_scenario()
    second = build_standard_scenario()
    assert first == second
    assert len(first.staff) == 30
    assert len(first.business_dates) == 31
    assert len(first.shift_kinds) == 13
    assert all(staff.name.startswith("職員") for staff in first.staff)
    assert build_small_scenario().staff


def test_prototype_is_outside_product_and_distribution_packages() -> None:
    source_files = (ROOT / "packaging" / "source-files.txt").read_text(encoding="utf-8")
    assert not any(line.startswith("prototypes/") for line in source_files.splitlines())
    with (ROOT / "pyproject.toml").open("rb") as stream:
        project = tomllib.load(stream)
    packages = project["tool"]["hatch"]["build"]["targets"]["wheel"]["packages"]
    assert not any("prototypes" in package for package in packages)
