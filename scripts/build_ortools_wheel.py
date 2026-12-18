"""固定ソースから Windows x64 / CPython 3.13 用 OR-Tools wheel を生成する。"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import zipfile
from datetime import UTC, datetime
from email.parser import BytesParser
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlsplit
from urllib.request import urlopen
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
MANIFEST_PATH = ROOT / "packaging" / "ortools-build.json"
EXPECTED_SOURCE = "551ad10d94835c99e5e1e684500d3db398c0e345"
COMMIT_PATTERN = re.compile(r"[0-9a-f]{40}\Z")
SHA256_PATTERN = re.compile(r"[0-9a-f]{64}\Z")
COIN_BINARY_MARKERS = (
    b"CoinUtils",
    b"CbcMain1",
    b"CbcModel",
    b"ClpSimplex",
    b"OsiSolverInterface",
    b"OsiClp",
    b"CglCutGenerator",
    b"SCIPcreate",
    b"SCIPsolve",
    b"SoPlex",
    b"Highs_create",
    b"highs.dll",
    b"libhighs",
    b"libscip",
)
COIN_DEPENDENCY_PATTERN = re.compile(r"(?:coin|cbc|clp|cgl|osi|scip|soplex|highs)", re.IGNORECASE)
CP_SAT_CHECK = """
from dataclasses import replace
from datetime import date
from importlib.metadata import distribution
from pathlib import Path
from zipfile import ZipFile
import hashlib
import sys

wheel = Path(sys.argv[1])
expected_hash = sys.argv[2]
dist = distribution("ortools")
assert dist.version == "9.15.6755", dist.version
assert hashlib.sha256(wheel.read_bytes()).hexdigest() == expected_hash
with ZipFile(wheel) as archive:
    for member in archive.namelist():
        if member.endswith((".dll", ".pyd")):
            installed = Path(dist.locate_file(member))
            assert installed.read_bytes() == archive.read(member), member

from shift_mini.core.evaluator import evaluate
from shift_mini.core.generation_contracts import GenerationOptions, GenerationParameters
from shift_mini.core.objective import default_objective_weights
from shift_mini.solver.cp_sat import CpSatShiftSolver
from tests.shift_mini.scenario import build_small_problem

class NeverStop:
    def is_stop_requested(self):
        return False

