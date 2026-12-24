from __future__ import annotations

import hashlib
import importlib.util
import struct
import subprocess
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest
from PIL import Image

spec = importlib.util.spec_from_file_location(
    "build_windows", Path(__file__).resolve().parents[2] / "scripts" / "build_windows.py"
)
assert spec is not None and spec.loader is not None
build_windows = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build_windows)


@pytest.fixture(autouse=True)
def archive_modules(monkeypatch: pytest.MonkeyPatch) -> set[str]:
    modules = set(
        build_windows.REQUIRED_BACKUP_MODULES
        | build_windows.REQUIRED_RUNTIME_MODULES
        | build_windows.REQUIRED_PDF_MODULES
        | build_windows.REQUIRED_MAIL_MODULES
    )
    archive = SimpleNamespace(open_embedded_archive=lambda _: SimpleNamespace(toc=modules))
    monkeypatch.setattr(build_windows, "CArchiveReader", lambda _: archive)
    return modules


def _populate_distribution(directory: Path) -> None:
    for relative in build_windows.REQUIRED_FILES:
        target = directory / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        if relative == build_windows.APP_ENTRY_POINTS:
            target.write_text(
                f"[building_manager_mini.application]\n"
                f"{build_windows.METER_READING_ENTRY_POINT}\n"
                f"{build_windows.WORK_LOG_ENTRY_POINT}\n"
                f"{build_windows.SHIFT_ENTRY_POINT}\n",
                encoding="utf-8",
            )
        elif relative == build_windows.APP_METADATA:
            target.write_bytes(f"Version: {build_windows.APP_VERSION}\n".encode())
        else:
            target.write_bytes(b"test")
    extension_suffix = build_windows.importlib.machinery.EXTENSION_SUFFIXES[0]
    for relative in (
        Path("ortools") / ".libs" / "ortools.dll",
        Path("ortools") / "sat" / "python" / f"cp_model_helper{extension_suffix}",
    ):
        target = directory / build_windows.INTERNAL / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"test")
    for relative in build_windows.REQUIRED_HASHED_MSVCP_FILES:
        target = directory / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"test")
    header = bytearray(0x86)
    header[:2] = b"MZ"
    struct.pack_into("<I", header, 60, 0x80)
    header[0x80:0x84] = b"PE\0\0"
    struct.pack_into("<H", header, 0x84, 0x8664)
    (directory / f"{build_windows.APP_NAME}.exe").write_bytes(header)
    for relative in build_windows.APP_RESOURCES:
        target = directory / build_windows.INTERNAL / "meter_reading_mini" / relative
        target.write_bytes((build_windows.PACKAGE / relative).read_bytes())
    for relative in build_windows.SHIFT_RESOURCES:
        target = directory / build_windows.INTERNAL / "shift_mini" / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((build_windows.ROOT / "src" / "shift_mini" / relative).read_bytes())
    for relative in build_windows.COMMON_RESOURCES:
        target = directory / build_windows.INTERNAL / "building_manager_mini" / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((build_windows.COMMON_PACKAGE / relative).read_bytes())
    common_schema = build_windows.INTERNAL / "building_manager_mini" / "db" / "schema.sql"
    (directory / common_schema).write_bytes(
        (build_windows.COMMON_PACKAGE / "db" / "schema.sql").read_bytes()
    )
    common_schema_v1 = build_windows.INTERNAL / "building_manager_mini" / "db" / "schema_v1.sql"
    (directory / common_schema_v1).write_bytes(
        (build_windows.COMMON_PACKAGE / "db" / "schema_v1.sql").read_bytes()
    )
    work_log_schema = build_windows.INTERNAL / "work_log_mini" / build_windows.WORK_LOG_SCHEMA
    (directory / work_log_schema).write_bytes(
        (build_windows.ROOT / "src" / "work_log_mini" / build_windows.WORK_LOG_SCHEMA).read_bytes()
    )
    work_log_schema_v1 = build_windows.INTERNAL / "work_log_mini" / build_windows.WORK_LOG_SCHEMA_V1
    (directory / work_log_schema_v1).write_bytes(
        (
            build_windows.ROOT / "src" / "work_log_mini" / build_windows.WORK_LOG_SCHEMA_V1
        ).read_bytes()
    )
    work_log_schema_v2 = build_windows.INTERNAL / "work_log_mini" / "db" / "schema_v2.sql"
    (directory / work_log_schema_v2).write_bytes(
        (build_windows.ROOT / "src" / "work_log_mini" / "db" / "schema_v2.sql").read_bytes()
    )
    work_log_schema_v3 = build_windows.INTERNAL / "work_log_mini" / "db" / "schema_v3.sql"
    (directory / work_log_schema_v3).write_bytes(
        (build_windows.ROOT / "src" / "work_log_mini" / "db" / "schema_v3.sql").read_bytes()
    )
    work_log_schema_v4 = build_windows.INTERNAL / "work_log_mini" / build_windows.WORK_LOG_SCHEMA_V4
    (directory / work_log_schema_v4).write_bytes(
        (build_windows.ROOT / "src" / "work_log_mini" / "db" / "schema_v4.sql").read_bytes()
    )
    work_log_schema_v5 = build_windows.INTERNAL / "work_log_mini" / build_windows.WORK_LOG_SCHEMA_V5
    (directory / work_log_schema_v5).write_bytes(
        (build_windows.ROOT / "src" / "work_log_mini" / "db" / "schema_v5.sql").read_bytes()
    )
    work_log_schema_v6 = build_windows.INTERNAL / "work_log_mini" / build_windows.WORK_LOG_SCHEMA_V6
    (directory / work_log_schema_v6).write_bytes(
        (build_windows.ROOT / "src" / "work_log_mini" / "db" / "schema_v6.sql").read_bytes()
    )
    work_log_schema_v7 = build_windows.INTERNAL / "work_log_mini" / build_windows.WORK_LOG_SCHEMA_V7
    (directory / work_log_schema_v7).write_bytes(
        (build_windows.ROOT / "src" / "work_log_mini" / "db" / "schema_v7.sql").read_bytes()
    )
    work_log_schema_v8 = build_windows.INTERNAL / "work_log_mini" / build_windows.WORK_LOG_SCHEMA_V8
    (directory / work_log_schema_v8).write_bytes(
        (build_windows.ROOT / "src" / "work_log_mini" / "db" / "schema_v8.sql").read_bytes()
    )
    bundled_font = (
        directory / build_windows.INTERNAL / "building_manager_mini" / build_windows.COMMON_PDF_FONT
    )
    bundled_font.write_bytes(
        (
            build_windows.ROOT / "src" / "building_manager_mini" / build_windows.COMMON_PDF_FONT
        ).read_bytes()
    )


