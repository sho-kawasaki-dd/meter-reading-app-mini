from __future__ import annotations

import ast
import hashlib
import importlib.util
import io
import json
import re
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from scripts.fetch_dependency_sources import Source

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts"
spec = importlib.util.spec_from_file_location(
    "build_distribution", SCRIPTS / "build_distribution.py"
)
assert spec is not None and spec.loader is not None
builder = importlib.util.module_from_spec(spec)
original_path = sys.path[:]
try:
    sys.path.insert(0, str(SCRIPTS))
    spec.loader.exec_module(builder)
finally:
    sys.path[:] = original_path

ortools_spec = importlib.util.spec_from_file_location(
    "build_ortools_wheel", SCRIPTS / "build_ortools_wheel.py"
)
assert ortools_spec is not None and ortools_spec.loader is not None
ortools_builder = importlib.util.module_from_spec(ortools_spec)
ortools_spec.loader.exec_module(ortools_builder)


def _digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _fake_vc_redist_source() -> Source:
    return builder.Source(
        component=builder.VC_REDIST_COMPONENT,
        version="14.52.37025.0",
        filename="vc_redist.x64-14.52.37025.0.exe",
        url="https://aka.ms/vc14/vc_redist.x64.exe",
        sha256=_digest(b"redist"),
        license="Microsoft Visual Studio License Terms",
    )


def _mock_python_runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "BUILD").write_text("20261215\n", encoding="ascii")
    modules = {
        "sys": SimpleNamespace(version_info=(3, 13, 18), base_prefix=str(tmp_path)),
        "platform": SimpleNamespace(python_version=lambda: "3.13.18"),
        "sqlite3": SimpleNamespace(sqlite_version="3.55.0"),
        "ssl": SimpleNamespace(OPENSSL_VERSION="OpenSSL 3.5.10 1 Dec 2026"),
        "pyexpat": SimpleNamespace(EXPAT_VERSION="expat_2.9.0"),
        "zlib": SimpleNamespace(ZLIB_RUNTIME_VERSION="1.4"),
        "decimal": SimpleNamespace(__libmpdec_version__="4.0.0"),
    }
    for name, module in modules.items():
        monkeypatch.setattr(builder, name, module)


def test_python_runtime_verification_records_exact_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mock_python_runtime(tmp_path, monkeypatch)

    assert builder._verify_python_runtime() == {
        "python": "3.13.18",
        "python-build-standalone": "20261215",
        "python_runtime_archive": (
            "cpython-3.13.18+20261215-x86_64-pc-windows-msvc-install_only_stripped.tar.gz"
        ),
        "python_runtime_archive_url": (
            "https://github.com/astral-sh/python-build-standalone/releases/download/20261215/"
            "cpython-3.13.18%2B20261215-x86_64-pc-windows-msvc-install_only_stripped.tar.gz"
        ),
        "python_runtime_archive_sha256": (
            "8eeb270d51cc9cd544cb6c314719f170b251859b61016ec7915494d016ef5932"
        ),
        "sqlite": "3.55.0",
        "openssl": "OpenSSL 3.5.10 1 Dec 2026",
        "expat": "2.9.0",
        "zlib": "1.4",
        "mpdecimal": "4.0.0",
    }


def test_python_runtime_verification_rejects_wrong_python_or_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mock_python_runtime(tmp_path, monkeypatch)
    builder.sys.version_info = (3, 13, 17)
    with pytest.raises(ValueError, match="Python 3.13.18"):
        builder._verify_python_runtime()

    builder.sys.version_info = (3, 13, 18)
    (tmp_path / "BUILD").write_text("20261026\n", encoding="ascii")
    with pytest.raises(ValueError, match="python-build-standalone 20261215"):
        builder._verify_python_runtime()


@pytest.mark.parametrize(
    ("module", "attribute", "value"),
    [
        ("sqlite3", "sqlite_version", "3.54.0"),
        ("ssl", "OPENSSL_VERSION", "OpenSSL 3.5.9 1 Dec 2026"),
        ("pyexpat", "EXPAT_VERSION", "expat_2.8.0"),
        ("zlib", "ZLIB_RUNTIME_VERSION", "1.3.2"),
        ("decimal", "__libmpdec_version__", "3.0.0"),
    ],
)
def test_python_runtime_verification_rejects_wrong_native_dependency(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    module: str,
    attribute: str,
    value: str,
) -> None:
    _mock_python_runtime(tmp_path, monkeypatch)
    monkeypatch.setattr(getattr(builder, module), attribute, value)

    with pytest.raises(ValueError, match="Python 標準ライブラリ依存"):
        builder._verify_python_runtime()


def test_windows_exe_verification_embedded_python_syntax() -> None:
    script = (SCRIPTS / "verify_windows_exe.ps1").read_text(encoding="utf-8")
    snippets = dict(re.findall(r"(?m)^\s*\$(\w+)\s*=\s*@'\n(.*?)\n'@", script, re.DOTALL))
    names = set(re.findall(r"Invoke-ProjectPython\s+@\(\s*'-c',\s*\$(\w+)", script))
    assert names
    for name in sorted(names):
        assert name in snippets
        ast.parse(snippets[name], filename=f"verify_windows_exe.ps1:{name}")


def _file(path: Path, content: bytes = b"content") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


def _source_tree(tmp_path: Path) -> tuple[Path, Path, list[str]]:
    root = tmp_path / "source"
    names = [
        "src/module.py",
        "tests/test_module.py",
        "scripts/build.py",
        "packaging/licenses/license.txt",
        "packaging/dependency-sources/manifest.json",
        "packaging/source-files.txt",
        "README.md",
    ]
    for name in names:
        _file(root / name)
    manifest = root / "packaging" / "source-files.txt"
    manifest.write_text("\n".join(names) + "\n", encoding="utf-8")
    return root, manifest, names


