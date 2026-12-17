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
from pathlib import Path
from types import SimpleNamespace

import pytest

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


def test_current_schema_is_included_in_source_and_bundle_allowlists() -> None:
    snapshot = builder.snapshot_source_files()
    bundle_files = builder.read_allowlist(builder.BUNDLE_ALLOWLIST)
    assert "src/building_manager_mini/assets/building-manager-mini.ico" in snapshot
    assert "src/building_manager_mini/assets/shift.png" in snapshot
    assert "packaging/windows_launcher.cs" in snapshot
    assert "_internal/building_manager_mini/assets/building-manager-mini.ico" in bundle_files
    assert "_internal/building_manager_mini/assets/shift.png" not in bundle_files
    assert "building-manager-mini.exe" in bundle_files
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
    assert "_internal/building_manager_mini/db/schema.sql" in builder.read_allowlist(
        builder.BUNDLE_ALLOWLIST
    )
    assert "_internal/building_manager_mini/db/schema_v1.sql" in builder.read_allowlist(
        builder.BUNDLE_ALLOWLIST
    )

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
    assert "_internal/work_log_mini/db/schema.sql" in builder.read_allowlist(
        builder.BUNDLE_ALLOWLIST
    )
    assert "_internal/work_log_mini/db/schema_v1.sql" in builder.read_allowlist(
        builder.BUNDLE_ALLOWLIST
    )
    assert "_internal/work_log_mini/db/schema_v2.sql" in builder.read_allowlist(
        builder.BUNDLE_ALLOWLIST
    )
    assert "_internal/work_log_mini/db/schema_v3.sql" in builder.read_allowlist(
        builder.BUNDLE_ALLOWLIST
    )
    assert "_internal/work_log_mini/db/schema_v4.sql" in builder.read_allowlist(
        builder.BUNDLE_ALLOWLIST
    )
    assert "_internal/work_log_mini/db/schema_v5.sql" in builder.read_allowlist(
        builder.BUNDLE_ALLOWLIST
    )
    assert "_internal/work_log_mini/db/schema_v6.sql" in builder.read_allowlist(
        builder.BUNDLE_ALLOWLIST
    )
    assert "_internal/work_log_mini/db/schema_v7.sql" in builder.read_allowlist(
        builder.BUNDLE_ALLOWLIST
    )
    assert "_internal/work_log_mini/db/schema_v8.sql" in builder.read_allowlist(
        builder.BUNDLE_ALLOWLIST
    )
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
    assert "_internal/meter_reading_mini/db/schema_v4.sql" in builder.read_allowlist(
        builder.BUNDLE_ALLOWLIST
    )
    assert "_internal/meter_reading_mini/db/schema_v5.sql" in builder.read_allowlist(
        builder.BUNDLE_ALLOWLIST
    )
    assert "_internal/meter_reading_mini/db/schema_v6.sql" in builder.read_allowlist(
        builder.BUNDLE_ALLOWLIST
    )
    assert "_internal/meter_reading_mini/db/schema_v7.sql" in builder.read_allowlist(
        builder.BUNDLE_ALLOWLIST
    )
    assert "_internal/meter_reading_mini/db/schema_v8.sql" in builder.read_allowlist(
        builder.BUNDLE_ALLOWLIST
    )
    assert "_internal/building_manager_mini-0.4.0.dist-info/entry_points.txt" in bundle_files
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
    assert manifest["toolchain"]["msvc_runtime"] == "/MD"


def test_ortools_build_patches_reject_unexpected_source_and_pin_downloads(
    tmp_path: Path,
) -> None:
    manifest = ortools_builder._read_manifest()
    patch_set = {"patches": manifest["patches"]}
    for patch in manifest["patches"]:
        path = tmp_path / patch["path"]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "\n\n".join(rule["old"] for rule in patch["replacements"]),
            encoding="utf-8",
        )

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

    (tmp_path / "cmake/dependencies/CMakeLists.txt").write_text(
        "unexpected upstream source\n", encoding="utf-8"
    )
    with pytest.raises(RuntimeError, match="patch の前提が一致"):
        ortools_builder._apply_patches(tmp_path, patch_set)