def _use_test_pango_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory = tmp_path / "pango"
    directory.mkdir()
    for name in build_windows.PANGO_DLL_NAMES:
        (directory / name).write_bytes(b"test DLL")
    monkeypatch.setattr(build_windows, "_find_pango_dll_directory", lambda: directory)
    return directory


@pytest.mark.parametrize(
    ("missing", "removed", "message"),
    [
        ("building_manager_mini.db.backup_bundle_restore", None, "不足=.*backup_bundle_restore"),
        ("building_manager_mini.core.legacy_restore", None, "不足=.*core.legacy_restore"),
        ("building_manager_mini.db.legacy_restore", None, "不足=.*db.legacy_restore"),
        ("shift_mini.runtime", None, "不足=.*shift_mini.runtime"),
        (None, "meter_reading_mini.db.restore", "廃止済み=.*meter_reading_mini.db.restore"),
    ],
)
def test_distribution_rejects_incorrect_backup_modules(
    tmp_path: Path,
    archive_modules: set[str],
    missing: str | None,
    removed: str | None,
    message: str,
) -> None:
    _populate_distribution(tmp_path)
    if missing is not None:
        archive_modules.remove(missing)
    if removed is not None:
        archive_modules.add(removed)

    with pytest.raises(RuntimeError, match=message):
        build_windows._validate_distribution(tmp_path)