@pytest.mark.parametrize(
    "name",
    ["../secret", "/absolute", "sub\\file", "C:/file", "sub//file", " name", "name "],
)
def test_allowlist_rejects_unsafe_paths(tmp_path: Path, name: str) -> None:
    path = tmp_path / "files.txt"
    path.write_text(f"{name}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="パスが不正"):
        builder.read_allowlist(path)


def test_allowlist_rejects_case_insensitive_duplicates(tmp_path: Path) -> None:
    path = tmp_path / "files.txt"
    path.write_text("dir/File\ndir/file\n", encoding="utf-8")
    with pytest.raises(ValueError, match="重複"):
        builder.read_allowlist(path)


def test_source_snapshot_rejects_unlisted_and_business_files(tmp_path: Path) -> None:
    root, manifest, names = _source_tree(tmp_path)
    snapshot = builder.snapshot_source_files(root, manifest)
    assert set(snapshot) == set(names)
    _file(root / "packaging" / "dependency-sources" / "downloaded.tar.gz")
    assert builder.snapshot_source_files(root, manifest) == snapshot

    _file(root / "src" / "unexpected.json")
    with pytest.raises(ValueError, match="許可リストにないソース"):
        builder.snapshot_source_files(root, manifest)
    (root / "src" / "unexpected.json").unlink()
    _file(root / "src" / "customer.db")
    manifest.write_text("\n".join([*names, "src/customer.db"]) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="業務データ"):
        builder.snapshot_source_files(root, manifest)


@pytest.mark.parametrize(
    "name",
    [
        "src/customer-export.html",
        "src/customer-export.json",
        "src/customer-export.csv",
        "src/app.log",
    ],
)
def test_source_snapshot_rejects_generated_or_business_artifacts(tmp_path: Path, name: str) -> None:
    root, manifest, names = _source_tree(tmp_path)
    _file(root / name)
    manifest.write_text("\n".join([*names, name]) + "\n", encoding="utf-8")

    with pytest.raises(ValueError, match="業務データ|生成 HTML / JSON"):
        builder.snapshot_source_files(root, manifest)


def test_current_schema_is_included_in_source_and_bundle_allowlists() -> None:
    snapshot = builder.snapshot_source_files()
    bundle_files = builder.read_allowlist(builder.BUNDLE_ALLOWLIST, allow_tree_patterns=True)
    assert "src/building_manager_mini/assets/building-manager-mini.ico" in snapshot
    assert "src/building_manager_mini/assets/shift.png" in snapshot
    assert "packaging/windows_launcher.cs" in snapshot
    assert "_internal/building_manager_mini/assets/building-manager-mini.ico" in bundle_files
    assert "_internal/building_manager_mini/assets/shift.png" in bundle_files
    assert "building-manager-mini.exe" in bundle_files
    assert {
        "_internal/api-ms-win-core-fibers-l1-1-1.dll",
        "_internal/api-ms-win-core-sysinfo-l1-2-0.dll",
    } <= set(bundle_files)
    assert "_internal/api-ms-win-core-file-l2-1-0.dll" not in bundle_files
    assert not any("meter-reading-mini.exe" in name for name in bundle_files)
    assert {
        "src/meter_reading_mini/public_api/__init__.py",
        "src/meter_reading_mini/public_api/contracts.py",
        "src/meter_reading_mini/public_api/reader.py",
        "src/meter_reading_mini/public_api/value_reader.py",
    } <= set(snapshot)
    assert "src/building_manager_mini/db/schema.sql" in snapshot
    assert "src/building_manager_mini/db/schema_v1.sql" in snapshot
    assert {
        "src/building_manager_mini/pdf_render/__init__.py",
        "src/building_manager_mini/pdf_render/weasy_renderer.py",
        "src/building_manager_mini/pdf_render/fonts/NotoSansJP[wght].ttf",
        "src/building_manager_mini/pdf_render/fonts/OFL.txt",
        "src/building_manager_mini/pdf_render/fonts/README.md",
    } <= set(snapshot)
    assert "_internal/building_manager_mini/db/schema.sql" in bundle_files
    assert "_internal/building_manager_mini/db/schema_v1.sql" in bundle_files

    assert "src/work_log_mini/db/schema.sql" in snapshot
    assert "src/work_log_mini/db/schema_v1.sql" in snapshot
    assert "src/work_log_mini/db/schema_v2.sql" in snapshot
    assert "src/work_log_mini/db/schema_v3.sql" in snapshot
    assert "src/work_log_mini/db/schema_v4.sql" in snapshot
    assert "src/work_log_mini/db/schema_v5.sql" in snapshot
    assert "src/work_log_mini/db/schema_v6.sql" in snapshot
    assert "src/work_log_mini/db/schema_v7.sql" in snapshot
    assert "src/work_log_mini/db/schema_v8.sql" in snapshot
    assert "src/work_log_mini/pdf_render/diagnostic.py" in snapshot
    assert "packaging/pango-dlls.txt" in snapshot
    assert "packaging/PANGO_SOURCES.md" in snapshot
    assert "packaging/licenses/OFL-1.1.txt" in snapshot
    assert "packaging/licenses/weasyprint-LICENSE.txt" in snapshot
    assert "_internal/work_log_mini/db/schema.sql" in bundle_files
    assert "_internal/work_log_mini/db/schema_v1.sql" in bundle_files
    assert "_internal/work_log_mini/db/schema_v2.sql" in bundle_files
    assert "_internal/work_log_mini/db/schema_v3.sql" in bundle_files
    assert "_internal/work_log_mini/db/schema_v4.sql" in bundle_files
    assert "_internal/work_log_mini/db/schema_v5.sql" in bundle_files
    assert "_internal/work_log_mini/db/schema_v6.sql" in bundle_files
    assert "_internal/work_log_mini/db/schema_v7.sql" in bundle_files
    assert "_internal/work_log_mini/db/schema_v8.sql" in bundle_files
    assert "scripts/diagnose_shift_dll_coexistence.py" in snapshot
    assert {
        "src/shift_mini/db/schema.sql",
        *(f"src/shift_mini/db/schema_v{version}.sql" for version in range(1, 7)),
    } <= set(snapshot)
    assert {
        "_internal/shift_mini/db/schema.sql",
        *(f"_internal/shift_mini/db/schema_v{version}.sql" for version in range(1, 7)),
    } <= set(bundle_files)
    assert {
        "_internal/shift_mini/**",
        "_internal/ortools/**",
        "_internal/numpy/**",
        "_internal/numpy.libs/**",
        "_internal/pandas/**",
        "_internal/pandas.libs/**",
        "_internal/google/_upb/**",
        "_internal/google/protobuf/**",
        "_internal/absl/**",
        "_internal/immutabledict/**",
        "_internal/dateutil/**",
        "_internal/jpholiday/**",
        "_internal/openpyxl/**",
        "_internal/et_xmlfile/**",
    } <= set(bundle_files)
    assert {f"_internal/{name}" for name in builder.build_windows.PANGO_DLL_NAMES} <= set(
        bundle_files
    )
    assert {
        "_internal/weasyprint/css/html5_ua.css",
        "_internal/weasyprint/pdf/sRGB2014.icc",
        "_internal/building_manager_mini/pdf_render/fonts/NotoSansJP[wght].ttf",
    } <= set(bundle_files)
    assert {
        "weasyprint",
        "pydyf",
        "tinyhtml5",
        "tinycss2",
        "cssselect2",
        "fontTools",
        "pyphen",
        "brotli",
        "zopfli",
        "cffi",
        "pycparser",
        "webencodings",
    } <= builder.AUDITED_MODULES
    assert Path("_internal/work_log_mini/db/schema_v1.sql") in builder.build_windows.REQUIRED_FILES
    assert (
        Path("_internal/building_manager_mini/pdf_render/fonts/NotoSansJP[wght].ttf")
        in builder.build_windows.REQUIRED_FILES
    )
    assert Path("_internal/work_log_mini/db/schema_v2.sql") in builder.build_windows.REQUIRED_FILES
    assert Path("_internal/work_log_mini/db/schema_v3.sql") in builder.build_windows.REQUIRED_FILES
    assert Path("_internal/work_log_mini/db/schema_v4.sql") in builder.build_windows.REQUIRED_FILES
    assert Path("_internal/work_log_mini/db/schema_v5.sql") in builder.build_windows.REQUIRED_FILES
    assert Path("_internal/work_log_mini/db/schema_v6.sql") in builder.build_windows.REQUIRED_FILES
    assert Path("_internal/work_log_mini/db/schema_v7.sql") in builder.build_windows.REQUIRED_FILES
    assert Path("_internal/work_log_mini/db/schema_v8.sql") in builder.build_windows.REQUIRED_FILES
    assert "src/meter_reading_mini/db/schema_v4.sql" in snapshot
    assert "src/meter_reading_mini/db/schema_v5.sql" in snapshot
    assert "src/meter_reading_mini/db/schema_v6.sql" in snapshot
    assert "src/meter_reading_mini/db/schema_v7.sql" in snapshot
    assert "src/meter_reading_mini/db/schema_v8.sql" in snapshot
    assert "_internal/meter_reading_mini/db/schema_v4.sql" in bundle_files
    assert "_internal/meter_reading_mini/db/schema_v5.sql" in bundle_files
    assert "_internal/meter_reading_mini/db/schema_v6.sql" in bundle_files
    assert "_internal/meter_reading_mini/db/schema_v7.sql" in bundle_files
    assert "_internal/meter_reading_mini/db/schema_v8.sql" in bundle_files
    assert "_internal/building_manager_mini-0.5.2.dist-info/entry_points.txt" in bundle_files
    assert "packaging/licenses/Pillow-LICENSE.txt" in snapshot
    assert {
        "packaging/licenses/beautifulsoup4-LICENSE.txt",
        "packaging/licenses/soupsieve-LICENSE.md",
    } <= set(snapshot)
    assert {"bs4", "soupsieve"} <= builder.AUDITED_MODULES
    extension_suffix = builder.build_windows.PIL_EXTENSION_SUFFIX
    for extension in ("_avif", "_imaging", "_imagingcms", "_imagingtk", "_webp"):
        assert f"_internal/PIL/{extension}.cp313-win_amd64.pyd" in bundle_files
        assert any(
            path.as_posix().endswith(f"PIL/{extension}{extension_suffix}")
            for path in builder.build_windows.REQUIRED_FILES
        )


def test_ortools_build_manifest_pins_source_dependencies_and_toolchain() -> None:
    manifest = ortools_builder._read_manifest()

    assert manifest["source"]["commit"] == "551ad10d94835c99e5e1e684500d3db398c0e345"
    assert manifest["source"]["submodules"] == []
    assert all(
        re.fullmatch(r"[0-9a-f]{40}", dependency["commit"])
        for dependency in manifest["dependencies"]
    )
    assert all(
        dependency["repository"].startswith("https://") for dependency in manifest["dependencies"]
    )
    assert manifest["cmake_options"]["USE_COINOR"] == "OFF"
    assert manifest["cmake_options"]["USE_GLOP"] == "OFF"
    assert manifest["cmake_options"]["USE_GUROBI"] == "OFF"
    assert manifest["cmake_options"]["BUILD_TESTING"] == "OFF"
    assert manifest["cmake_options"]["BUILD_VENV"] == "OFF"
    assert manifest["cmake_options"]["GENERATE_PYTHON_STUB"] == "OFF"
    assert manifest["cmake_options"]["USE_GUROBI"] == "OFF"
    assert manifest["target"] == {
        "python": "3.13.18",
        "python_abi": "cp313",
        "platform": "win_amd64",
    }
    assert manifest["toolchain"]["visual_studio"] == "18.13.12514.329"
    assert manifest["toolchain"]["msvc_compiler"] == "19.44.35230"
    assert manifest["toolchain"]["msvc_runtime"] == "/MD"
    python_build_dependencies = {
        dependency["name"]: dependency for dependency in manifest["python_build_dependencies"]
    }
    assert set(python_build_dependencies) == {
        "mypy-protobuf",
        "setuptools",
        "packaging",
        "wheel",
        "typing-extensions",
    }
    assert python_build_dependencies["mypy-protobuf"]["version"] == "3.5.0"
    assert python_build_dependencies["mypy-protobuf"]["sha256"] == (
        "0d0548c6b9a6faf14ce1a9ce2831c403a5c1f2a9363e85b1e2c51d5d57aa8393"
    )


def test_ortools_workflow_runs_only_on_manual_dispatch() -> None:
    workflow = (ROOT / ".github/workflows/sh-phase6-ortools-wheel.yml").read_text(encoding="utf-8")
    triggers = workflow.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]

    assert triggers.strip() == "workflow_dispatch:"