def test_ortools_build_manifest_rejects_floating_dependency_references() -> None:
    manifest = json.loads((ROOT / "packaging" / "ortools-build.json").read_text(encoding="utf-8"))
    manifest["dependencies"][0]["repository"] = "http://example.invalid/dependency.git"

    with pytest.raises(ValueError, match="HTTPS"):
        ortools_builder._validate_manifest(manifest)

    manifest = json.loads((ROOT / "packaging" / "ortools-build.json").read_text(encoding="utf-8"))
    manifest["dependencies"][0]["commit"] = "main"

    with pytest.raises(ValueError, match="完全な commit"):
        ortools_builder._validate_manifest(manifest)


def test_distribution_entry_points_exclude_shift() -> None:
    entry_points = (
        "[building_manager_mini.application]\n"
        "meter-reading = meter_reading_mini.app:register_application\n"
        "work-log = work_log_mini.app:register_application\n"
        "shift = shift_mini.app:register_application\n"
    )

    filtered = builder.build_windows.without_shift_application_entry_point(entry_points)

    assert "shift =" not in filtered
    assert "meter-reading = meter_reading_mini.app:register_application" in filtered
    assert "work-log = work_log_mini.app:register_application" in filtered


def test_distribution_excludes_solver_and_transitive_dependencies() -> None:
    expected_modules = {
        "ortools",
        "numpy",
        "pandas",
        "google.protobuf",
        "absl",
        "immutabledict",
        "dateutil",
    }
    assert expected_modules <= builder.build_windows.EXCLUDED_SOLVER_MODULE_ROOTS
    assert {
        "ortools",
        "numpy",
        "numpy.libs",
        "pandas",
        "pandas.libs",
        "protobuf",
        "absl",
        "immutabledict",
        "dateutil",
    } <= builder.build_windows.EXCLUDED_SOLVER_PATH_PARTS

    spec_text = (ROOT / "packaging" / "building_manager_mini.spec").read_text(encoding="utf-8")
    assert all(f'"{name}"' in spec_text for name in expected_modules)
    bundle_files = builder.read_allowlist(builder.BUNDLE_ALLOWLIST)
    assert not any(
        part.casefold() in builder.build_windows.EXCLUDED_SOLVER_PATH_PARTS
        for path in bundle_files
        for part in Path(path).parts
    )


def test_distribution_excludes_optional_xlsx_libraries() -> None:
    excluded = {"openpyxl", "et_xmlfile"}
    assert excluded <= builder.build_windows.EXCLUDED_OPTIONAL_MODULE_ROOTS
    assert excluded <= builder.build_windows.EXCLUDED_OPTIONAL_PATH_PARTS
    spec_text = (ROOT / "packaging" / "building_manager_mini.spec").read_text(encoding="utf-8")
    assert all(f'"{name}"' in spec_text for name in excluded)
    assert excluded <= builder.build_windows.EXCLUDED_MODULE_ROOTS
    assert excluded <= builder.build_windows.EXCLUDED_MODULE_PATH_PARTS
    bundle_files = builder.read_allowlist(builder.BUNDLE_ALLOWLIST)
    assert not any(
        part.casefold() in builder.build_windows.EXCLUDED_OPTIONAL_PATH_PARTS
        for path in bundle_files
        for part in Path(path).parts
    )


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


def _fresh_distribution(working: Path) -> Path:
    distribution = working / f"{builder.APP_NAME}-{'a' * 32}" / builder.APP_NAME
    distribution.mkdir(parents=True)
    return distribution


def _fake_bundle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, dict[str, str], Path]:
    stage = tmp_path / "stage"
    allowlist = tmp_path / "bundle-files.txt"
    allowlist.write_text("building-manager-mini.exe\n_internal/python313.dll\n", encoding="utf-8")
    _file(stage / "app" / "building-manager-mini.exe")
    _file(stage / "app" / "_internal" / "python313.dll")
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
    monkeypatch.setattr(builder.build_windows, "_validate_distribution", lambda path: None)
    monkeypatch.setattr(builder.build_windows, "_validate_executable", lambda path: None)
    monkeypatch.setattr(builder, "_verify_pyz", lambda path: None)
    monkeypatch.setattr(
        builder, "tzdata_files", lambda: {"_internal/tzdata/zoneinfo/Asia/Tokyo": timezone}
    )
    return stage, snapshot, allowlist