def test_distribution_rejects_missing_runtime_module(
    tmp_path: Path, archive_modules: set[str]
) -> None:
    _populate_distribution(tmp_path)
    archive_modules.remove("typing_extensions")

    with pytest.raises(RuntimeError, match="実行時モジュールが不足.*typing_extensions"):
        build_windows._validate_distribution(tmp_path)


def test_distribution_requires_package_local_hashed_msvcp_runtime(tmp_path: Path) -> None:
    if not build_windows.REQUIRED_HASHED_MSVCP_FILES:
        pytest.skip("実行環境に hash 付き MSVCP runtime がありません。")
    _populate_distribution(tmp_path)
    missing = tmp_path / build_windows.REQUIRED_HASHED_MSVCP_FILES[0]
    missing.unlink()

    with pytest.raises(RuntimeError, match="NumPy 等の実行時ネイティブ資産がありません"):
        build_windows._validate_distribution(tmp_path)


def test_distribution_rejects_incorrect_application_metadata(tmp_path: Path) -> None:
    _populate_distribution(tmp_path)
    metadata = tmp_path / build_windows.APP_METADATA
    metadata.write_bytes(b"Version: 0.0.0\n")
    with pytest.raises(RuntimeError, match="ZIP の作成に必要なアプリ版"):
        build_windows._validate_distribution(tmp_path)

    metadata.write_bytes(f"Version: {build_windows.APP_VERSION}\n".encode())
    metadata.with_name("direct_url.json").write_bytes(b"{}")
    with pytest.raises(RuntimeError, match="実行時メタデータに不要な項目"):
        build_windows._validate_distribution(tmp_path)


@pytest.mark.parametrize(
    ("system", "machine", "pointer_size", "supported"),
    [
        ("win32", "AMD64", 8, True),
        ("win32", "x86_64", 8, True),
        ("win32", "AMD64", 4, False),
        ("win32", "x86", 4, False),
        ("win32", "ARM64", 8, False),
        ("linux", "x86_64", 8, False),
    ],
)
def test_build_requires_windows_x64_python(
    monkeypatch: pytest.MonkeyPatch,
    system: str,
    machine: str,
    pointer_size: int,
    supported: bool,
) -> None:
    with monkeypatch.context() as scoped:
        scoped.setattr(build_windows.sys, "platform", system)
        scoped.setattr(build_windows.platform, "machine", lambda: machine)
        scoped.setattr(build_windows.struct, "calcsize", lambda _format: pointer_size)
        if supported:
            build_windows._require_windows_x64()
        else:
            with pytest.raises(RuntimeError, match="Windows x64"):
                build_windows._require_windows_x64()


def test_each_build_uses_fresh_paths_and_keeps_previous_outputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    output_root = tmp_path / "output"
    previous = output_root / "previous"
    previous.mkdir(parents=True)
    sentinel = previous / "sentinel.txt"
    sentinel.write_text("unchanged", encoding="utf-8")
    workspaces: list[Path] = []
    monkeypatch.setattr(build_windows, "_require_windows_x64", lambda: None)
    _use_test_pango_directory(tmp_path, monkeypatch)

    def run(command: list[str], *, cwd: Path, check: bool) -> None:
        assert check and cwd == build_windows.ROOT
        assert command[:3] == [build_windows.sys.executable, "-m", "PyInstaller"]
        assert command[-1] == str(build_windows.SPEC)
        dist = Path(command[command.index("--distpath") + 1])
        work = Path(command[command.index("--workpath") + 1])
        assert dist.parent == work.parent.parent == output_root
        assert dist.name.startswith(f"{build_windows.APP_NAME}-")
        assert work.parent.name.startswith(".pyinstaller-work-")
        assert (dist / ".build-in-progress").is_file()
        assert not (dist / build_windows.APP_NAME).exists() and not work.exists()
        workspaces.append(work.parent)
        _populate_distribution(dist / build_windows.APP_NAME)

    monkeypatch.setattr(build_windows.subprocess, "run", run)
    first = build_windows.build(output_root)
    second = build_windows.build(output_root)

    assert first != second
    assert first.is_dir() and second.is_dir()
    assert not (first.parent / ".build-in-progress").exists()
    assert not (second.parent / ".build-in-progress").exists()
    assert workspaces[0] != workspaces[1]
    assert all(not workspace.exists() for workspace in workspaces)
    assert sentinel.read_text(encoding="utf-8") == "unchanged"
    build_windows._validate_distribution(first)
    build_windows._validate_distribution(second)