def test_ortools_workflow_uses_verified_distribution_python() -> None:
    workflow = (ROOT / ".github/workflows/sh-phase6-ortools-wheel.yml").read_text(encoding="utf-8")

    assert builder.PYTHON_RUNTIME_ARCHIVE_URL in workflow
    assert builder.PYTHON_RUNTIME_ARCHIVE_SHA256 in workflow
    assert workflow.index("Get-FileHash -LiteralPath $archive") < workflow.index("tar -xf $archive")
    assert "actions/setup-python@" not in workflow
    assert "Add-Content -Path $env:GITHUB_PATH -Value $pythonDir" in workflow
    assert "uv pip install --python (Get-Command python).Source --no-deps --no-index" in workflow


def test_ortools_build_manifest_rejects_unpinned_python_build_dependency() -> None:
    manifest = ortools_builder._read_manifest()
    manifest["python_build_dependencies"][0]["version"] = "latest"

    with pytest.raises(ValueError, match="固定 Python build dependency の版が不正"):
        ortools_builder._validate_manifest(manifest)


def test_ortools_build_pins_upstream_version_environment() -> None:
    environment: dict[str, str] = {}

    ortools_builder._set_ortools_version_environment(environment, {"ortools_version": "9.15.6755"})

    assert environment == {"OR_TOOLS_PATCH": "6755"}