def test_bundle_requires_exact_files_and_verified_timezone_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stage, snapshot, allowlist = _fake_bundle(tmp_path, monkeypatch)
    result = builder.verify_bundle(stage, snapshot, allowlist=allowlist)
    assert result["app/_internal/tzdata/zoneinfo/Asia/Tokyo"] == _digest(b"zone")

    unexpected = stage / "app" / "data.db"
    _file(unexpected, b"private")
    with pytest.raises(ValueError, match="許可対象外"):
        builder.verify_bundle(stage, snapshot, allowlist=allowlist)
    unexpected.unlink()
    _file(stage / "app" / "meter-reading-mini.exe", b"old")
    with pytest.raises(ValueError, match="許可対象外"):
        builder.verify_bundle(stage, snapshot, allowlist=allowlist)
    (stage / "app" / "meter-reading-mini.exe").unlink()
    (stage / "app" / "_internal" / "tzdata" / "zoneinfo" / "Asia" / "Tokyo").write_bytes(b"old")
    with pytest.raises(ValueError, match="タイムゾーン資産"):
        builder.verify_bundle(stage, snapshot, allowlist=allowlist)


def test_bundle_rejects_missing_or_changed_legal_notices(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stage, snapshot, allowlist = _fake_bundle(tmp_path, monkeypatch)
    (stage / "licenses" / "original.txt").write_bytes(b"modified")
    with pytest.raises(ValueError, match="ライセンス原文"):
        builder.verify_bundle(stage, snapshot, allowlist=allowlist)
    (stage / "SOURCE_CODE.txt").unlink()
    with pytest.raises(ValueError, match="不足"):
        builder.verify_bundle(stage, snapshot, allowlist=allowlist)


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
    monkeypatch.setattr(builder, "read_sources", lambda: ("pending", "pending", []))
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
    output = tmp_path / "output"
    with pytest.raises(ValueError, match="Sandbox / VM 検証が未完了"):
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
    monkeypatch.setattr(builder, "verify_environment", lambda sources: {})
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
    monkeypatch.setattr(builder, "read_sources", lambda: ("pending", "pending", []))
    monkeypatch.setattr(builder, "read_cargo_sources", lambda sources, directory: [])
    monkeypatch.setattr(builder, "snapshot_source_files", lambda: {})
    monkeypatch.setattr(builder, "verify_sources", lambda sources, directory: None)
    monkeypatch.setattr(builder, "verify_environment", lambda sources: {})
    monkeypatch.setattr(builder, "_inno_version", lambda compiler: "6.7.3")
    monkeypatch.setattr(builder, "_project_version", lambda: "0.1.0")
    monkeypatch.setattr(builder.build_windows, "build", lambda working: old_distribution)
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
    monkeypatch.setattr(builder, "read_sources", lambda: ("pending", "pending", []))
    monkeypatch.setattr(builder, "read_cargo_sources", lambda sources, directory: [])
    monkeypatch.setattr(builder, "snapshot_source_files", lambda: {})
    monkeypatch.setattr(builder, "verify_sources", lambda sources, directory: None)
    monkeypatch.setattr(builder, "verify_environment", lambda sources: {})
    monkeypatch.setattr(builder, "_inno_version", lambda compiler: "6.7.3")
    monkeypatch.setattr(builder, "_project_version", lambda: "0.1.0")
    monkeypatch.setattr(builder.build_windows, "build", _fresh_distribution)
    monkeypatch.setattr(builder, "_assemble_bundle", lambda *args: None)
    monkeypatch.setattr(builder, "verify_bundle", lambda *args: {})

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
    monkeypatch.setattr(builder, "read_sources", lambda: ("pending", "pending", []))
    monkeypatch.setattr(builder, "read_cargo_sources", lambda sources, directory: [])
    monkeypatch.setattr(builder, "snapshot_source_files", lambda: {})
    monkeypatch.setattr(builder, "verify_sources", lambda sources, directory: None)
    monkeypatch.setattr(builder, "verify_environment", lambda sources: {"python": "3.13.12"})
    monkeypatch.setattr(builder, "_inno_version", lambda compiler: "6.7.3")
    monkeypatch.setattr(builder, "_project_version", lambda: "0.1.0")
    monkeypatch.setattr(builder.build_windows, "build", _fresh_distribution)
    monkeypatch.setattr(builder, "_assemble_bundle", lambda *args: None)
    monkeypatch.setattr(builder, "verify_bundle", lambda *args: {"app/file": _digest(b"app")})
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
    sums = (result / "SHA256SUMS.txt").read_text(encoding="ascii")
    for name in names:
        if name != "SHA256SUMS.txt":
            assert f"{builder.sha256_file(result / name)}  {name}\n" in sums
    assert (output / "previous" / "sentinel.txt").read_bytes() == b"keep"