def test_failed_build_does_not_publish_partial_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    output_root = tmp_path / "output"
    output_root.mkdir()
    sentinel = output_root / "previous.txt"
    sentinel.write_text("unchanged", encoding="utf-8")
    monkeypatch.setattr(build_windows, "_require_windows_x64", lambda: None)
    _use_test_pango_directory(tmp_path, monkeypatch)

    def fail(command: list[str], *, cwd: Path, check: bool) -> None:
        dist = Path(command[command.index("--distpath") + 1]) / build_windows.APP_NAME
        _populate_distribution(dist)
        raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(build_windows.subprocess, "run", fail)
    with pytest.raises(subprocess.CalledProcessError):
        build_windows.build(output_root)

    assert list(output_root.iterdir()) == [sentinel]
    assert sentinel.read_text(encoding="utf-8") == "unchanged"


def test_existing_destination_is_never_overwritten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    output_root = tmp_path / "output"
    existing = output_root / f"{build_windows.APP_NAME}-{'a' * 32}"
    existing.mkdir(parents=True)
    sentinel = existing / "sentinel.txt"
    sentinel.write_text("unchanged", encoding="utf-8")
    monkeypatch.setattr(build_windows, "_require_windows_x64", lambda: None)
    _use_test_pango_directory(tmp_path, monkeypatch)
    monkeypatch.setattr(build_windows, "uuid4", lambda: UUID("a" * 32))

    def run(command: list[str], *, cwd: Path, check: bool) -> None:
        dist = Path(command[command.index("--distpath") + 1])
        _populate_distribution(dist / build_windows.APP_NAME)

    monkeypatch.setattr(build_windows.subprocess, "run", run)
    with pytest.raises(FileExistsError):
        build_windows.build(output_root)
    assert list(output_root.iterdir()) == [existing]
    assert sentinel.read_text(encoding="utf-8") == "unchanged"


@pytest.mark.parametrize("name", ["schema.sql", "schema_v4.sql", "schema_v5.sql", "schema_v6.sql"])
def test_distribution_rejects_missing_or_changed_assets(tmp_path: Path, name: str) -> None:
    _populate_distribution(tmp_path)
    schema = tmp_path / build_windows.INTERNAL / "meter_reading_mini" / "db" / name
    schema.unlink()
    with pytest.raises(RuntimeError, match="実行時資産が不足"):
        build_windows._validate_distribution(tmp_path)
    schema.write_text("stale", encoding="utf-8")
    with pytest.raises(RuntimeError, match="ソースと一致しません"):
        build_windows._validate_distribution(tmp_path)


def test_frozen_work_log_v5_schema_is_included_in_pyinstaller_spec() -> None:
    spec_source = build_windows.SPEC.read_text(encoding="utf-8")
    assert '"schema_v4.sql"' in spec_source
    assert '"schema_v5.sql"' in spec_source
    assert '"schema_v6.sql"' in spec_source
    assert 'root / "src" / "building_manager_mini" / "__main__.py"' in spec_source
    assert '"meter_reading_mini.app"' in spec_source
    assert '"entry_points.txt"' in spec_source
    assert '"METADATA"' in spec_source
    assert 'common_package / "db" / "schema.sql"' in spec_source
    assert 'common_package / "db" / "schema_v1.sql"' in spec_source
    assert 'work_log_package / "db" / "schema.sql"' in spec_source
    assert 'work_log_package / "db" / "schema_v1.sql"' in spec_source
    assert 'work_log_package / "db" / "schema_v5.sql"' in spec_source
    assert 'work_log_package / "db" / "schema_v6.sql"' in spec_source