def test_ortools_build_dependency_install_verifies_hash_and_import(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wheel_content = b"verified wheel content"
    dependency = {
        "name": "mypy-protobuf",
        "version": "3.5.0",
        "module": "mypy_protobuf",
        "url": "https://example.test/mypy_protobuf-3.5.0-py3-none-any.whl",
        "sha256": _digest(wheel_content),
    }
    monkeypatch.setattr(
        ortools_builder,
        "urlopen",
        lambda _url, timeout: io.BytesIO(wheel_content),
    )
    commands: list[list[str] | str] = []

    def fake_run(command: list[str] | str, **_kwargs: object) -> subprocess.CompletedProcess[str]:
        commands.append(command)
        stdout = "3.5.0\n" if len(commands) == 2 else ""
        return subprocess.CompletedProcess(command, 0, stdout, "")

    monkeypatch.setattr(ortools_builder, "_run", fake_run)
    interpreter = tmp_path / "venv" / "Scripts" / "python.exe"
    records = ortools_builder._install_python_build_dependencies(
        tmp_path,
        interpreter,
        {},
        {"python_build_dependencies": [dependency]},
    )

    assert len(commands) == 3
    assert isinstance(commands[0], list)
    assert commands[0][:3] == ["uv", "pip", "install"]
    assert commands[0][-2] == "--no-deps"
    assert records[0]["installed_version"] == "3.5.0"
    assert records[0]["sha256"] == dependency["sha256"]
    assert (
        tmp_path / "python-build-wheels" / "mypy_protobuf-3.5.0-py3-none-any.whl"
    ).read_bytes() == (wheel_content)
    assert commands[2] == [str(interpreter), "-c", "import mypy_protobuf"]


def test_ortools_build_dependency_hash_mismatch_stops_before_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dependency = {
        "name": "mypy-protobuf",
        "version": "3.5.0",
        "module": "mypy_protobuf",
        "url": "https://example.test/mypy_protobuf-3.5.0-py3-none-any.whl",
        "sha256": "0" * 64,
    }
    monkeypatch.setattr(
        ortools_builder,
        "urlopen",
        lambda _url, timeout: io.BytesIO(b"unexpected wheel content"),
    )

    def fail_install(*_args: object, **_kwargs: object) -> None:
        pytest.fail("hash が不一致の wheel をインストールしようとしました")

    monkeypatch.setattr(ortools_builder, "_run", fail_install)
    with pytest.raises(RuntimeError, match="SHA-256 が一致しません"):
        ortools_builder._install_python_build_dependencies(
            tmp_path,
            tmp_path / "venv" / "Scripts" / "python.exe",
            {},
            {"python_build_dependencies": [dependency]},
        )


def test_ortools_build_environment_exposes_virtualenv_scripts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    environment = {"PATH": "original-path"}

    def fake_run(command: list[str] | str, **_kwargs: object) -> subprocess.CompletedProcess[str]:
        if isinstance(command, list) and command[:2] == ["uv", "sync"]:
            scripts = tmp_path / "verification-venv" / "Scripts"
            scripts.mkdir(parents=True)
            (scripts / "python.exe").touch()
        stdout = (
            "False\n"
            if isinstance(command, list) and "importlib.util.find_spec('ortools')" in command[-1]
            else ""
        )
        return subprocess.CompletedProcess(command, 0, stdout, "")

    monkeypatch.setattr(ortools_builder, "_run", fake_run)
    monkeypatch.setattr(ortools_builder, "_install_python_build_dependencies", lambda *_args: [])

    virtual_environment, interpreter, dependencies = ortools_builder._prepare_build_environment(
        tmp_path, environment, {}
    )

    assert interpreter == virtual_environment / "Scripts" / "python.exe"
    assert environment["PATH"].split(ortools_builder.os.pathsep)[0] == str(
        virtual_environment / "Scripts"
    )
    assert dependencies == []


def test_ortools_build_patches_reject_unexpected_source_and_pin_downloads(
    tmp_path: Path,
) -> None:
    manifest = ortools_builder._read_manifest()
    patch_set = {"patches": manifest["patches"]}
    for patch in manifest["patches"]:
        path = tmp_path / patch["path"]
        path.parent.mkdir(parents=True, exist_ok=True)
        source_text = "\n\n".join(rule["old"] for rule in patch["replacements"])
        if patch["path"] == "cmake/cpp.cmake":
            source_text += (
                "\n\n list(APPEND OR_TOOLS_COMPILE_DEFINITIONS "
                '"OR_PROTO_DLL=__declspec(dllimport)")'
            )
        path.write_text(source_text, encoding="utf-8")

    records = ortools_builder._apply_patches(tmp_path, patch_set)

    assert len(records) == len(manifest["patches"])
    patched_cmake = (tmp_path / "cmake/dependencies/CMakeLists.txt").read_text(encoding="utf-8")
    for dependency in manifest["dependencies"]:
        if dependency["name"] != "pybind11_protobuf":
            assert dependency["commit"] in patched_cmake
    swig_input = next(item for item in manifest["network_inputs"] if item["name"] == "swigwin")
    patched_swig = (tmp_path / "cmake/dependencies/SWIG.CMakeLists.txt.in").read_text(
        encoding="utf-8"
    )
    assert f"URL_HASH SHA256={swig_input['sha256']}" in patched_swig
    patched_python = (tmp_path / "cmake/python.cmake").read_text(encoding="utf-8")
    for target in (
        "math_opt_core_pybind11",
        "math_opt_elemental_pybind11",
        "math_opt_io_pybind11",
        "status_py_extension_stub",
    ):
        assert f"$<$<TARGET_EXISTS:{target}>:$<TARGET_FILE:{target}>>" in patched_python
    patched_setup = (tmp_path / "ortools/python/setup.py.in").read_text(encoding="utf-8")
    for target in (
        "math_opt_core_pybind11",
        "math_opt_elemental_pybind11",
        "math_opt_io_pybind11",
        "pdlp_pybind11",
        "status_py_extension_stub",
    ):
        assert f"$<$<TARGET_EXISTS:{target}>:'$<TARGET_FILE_NAME:{target}>',>" in patched_setup
    patched_model_builder = (
        tmp_path / "ortools/linear_solver/wrappers/model_builder_helper.cc"
    ).read_text(encoding="utf-8")
    assert "#if defined(USE_GUROBI)" in patched_model_builder
    assert "GurobiIsCorrectlyInstalled();" in patched_model_builder
    assert "GurobiSolveProto(std::move(request))" in patched_model_builder
    assert "#if defined(USE_GLOP)" in patched_model_builder
    assert (
        "GlopSolveProto(std::move(request), &interrupt_solve_, log_callback_)"
        in patched_model_builder
    )
    patched_cpp = (tmp_path / "cmake/cpp.cmake").read_text(encoding="utf-8")
    assert '"/utf-8" # Compile UTF-8 source files' in patched_cpp
    assert (
        'list(REMOVE_ITEM PROTO_COMPILE_DEFINITIONS "OR_PROTO_DLL=__declspec(dllimport)")'
        in patched_cpp
    )
    assert (
        "set_property(TARGET ${PROTO_NAME}_proto PROPERTY OR_PROTO_LIBRARY_TARGET TRUE)"
        in patched_cpp
    )
    assert (
        "target_compile_definitions(${PROTO_NAME}_proto INTERFACE "
        '"$<$<NOT:$<BOOL:$<TARGET_PROPERTY:OR_PROTO_LIBRARY_TARGET>>>:'
        'OR_PROTO_DLL=__declspec(dllimport)>")' in patched_cpp
    )
    assert (
        'list(APPEND OR_TOOLS_COMPILE_DEFINITIONS "OR_PROTO_DLL=__declspec(dllimport)")'
        in patched_cpp
    )

    (tmp_path / "cmake/dependencies/CMakeLists.txt").write_text(
        "unexpected upstream source\n", encoding="utf-8"
    )
    with pytest.raises(RuntimeError, match="patch の前提が一致"):
        ortools_builder._apply_patches(tmp_path, patch_set)


def test_ortools_build_msvc_version_probe_uses_non_failing_help_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dev_command = tmp_path / "Common7" / "Tools" / "VsDevCmd.bat"
    dev_command.parent.mkdir(parents=True)
    dev_command.write_text("", encoding="utf-8")
    commands: list[list[str] | str] = []

    def fake_run(command: list[str] | str, **_kwargs: object) -> subprocess.CompletedProcess[str]:
        commands.append(command)
        if len(commands) == 1:
            return subprocess.CompletedProcess(
                command, 0, "VSCMD_ARG_TGT_ARCH=x64\nPATH=fake-path\n", ""
            )
        return subprocess.CompletedProcess(command, 0, "Version 19.44.35230 for x64\n", "")

    monkeypatch.setattr(ortools_builder, "_run", fake_run)
    monkeypatch.setattr(ortools_builder.shutil, "which", lambda _name, path=None: "cl.exe")

    environment, details = ortools_builder._load_msvc_environment(
        tmp_path, ortools_builder._read_manifest()
    )

    first_command = commands[0]
    second_command = commands[1]
    assert isinstance(first_command, str)
    assert ' /c "call "' in first_command
    assert isinstance(second_command, list)
    assert second_command == ["cl.exe", "/Bv", "/?"]
    assert environment["VSCMD_ARG_TGT_ARCH"] == "x64"
    assert "Version 19.44.35230 for x64" in details


def test_ortools_build_manifest_rejects_floating_dependency_references() -> None:
    manifest = json.loads((ROOT / "packaging" / "ortools-build.json").read_text(encoding="utf-8"))
    manifest["dependencies"][0]["repository"] = "http://example.invalid/dependency.git"

    with pytest.raises(ValueError, match="HTTPS"):
        ortools_builder._validate_manifest(manifest)

    manifest = json.loads((ROOT / "packaging" / "ortools-build.json").read_text(encoding="utf-8"))
    manifest["dependencies"][0]["commit"] = "main"

    with pytest.raises(ValueError, match="完全な commit"):
        ortools_builder._validate_manifest(manifest)


def test_distribution_requires_shift_solver_dependencies() -> None:
    required = {
        "shift_mini.app",
        "shift_mini.runtime",
        "shift_mini.ui.main_window",
        "shift_mini.public_api",
        "shift_mini.public_api.contracts",
        "shift_mini.public_api.reader",
        "shift_mini.public_api.roster",
        "shift_mini.solver._cp_sat",
        "shift_mini.xlsx_export.writer",
        "meter_reading_mini.public_api",
        "meter_reading_mini.public_api.contracts",
        "meter_reading_mini.public_api.reader",
        "meter_reading_mini.public_api.value_reader",
        "jpholiday",
        "ortools.sat.python.cp_model",
        "numpy",
        "pandas",
        "google.protobuf",
        "absl",
        "immutabledict",
        "openpyxl",
        "et_xmlfile",
    }
    assert required <= builder.build_windows.REQUIRED_RUNTIME_MODULES
    spec_text = (ROOT / "packaging" / "building_manager_mini.spec").read_text(encoding="utf-8")
    assert 'collect_submodules("shift_mini")' in spec_text
    assert 'collect_submodules("meter_reading_mini.public_api")' in spec_text
    assert 'collect_dynamic_libs("ortools")' in spec_text
    assert 'collect_submodules("ortools.sat")' in spec_text
    assert "collect_all(dependency)" in spec_text
    assert '"openpyxl",' in spec_text
    assert "without_shift_application_entry_point" not in spec_text
    development_modules = (
        "pytest",
        "_pytest",
        "pluggy",
        "iniconfig",
        "py",
        "pygments",
        "colorama",
    )
    for development_module in development_modules:
        assert f'"{development_module}"' in spec_text
    assert "excludes=[" in spec_text


def test_shift_audit_modules_are_separate_from_common_audit() -> None:
    assert {
        "shift_mini",
        "ortools",
        "numpy",
        "pandas",
        "google",
        "absl",
        "immutabledict",
        "jpholiday",
        "openpyxl",
        "et_xmlfile",
    } <= builder.SHIFT_AUDITED_MODULES
    assert "shift_mini" not in builder.COMMON_AUDITED_MODULES
    assert "ortools" not in builder.COMMON_AUDITED_MODULES
    assert builder.AUDITED_MODULES == (
        builder.COMMON_AUDITED_MODULES | builder.SHIFT_AUDITED_MODULES
    )


def test_native_binary_inventory_records_size_and_sha256(tmp_path: Path) -> None:
    bundle = tmp_path / "bundle"
    native = bundle / "app" / "numpy.libs"
    native.mkdir(parents=True)
    (native / "numpy.dll").write_bytes(b"native")
    (native / "readme.txt").write_text("not native", encoding="utf-8")

    inventory = builder.inventory_native_binaries(bundle)

    assert inventory == [
        {
            "path": "app/numpy.libs/numpy.dll",
            "size": 6,
            "sha256": hashlib.sha256(b"native").hexdigest(),
        }
    ]


def test_shift_audit_documents_and_dependency_manifest_are_present() -> None:
    notices = (ROOT / "packaging" / "THIRD_PARTY_NOTICES.txt").read_text(encoding="utf-8")
    source_code = (ROOT / "packaging" / "SOURCE_CODE.txt").read_text(encoding="utf-8")
    manifest = json.loads(
        (ROOT / "packaging" / "dependency-sources" / "manifest.json").read_text(encoding="utf-8")
    )

    assert "シフト管理の依存 (SH-Phase 6)" in notices
    assert "USE_COINOR=OFF" in notices
    assert "シフト関連の再ビルド" in source_code
    assert manifest["audit_status"] == "pending"
    assert manifest["sandbox_validation_status"] == "pending"
    assert manifest["shift_audit_status"] == "pending"
    shift_pypi = {item["name"]: item["version"] for item in manifest["pypi"]}
    assert {
        name: version
        for name, version in {
            "absl-py": "2.5.1",
            "et-xmlfile": "2.0.0",
            "immutabledict": "4.3.1",
            "jpholiday": "1.0.3",
            "numpy": "2.5.5",
            "openpyxl": "3.1.5",
            "pandas": "3.1.2",
            "protobuf": "6.33.6",
            "python-dateutil": "4.0.0",
        }.items()
        if name in shift_pypi
    } == {
        "absl-py": "2.5.1",
        "et-xmlfile": "2.0.0",
        "immutabledict": "4.3.1",
        "jpholiday": "1.0.3",
        "numpy": "2.5.5",
        "openpyxl": "3.1.5",
        "pandas": "3.1.2",
        "protobuf": "6.33.6",
        "python-dateutil": "4.0.0",
    }


def _create_ortools_build_artifacts(
    tmp_path: Path,
) -> tuple[Path, Path, Path, dict[str, str]]:
    wheel = tmp_path / "ortools-9.15.6755-cp313-cp313-win_amd64.whl"
    native = {
        "ortools/.libs/ortools.dll": b"local dll",
        "ortools/sat/python/cp_model_helper.cp313-win_amd64.pyd": b"local extension",
    }
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr(
            "ortools-9.15.6755.dist-info/METADATA",
            "Name: ortools\nVersion: 9.15.6755\nLicense: Apache-2.0\n",
        )
        for name, content in native.items():
            archive.writestr(name, content)

    configuration = json.loads((ROOT / "packaging" / "ortools-build.json").read_text())
    installed_root = tmp_path / "installed"
    records = []
    digests = {}
    for name, content in native.items():
        path = installed_root.joinpath(*PurePosixPath(name).parts)
        _file(path, content)
        digest = _digest(content)
        digests[name] = digest
        records.append(
            {
                "path": name,
                "sha256": digest,
                "pe_machine": "x64",
                "pe_dependencies": [],
                "coin_solver_strings": [],
                "coin_solver_exports": [],
            }
        )
    build_manifest = {
        "schema_version": 1,
        "status": "verified_local_build_not_distribution_approval",
        "ortools_version": "9.15.6755",
        "source": {"commit": configuration["source"]["commit"]},
        "source_manifest_sha256": builder.sha256_file(ROOT / "packaging" / "ortools-build.json"),
        "cmake_options": {"USE_COINOR": "OFF"},
        "wheel": {
            "filename": wheel.name,
            "sha256": _digest(wheel.read_bytes()),
            "license": "Apache-2.0",
            "native_binaries": records,
        },
    }
    manifest_path = tmp_path / "ortools-build-manifest.json"
    manifest_path.write_text(json.dumps(build_manifest), encoding="utf-8")
    return wheel, manifest_path, installed_root, digests


def test_distribution_accepts_only_matching_local_ortools_wheel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wheel, manifest, installed_root, digests = _create_ortools_build_artifacts(tmp_path)
    installed_files = tuple(PurePosixPath(name) for name in digests)
    monkeypatch.setattr(
        builder.importlib.metadata,
        "distribution",
        lambda name: SimpleNamespace(
            version="9.15.6755",
            files=installed_files,
            locate_file=lambda relative: installed_root.joinpath(*relative.parts),
        ),
    )

    assert builder.verify_ortools_build(wheel, manifest) == digests

    changed = installed_root / "ortools" / ".libs" / "ortools.dll"
    changed.write_bytes(b"public wheel binary")
    with pytest.raises(ValueError, match="導入済み OR-Tools のネイティブ資産"):
        builder.verify_ortools_build(wheel, manifest)


def test_distribution_rejects_changed_ortools_wheel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wheel, manifest, installed_root, digests = _create_ortools_build_artifacts(tmp_path)
    monkeypatch.setattr(
        builder.importlib.metadata,
        "distribution",
        lambda name: SimpleNamespace(
            version="9.15.6755",
            files=tuple(PurePosixPath(name) for name in digests),
            locate_file=lambda relative: installed_root.joinpath(*relative.parts),
        ),
    )
    with zipfile.ZipFile(wheel, "a") as archive:
        archive.writestr("ortools/unexpected.dll", b"unexpected")

    with pytest.raises(ValueError, match="SHA-256"):
        builder.verify_ortools_build(wheel, manifest)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("pe_dependencies", ["CoinUtils.dll"]),
        ("coin_solver_strings", ["CoinUtils"]),
        ("coin_solver_exports", ["SCIPsolve"]),
    ],
)
def test_distribution_rejects_coin_solver_artifacts_in_ortools_record(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    field: str,
    value: list[str],
) -> None:
    wheel, manifest_path, installed_root, digests = _create_ortools_build_artifacts(tmp_path)
    monkeypatch.setattr(
        builder.importlib.metadata,
        "distribution",
        lambda name: SimpleNamespace(
            version="9.15.6755",
            files=tuple(PurePosixPath(name) for name in digests),
            locate_file=lambda relative: installed_root.joinpath(*relative.parts),
        ),
    )
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["wheel"]["native_binaries"][0][field] = value
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(ValueError, match="ネイティブ資産の記録が不正"):
        builder.verify_ortools_build(wheel, manifest_path)