problem = build_small_problem()
outcome = CpSatShiftSolver().solve(
    problem,
    GenerationOptions(date(2027, 1, 1), False),
    GenerationParameters(5, 1, 1, 0, default_objective_weights()),
    lambda _: None,
    NeverStop(),
)
assert outcome.status.value in {"OPTIMAL", "FEASIBLE"}, outcome.status
evaluation = evaluate(replace(problem, assignments=outcome.assignments))
assert all(issue.category not in {"integrity", "required"} for issue in evaluation.issues)
print("local OR-Tools wheel: CP-SAT solve and independent evaluator passed")
"""


def _read_manifest(path: Path = MANIFEST_PATH) -> dict[str, Any]:
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise ValueError(f"OR-Tools ビルド manifest を読み込めません: {path}") from error
    _validate_manifest(manifest)
    return manifest


def _validate_manifest(manifest: object) -> None:
    if not isinstance(manifest, dict) or manifest.get("schema_version") != 1:
        raise ValueError("OR-Tools ビルド manifest の schema_version が不正です。")
    if manifest.get("ortools_version") != "9.15.6755":
        raise ValueError("固定 OR-Tools 版が 9.15.6755 と一致しません。")

    source = manifest.get("source")
    if not isinstance(source, dict) or source.get("commit") != EXPECTED_SOURCE:
        raise ValueError("OR-Tools の上流コミットが manifest の固定値と一致しません。")
    if source.get("repository") != "https://github.com/google/or-tools.git":
        raise ValueError("OR-Tools のソース URL が不正です。")
    if source.get("submodules") != []:
        raise ValueError("未監査の OR-Tools submodule は許可されていません。")

    target = manifest.get("target")
    if not isinstance(target, dict) or target != {
        "python": "3.13.17",
        "python_abi": "cp313",
        "platform": "win_amd64",
    }:
        raise ValueError("OR-Tools の wheel 対象が固定条件と一致しません。")

    toolchain = manifest.get("toolchain")
    required_toolchain = {
        "runner_image",
        "visual_studio",
        "msvc_toolset",
        "msvc_compiler",
        "windows_sdk",
        "cmake",
        "ninja",
        "uv",
        "msvc_runtime",
    }
    if not isinstance(toolchain, dict) or not required_toolchain <= toolchain.keys():
        raise ValueError("固定 toolchain の情報が不足しています。")
    for key in ("visual_studio", "msvc_compiler"):
        if not isinstance(toolchain[key], str) or not re.fullmatch(
            r"[0-9]+(?:\.[0-9]+){2,3}", toolchain[key]
        ):
            raise ValueError(f"固定 toolchain の版が不正です: {key}")
    if toolchain["msvc_runtime"] != "/MD":
        raise ValueError("MSVC runtime は /MD に固定してください。")

    dependencies = manifest.get("dependencies")
    if not isinstance(dependencies, list) or not dependencies:
        raise ValueError("固定 third-party dependency がありません。")
    names: set[str] = set()
    for dependency in dependencies:
        if not isinstance(dependency, dict):
            raise ValueError("third-party dependency の形式が不正です。")
        name = dependency.get("name")
        if not isinstance(name, str) or name in names:
            raise ValueError("third-party dependency 名が不正または重複しています。")
        names.add(name)
        repository = dependency.get("repository")
        if not isinstance(repository, str) or not repository.startswith("https://"):
            raise ValueError(f"third-party dependency URL は HTTPS が必要です: {name}")
        if not isinstance(dependency.get("version"), str) or not dependency["version"]:
            raise ValueError(f"third-party dependency の版がありません: {name}")
        commit = dependency.get("commit")
        if not isinstance(commit, str) or not COMMIT_PATTERN.fullmatch(commit):
            raise ValueError(f"third-party dependency の完全な commit がありません: {name}")
        directory = dependency.get("fetchcontent_directory")
        if not isinstance(directory, str) or not directory.endswith("-src"):
            raise ValueError(f"FetchContent source directory が不正です: {name}")

    python_build_dependencies = manifest.get("python_build_dependencies")
    if not isinstance(python_build_dependencies, list) or not python_build_dependencies:
        raise ValueError("固定 Python build dependency がありません。")
    python_names: set[str] = set()
    for dependency in python_build_dependencies:
        if not isinstance(dependency, dict):
            raise ValueError("Python build dependency の形式が不正です。")
        name = dependency.get("name")
        if not isinstance(name, str) or name in python_names:
            raise ValueError("Python build dependency 名が不正または重複しています。")
        python_names.add(name)
        version = dependency.get("version")
        if not isinstance(version, str) or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)*", version):
            raise ValueError(f"固定 Python build dependency の版が不正です: {name}")
        module = dependency.get("module")
        if not isinstance(module, str) or not re.fullmatch(
            r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*", module
        ):
            raise ValueError(f"Python build dependency の import 名が不正です: {name}")
        url = dependency.get("url")
        if not isinstance(url, str) or not url.startswith("https://"):
            raise ValueError(f"Python build dependency URL は HTTPS が必要です: {name}")
        digest = dependency.get("sha256")
        if not isinstance(digest, str) or not SHA256_PATTERN.fullmatch(digest):
            raise ValueError(f"Python build dependency の SHA-256 が不正です: {name}")

    network_inputs = manifest.get("network_inputs")
    if not isinstance(network_inputs, list) or not network_inputs:
        raise ValueError("SHA-256 を固定したネットワーク入力がありません。")
    for item in network_inputs:
        if not isinstance(item, dict):
            raise ValueError("ネットワーク入力の形式が不正です。")
        digest = item.get("sha256")
        if not isinstance(digest, str) or not SHA256_PATTERN.fullmatch(digest):
            raise ValueError(f"ネットワーク入力の SHA-256 が不正です: {item.get('name')}")
        url = item.get("url")
        if not isinstance(url, str) or not url.startswith("https://"):
            raise ValueError(f"ネットワーク入力 URL は HTTPS が必要です: {item.get('name')}")

    options = manifest.get("cmake_options")
    if not isinstance(options, dict) or options.get("USE_COINOR") != "OFF":
        raise ValueError("USE_COINOR=OFF は必須です。")
    if (
        options.get("BUILD_TESTING") != "OFF"
        or options.get("BUILD_VENV") != "OFF"
        or options.get("GENERATE_PYTHON_STUB") != "OFF"
    ):
        raise ValueError("wheel 生成では CMake test・venv・Python stub を無効にしてください。")
    for option in (
        "BUILD_MATH_OPT",
        "USE_GLOP",
        "USE_GLPK",
        "USE_GUROBI",
        "USE_HIGHS",
        "USE_PDLP",
        "USE_SCIP",
    ):
        if options.get(option) != "OFF":
            raise ValueError(f"{option}=OFF は CP-SAT 専用ビルドの必須条件です。")

    patches = manifest.get("patches")
    if not isinstance(patches, list) or not patches:
        raise ValueError("固定 dependency patch がありません。")
    for patch in patches:
        if not isinstance(patch, dict) or not isinstance(patch.get("path"), str):
            raise ValueError("dependency patch のパスが不正です。")
        replacements = patch.get("replacements")
        if not isinstance(replacements, list) or not replacements:
            raise ValueError(f"dependency patch が空です: {patch.get('path')}")
        for replacement in replacements:
            if (
                not isinstance(replacement, dict)
                or not isinstance(replacement.get("old"), str)
                or not isinstance(replacement.get("new"), str)
            ):
                raise ValueError(f"dependency patch の置換規則が不正です: {patch['path']}")


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while chunk := source.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _run(
    command: list[str] | str, *, cwd: Path | None = None, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            command,
            cwd=cwd,
            env=env,
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except subprocess.CalledProcessError as error:
        details = f"{error.stdout or ''}\n{error.stderr or ''}".strip()
        command_name = command[0] if isinstance(command, list) else command
        raise RuntimeError(
            f"コマンドが失敗しました ({error.returncode}): {command_name}\n{details}"
        ) from error


def _run_streaming(command: list[str], *, cwd: Path, env: dict[str, str]) -> None:
    subprocess.run(command, cwd=cwd, env=env, check=True)


def _version(command: list[str], pattern: str, expected: str, env: dict[str, str]) -> str:
    result = _run(command, env=env)
    output = f"{result.stdout}\n{result.stderr}"
    match = re.search(pattern, output)
    actual = match.group(1) if match else output.strip()
    if actual != expected:
        raise RuntimeError(f"tool version が一致しません: expected={expected}, actual={actual}")
    return actual


def _find_vswhere() -> Path:
    candidate = (
        Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"))
        / "Microsoft Visual Studio"
        / "Installer"
        / "vswhere.exe"
    )
    if not candidate.is_file():
        raise RuntimeError(f"vswhere.exe がありません: {candidate}")
    return candidate


def _visual_studio(manifest: dict[str, Any]) -> tuple[Path, str]:
    expected = manifest["toolchain"]["visual_studio"]
    version_parts = expected.split(".")
    version_range = (
        f"[{version_parts[0]}.{version_parts[1]},{version_parts[0]}.{int(version_parts[1]) + 1})"
    )
    vswhere = _find_vswhere()
    version = _run(
        [
            str(vswhere),
            "-latest",
            "-products",
            "*",
            "-version",
            version_range,
            "-property",
            "installationVersion",
        ]
    ).stdout.strip()
    if version != expected:
        raise RuntimeError(f"Visual Studio {expected} が必要です。検出値: {version or 'なし'}")
    install = Path(
        _run(
            [
                str(vswhere),
                "-latest",
                "-products",
                "*",
                "-version",
                version_range,
                "-property",
                "installationPath",
            ]
        ).stdout.strip()
    )
    toolset = manifest["toolchain"]["msvc_toolset"]
    toolset_directory = install / "VC" / "Tools" / "MSVC" / toolset
    if not toolset_directory.is_dir():
        raise RuntimeError(f"固定 MSVC toolset がありません: {toolset_directory}")
    sdk = manifest["toolchain"]["windows_sdk"]
    sdk_root = Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"))
    sdk_include = sdk_root / "Windows Kits" / "10" / "Include" / sdk
    if not sdk_include.is_dir():
        raise RuntimeError(f"固定 Windows SDK がありません: {sdk_include}")
    return install, version


def _load_msvc_environment(install: Path, manifest: dict[str, Any]) -> tuple[dict[str, str], str]:
    toolchain = manifest["toolchain"]
    dev_command = install / "Common7" / "Tools" / "VsDevCmd.bat"
    if not dev_command.is_file():
        raise RuntimeError(f"Visual Studio 開発環境起動スクリプトがありません: {dev_command}")
    toolset_family = ".".join(toolchain["msvc_toolset"].split(".")[:2])
    command = (
        f'call "{dev_command}" -arch=x64 -host_arch=x64 '
        f"-vcvars_ver={toolset_family} -winsdk={toolchain['windows_sdk']} >nul && set"
    )
    command_line = f'"{os.environ.get("COMSPEC", "cmd.exe")}" /d /s /c "{command}"'
    result = _run(command_line, env=os.environ.copy())
    environment = os.environ.copy()
    for line in result.stdout.splitlines():
        key, separator, value = line.partition("=")
        if separator and key and not key.startswith("="):
            environment[key] = value
    if environment.get("VSCMD_ARG_TGT_ARCH", "").casefold() != "x64":
        raise RuntimeError("Visual Studio の target architecture が x64 ではありません。")
    compiler = shutil.which("cl.exe", path=environment.get("PATH"))
    if compiler is None:
        raise RuntimeError("固定 Visual Studio toolset の cl.exe を起動できません。")
    compiler_output = _run([compiler, "/Bv", "/?"], env=environment)
    details = f"{compiler_output.stdout}\n{compiler_output.stderr}"
    match = re.search(r"Version ([0-9.]+) for x64", details)
    if not match or match.group(1) != toolchain["msvc_compiler"]:
        actual = match.group(1) if match else "検出できません"
        raise RuntimeError(
            f"MSVC compiler {toolchain['msvc_compiler']} が必要です。検出値: {actual}"
        )
    return environment, details.strip()


def _check_environment(
    manifest: dict[str, Any],
) -> tuple[dict[str, str], dict[str, str]]:
    target = manifest["target"]
    if (
        sys.platform != "win32"
        or platform.machine().casefold() not in {"amd64", "x86_64"}
        or struct.calcsize("P") != 8
    ):
        raise RuntimeError("Windows x64 環境でのみ OR-Tools wheel をビルドできます。")
    python_version = platform.python_version()
    if python_version != target["python"]:
        raise RuntimeError(f"CPython {target['python']} が必要です。検出値: {python_version}")
    if platform.python_implementation() != "CPython":
        raise RuntimeError("wheel ビルドには CPython が必要です。")

    install, visual_studio_version = _visual_studio(manifest)
    environment, compiler_details = _load_msvc_environment(install, manifest)
    cmake = _version(
        ["cmake", "--version"],
        r"cmake version ([0-9.]+)",
        manifest["toolchain"]["cmake"],
        environment,
    )
    ninja = _version(
        ["ninja", "--version"], r"([0-9.]+)", manifest["toolchain"]["ninja"], environment
    )
    uv = _version(["uv", "--version"], r"uv ([0-9.]+)", manifest["toolchain"]["uv"], environment)
    ninja_path = shutil.which("ninja", path=environment.get("PATH"))
    if ninja_path is None:
        raise RuntimeError("Ninja executable がありません。")
    compiler_version = re.search(r"Version ([0-9.]+) for x64", compiler_details)
    if compiler_version is None:
        raise RuntimeError("MSVC compiler の版を検出できません。")
    versions = {
        "python": python_version,
        "visual_studio": visual_studio_version,
        "msvc_toolset": manifest["toolchain"]["msvc_toolset"],
        "msvc_compiler": compiler_version.group(1),
        "windows_sdk": manifest["toolchain"]["windows_sdk"],
        "cmake": cmake,
        "ninja": ninja,
        "uv": uv,
        "msvc_runtime": manifest["toolchain"]["msvc_runtime"],
    }
    environment["MRM_NINJA_PATH"] = ninja_path
    return environment, versions


def _apply_patches(source: Path, manifest: dict[str, Any]) -> list[dict[str, str]]:
    applied: list[dict[str, str]] = []
    for patch in manifest["patches"]:
        relative = PurePosixPath(patch["path"])
        if relative.is_absolute() or any(part in {"", ".", ".."} for part in relative.parts):
            raise ValueError(f"OR-Tools patch path が不正です: {patch['path']}")
        path = source.joinpath(*relative.parts)
        try:
            original = path.read_bytes().decode("utf-8").replace("\r\n", "\n")
        except (OSError, UnicodeError) as error:
            raise RuntimeError(f"OR-Tools patch 対象がありません: {path}") from error
        content = original
        for replacement in patch["replacements"]:
            old = replacement["old"]
            if content.count(old) != 1:
                raise RuntimeError(f"固定 OR-Tools patch の前提が一致しません: {patch['path']}")
            content = content.replace(old, replacement["new"], 1)
        path.write_text(content, encoding="utf-8", newline="\n")
        applied.append(
            {
                "path": patch["path"],
                "upstream_sha256": hashlib.sha256(original.encode("utf-8")).hexdigest(),
                "patched_sha256": _sha256_file(path),
            }
        )
    return applied


def _clone_source(source: Path, manifest: dict[str, Any]) -> None:
    source_config = manifest["source"]
    _run(
        [
            "git",
            "clone",
            "--filter=blob:none",
            "--no-checkout",
            source_config["repository"],
            str(source),
        ]
    )
    _run(["git", "config", "core.autocrlf", "false"], cwd=source)
    _run(["git", "fetch", "--depth", "1", "origin", source_config["commit"]], cwd=source)
    _run(["git", "checkout", "--detach", source_config["commit"]], cwd=source)
    commit = _run(["git", "rev-parse", "HEAD"], cwd=source).stdout.strip()
    if commit != source_config["commit"]:
        raise RuntimeError(f"OR-Tools source commit が一致しません: {commit}")
    if (source / ".gitmodules").exists():
        raise RuntimeError("manifest にない OR-Tools submodule を検出しました。")
    tree = _run(["git", "ls-tree", "-r", "HEAD"], cwd=source).stdout
    if re.search(r"(?m)^160000 commit ", tree):
        raise RuntimeError("manifest にない OR-Tools gitlink を検出しました。")


def _install_python_build_dependencies(
    workspace: Path,
    interpreter: Path,
    environment: dict[str, str],
    manifest: dict[str, Any],
) -> list[dict[str, str]]:
    wheelhouse = workspace / "python-build-wheels"
    wheelhouse.mkdir()
    installed: list[dict[str, str]] = []
    for dependency in manifest["python_build_dependencies"]:
        filename = PurePosixPath(urlsplit(dependency["url"]).path).name
        if not filename.endswith(".whl"):
            raise ValueError(f"Python build dependency は wheel が必要です: {dependency['name']}")
        wheel = wheelhouse / filename
        with urlopen(dependency["url"], timeout=60) as response, wheel.open("wb") as output:
            shutil.copyfileobj(response, output)
        digest = _sha256_file(wheel)
        if digest != dependency["sha256"]:
            raise RuntimeError(
                f"Python build dependency の SHA-256 が一致しません: {dependency['name']}"
            )
        _run(
            [
                "uv",
                "pip",
                "install",
                "--python",
                str(interpreter),
                "--no-deps",
                str(wheel),
            ],
            env=environment,
        )
        installed_version = _run(
            [
                str(interpreter),
                "-c",
                "import importlib.metadata as metadata, sys; print(metadata.version(sys.argv[1]))",
                dependency["name"],
            ],
            env=environment,
        ).stdout.strip()
        if installed_version != dependency["version"]:
            raise RuntimeError(f"Python build dependency の版が一致しません: {dependency['name']}")
        _run(
            [str(interpreter), "-c", f"import {dependency['module']}"],
            env=environment,
        )
        installed.append(
            {**dependency, "filename": filename, "installed_version": installed_version}
        )
    return installed


def _prepare_build_environment(
    workspace: Path, environment: dict[str, str], manifest: dict[str, Any]
) -> tuple[Path, Path, list[dict[str, str]]]:
    virtual_environment = workspace / "verification-venv"
    environment["UV_PROJECT_ENVIRONMENT"] = str(virtual_environment)
    _run(
        [
            "uv",
            "sync",
            "--locked",
            "--no-install-project",
            "--no-install-package",
            "ortools",
            "--no-dev",
            "--python",
            sys.executable,
        ],
        cwd=ROOT,
        env=environment,
    )
    interpreter = virtual_environment / "Scripts" / "python.exe"
    if not interpreter.is_file():
        raise RuntimeError("隔離した wheel 検証用 Python が作成されませんでした。")
    environment["PATH"] = os.pathsep.join(
        (str(virtual_environment / "Scripts"), environment.get("PATH", ""))
    ).rstrip(os.pathsep)
    installed = _run(
        [
            str(interpreter),
            "-c",
            "import importlib.util; print(importlib.util.find_spec('ortools') is not None)",
        ],
        env=environment,
    )
    if installed.stdout.strip() != "False":
        raise RuntimeError("隔離環境に公開 OR-Tools wheel が混入しています。")
    python_build_dependencies = _install_python_build_dependencies(
        workspace, interpreter, environment, manifest
    )
    return virtual_environment, interpreter, python_build_dependencies


def _cmake_arguments(
    source: Path,
    build: Path,
    interpreter: Path,
    manifest: dict[str, Any],
    environment: dict[str, str],
) -> list[str]:
    arguments = [
        "cmake",
        "-S",
        str(source),
        "-B",
        str(build),
        "-G",
        "Ninja",
        f"-DCMAKE_MAKE_PROGRAM={environment['MRM_NINJA_PATH']}",
        f"-DPython3_EXECUTABLE={interpreter}",
        f"-DPython_EXECUTABLE={interpreter}",
        "-DCMAKE_BUILD_TYPE=Release",
        "-DCMAKE_MSVC_RUNTIME_LIBRARY:STRING=MultiThreadedDLL",
    ]
    arguments.extend(f"-D{name}={value}" for name, value in manifest["cmake_options"].items())
    return arguments


def _set_ortools_version_environment(environment: dict[str, str], manifest: dict[str, Any]) -> None:
    environment["OR_TOOLS_PATCH"] = manifest["ortools_version"].split(".")[2]


def _verify_dependency_commits(build: Path, manifest: dict[str, Any]) -> dict[str, str]:
    commits: dict[str, str] = {}
    for dependency in manifest["dependencies"]:
        path = build / "_deps" / dependency["fetchcontent_directory"]
        if not path.is_dir():
            raise RuntimeError(
                f"固定 dependency が FetchContent により取得されていません: {dependency['name']}"
            )
        commit = _run(["git", "rev-parse", "HEAD"], cwd=path).stdout.strip()
        if commit != dependency["commit"]:
            raise RuntimeError(
                f"{dependency['name']} の commit が一致しません: expected="
                f"{dependency['commit']}, actual={commit}"
            )
        commits[dependency["name"]] = commit
    return commits


def _pe_machine(payload: bytes, path: str) -> int:
    if len(payload) < 64 or payload[:2] != b"MZ":
        raise RuntimeError(f"PE header がありません: {path}")
    pe_offset = struct.unpack_from("<I", payload, 60)[0]
    if len(payload) < pe_offset + 6 or payload[pe_offset : pe_offset + 4] != b"PE\0\0":
        raise RuntimeError(f"PE header が不正です: {path}")
    return struct.unpack_from("<H", payload, pe_offset + 4)[0]


def _native_inventory(
    wheel: Path, dumpbin: str, environment: dict[str, str]
) -> list[dict[str, object]]:
    inventory: list[dict[str, object]] = []
    with zipfile.ZipFile(wheel) as archive:
        for name in sorted(
            member for member in archive.namelist() if member.casefold().endswith((".dll", ".pyd"))
        ):
            payload = archive.read(name)
            if _pe_machine(payload, name) != 0x8664:
                raise RuntimeError(f"x64 以外の native binary を検出しました: {name}")
            binary_path = Path(wheel.parent) / "_native-inspection" / PurePosixPath(name)
            binary_path.parent.mkdir(parents=True, exist_ok=True)
            binary_path.write_bytes(payload)
            dependencies = _run([dumpbin, "/DEPENDENTS", str(binary_path)], env=environment)
            exports = _run([dumpbin, "/EXPORTS", str(binary_path)], env=environment)
            dependency_names = sorted(
                set(
                    re.findall(
                        r"(?im)^\s+([A-Za-z0-9_.+-]+\.dll)\s*$",
                        dependencies.stdout,
                    )
                )
            )
            symbols = sorted(
                {
                    marker.decode("ascii")
                    for marker in COIN_BINARY_MARKERS
                    if marker.lower() in payload.lower()
                    or marker.decode("ascii").lower().encode("utf-16le") in payload.lower()
                }
            )
            suspicious_dependencies = [
                item for item in dependency_names if COIN_DEPENDENCY_PATTERN.search(item)
            ]
            export_text = f"{exports.stdout}\n{exports.stderr}"
            suspicious_exports = sorted(
                {
                    marker.decode("ascii")
                    for marker in COIN_BINARY_MARKERS
                    if marker.lower() in export_text.lower().encode("utf-8")
                }
            )
            if symbols or suspicious_dependencies or suspicious_exports:
                raise RuntimeError(
                    f"Coin-OR / SCIP / HiGHS 等の残存を検出しました: {name}; "
                    f"strings={symbols}, dependencies={suspicious_dependencies}, "
                    f"exports={suspicious_exports}"
                )
            inventory.append(
                {
                    "path": name,
                    "size": len(payload),
                    "sha256": hashlib.sha256(payload).hexdigest(),
                    "pe_machine": "x64",
                    "pe_dependencies": dependency_names,
                    "coin_solver_strings": symbols,
                    "coin_solver_exports": suspicious_exports,
                }
            )
    required = {
        "ortools/.libs/ortools.dll",
        next(
            (
                name
                for name in (
                    "ortools/sat/python/cp_model_helper.cp313-win_amd64.pyd",
                    "ortools/sat/python/cp_model_helper.pyd",
                )
                if any(record["path"] == name for record in inventory)
            ),
            "",
        ),
    }
    paths = {str(record["path"]) for record in inventory}
    if "ortools/.libs/ortools.dll" not in paths or "" in required:
        raise RuntimeError("wheel に必須の ortools.dll / cp_model_helper.pyd がありません。")
    return inventory


def _inspect_wheel(
    wheel: Path, manifest: dict[str, Any], environment: dict[str, str]
) -> tuple[list[dict[str, object]], str]:
    expected_name = "ortools-9.15.6755-cp313-cp313-win_amd64.whl"
    if wheel.name != expected_name:
        raise RuntimeError(f"wheel 名が対象 ABI と一致しません: {wheel.name}")
    with zipfile.ZipFile(wheel) as archive:
        bad_member = archive.testzip()
        if bad_member is not None:
            raise RuntimeError(f"wheel 内のファイルが破損しています: {bad_member}")
        for name in archive.namelist():
            member = PurePosixPath(name)
            if (
                "\\" in name
                or member.is_absolute()
                or any(part in {"", ".", ".."} for part in member.parts)
            ):
                raise RuntimeError(f"wheel 内に不正なパスがあります: {name}")
        metadata_names = [
            name for name in archive.namelist() if name.endswith(".dist-info/METADATA")
        ]
        if len(metadata_names) != 1:
            raise RuntimeError("wheel の METADATA を一意に特定できません。")
        metadata = BytesParser().parsebytes(archive.read(metadata_names[0]))
        if metadata.get("Name", "").casefold() != "ortools":
            raise RuntimeError("wheel の project name が ortools ではありません。")
        if metadata.get("Version") != manifest["ortools_version"]:
            raise RuntimeError("wheel の版が manifest と一致しません。")
        license_value = metadata.get("License-Expression") or metadata.get("License") or ""
        if "apache" not in license_value.casefold():
            raise RuntimeError("wheel の license metadata に Apache 2.0 がありません。")
        license_files = [
            name
            for name in archive.namelist()
            if name.endswith(".dist-info/licenses/LICENSE") or name == "ortools/LICENSE"
        ]
        if not license_files:
            raise RuntimeError("wheel に OR-Tools の Apache 2.0 license 原文がありません。")
    dumpbin = shutil.which("dumpbin.exe", path=environment.get("PATH"))
    if dumpbin is None:
        raise RuntimeError("MSVC dumpbin.exe がありません。")
    return _native_inventory(wheel, dumpbin, environment), license_value


def _verify_installed_wheel(
    wheel: Path,
    wheel_sha256: str,
    interpreter: Path,
    environment: dict[str, str],
) -> None:
    _run(
        [
            "uv",
            "pip",
            "install",
            "--python",
            str(interpreter),
            "--no-deps",
            str(wheel),
        ],
        env=environment,
    )
    verify_environment = environment.copy()
    verify_environment["PYTHONPATH"] = os.pathsep.join(
        (str(ROOT / "src"), str(ROOT), verify_environment.get("PYTHONPATH", ""))
    ).rstrip(os.pathsep)
    _run(
        [str(interpreter), "-c", CP_SAT_CHECK, str(wheel), wheel_sha256],
        cwd=ROOT,
        env=verify_environment,
    )


def build(output_directory: Path, *, jobs: int = 8) -> Path:
    manifest = _read_manifest()
    if jobs < 1:
        raise ValueError("並列ビルド数は 1 以上にしてください。")
    environment, toolchain = _check_environment(manifest)
    output_directory = output_directory.expanduser().resolve()
    if " " in str(output_directory):
        raise ValueError("OR-Tools のソース・ビルドパスに空白を含められません。")
    if output_directory.exists():
        raise ValueError(f"出力先は新規ディレクトリである必要があります: {output_directory}")
    output_directory.parent.mkdir(parents=True, exist_ok=True)
    start_time = datetime.now(UTC)
    manifest_hash = _sha256_file(MANIFEST_PATH)
    _set_ortools_version_environment(environment, manifest)
    with tempfile.TemporaryDirectory(
        prefix=f"ortools-{uuid4().hex[:8]}-", dir=output_directory.parent
    ) as work:
        workspace = Path(work)
        source = workspace / "source"
        build_directory = workspace / "cmake-build"
        _clone_source(source, manifest)
        patch_records = _apply_patches(source, manifest)
        _, interpreter, python_build_dependencies = _prepare_build_environment(
            workspace, environment, manifest
        )
        configure = _cmake_arguments(source, build_directory, interpreter, manifest, environment)
        _run(configure, cwd=source, env=environment)
        cache = (build_directory / "CMakeCache.txt").read_text(encoding="utf-8")
        if not re.search(r"(?m)^CMAKE_MSVC_RUNTIME_LIBRARY:[^=]+=MultiThreadedDLL$", cache):
            raise RuntimeError("CMake が /MD runtime を採用していません。")
        for option, value in manifest["cmake_options"].items():
            if f"{option}:BOOL={value}" not in cache:
                raise RuntimeError(f"CMake option が反映されていません: {option}={value}")
        dependency_commits = _verify_dependency_commits(build_directory, manifest)
        _run_streaming(
            [
                "cmake",
                "--build",
                str(build_directory),
                "--config",
                "Release",
                "--target",
                "python_package",
                "--parallel",
                str(jobs),
            ],
            cwd=source,
            env=environment,
        )
        wheel_directory = build_directory / "python" / "dist"
        wheels = sorted(wheel_directory.glob("ortools-*.whl")) if wheel_directory.is_dir() else []
        if len(wheels) != 1:
            raise RuntimeError(f"生成された OR-Tools wheel が一つではありません: {wheels}")
        wheel = wheels[0]
        native_files, license_value = _inspect_wheel(wheel, manifest, environment)
        wheel_sha256 = _sha256_file(wheel)
        _verify_installed_wheel(wheel, wheel_sha256, interpreter, environment)
        swig_executable = build_directory / "dependencies" / "SWIG" / "source" / "swig.exe"
        if not swig_executable.is_file():
            raise RuntimeError("固定 SWIG archive から展開された実行ファイルがありません。")
        swig_version = _run([str(swig_executable), "-version"], env=environment)
        if "SWIG Version 4.3.0" not in f"{swig_version.stdout}\n{swig_version.stderr}":
            raise RuntimeError("固定 SWIG 4.3.0 以外の実行ファイルが使われました。")
        stage = workspace / "result"
        stage.mkdir()
        generated_wheel = stage / wheel.name
        shutil.copyfile(wheel, generated_wheel)
        if _sha256_file(generated_wheel) != wheel_sha256:
            raise RuntimeError("出力先へ複写した wheel の SHA-256 が一致しません。")
        build_record = {
            "schema_version": 1,
            "status": "verified_local_build_not_distribution_approval",
            "generated_at_utc": datetime.now(UTC).isoformat(),
            "build_started_at_utc": start_time.isoformat(),
            "ortools_version": manifest["ortools_version"],
            "source": manifest["source"],
            "source_manifest_sha256": manifest_hash,
            "third_party_dependencies": dependency_commits,
            "python_build_dependencies": python_build_dependencies,
            "network_inputs": manifest["network_inputs"],
            "patches": patch_records,
            "toolchain": toolchain,
            "cmake_options": manifest["cmake_options"],
            "wheel": {
                "filename": generated_wheel.name,
                "sha256": wheel_sha256,
                "license": license_value,
                "native_binaries": native_files,
            },
            "notice": (
                "共通依存の監査・Sandbox 検証は未完了です。"
                "この検証成果物を第三者配布や release に使用しないでください。"
            ),
        }
        record_path = stage / "ortools-build-manifest.json"
        record_path.write_text(
            json.dumps(build_record, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        stage.replace(output_directory)
    return output_directory / wheel.name


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=ROOT / "dist" / "ortools-wheel",
        help="生成 wheel と検証記録を置く空の出力先",
    )
    parser.add_argument("--jobs", type=int, default=8, help="CMake 並列ビルド数")
    args = parser.parse_args()
    try:
        wheel = build(args.output_dir, jobs=args.jobs)
    except (
        OSError,
        ValueError,
        RuntimeError,
        subprocess.CalledProcessError,
        zipfile.BadZipFile,
    ) as error:
        print(f"OR-Tools 自前 wheel の生成に失敗しました: {error}", file=sys.stderr)
        return 1
    print(f"固定ソースから生成・検証した wheel: {wheel}")
    print("これは監査・Sandbox 検証前の一時成果物であり、配布には使用できません。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