def test_pdf_runtime_resources_are_included_in_the_pyinstaller_spec() -> None:
    spec_source = build_windows.SPEC.read_text(encoding="utf-8")
    assert 'collect_data_files("weasyprint", include_py_files=False)' in spec_source
    assert 'collect_submodules("weasyprint")' in spec_source
    assert 'pdf_render" / "fonts" / "NotoSansJP[wght].ttf' in spec_source
    assert "pango-dlls.txt" in spec_source
    assert len(build_windows.PANGO_DLL_NAMES) >= 20
    assert {
        "building_manager_mini.pdf_render.weasy_renderer",
        "work_log_mini.pdf_render.diagnostic",
        "weasyprint",
        "weasyprint.css",
    } == build_windows.REQUIRED_PDF_MODULES


def test_distribution_rejects_missing_glib_zlib_dependency(tmp_path: Path) -> None:
    _populate_distribution(tmp_path)
    dependency = tmp_path / build_windows.INTERNAL / "libz-1.dll"
    if dependency.exists():
        dependency.unlink()
    with pytest.raises(RuntimeError, match="実行時資産が不足"):
        build_windows._validate_distribution(tmp_path)


def test_distribution_rejects_missing_mail_repository(
    tmp_path: Path, archive_modules: set[str]
) -> None:
    _populate_distribution(tmp_path)
    archive_modules.remove("work_log_mini.db.mail_repository")
    with pytest.raises(RuntimeError, match="メール送付 DB モジュールが不足"):
        build_windows._validate_distribution(tmp_path)
    assert '"work_log_mini.db.mail_repository"' in build_windows.SPEC.read_text(encoding="utf-8")


@pytest.mark.parametrize("name", ["schema.sql", "schema_v1.sql"])
def test_distribution_rejects_missing_or_changed_common_schema(tmp_path: Path, name: str) -> None:
    _populate_distribution(tmp_path)
    schema = tmp_path / build_windows.INTERNAL / "building_manager_mini" / "db" / name
    schema.unlink()
    with pytest.raises(RuntimeError, match="実行時資産が不足"):
        build_windows._validate_distribution(tmp_path)
    schema.write_text("stale", encoding="utf-8")
    with pytest.raises(RuntimeError, match="ソースと一致しません"):
        build_windows._validate_distribution(tmp_path)


@pytest.mark.parametrize(
    "name",
    [
        "schema.sql",
        "schema_v1.sql",
        "schema_v2.sql",
        "schema_v3.sql",
        "schema_v4.sql",
        "schema_v5.sql",
        "schema_v6.sql",
    ],
)
def test_distribution_rejects_missing_or_changed_work_log_schema(tmp_path: Path, name: str) -> None:
    _populate_distribution(tmp_path)
    schema = tmp_path / build_windows.INTERNAL / "work_log_mini" / "db" / name
    schema.unlink()
    with pytest.raises(RuntimeError, match="実行時資産が不足"):
        build_windows._validate_distribution(tmp_path)
    schema.write_text("stale", encoding="utf-8")
    with pytest.raises(RuntimeError, match="ソースと一致しません"):
        build_windows._validate_distribution(tmp_path)


def test_pango_directory_requires_the_complete_bundled_dll_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory = tmp_path / "pango"
    directory.mkdir()
    monkeypatch.setenv("WEASYPRINT_DLL_DIRECTORIES", str(directory))
    for name in build_windows.PANGO_DLL_NAMES:
        (directory / name).write_bytes(b"test DLL")

    assert build_windows._find_pango_dll_directory() == directory.resolve()

    (directory / build_windows.PANGO_DLL_NAMES[0]).unlink()
    monkeypatch.setattr(
        build_windows,
        "PANGO_DLL_NAMES",
        (*build_windows.PANGO_DLL_NAMES, "missing-required.dll"),
    )
    with pytest.raises(RuntimeError, match="Pango DLL 一式"):
        build_windows._find_pango_dll_directory()


def test_installation_guard_path_matches_the_integrated_application() -> None:
    root = build_windows.ROOT
    guard_source = (root / "src" / "building_manager_mini" / "installation_guard.py").read_text(
        encoding="utf-8"
    )
    launcher_source = (root / "packaging" / "windows_launcher.cs").read_text(encoding="utf-8")
    installer_source = (root / "packaging" / "building_manager_mini.iss").read_text(
        encoding="utf-8"
    )

    assert build_windows.APP_NAME == "building-manager-mini"
    assert '_INSTALLATION_GUARD_APP_NAME = "building-manager-mini"' in guard_source
    assert 'Path.Combine(local, "building-manager-mini", "installation.guard")' in launcher_source
    assert "ExpandConstant('{localappdata}\\building-manager-mini')" in installer_source
    assert "AddBackslash(DirectoryName) + 'installation.guard'" in installer_source