def test_current_history_plan_is_included_in_source_snapshot() -> None:
    assert (
        "docs/meter_reading/implemented/検針履歴閲覧・CSV出力計画.md"
        in builder.snapshot_source_files()
    )


def test_building_manager_documents_are_in_source_snapshot() -> None:
    snapshot = builder.snapshot_source_files()
    assert "docs/building_manager/implemented/BM-Phase3_業務日誌基本作業計画.md" in snapshot
    assert "docs/building_manager/BM-Phase8_メール送付作業計画.md" in snapshot
    assert "docs/building_manager/業務日誌アプリ要件定義.md" in snapshot
    assert "docs/periodic_work/定期作業記録アプリ要件定義.md" in snapshot
    assert "docs/shift/シフト管理アプリ要件定義.md" in snapshot
    assert "docs/work_log/業務日誌開発計画書.md" in snapshot


def test_shift_phase6_plan_is_included_in_source_snapshot() -> None:
    assert "docs/shift/implemented/SH-Phase6_配布作業計画.md" in builder.snapshot_source_files()


def test_current_sheet_datetime_plan_is_included_in_source_snapshot() -> None:
    assert (
        "docs/meter_reading/implemented/検針シート予定日表示・日付時刻分類計画.md"
        in builder.snapshot_source_files()
    )


def test_current_aggregation_json_plan_is_included_in_source_snapshot() -> None:
    assert (
        "docs/meter_reading/implemented/v0.2.2_使用量集計JSON一括出力計画.md"
        in builder.snapshot_source_files()
    )


def test_current_raw_only_negative_plan_is_included_in_source_snapshot() -> None:
    assert (
        "docs/meter_reading/implemented/v0.2.3_raw_only読値の負数許容計画.md"
        in builder.snapshot_source_files()
    )


def test_implemented_reading_route_plan_is_included_in_source_snapshot() -> None:
    assert (
        "docs/meter_reading/implemented/v0.3.0_検針順路並び順設定計画.md"
        in builder.snapshot_source_files()
    )