def test_installer_uses_new_identity_and_preserves_user_data_on_uninstall() -> None:
    installer_source = (build_windows.ROOT / "packaging" / "building_manager_mini.iss").read_text(
        encoding="utf-8"
    )
    old_app_id = "{E78AA3AE-60B5-47C4-9EFA-32AE6BDF0C44}"

    assert "AppId={{A7B61D3E-914F-4F28-9AC2-6D52B2E437C1}" in installer_source
    assert old_app_id in installer_source
    assert installer_source.count(old_app_id) == 1
    assert "DefaultDirName={localappdata}\\Programs\\building-manager-mini" in installer_source
    assert (
        "OldInstallDirectory = '{localappdata}\\Programs\\meter-reading-mini'" in installer_source
    )
    assert 'AppName "Building Manager Mini"' in installer_source
    assert 'Name: "english"; MessagesFile: "compiler:Default.isl"' in installer_source
    assert 'Name: "{userprograms}\\{#AppName}"' in installer_source
    assert 'Name: "{userprograms}\\{#AppName} License"' in installer_source
    assert 'Name: "{userprograms}\\{#AppName} Third-Party Notices"' in installer_source
    assert 'Name: "{userprograms}\\{#AppName} Corresponding Source"' in installer_source
    assert not any(
        "\u3040" <= character <= "\u30ff" or "\u4e00" <= character <= "\u9fff"
        for character in installer_source
    )
    assert "[UninstallDelete]" not in installer_source


def test_installer_checks_old_guard_then_uninstalls_legacy_version() -> None:
    installer_source = (build_windows.ROOT / "packaging" / "building_manager_mini.iss").read_text(
        encoding="utf-8"
    )
    setup_code = installer_source.split("function InitializeSetup", 1)[1].split(
        "function PrepareToInstall", 1
    )[0]

    assert "Result := False;" in setup_code
    assert "HKEY_CURRENT_USER, OldUninstallKey" in installer_source
    assert "HKEY_LOCAL_MACHINE" not in installer_source
    assert "OldAppId + '_is1'" in installer_source
    assert "ExpandConstant('{localappdata}\\meter-reading-mini')" in installer_source
    assert (
        setup_code.index("AcquireGuardAt(")
        < setup_code.index("ReleaseGuard;")
        < setup_code.index("AcquireGuard('installation or update')")
        < setup_code.index("UninstallOldVersion")
    )
    assert "ewWaitUntilTerminated" in installer_source
    assert "RegKeyExists(HKEY_CURRENT_USER, OldUninstallKey)" in installer_source
    assert "UninstallExitCode <> 0" in installer_source
    assert "The versions cannot be installed side by side." in installer_source
    assert "Uninstall the previous version manually" in installer_source
    assert "The previous Meter Reading Mini version is installed." in installer_source
    assert "ExpandConstant('{localappdata}\\building-manager-mini')" in installer_source


def test_integrated_assets_are_bundled_and_product_icon_has_all_required_sizes(
    tmp_path: Path,
) -> None:
    _populate_distribution(tmp_path)
    build_windows._validate_distribution(tmp_path)

    icon_path = build_windows.COMMON_PACKAGE / "assets" / "building-manager-mini.ico"
    with Image.open(icon_path) as icon:
        assert icon.format == "ICO"
        assert sorted(icon.info["sizes"]) == [
            (16, 16),
            (20, 20),
            (24, 24),
            (32, 32),
            (40, 40),
            (48, 48),
            (64, 64),
            (96, 96),
            (128, 128),
            (256, 256),
        ]


def test_distribution_requires_the_meter_reading_entry_point_metadata(tmp_path: Path) -> None:
    _populate_distribution(tmp_path)
    entry_points = tmp_path / build_windows.APP_ENTRY_POINTS
    entry_points.unlink()
    with pytest.raises(RuntimeError, match="実行時資産が不足"):
        build_windows._validate_distribution(tmp_path)

    entry_points.parent.mkdir(parents=True, exist_ok=True)
    entry_points.write_text("[other.application]\nwrong = app:start\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="起動登録"):
        build_windows._validate_distribution(tmp_path)


@pytest.mark.parametrize(
    "module",
    [
        "shift_mini.app",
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
        "ortools.sat.python.cp_model",
        "numpy",
        "pandas",
        "jpholiday",
        "openpyxl",
    ],
)
def test_distribution_requires_shift_and_solver_modules(
    tmp_path: Path, archive_modules: set[str], module: str
) -> None:
    _populate_distribution(tmp_path)
    archive_modules.remove(module)

    with pytest.raises(RuntimeError, match="実行時モジュールが不足"):
        build_windows._validate_distribution(tmp_path)


@pytest.mark.parametrize(
    "relative",
    [
        Path("_internal/building_manager_mini/assets/shift.png"),
        Path("_internal/shift_mini/db/schema.sql"),
        *(Path(f"_internal/shift_mini/db/schema_v{version}.sql") for version in range(1, 7)),
    ],
)
def test_distribution_requires_shift_icon_and_all_schemas(tmp_path: Path, relative: Path) -> None:
    _populate_distribution(tmp_path)
    (tmp_path / relative).unlink()
    with pytest.raises(RuntimeError, match="実行時資産が不足"):
        build_windows._validate_distribution(tmp_path)


@pytest.mark.parametrize(
    "name", ["schema.sql", *(f"schema_v{version}.sql" for version in range(1, 7))]
)
def test_distribution_rejects_changed_shift_schemas(tmp_path: Path, name: str) -> None:
    _populate_distribution(tmp_path)
    schema = tmp_path / build_windows.INTERNAL / "shift_mini" / "db" / name
    schema.write_text("stale", encoding="utf-8")
    with pytest.raises(RuntimeError, match="実行時資産が現在のソースと一致しません"):
        build_windows._validate_distribution(tmp_path)


def test_distribution_rejects_public_or_modified_ortools_binary(
    tmp_path: Path,
) -> None:
    _populate_distribution(tmp_path)
    relative = "ortools/.libs/ortools.dll"
    bundled = tmp_path / build_windows.INTERNAL / relative
    bundled.parent.mkdir(parents=True, exist_ok=True)
    bundled.write_bytes(b"public wheel binary")
    native_binaries = {
        relative: hashlib.sha256(b"local wheel").hexdigest(),
        **{name: "0" * 64 for name in build_windows.REQUIRED_ORTOOLS_NATIVE_FILES},
    }
    extension_suffix = build_windows.importlib.machinery.EXTENSION_SUFFIXES[0]
    native_binaries.update(
        {
            f"ortools/sat/python/cp_model_helper{extension_suffix}": "0" * 64,
        }
    )

    with pytest.raises(RuntimeError, match="自前 OR-Tools のネイティブ資産が一致しません"):
        build_windows._validate_distribution(
            tmp_path,
            ortools_native_binaries=native_binaries,
        )


def test_distribution_rejects_native_files_absent_from_the_wheel(
    tmp_path: Path,
) -> None:
    _populate_distribution(tmp_path)
    internal = tmp_path / build_windows.INTERNAL
    expected_binaries: dict[str, str] = {}
    extension_suffix = build_windows.importlib.machinery.EXTENSION_SUFFIXES[0]
    for name in build_windows.REQUIRED_ORTOOLS_NATIVE_FILES:
        target = internal.joinpath(*Path(name).parts)
        if not target.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"required extension")
        expected_binaries[name] = hashlib.sha256(target.read_bytes()).hexdigest()
    runtime_extension = f"ortools/sat/python/cp_model_helper{extension_suffix}"
    runtime_path = internal.joinpath(*Path(runtime_extension).parts)
    expected_binaries[runtime_extension] = hashlib.sha256(runtime_path.read_bytes()).hexdigest()
    unrelated = internal / "pybind11_abseil" / "status.cp313-win_amd64.pyd"
    unrelated.parent.mkdir(parents=True)
    unrelated.write_bytes(b"extension from another wheel")

    with pytest.raises(RuntimeError, match="自前 OR-Tools wheel にないネイティブ資産"):
        build_windows._validate_distribution(tmp_path, ortools_native_binaries=expected_binaries)