def test_project_version_is_read_from_pyproject(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "pyproject.toml").write_text('[project]\nversion = "0.1.1"\n', encoding="utf-8")
    monkeypatch.setattr(builder, "ROOT", tmp_path)
    assert builder._project_version() == "0.1.1"


def test_only_completed_current_distribution_is_accepted(tmp_path: Path) -> None:
    working = tmp_path / "work"
    distribution = working / f"{builder.APP_NAME}-{'a' * 32}" / builder.APP_NAME
    distribution.mkdir(parents=True)
    builder._require_current_distribution(distribution, working)
    marker = distribution.parent / ".build-in-progress"
    marker.touch()
    with pytest.raises(ValueError, match="今回完了した"):
        builder._require_current_distribution(distribution, working)
    marker.unlink()
    with pytest.raises(ValueError, match="今回完了した"):
        builder._require_current_distribution(distribution, tmp_path / "other-work")


def _fresh_distribution(working: Path, **_kwargs: object) -> Path:
    distribution = working / f"{builder.APP_NAME}-{'a' * 32}" / builder.APP_NAME
    distribution.mkdir(parents=True)
    return distribution


def _fake_bundle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, dict[str, str], Path, Source]:
    stage = tmp_path / "stage"
    allowlist = tmp_path / "bundle-files.txt"
    allowlist.write_text(
        "building-manager-mini.exe\n_internal/python313.dll\n_internal/shift_mini/data.bin\n",
        encoding="utf-8",
    )
    _file(stage / "app" / "building-manager-mini.exe")
    vc_redist = _fake_vc_redist_source()
    _file(stage / builder.VC_REDIST_STAGE_PATH, b"redist")
    _file(stage / "app" / "_internal" / "python313.dll")
    _file(stage / "app" / "_internal" / "shift_mini" / "data.bin")
    _file(stage / "building-manager-mini.exe")
    _file(stage / "licenses" / "Qt-third-party-notices.txt")
    _file(stage / "licenses" / "Rust-third-party-notices.txt")
    _file(stage / "app" / "_internal" / "tzdata" / "zoneinfo" / "Asia" / "Tokyo", b"zone")
    timezone = tmp_path / "timezone"
    timezone.write_bytes(b"zone")
    snapshot = {}
    for name in builder.REQUIRED_ROOT_FILES:
        content = name.encode()
        _file(stage / name, content)
        key = name if name == "LICENSE" else f"packaging/{name}"
        snapshot[key] = _digest(content)
    _file(stage / "licenses" / "original.txt", b"license")
    snapshot["packaging/licenses/original.txt"] = _digest(b"license")
    monkeypatch.setattr(
        builder.build_windows, "_validate_distribution", lambda path, **_kwargs: None
    )
    monkeypatch.setattr(builder.build_windows, "_validate_executable", lambda path: None)
    monkeypatch.setattr(builder, "_verify_pyz", lambda path: None)
    monkeypatch.setattr(
        builder, "tzdata_files", lambda: {"_internal/tzdata/zoneinfo/Asia/Tokyo": timezone}
    )
    return stage, snapshot, allowlist, vc_redist


def test_bundle_requires_exact_files_and_verified_timezone_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stage, snapshot, allowlist, vc_redist = _fake_bundle(tmp_path, monkeypatch)
    result = builder.verify_bundle(stage, snapshot, vc_redist=vc_redist, allowlist=allowlist)
    assert result["app/_internal/tzdata/zoneinfo/Asia/Tokyo"] == _digest(b"zone")
    assert result[builder.VC_REDIST_STAGE_PATH] == vc_redist.sha256

    runtime = stage / "app" / "_internal" / "MSVCP140.dll"
    _file(runtime, b"runtime")
    with pytest.raises(ValueError, match="Microsoft runtime が残っています"):
        builder.verify_bundle(stage, snapshot, vc_redist=vc_redist, allowlist=allowlist)
    runtime.unlink()

    redist = stage / builder.VC_REDIST_STAGE_PATH
    redist.write_bytes(b"tampered")
    with pytest.raises(ValueError, match="Redistributable の SHA256"):
        builder.verify_bundle(stage, snapshot, vc_redist=vc_redist, allowlist=allowlist)
    redist.write_bytes(b"redist")

    unexpected = stage / "app" / "data.db"
    _file(unexpected, b"private")
    with pytest.raises(ValueError, match="許可対象外"):
        builder.verify_bundle(stage, snapshot, vc_redist=vc_redist, allowlist=allowlist)
    unexpected.unlink()
    _file(stage / "app" / "meter-reading-mini.exe", b"old")
    with pytest.raises(ValueError, match="許可対象外"):
        builder.verify_bundle(stage, snapshot, vc_redist=vc_redist, allowlist=allowlist)
    (stage / "app" / "meter-reading-mini.exe").unlink()
    (stage / "app" / "_internal" / "tzdata" / "zoneinfo" / "Asia" / "Tokyo").write_bytes(b"old")
    with pytest.raises(ValueError, match="タイムゾーン資産"):
        builder.verify_bundle(stage, snapshot, vc_redist=vc_redist, allowlist=allowlist)


@pytest.mark.parametrize(
    "relative",
    [
        "app/_internal/shift_mini/generated.html",
        "app/_internal/shift_mini/customer.json",
        "app/_internal/shift_mini/app.log",
        "app/_internal/shift_mini/customer.db",
        "app/_internal/shift_mini/personal-data.txt",
    ],
)
def test_bundle_rejects_generated_or_business_artifacts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    relative: str,
) -> None:
    stage, snapshot, allowlist, vc_redist = _fake_bundle(tmp_path, monkeypatch)
    _file(stage / relative, b"private business data")

    with pytest.raises(ValueError, match="許可対象外"):
        builder.verify_bundle(stage, snapshot, vc_redist=vc_redist, allowlist=allowlist)


def test_bundle_rejects_missing_or_changed_legal_notices(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stage, snapshot, allowlist, vc_redist = _fake_bundle(tmp_path, monkeypatch)
    (stage / "licenses" / "original.txt").write_bytes(b"modified")
    with pytest.raises(ValueError, match="ライセンス原文"):
        builder.verify_bundle(stage, snapshot, vc_redist=vc_redist, allowlist=allowlist)
    (stage / "SOURCE_CODE.txt").unlink()
    with pytest.raises(ValueError, match="不足"):
        builder.verify_bundle(stage, snapshot, vc_redist=vc_redist, allowlist=allowlist)


def test_normalize_msvcp_imports_rewrites_all_matching_pe_import_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old_name = b"msvcp140-" + b"a" * 32 + b".dll"
    replacement = b"MSVCP140.dll\0"
    offset = len(b"prefix")
    paths = [tmp_path / f"module-{index}.pyd" for index in range(4)]
    for path in paths:
        path.write_bytes(b"prefix" + old_name + b"\0tail")
    runtime_copies = [
        tmp_path / directory / (old_name.decode("ascii"))
        for directory in ("numpy.libs", "pandas.libs", "zopfli.libs")
    ]
    for path in runtime_copies:
        _file(path, b"runtime")

    class FakePE:
        def __init__(self, path: str, *, fast_load: bool) -> None:
            assert fast_load
            self.path = Path(path)
            self.DIRECTORY_ENTRY_IMPORT = []

        def parse_data_directories(self, *, directories: list[int]) -> None:
            assert directories == [1]
            if old_name in self.path.read_bytes():
                self.DIRECTORY_ENTRY_IMPORT = [
                    SimpleNamespace(dll=old_name, struct=SimpleNamespace(Name=offset))
                ]

        def get_offset_from_rva(self, rva: int) -> int:
            assert rva == offset
            return offset

        def close(self) -> None:
            pass

    monkeypatch.setitem(
        sys.modules,
        "pefile",
        SimpleNamespace(PE=FakePE, DIRECTORY_ENTRY={"IMAGE_DIRECTORY_ENTRY_IMPORT": 1}),
    )

    assert builder.normalize_msvcp_imports(tmp_path) == [path.name for path in paths]
    for path in paths:
        assert (
            path.read_bytes() == b"prefix" + replacement + old_name[len(replacement) :] + b"\0tail"
        )
    assert all(not path.exists() for path in runtime_copies)
    assert all(not path.parent.exists() for path in runtime_copies)


def test_pyz_rejects_unaudited_python_modules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Archive:
        def __init__(self, path: str) -> None:
            pass

        def open_embedded_archive(self, name: str) -> SimpleNamespace:
            return SimpleNamespace(
                toc={"os.path": (), "meter_reading_mini.app": (), "unknown.x": ()}
            )

    monkeypatch.setattr(builder, "CArchiveReader", Archive)
    with pytest.raises(ValueError, match="unknown"):
        builder._verify_pyz(tmp_path / "app.exe")


def test_qt_notices_use_only_license_and_attribution_files(tmp_path: Path) -> None:
    entries = []
    for component in ("Qt-qtbase", "Qt-qtsvg", "Qt-qtcharts"):
        filename = f"{component}.tar.xz"
        with tarfile.open(tmp_path / filename, "w:xz") as archive:
            for name, content in (
                ("qt/qt_attribution.json", b'{"name":"test"}'),
                ("qt/LICENSES/test.txt", b"license"),
                ("qt/private.db", b"secret"),
            ):
                info = tarfile.TarInfo(name)
                info.size = len(content)
                archive.addfile(info, io.BytesIO(content))
        entries.append(
            builder.Source(component, "1", filename, "https://example.test/a", "0" * 64, "GPL")
        )
    output = tmp_path / "notices.txt"
    builder.write_qt_notices(entries, tmp_path, output)
    text = output.read_text(encoding="utf-8")
    assert text.count('{"name":"test"}') == 3
    assert text.count("license\n") == 3
    assert "secret" not in text


def test_cargo_notices_record_metadata_and_only_notices(tmp_path: Path) -> None:
    filename = "example-1.crate"
    with tarfile.open(tmp_path / filename, "w:gz") as archive:
        for name, content in (
            ("example-1/Cargo.toml", b'[package]\nname="example"\nversion="1"\nlicense="MIT"\n'),
            ("example-1/LICENSE-MIT", b"license"),
            ("example-1/AUTHORS", b"author notice"),
            ("example-1/private.db", b"secret"),
        ):
            info = tarfile.TarInfo(name)
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
    entry = builder.Source(
        "cargo:example@1", "1", filename, "https://example.test/a", "0" * 64, "未監査"
    )
    output = tmp_path / "notices.txt"
    builder.write_cargo_notices([entry], tmp_path, output)
    text = output.read_text(encoding="utf-8")
    assert "cargo:example@1" in text
    assert "Cargo.toml のライセンス: MIT" in text
    assert "example-1/LICENSE-MIT" in text
    assert "example-1/AUTHORS" in text
    assert "license\n" in text
    assert "secret" not in text

    wrong_version = builder.Source(
        "cargo:example@2", "2", filename, "https://example.test/a", "0" * 64, "未監査"
    )
    with pytest.raises(ValueError, match="一致しません"):
        builder.write_cargo_notices([wrong_version], tmp_path, output)


def test_cargo_notices_flag_missing_license_file(tmp_path: Path) -> None:
    filename = "example-1.crate"
    content = b'[package]\nname="example"\nversion="1"\nlicense="MIT"\n'
    with tarfile.open(tmp_path / filename, "w:gz") as archive:
        info = tarfile.TarInfo("example-1/Cargo.toml")
        info.size = len(content)
        archive.addfile(info, io.BytesIO(content))
    entry = builder.Source(
        "cargo:example@1", "1", filename, "https://example.test/a", "0" * 64, "未監査"
    )
    output = tmp_path / "notices.txt"
    builder.write_cargo_notices([entry], tmp_path, output)
    assert "アーカイブ内に通知原文がなく" in output.read_text(encoding="utf-8")


def test_cargo_notices_verify_upstream_sources_before_supplementing(tmp_path: Path) -> None:
    commit = "a" * 40
    filename = "example-1.crate"
    with tarfile.open(tmp_path / filename, "w:gz") as archive:
        for name, content in (
            ("example-1/Cargo.toml", b'[package]\nname="example"\nversion="1"\nlicense="MIT"\n'),
            (
                "example-1/.cargo_vcs_info.json",
                json.dumps({"git": {"sha1": commit}, "path_in_vcs": "crates/rt"}).encode(),
            ),
            ("example-1/src/lib.rs", b"fn example() {}"),
        ):
            info = tarfile.TarInfo(name)
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
    upstream_root = f"example-upstream-{commit}"
    upstream_filename = f"{upstream_root}.tar.gz"

    def write_upstream(content: bytes) -> None:
        with tarfile.open(tmp_path / upstream_filename, "w:gz") as archive:
            for name, data in (
                (f"{upstream_root}/crates/rt/src/lib.rs", content),
                (f"{upstream_root}/LICENSE-MIT", b"upstream license"),
            ):
                info = tarfile.TarInfo(name)
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))

    write_upstream(b"fn example() {}")
    crate = builder.Source(
        "cargo:example@1", "1", filename, "https://example.test/a", "0" * 64, "未監査"
    )
    upstream = builder.Source(
        "cargo-vcs:example@1",
        commit,
        upstream_filename,
        "https://example.test/b",
        "0" * 64,
        "MIT",
    )
    output = tmp_path / "notices.txt"
    builder.write_cargo_notices([crate, upstream], tmp_path, output)
    text = output.read_text(encoding="utf-8")
    assert "upstream license" in text
    assert "アーカイブ内に通知原文がなく" not in text

    wrong_commit = builder.Source(
        upstream.component,
        "b" * 40,
        upstream.filename,
        upstream.url,
        upstream.sha256,
        upstream.license,
    )
    with pytest.raises(ValueError, match="上流コミット"):
        builder.write_cargo_notices([crate, wrong_commit], tmp_path, output)

    write_upstream(b"fn altered() {}")
    with pytest.raises(ValueError, match="上流ソースが一致しません"):
        builder.write_cargo_notices([crate, upstream], tmp_path, output)


def test_source_archive_contains_only_allowlisted_inputs_and_checks_hashes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, manifest, _ = _source_tree(tmp_path)
    snapshot = builder.snapshot_source_files(root, manifest)
    source_dir = tmp_path / "dependencies"
    _file(source_dir / "dep.tar.gz", b"dependency")
    source = builder.Source(
        "dependency", "1", "dep.tar.gz", "https://example.test/dep", _digest(b"dependency"), "MIT"
    )
    monkeypatch.setattr(builder, "ROOT", root)
    destination = tmp_path / "sources.zip"
    builder.write_source_archive(destination, snapshot, [source], source_dir)
    assert destination.is_file()
    (source_dir / "dep.tar.gz").write_bytes(b"modified")
    with pytest.raises(ValueError, match="一致しません"):
        builder.write_source_archive(tmp_path / "changed.zip", snapshot, [source], source_dir)


def test_release_is_refused_when_source_audit_is_pending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sources = [_fake_vc_redist_source()]
    monkeypatch.setattr(builder, "read_sources", lambda: ("pending", "pending", sources))
    output = tmp_path / "output"
    with pytest.raises(ValueError, match="監査が未完了"):
        builder.build(output, tmp_path, verification_only=False)
    assert not output.exists()


def test_build_modes_are_mutually_exclusive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(ValueError, match="同時に指定"):
        builder.build(tmp_path / "output", tmp_path, verification_only=True, personal_use=True)
    monkeypatch.setattr(
        sys, "argv", ["build_distribution.py", "--verification-only", "--personal-use"]
    )
    with pytest.raises(SystemExit) as error:
        builder.main()
    assert error.value.code == 2
    assert not (tmp_path / "output").exists()


def test_release_is_refused_when_sandbox_validation_is_pending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(builder, "read_sources", lambda: ("complete", "pending", []))
    monkeypatch.setattr(builder, "read_shift_audit_status", lambda: "complete")
    output = tmp_path / "output"
    with pytest.raises(ValueError, match="Sandbox / VM 検証が未完了"):
        builder.build(output, tmp_path, verification_only=False)
    assert not output.exists()


def test_release_is_refused_when_shift_audit_is_pending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(builder, "read_sources", lambda: ("complete", "complete", []))
    monkeypatch.setattr(builder, "read_shift_audit_status", lambda: "pending")
    output = tmp_path / "output"
    with pytest.raises(ValueError, match="シフト関連依存の監査が未完了"):
        builder.build(output, tmp_path, verification_only=False)
    assert not output.exists()