@pytest.mark.parametrize(
    "relative",
    [
        Path("ortools") / ".libs" / "ortools.dll",
        Path("ortools")
        / "sat"
        / "python"
        / f"cp_model_helper{build_windows.importlib.machinery.EXTENSION_SUFFIXES[0]}",
    ],
)
def test_distribution_rejects_missing_ortools_native_file(tmp_path: Path, relative: Path) -> None:
    _populate_distribution(tmp_path)
    (tmp_path / build_windows.INTERNAL / relative).unlink()

    with pytest.raises(RuntimeError, match="OR-Tools の実行時ネイティブ資産がありません"):
        build_windows._validate_distribution(tmp_path)


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (b"not an executable", "形式が不正"),
        (b"MZ" + bytes(58) + bytes.fromhex("80000000"), "形式が不正"),
        (
            b"MZ" + bytes(58) + bytes.fromhex("80000000") + bytes(64) + b"PE\0\0" + b"\x4c\x01",
            "x64 用ではありません",
        ),
    ],
)
def test_distribution_rejects_invalid_or_non_x64_executable(
    tmp_path: Path, content: bytes, message: str
) -> None:
    _populate_distribution(tmp_path)
    (tmp_path / f"{build_windows.APP_NAME}.exe").write_bytes(content)
    with pytest.raises(RuntimeError, match=message):
        build_windows._validate_distribution(tmp_path)


@pytest.mark.parametrize(
    "relative",
    [
        Path("meter_reading.db"),
        Path("meter_reading.db-wal"),
        Path("database.sqlite3"),
        Path("backup.bak"),
        Path("app.log"),
        Path("app.log.1"),
        Path("ui_settings.json"),
        Path("meter_reading_20261107.html"),
        Path("meter_reading_draft_20261107.json"),
        Path("backups") / "copy",
        Path("logs") / "trace",
    ],
)
def test_distribution_rejects_business_data(tmp_path: Path, relative: Path) -> None:
    _populate_distribution(tmp_path)
    candidate = tmp_path / relative
    candidate.parent.mkdir(parents=True, exist_ok=True)
    candidate.write_text("business data", encoding="utf-8")
    with pytest.raises(RuntimeError, match="業務データ"):
        build_windows._validate_distribution(tmp_path)


def test_failed_validation_does_not_publish_partial_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(build_windows, "_require_windows_x64", lambda: None)
    _use_test_pango_directory(tmp_path, monkeypatch)
    output_root = tmp_path / "output"

    def run(command: list[str], *, cwd: Path, check: bool) -> None:
        dist = Path(command[command.index("--distpath") + 1]) / build_windows.APP_NAME
        _populate_distribution(dist)
        (dist / "meter_reading.db").write_bytes(b"private")

    monkeypatch.setattr(build_windows.subprocess, "run", run)
    with pytest.raises(RuntimeError, match="業務データ"):
        build_windows.build(output_root)
    assert not list(output_root.iterdir())


def test_build_cli_reports_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        build_windows.sys, "argv", ["build_windows.py", "--output-root", str(tmp_path)]
    )

    def fail(_output_root: Path) -> Path:
        raise OSError("書込失敗")

    monkeypatch.setattr(build_windows, "build", fail)
    assert build_windows.main() == 1
    assert "書込失敗" in capsys.readouterr().err


def test_build_cli_reports_the_validated_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        build_windows.sys, "argv", ["build_windows.py", "--output-root", str(tmp_path)]
    )
    destination = tmp_path / "new-build" / build_windows.APP_NAME
    monkeypatch.setattr(build_windows, "build", lambda output_root: destination)

    assert build_windows.main() == 0
    output = capsys.readouterr().out
    assert str(destination / f"{build_windows.APP_NAME}.exe") in output
    assert "開発検証用" in output