def test_verification_build_rejects_wrong_inno_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inno = tmp_path / "ISCC.exe"
    _file(inno)
    monkeypatch.setattr(builder, "read_sources", lambda: ("pending", "pending", []))
    monkeypatch.setattr(builder, "read_cargo_sources", lambda sources, directory: [])
    monkeypatch.setattr(builder, "snapshot_source_files", lambda: {})
    monkeypatch.setattr(builder, "verify_sources", lambda sources, directory: None)
    monkeypatch.setattr(builder, "verify_environment", lambda *args, **kwargs: {})
    monkeypatch.setattr(builder, "_inno_version", lambda compiler: "6.7.2")
    with pytest.raises(ValueError, match="Inno Setup 6.7.3"):
        builder.build(tmp_path / "output", tmp_path, verification_only=True, inno_compiler=inno)
    assert not (tmp_path / "output").exists()


def test_personal_build_rejects_business_data_before_building(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, manifest, names = _source_tree(tmp_path)
    _file(root / "src" / "customer.db")
    manifest.write_text("\n".join([*names, "src/customer.db"]) + "\n", encoding="utf-8")
    snapshot_source_files = builder.snapshot_source_files
    monkeypatch.setattr(builder, "read_sources", lambda: ("pending", "pending", []))
    monkeypatch.setattr(
        builder, "snapshot_source_files", lambda: snapshot_source_files(root, manifest)
    )
    output = tmp_path / "output"
    with pytest.raises(ValueError, match="業務データ"):
        builder.build(output, tmp_path, verification_only=False, personal_use=True)
    assert not output.exists()


def test_personal_build_rejects_previous_distribution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inno = tmp_path / "ISCC.exe"
    _file(inno)
    old_distribution = tmp_path / "previous" / builder.APP_NAME
    old_distribution.mkdir(parents=True)
    sources = [_fake_vc_redist_source()]
    monkeypatch.setattr(builder, "read_sources", lambda: ("pending", "pending", sources))
    monkeypatch.setattr(builder, "read_cargo_sources", lambda sources, directory: [])
    monkeypatch.setattr(builder, "snapshot_source_files", lambda: {})
    monkeypatch.setattr(builder, "verify_sources", lambda sources, directory: None)
    monkeypatch.setattr(builder, "verify_environment", lambda *args, **kwargs: {})
    monkeypatch.setattr(builder, "_inno_version", lambda compiler: "6.7.3")
    monkeypatch.setattr(builder, "_project_version", lambda: "0.1.0")
    monkeypatch.setattr(builder.build_windows, "build", lambda working, **_kwargs: old_distribution)
    with pytest.raises(ValueError, match="今回完了した"):
        builder.build(
            tmp_path / "output",
            tmp_path,
            verification_only=False,
            personal_use=True,
            inno_compiler=inno,
        )
    assert old_distribution.is_dir()
    assert not list((tmp_path / "output").iterdir())


def test_failed_build_removes_only_new_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    output = tmp_path / "output"
    _file(output / "previous" / "sentinel.txt", b"keep")
    inno = tmp_path / "ISCC.exe"
    _file(inno)
    sources = [_fake_vc_redist_source()]
    monkeypatch.setattr(builder, "read_sources", lambda: ("pending", "pending", sources))
    monkeypatch.setattr(builder, "read_cargo_sources", lambda sources, directory: [])
    monkeypatch.setattr(builder, "snapshot_source_files", lambda: {})
    monkeypatch.setattr(builder, "verify_sources", lambda sources, directory: None)
    monkeypatch.setattr(builder, "verify_environment", lambda *args, **kwargs: {})
    monkeypatch.setattr(builder, "_inno_version", lambda compiler: "6.7.3")
    monkeypatch.setattr(builder, "_project_version", lambda: "0.1.0")
    monkeypatch.setattr(builder.build_windows, "build", _fresh_distribution)
    monkeypatch.setattr(builder, "normalize_msvcp_imports", lambda directory: [])
    monkeypatch.setattr(builder, "_assemble_bundle", lambda *args: None)
    monkeypatch.setattr(builder, "verify_bundle", lambda *args, **kwargs: {})

    def fail(*args: object, **kwargs: object) -> None:
        raise subprocess.CalledProcessError(1, ["ISCC"])

    monkeypatch.setattr(builder.subprocess, "run", fail)
    with pytest.raises(subprocess.CalledProcessError):
        builder.build(output, tmp_path, verification_only=True, inno_compiler=inno)
    assert list(output.iterdir()) == [output / "previous"]
    assert (output / "previous" / "sentinel.txt").read_bytes() == b"keep"


@pytest.mark.parametrize(
    ("mode", "build_type", "definition"),
    [
        ("verification", "local-verification", "/DVerificationOnly"),
        ("personal-use", "personal-use", "/DPersonalUse"),
    ],
)
def test_successful_non_release_output_has_exact_artifacts_and_hashes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, build_type: str, definition: str
) -> None:
    output = tmp_path / "output"
    _file(output / "previous" / "sentinel.txt", b"keep")
    inno = tmp_path / "ISCC.exe"
    _file(inno)
    sources = [_fake_vc_redist_source()]
    monkeypatch.setattr(builder, "read_sources", lambda: ("pending", "pending", sources))
    monkeypatch.setattr(builder, "read_cargo_sources", lambda sources, directory: [])
    monkeypatch.setattr(builder, "snapshot_source_files", lambda: {})
    monkeypatch.setattr(builder, "verify_sources", lambda sources, directory: None)
    monkeypatch.setattr(
        builder, "verify_environment", lambda *args, **kwargs: {"python": "3.13.18"}
    )
    monkeypatch.setattr(builder, "_inno_version", lambda compiler: "6.7.3")
    monkeypatch.setattr(builder, "_project_version", lambda: "0.1.0")
    monkeypatch.setattr(builder.build_windows, "build", _fresh_distribution)
    monkeypatch.setattr(builder, "normalize_msvcp_imports", lambda directory: [])
    monkeypatch.setattr(builder, "_assemble_bundle", lambda *args: None)
    monkeypatch.setattr(
        builder, "verify_bundle", lambda *args, **kwargs: {"app/file": _digest(b"app")}
    )
    monkeypatch.setattr(
        builder, "write_source_archive", lambda path, *args: path.write_bytes(b"source")
    )

    def compile_installer(command: list[str], **kwargs: object) -> None:
        assert definition in command
        assert ("/DVerificationOnly" in command) != ("/DPersonalUse" in command)
        name = next(
            arg.removeprefix("/DOutputName=") for arg in command if arg.startswith("/DOutputName=")
        )
        directory = next(arg.removeprefix("/O") for arg in command if arg.startswith("/O"))
        _file(Path(directory) / f"{name}.exe", b"installer")

    monkeypatch.setattr(builder.subprocess, "run", compile_installer)
    result = builder.build(
        output,
        tmp_path,
        verification_only=mode == "verification",
        personal_use=mode == "personal-use",
        inno_compiler=inno,
    )
    assert re.fullmatch(rf"building-manager-mini-0\.1\.0-{mode}-[0-9a-f]{{32}}", result.name)
    names = sorted(path.name for path in result.iterdir())
    prefix = f"building-manager-mini-0.1.0-{mode}"
    assert names == sorted(
        [
            "SHA256SUMS.txt",
            f"{prefix}-manifest.json",
            f"{prefix}-setup.exe",
            f"{prefix}-sources.zip",
        ]
    )
    manifest = json.loads((result / f"{prefix}-manifest.json").read_text(encoding="utf-8"))
    assert manifest["source_audit"] == "pending"
    assert manifest["sandbox_validation"] == "pending"
    assert manifest["build_type"] == build_type
    assert isinstance(manifest["native_binary_inventory"], list)
    sums = (result / "SHA256SUMS.txt").read_text(encoding="ascii")
    for name in names:
        if name != "SHA256SUMS.txt":
            assert f"{builder.sha256_file(result / name)}  {name}\n" in sums
    assert (output / "previous" / "sentinel.txt").read_bytes() == b"keep"
