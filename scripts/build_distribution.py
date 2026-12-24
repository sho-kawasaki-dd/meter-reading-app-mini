"""Windows x64 のインストーラーと対応ソース候補を作成する。"""

from __future__ import annotations

import argparse
import decimal
import hashlib
import importlib.metadata
import json
import os
import platform
import pyexpat
import re
import shutil
import sqlite3
import ssl
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import zipfile
import zlib
from contextlib import ExitStack
from email.parser import BytesParser
from pathlib import Path, PurePosixPath
from typing import IO, TextIO
from uuid import uuid4

import build_windows
from fetch_dependency_sources import (
    SOURCE_DIRECTORY,
    Source,
    read_cargo_sources,
    read_shift_audit_status,
    read_sources,
    sha256_file,
    source_records,
    verify_sources,
)
from PyInstaller.archive.readers import CArchiveReader
from PyInstaller.utils.hooks import collect_data_files
from PySide6.QtCore import qVersion

ROOT = Path(__file__).resolve().parents[1]
SOURCE_ALLOWLIST = ROOT / "packaging" / "source-files.txt"
BUNDLE_ALLOWLIST = ROOT / "packaging" / "bundle-files.txt"
INSTALLER = ROOT / "packaging" / "building_manager_mini.iss"
LAUNCHER = ROOT / "packaging" / "windows_launcher.cs"
APP_NAME = "building-manager-mini"
PYTHON_BUILD = "20261215"
ALLOWED_SOURCE_HTML = frozenset(
    {
        "src/meter_reading_mini/core/mobile_reading_assets/sheet.html",
        "tests/work_log_mini/fixtures/jma/kyoto_2026-10.html",
        "tests/work_log_mini/fixtures/jma/kyoto_2026-11.html",
        "tests/work_log_mini/fixtures/jma/kyotanabe_2026-10.html",
        "tests/work_log_mini/fixtures/jma/kyotanabe_2026-11.html",
        "tests/work_log_mini/fixtures/jma/processed/kyoto_2026-11_missing-day-28.html",
        "tests/work_log_mini/fixtures/jma/processed/kyotanabe_2026-11_missing-day-28.html",
    }
)
ALLOWED_SOURCE_JSON = frozenset(
    {
        "packaging/dependency-sources/manifest.json",
        "packaging/ortools-build.json",
    }
)
PYTHON_RUNTIME_ARCHIVE = (
    "cpython-3.13.18+20261215-x86_64-pc-windows-msvc-install_only_stripped.tar.gz"
)
PYTHON_RUNTIME_ARCHIVE_URL = (
    "https://github.com/astral-sh/python-build-standalone/releases/download/20261215/"
    "cpython-3.13.18%2B20261215-x86_64-pc-windows-msvc-install_only_stripped.tar.gz"
)
PYTHON_RUNTIME_ARCHIVE_SHA256 = "8eeb270d51cc9cd544cb6c314719f170b251859b61016ec7915494d016ef5932"
VC_REDIST_COMPONENT = "Microsoft-VC-Redistributable-x64"
VC_REDIST_STAGE_PATH = "prerequisites/vc_redist.x64.exe"
REQUIRED_ROOT_FILES = (
    "LICENSE",
    "DISTRIBUTION_LICENSE.txt",
    "THIRD_PARTY_NOTICES.txt",
    "SOURCE_CODE.txt",
)
COMMON_AUDITED_MODULES = frozenset(
    {
        "building_manager_mini",
        "meter_reading_mini",
        "work_log_mini",
        "PySide6",
        "shiboken6",
        "bs4",
        "pydantic",
        "pydantic_core",
        "PIL",
        "brotli",
        "cffi",
        "cssselect2",
        "fontTools",
        "annotated_types",
        "typing_extensions",
        "typing_inspection",
        "soupsieve",
        "pycparser",
        "pydyf",
        "pyphen",
        "tinycss2",
        "tinyhtml5",
        "webencodings",
        "weasyprint",
        "zopfli",
        "tzdata",
        "platformdirs",
        "packaging",
        "setuptools",
        "_distutils_hack",
        "_pyi_rth_utils",
    }
)

SHIFT_AUDITED_MODULES = frozenset(
    {
        "shift_mini",
        "ortools",
        "numpy",
        "pandas",
        "google",
        "absl",
        "immutabledict",
        "dateutil",
        "jpholiday",
        "openpyxl",
        "et_xmlfile",
    }
)

AUDITED_MODULES = COMMON_AUDITED_MODULES | SHIFT_AUDITED_MODULES


def _sha256_stream(stream: IO[bytes]) -> str:
    digest = hashlib.sha256()
    while chunk := stream.read(1024 * 1024):
        digest.update(chunk)
    return digest.hexdigest()


def read_allowlist(path: Path, *, allow_tree_patterns: bool = False) -> list[str]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError) as error:
        raise ValueError(f"許可リストを読み込めません: {path}") from error
    names: list[str] = []
    seen: set[str] = set()
    for line in lines:
        if not line or line.startswith("#"):
            continue
        is_tree_pattern = line.endswith("/**") and line.count("*") == 2
        path_text = line.removesuffix("/**") if is_tree_pattern else line
        parts = PurePosixPath(path_text)
        if (
            line != line.strip()
            or "\\" in line
            or ":" in line
            or ("*" in line and (not allow_tree_patterns or not is_tree_pattern))
            or parts.is_absolute()
            or parts.as_posix() != path_text
            or any(part in {"", ".", ".."} for part in parts.parts)
            or line.casefold() in seen
        ):
            raise ValueError(f"許可リストのパスが不正または重複しています: {line}")
        names.append(line)
        seen.add(line.casefold())
    if not names:
        raise ValueError(f"許可リストが空です: {path}")
    return names


def _reject_link(path: Path, root: Path) -> None:
    current = path
    while current != root:
        if current.is_symlink() or current.is_junction():
            raise ValueError(f"リンクを成果物に含められません: {current}")
        current = current.parent


def snapshot_source_files(root: Path = ROOT, allowlist: Path = SOURCE_ALLOWLIST) -> dict[str, str]:
    names = read_allowlist(allowlist)
    if "packaging/source-files.txt" not in names:
        raise ValueError("ソース許可リスト自身が含まれていません。")
    snapshot: dict[str, str] = {}
    for name in names:
        path = root.joinpath(*PurePosixPath(name).parts)
        _reject_link(path, root)
        if not path.is_file():
            raise ValueError(f"許可リストのソースがありません: {name}")
        lowered = name.casefold()
        if lowered.endswith(
            (
                ".db",
                ".db-wal",
                ".db-shm",
                ".sqlite",
                ".sqlite3",
                ".bak",
                ".log",
                ".csv",
                ".xlsx",
                ".pdf",
                ".eml",
                ".msg",
            )
        ) or any(
            part.casefold() in {"backups", "data", "exports", "logs"}
            for part in PurePosixPath(name).parts
        ):
            raise ValueError(f"業務データをソースに含められません: {name}")
        if (lowered.endswith(".html") and name not in ALLOWED_SOURCE_HTML) or (
            lowered.endswith(".json") and name not in ALLOWED_SOURCE_JSON
        ):
            raise ValueError(f"生成 HTML / JSON をソースに含められません: {name}")
        snapshot[name] = sha256_file(path)

    expected = set(names)
    for subtree in ("src", "tests", "scripts", "packaging"):
        directory = root / subtree
        if not directory.is_dir():
            raise ValueError(f"ソースディレクトリがありません: {subtree}")
        for path in directory.rglob("*"):
            relative = path.relative_to(root)
            if "__pycache__" in relative.parts or relative.suffix == ".pyc":
                continue
            if (
                relative.parts[:2] == ("packaging", "dependency-sources")
                and relative.name != "manifest.json"
            ):
                continue
            _reject_link(path, root)
            if path.is_file() and relative.as_posix() not in expected:
                raise ValueError(f"許可リストにないソースがあります: {relative}")
    return snapshot


def _project_version() -> str:
    try:
        project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError) as error:
        raise ValueError(f"アプリの版を読み込めません: {error}") from error
    version = project.get("project", {}).get("version")
    if (
        not isinstance(version, str)
        or not version
        or not all(part.isdigit() for part in version.split("."))
    ):
        raise ValueError("アプリの版は数字とピリオドで指定してください。")
    return version


def verify_ortools_build(wheel_path: Path, build_manifest_path: Path) -> dict[str, str]:
    try:
        build_manifest = json.loads(build_manifest_path.read_text(encoding="utf-8"))
        build_configuration = json.loads(
            (ROOT / "packaging" / "ortools-build.json").read_text(encoding="utf-8")
        )
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise ValueError(f"OR-Tools 自前ビルド記録を読み込めません: {error}") from error

    if not isinstance(build_manifest, dict):
        raise ValueError("OR-Tools ビルド記録の形式が不正です。")
    source_record = build_manifest.get("source")
    cmake_options = build_manifest.get("cmake_options")
    target_record = build_manifest.get("target", {})
    wheel_record = build_manifest.get("wheel")
    expected_filename = "ortools-9.15.6755-cp313-cp313-win_amd64.whl"
    if (
        build_manifest.get("schema_version") != 1
        or build_manifest.get("status") != "verified_local_build_not_distribution_approval"
        or build_manifest.get("ortools_version") != "9.15.6755"
        or not isinstance(source_record, dict)
        or source_record.get("commit") != build_configuration["source"]["commit"]
        or build_manifest.get("source_manifest_sha256")
        != sha256_file(ROOT / "packaging" / "ortools-build.json")
        or not isinstance(cmake_options, dict)
        or cmake_options.get("USE_COINOR") != "OFF"
        or not isinstance(wheel_record, dict)
        or not isinstance(target_record, dict)
        or wheel_path.name != expected_filename
        or wheel_record.get("filename") != expected_filename
        or target_record.get("python_abi", "cp313") != "cp313"
        or target_record.get("platform", "win_amd64") != "win_amd64"
        or "apache" not in str(wheel_record.get("license", "")).casefold()
    ):
        raise ValueError("OR-Tools ビルド記録が固定 manifest または対象 wheel と一致しません。")

    wheel_digest = sha256_file(wheel_path)
    if wheel_record.get("sha256") != wheel_digest:
        raise ValueError("OR-Tools wheel の SHA-256 がビルド記録と一致しません。")

    native_records = wheel_record.get("native_binaries")
    if not isinstance(native_records, list) or not native_records:
        raise ValueError("OR-Tools ビルド記録にネイティブ資産一覧がありません。")
    native_binaries: dict[str, str] = {}
    for record in native_records:
        if not isinstance(record, dict):
            raise ValueError("OR-Tools ネイティブ資産の記録が不正です。")
        name = record.get("path")
        digest = record.get("sha256")
        if (
            not isinstance(name, str)
            or not name.startswith("ortools/")
            or "\\" in name
            or PurePosixPath(name).is_absolute()
            or ".." in PurePosixPath(name).parts
            or not isinstance(digest, str)
            or not re.fullmatch(r"[0-9a-f]{64}", digest)
            or name in native_binaries
            or record.get("pe_machine") != "x64"
            or not isinstance(record.get("pe_dependencies"), list)
            or not isinstance(record.get("coin_solver_strings"), list)
            or not isinstance(record.get("coin_solver_exports"), list)
            or record.get("coin_solver_strings")
            or record.get("coin_solver_exports")
            or any("coin" in str(item).casefold() for item in record.get("pe_dependencies", []))
        ):
            raise ValueError(f"OR-Tools ネイティブ資産の記録が不正です: {name}")
        native_binaries[name] = digest

    required_native = build_windows.REQUIRED_ORTOOLS_NATIVE_FILES
    if not required_native <= native_binaries.keys():
        raise ValueError("OR-Tools wheel に必須 DLL / CP-SAT 拡張の記録がありません。")

    try:
        with zipfile.ZipFile(wheel_path) as archive:
            if archive.testzip() is not None:
                raise ValueError("OR-Tools wheel の内部に破損ファイルがあります。")
            metadata_names = [
                name for name in archive.namelist() if name.endswith(".dist-info/METADATA")
            ]
            if len(metadata_names) != 1:
                raise ValueError("OR-Tools wheel の metadata を一意に特定できません。")
            metadata = BytesParser().parsebytes(archive.read(metadata_names[0]))
            license_text = metadata.get("License-Expression") or metadata.get("License") or ""
            if (
                metadata.get("Name", "").casefold() != "ortools"
                or metadata.get("Version") != "9.15.6755"
                or "apache" not in license_text.casefold()
            ):
                raise ValueError("OR-Tools wheel の名前・版・ライセンスが一致しません。")
            wheel_native = {
                name
                for name in archive.namelist()
                if name.startswith("ortools/") and name.casefold().endswith((".dll", ".pyd"))
            }
            if wheel_native != native_binaries.keys():
                raise ValueError("OR-Tools wheel のネイティブ資産一覧が監査記録と一致しません。")
            for name, digest in native_binaries.items():
                if hashlib.sha256(archive.read(name)).hexdigest() != digest:
                    raise ValueError(f"OR-Tools wheel 内のネイティブ資産が不一致です: {name}")
    except (OSError, zipfile.BadZipFile, KeyError) as error:
        raise ValueError(f"OR-Tools wheel を検査できません: {error}") from error

    try:
        distribution = importlib.metadata.distribution("ortools")
    except importlib.metadata.PackageNotFoundError as error:
        raise ValueError("自前 OR-Tools wheel が現在の Python 環境にありません。") from error
    installed_native = {
        item.as_posix()
        for item in distribution.files or ()
        if item.as_posix().startswith("ortools/") and item.suffix.casefold() in {".dll", ".pyd"}
    }
    if distribution.version != "9.15.6755" or installed_native != native_binaries.keys():
        raise ValueError("導入済み OR-Tools が検証済み自前 wheel と一致しません。")
    for name, digest in native_binaries.items():
        installed_path = Path(str(distribution.locate_file(PurePosixPath(name))))
        if not installed_path.is_file() or sha256_file(installed_path) != digest:
            raise ValueError(f"導入済み OR-Tools のネイティブ資産が不一致です: {name}")

    return native_binaries


def verify_environment(
    sources: list[Source],
    *,
    ortools_wheel: Path | None = None,
    ortools_build_manifest: Path | None = None,
) -> dict[str, str]:
    build_windows._require_windows_x64()
    if ortools_wheel is None or ortools_build_manifest is None:
        raise ValueError("検証済み OR-Tools wheel とビルド記録を指定してください。")
    dependencies = _verify_python_runtime()
    if qVersion() != "6.12.0":
        raise ValueError(f"監査対象外の Qt です: {qVersion()}")
    dependencies["qt"] = qVersion()
    native_binaries = verify_ortools_build(ortools_wheel, ortools_build_manifest)
    dependencies["ortools_local_wheel_sha256"] = sha256_file(ortools_wheel)
    dependencies["ortools_build_manifest_sha256"] = sha256_file(ortools_build_manifest)
    dependencies["ortools_native_binary_count"] = str(len(native_binaries))
    for source in sources:
        if source.url.startswith("https://files.pythonhosted.org/"):
            try:
                installed = importlib.metadata.version(source.component)
            except importlib.metadata.PackageNotFoundError as error:
                raise ValueError(f"依存パッケージがありません: {source.component}") from error
            if installed != source.version:
                raise ValueError(
                    f"依存パッケージの版が一致しません: {source.component} "
                    f"(期待 {source.version}、実際 {installed})"
                )
            dependencies[source.component] = installed
    for name in ("PySide6", "PySide6_Addons", "PySide6_Essentials", "shiboken6"):
        installed = importlib.metadata.version(name)
        if installed != "6.12.0":
            raise ValueError(f"監査対象外の {name} です: {installed}")
        dependencies[name] = installed
    return dependencies


def _verify_python_runtime() -> dict[str, str]:
    if sys.version_info[:3] != (3, 13, 18):
        raise ValueError("監査対象の Python 3.13.18 が必要です。")
    build_file = Path(sys.base_prefix) / "BUILD"
    if not build_file.is_file() or build_file.read_text(encoding="ascii").strip() != PYTHON_BUILD:
        raise ValueError(f"監査対象の python-build-standalone {PYTHON_BUILD} が必要です。")
    if (
        sqlite3.sqlite_version != "3.55.0"
        or not ssl.OPENSSL_VERSION.startswith("OpenSSL 3.5.10 ")
        or pyexpat.EXPAT_VERSION != "expat_2.9.0"
        or zlib.ZLIB_RUNTIME_VERSION != "1.4"
        or decimal.__libmpdec_version__ != "4.0.0"
    ):
        raise ValueError("監査対象外の SQLite または Python 標準ライブラリ依存が含まれています。")
    return {
        "python": platform.python_version(),
        "python-build-standalone": PYTHON_BUILD,
        "python_runtime_archive": PYTHON_RUNTIME_ARCHIVE,
        "python_runtime_archive_url": PYTHON_RUNTIME_ARCHIVE_URL,
        "python_runtime_archive_sha256": PYTHON_RUNTIME_ARCHIVE_SHA256,
        "sqlite": sqlite3.sqlite_version,
        "openssl": ssl.OPENSSL_VERSION,
        "expat": "2.9.0",
        "zlib": zlib.ZLIB_RUNTIME_VERSION,
        "mpdecimal": decimal.__libmpdec_version__,
    }


def tzdata_files() -> dict[str, Path]:
    result: dict[str, Path] = {}
    for source, destination in collect_data_files("tzdata"):
        source_path = Path(source)
        relative = (Path("_internal") / destination / source_path.name).as_posix()
        if relative in result:
            raise ValueError(f"タイムゾーン資産が重複しています: {relative}")
        result[relative] = source_path
    if not result:
        raise ValueError("タイムゾーン資産を確認できません。")
    return result


def _verify_pyz(executable: Path) -> None:
    archive = CArchiveReader(str(executable)).open_embedded_archive("PYZ.pyz")
    top_level = {name.split(".", 1)[0] for name in archive.toc}
    unknown = top_level - set(sys.stdlib_module_names) - AUDITED_MODULES
    if unknown:
        raise ValueError(f"監査対象外の Python モジュールがあります: {', '.join(sorted(unknown))}")


def verify_bundle(
    directory: Path,
    snapshot: dict[str, str],
    *,
    vc_redist: Source,
    allowlist: Path = BUNDLE_ALLOWLIST,
    ortools_native_binaries: dict[str, str] | None = None,
) -> dict[str, str]:
    build_windows._validate_distribution(
        directory / "app",
        ortools_native_binaries=ortools_native_binaries,
        require_hashed_msvcp=False,
    )
    build_windows._validate_executable(directory / f"{APP_NAME}.exe")
    app_files = read_allowlist(allowlist, allow_tree_patterns=True)
    tzdata = tzdata_files()
    expected: set[str] = set(REQUIRED_ROOT_FILES)
    expected.add(f"{APP_NAME}.exe")
    expected.add(VC_REDIST_STAGE_PATH)
    expected.add("licenses/Qt-third-party-notices.txt")
    expected.add("licenses/Rust-third-party-notices.txt")
    for name in app_files:
        if name.endswith("/**"):
            allowed_directory = directory / "app" / PurePosixPath(name.removesuffix("/**"))
            expanded = {
                path.relative_to(directory / "app").as_posix()
                for path in allowed_directory.rglob("*")
                if path.is_file()
            }
            expected.update(f"app/{relative}" for relative in expanded)
        else:
            expected.add(f"app/{name}")
    expected.update(f"app/{name}" for name in tzdata)
    expected.update(
        name.removeprefix("packaging/")
        for name in snapshot
        if name.startswith("packaging/licenses/")
    )
    actual: set[str] = set()
    expected_directories = {
        parent.as_posix()
        for name in expected
        for parent in PurePosixPath(name).parents
        if parent.as_posix() != "."
    }
    for path in directory.rglob("*"):
        _reject_link(path, directory)
        name = path.relative_to(directory).as_posix()
        if path.is_file():
            if name.startswith("app/") and _is_app_local_microsoft_runtime(path.name):
                raise ValueError(f"アプリ内に Microsoft runtime が残っています: {name}")
            actual.add(name)
        elif path.is_dir() and name not in expected_directories:
            raise ValueError(f"許可リストにない同梱ディレクトリがあります: {name}")
    if actual != expected:
        missing = sorted(expected - actual)
        unexpected = sorted(actual - expected)
        raise ValueError(f"同梱ファイルの不一致: 不足={missing}、許可対象外={unexpected}")
    if sha256_file(directory / VC_REDIST_STAGE_PATH) != vc_redist.sha256:
        raise ValueError("同梱する Microsoft Visual C++ Redistributable の SHA256 が一致しません。")
    for relative, source in tzdata.items():
        if sha256_file(directory / "app" / relative) != sha256_file(source):
            raise ValueError(f"タイムゾーン資産が一致しません: {relative}")
    for name, digest in snapshot.items():
        if name.startswith("packaging/licenses/"):
            bundled = directory / name.removeprefix("packaging/")
            if sha256_file(bundled) != digest:
                raise ValueError(f"ライセンス原文が一致しません: {name}")
    for name in REQUIRED_ROOT_FILES:
        source_name = name if name == "LICENSE" else f"packaging/{name}"
        if sha256_file(directory / name) != snapshot[source_name]:
            raise ValueError(f"配布通知が一致しません: {name}")
    _verify_pyz(directory / "app" / f"{APP_NAME}.exe")
    return {name: sha256_file(directory / name) for name in sorted(actual)}


def _is_app_local_microsoft_runtime(filename: str) -> bool:
    name = filename.casefold()
    return (
        name == "ucrtbase.dll"
        or name.startswith("api-ms-win-crt-")
        or re.fullmatch(r"(?:msvcp140(?:_[12])?|vcruntime140(?:_[12])?)\.dll", name) is not None
        or re.fullmatch(r"msvcp140-[0-9a-f]{32}\.dll", name) is not None
    )


def _vc_redist_source(sources: list[Source]) -> Source:
    matches = [source for source in sources if source.component == VC_REDIST_COMPONENT]
    if len(matches) != 1 or matches[0].version != "14.52.37025.0":
        raise ValueError("固定版 Microsoft Visual C++ Redistributable x64 が必要です。")
    return matches[0]


def normalize_msvcp_imports(directory: Path) -> list[str]:
    import pefile

    normalized: list[str] = []
    import_pattern = re.compile(rb"msvcp140-[0-9a-f]{32}\.dll", re.IGNORECASE)
    replacement = b"MSVCP140.dll\0"
    for path in sorted(directory.rglob("*.pyd")):
        pe = pefile.PE(str(path), fast_load=True)
        patches: list[tuple[int, bytes]] = []
        try:
            pe.parse_data_directories(
                directories=[
                    pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_IMPORT"],
                ]
            )
            for entry in getattr(pe, "DIRECTORY_ENTRY_IMPORT", []):
                if not import_pattern.fullmatch(entry.dll):
                    continue
                offset = pe.get_offset_from_rva(entry.struct.Name)
                original = entry.dll + b"\0"
                if len(replacement) > len(original):
                    raise ValueError(f"MSVCP import name is too short to normalize: {path}")
                patches.append((offset, original))
        finally:
            pe.close()
        if not patches:
            continue
        with path.open("r+b") as binary:
            for offset, original in patches:
                binary.seek(offset)
                if binary.read(len(original)) != original:
                    raise ValueError(f"MSVCP import table changed during normalization: {path}")
                binary.seek(offset)
                binary.write(replacement)
        normalized.append(path.relative_to(directory).as_posix())
        pe = pefile.PE(str(path), fast_load=True)
        try:
            pe.parse_data_directories(
                directories=[
                    pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_IMPORT"],
                ]
            )
            if any(
                import_pattern.fullmatch(entry.dll)
                for entry in getattr(pe, "DIRECTORY_ENTRY_IMPORT", [])
            ):
                raise ValueError(f"hash 付き MSVCP import が残っています: {path}")
        finally:
            pe.close()
    if len(normalized) != 4:
        raise ValueError(
            "正規化対象の hash 付き MSVCP import は4件である必要があります。"
            f" (検出: {len(normalized)})"
        )
    runtime_directories: set[Path] = set()
    for path in directory.rglob("*.dll"):
        if path.is_file() and re.fullmatch(r"msvcp140-[0-9a-f]{32}\.dll", path.name.casefold()):
            _reject_link(path, directory)
            path.unlink()
            runtime_directories.add(path.parent)
    for runtime_directory in sorted(
        runtime_directories, key=lambda path: len(path.parts), reverse=True
    ):
        if runtime_directory.is_dir() and not any(runtime_directory.iterdir()):
            runtime_directory.rmdir()
    return normalized


def inventory_native_binaries(directory: Path) -> list[dict[str, object]]:
    records: list[dict[str, object]] = []
    for path in sorted(directory.rglob("*"), key=lambda item: item.as_posix()):
        if not path.is_file() or path.suffix.casefold() not in {".dll", ".exe", ".pyd"}:
            continue
        relative = path.relative_to(directory).as_posix()
        records.append(
            {
                "path": relative,
                "size": path.stat().st_size,
                "sha256": sha256_file(path),
            }
        )
    return records


def write_qt_notices(sources: list[Source], source_dir: Path, destination: Path) -> None:
    qt_sources = [
        source for source in sources if source.component in {"Qt-qtbase", "Qt-qtsvg", "Qt-qtcharts"}
    ]
    if len(qt_sources) != 3:
        raise ValueError("Qt の対応ソースが不足しています。")
    with destination.open("w", encoding="utf-8", newline="\n") as output:
        for source in qt_sources:
            count = 0
            with tarfile.open(source_dir / source.filename, "r:xz") as archive:
                for member in archive:
                    name = PurePosixPath(member.name)
                    if not member.isfile() or name.is_absolute() or ".." in name.parts:
                        continue
                    base = name.name.casefold()
                    if not (
                        base == "qt_attribution.json"
                        or base in {"license", "license.txt", "copying", "copying.txt"}
                        or "LICENSES" in name.parts
                    ):
                        continue
                    if member.size > 2 * 1024 * 1024:
                        raise ValueError(f"Qt 通知が大きすぎます: {member.name}")
                    stream = archive.extractfile(member)
                    if stream is None:
                        raise ValueError(f"Qt 通知を読み込めません: {member.name}")
                    with stream:
                        content = stream.read().decode("utf-8")
                    output.write(f"===== {source.component}/{member.name} =====\n")
                    output.write(content)
                    output.write("\n\n")
                    count += 1
            if not count:
                raise ValueError(f"Qt の第三者通知がありません: {source.component}")


def _cargo_upstream_notices(
    crate: tarfile.TarFile,
    source: Source,
    sources: list[Source],
    source_dir: Path,
    output: TextIO,
) -> int:
    component = source.component.replace("cargo:", "cargo-vcs:", 1)
    matches = [item for item in sources if item.component == component]
    if not matches:
        return 0
    if len(matches) != 1 or not matches[0].filename.endswith(".tar.gz"):
        raise ValueError(f"Cargo の上流ソースが不正です: {source.component}")
    upstream = matches[0]
    crate_root = source.filename.removesuffix(".crate")
    metadata_name = f"{crate_root}/.cargo_vcs_info.json"
    metadata_members = [member for member in crate if member.name == metadata_name]
    if (
        len(metadata_members) != 1
        or not metadata_members[0].isfile()
        or metadata_members[0].size > 1024 * 1024
    ):
        raise ValueError(f"Cargo の上流コミット情報が不正です: {source.filename}")
    stream = crate.extractfile(metadata_members[0])
    if stream is None:
        raise ValueError(f"Cargo の上流コミット情報を読み込めません: {source.filename}")
    with stream:
        metadata = json.load(stream)
    git = metadata.get("git") if isinstance(metadata, dict) else None
    path_in_vcs = metadata.get("path_in_vcs") if isinstance(metadata, dict) else None
    if (
        not isinstance(git, dict)
        or git.get("sha1") != upstream.version
        or git.get("dirty", False) is not False
        or not isinstance(path_in_vcs, str)
        or "\\" in path_in_vcs
        or ":" in path_in_vcs
        or (path_in_vcs and PurePosixPath(path_in_vcs).as_posix() != path_in_vcs)
        or ".." in PurePosixPath(path_in_vcs).parts
        or PurePosixPath(path_in_vcs).is_absolute()
    ):
        raise ValueError(f"Cargo の上流コミットまたはパスが一致しません: {source.filename}")

    crate_files = [
        member
        for member in crate
        if member.isfile()
        and member.name.startswith(f"{crate_root}/")
        and member.name.endswith(".rs")
    ]
    if not crate_files:
        raise ValueError(f"Cargo の Rust ソースがありません: {source.filename}")
    upstream_root = upstream.filename.removesuffix(".tar.gz")
    with tarfile.open(source_dir / upstream.filename, "r:gz") as archive:
        members = [member for member in archive if member.isfile()]
        by_name = {member.name: member for member in members}
        if len(by_name) != len(members):
            raise ValueError(f"Cargo の上流ソースに重複があります: {upstream.filename}")
        for member in crate_files:
            relative = PurePosixPath(member.name.removeprefix(f"{crate_root}/"))
            if relative.is_absolute() or ".." in relative.parts:
                raise ValueError(f"Cargo のソースパスが不正です: {member.name}")
            name = PurePosixPath(upstream_root, path_in_vcs, relative).as_posix()
            other = by_name.get(name)
            if other is None or member.size != other.size:
                raise ValueError(f"Cargo の上流ソースが一致しません: {member.name}")
            local_stream = crate.extractfile(member)
            upstream_stream = archive.extractfile(other)
            if local_stream is None or upstream_stream is None:
                raise ValueError(f"Cargo の上流ソースを読み込めません: {member.name}")
            with local_stream, upstream_stream:
                if _sha256_stream(local_stream) != _sha256_stream(upstream_stream):
                    raise ValueError(f"Cargo の上流ソースが一致しません: {member.name}")

        count = 0
        for member in members:
            name = PurePosixPath(member.name)
            if (
                len(name.parts) != 2
                or name.parts[0] != upstream_root
                or not name.name.casefold().startswith(
                    ("license", "copying", "notice", "copyright", "authors")
                )
            ):
                continue
            if member.size > 2 * 1024 * 1024:
                raise ValueError(f"Cargo の上流通知が大きすぎます: {member.name}")
            notice = archive.extractfile(member)
            if notice is None:
                raise ValueError(f"Cargo の上流通知を読み込めません: {member.name}")
            with notice:
                content = notice.read().decode("utf-8")
            output.write(f"--- {upstream.component}/{member.name} ---\n{content}\n")
            count += 1
        if not count:
            raise ValueError(f"Cargo の上流通知がありません: {upstream.filename}")
        return count


def write_cargo_notices(sources: list[Source], source_dir: Path, destination: Path) -> None:
    cargo_sources = [source for source in sources if source.component.startswith("cargo:")]
    if not cargo_sources:
        raise ValueError("Cargo の対応ソースがありません。")
    with destination.open("w", encoding="utf-8", newline="\n") as output:
        output.write(
            "Cargo.lock から取得した Rust 依存の通知候補です。配布前の監査が必要です。\n\n"
        )
        for source in cargo_sources:
            root = source.filename.removesuffix(".crate")
            with tarfile.open(source_dir / source.filename, "r:gz") as archive:
                members = archive.getmembers()
                manifests = [member for member in members if member.name == f"{root}/Cargo.toml"]
                if (
                    len(manifests) != 1
                    or not manifests[0].isfile()
                    or manifests[0].size > 2 * 1024 * 1024
                ):
                    raise ValueError(f"Cargo.toml が不正です: {source.filename}")
                stream = archive.extractfile(manifests[0])
                if stream is None:
                    raise ValueError(f"Cargo.toml を読み込めません: {source.filename}")
                with stream:
                    package = tomllib.loads(stream.read().decode("utf-8")).get("package")
                if (
                    not isinstance(package, dict)
                    or f"cargo:{package.get('name')}@{package.get('version')}" != source.component
                    or package.get("version") != source.version
                ):
                    raise ValueError(f"Cargo パッケージ情報が一致しません: {source.filename}")
                license_name = package.get("license")
                license_file = package.get("license-file")
                if not isinstance(license_name, str) and not isinstance(license_file, str):
                    raise ValueError(f"Cargo のライセンス情報がありません: {source.filename}")
                output.write(f"===== {source.component} =====\n")
                output.write(f"SHA256: {source.sha256}\n")
                output.write(f"取得元: {source.url}\n")
                if isinstance(license_name, str):
                    output.write(f"Cargo.toml のライセンス: {license_name}\n")
                count = 0
                for member in members:
                    name = PurePosixPath(member.name)
                    if (
                        not member.isfile()
                        or name.is_absolute()
                        or ".." in name.parts
                        or not name.parts
                        or name.parts[0] != root
                    ):
                        continue
                    base = name.name.casefold()
                    if not base.startswith(
                        ("license", "copying", "notice", "copyright", "authors")
                    ) and (
                        not isinstance(license_file, str)
                        or name.as_posix() != f"{root}/{license_file}"
                    ):
                        continue
                    if member.size > 2 * 1024 * 1024:
                        raise ValueError(f"Cargo 通知が大きすぎます: {member.name}")
                    notice = archive.extractfile(member)
                    if notice is None:
                        raise ValueError(f"Cargo 通知を読み込めません: {member.name}")
                    with notice:
                        content = notice.read().decode("utf-8")
                    output.write(f"--- {member.name} ---\n{content}\n")
                    count += 1
                if not count:
                    count = _cargo_upstream_notices(archive, source, sources, source_dir, output)
                if not count:
                    output.write("アーカイブ内に通知原文がなく、配布前の個別確認が必要です。\n")
                output.write("\n")


def _compiler_path() -> Path:
    windows = os.environ.get("WINDIR")
    if not windows:
        raise ValueError("Windows のシステムディレクトリを確認できません。")
    compiler = Path(windows) / "Microsoft.NET" / "Framework" / "v4.0.30319" / "csc.exe"
    if not compiler.is_file():
        raise ValueError(f"C# コンパイラーがありません: {compiler}")
    return compiler


def _inno_version(compiler: Path) -> str:
    import winreg

    uninstall = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (winreg.KEY_WOW64_32KEY, winreg.KEY_WOW64_64KEY):
            try:
                root = winreg.OpenKey(hive, uninstall, 0, winreg.KEY_READ | view)
            except FileNotFoundError:
                continue
            with root:
                for index in range(winreg.QueryInfoKey(root)[0]):
                    with winreg.OpenKey(root, winreg.EnumKey(root, index)) as entry:
                        try:
                            location, _ = winreg.QueryValueEx(entry, "InstallLocation")
                            version, _ = winreg.QueryValueEx(entry, "DisplayVersion")
                        except FileNotFoundError:
                            continue
                        if (
                            isinstance(location, str)
                            and isinstance(version, str)
                            and Path(location).resolve() == compiler.parent.resolve()
                        ):
                            return version
    raise ValueError(f"Inno Setup の登録版を確認できません: {compiler}")


def _find_inno() -> Path:
    locations = [
        Path(os.environ["LOCALAPPDATA"]) / "Programs" / "Inno Setup 6" / "ISCC.exe",
        Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"))
        / "Inno Setup 6"
        / "ISCC.exe",
    ]
    for location in locations:
        if location.is_file():
            return location
    raise ValueError("Inno Setup 6.7.3 の ISCC.exe がありません。")


def _assemble_bundle(
    distribution: Path,
    stage: Path,
    snapshot: dict[str, str],
    sources: list[Source],
    source_dir: Path,
) -> None:
    for path in distribution.rglob("*"):
        _reject_link(path, distribution)
    stage.mkdir()
    shutil.copytree(distribution, stage / "app")
    vc_redist = _vc_redist_source(sources)
    redist_path = stage / VC_REDIST_STAGE_PATH
    redist_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source_dir / vc_redist.filename, redist_path)
    for name in REQUIRED_ROOT_FILES:
        source = ROOT / name if name == "LICENSE" else ROOT / "packaging" / name
        shutil.copyfile(source, stage / name)
    for name in snapshot:
        if name.startswith("packaging/licenses/"):
            destination = stage / name.removeprefix("packaging/")
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, destination)
    write_qt_notices(sources, source_dir, stage / "licenses" / "Qt-third-party-notices.txt")
    write_cargo_notices(sources, source_dir, stage / "licenses" / "Rust-third-party-notices.txt")
    icon = ROOT / "src" / "building_manager_mini" / "assets" / "building-manager-mini.ico"
    subprocess.run(
        [
            str(_compiler_path()),
            "/nologo",
            "/codepage:65001",
            "/target:winexe",
            "/platform:x64",
            "/optimize+",
            f"/win32icon:{icon}",
            f"/out:{stage / f'{APP_NAME}.exe'}",
            str(LAUNCHER),
        ],
        cwd=ROOT,
        check=True,
    )


def _require_current_distribution(distribution: Path, working: Path) -> None:
    run_directory = distribution.parent
    if (
        distribution.name != APP_NAME
        or run_directory.parent != working
        or not re.fullmatch(rf"{re.escape(APP_NAME)}-[0-9a-f]{{32}}", run_directory.name)
        or not distribution.is_dir()
        or (run_directory / ".build-in-progress").exists()
    ):
        raise ValueError("今回完了した PyInstaller の成果物ではありません。")


def write_source_archive(
    destination: Path, snapshot: dict[str, str], sources: list[Source], source_dir: Path
) -> None:
    expected = dict(snapshot)
    for source in sources:
        name = f"packaging/dependency-sources/{source.filename}"
        if name in expected:
            raise ValueError(f"ソースアーカイブの名前が重複しています: {name}")
        expected[name] = source.sha256
    with zipfile.ZipFile(destination, "x", allowZip64=True) as archive:
        for name in sorted(snapshot):
            archive.write(ROOT / name, name, compress_type=zipfile.ZIP_DEFLATED)
        for source in sources:
            archive.write(
                source_dir / source.filename,
                f"packaging/dependency-sources/{source.filename}",
                compress_type=zipfile.ZIP_STORED,
            )
    with zipfile.ZipFile(destination) as archive:
        if len(archive.namelist()) != len(expected) or set(archive.namelist()) != set(expected):
            raise ValueError("ソースアーカイブの内容が許可リストと一致しません。")
        for name, digest in expected.items():
            with archive.open(name) as stream:
                if _sha256_stream(stream) != digest:
                    raise ValueError(f"ソースアーカイブの内容が一致しません: {name}")


def build(
    output_root: Path,
    source_dir: Path,
    *,
    verification_only: bool,
    personal_use: bool = False,
    inno_compiler: Path | None = None,
    ortools_wheel: Path | None = None,
    ortools_build_manifest: Path | None = None,
) -> Path:
    if verification_only and personal_use:
        raise ValueError("検証用と自己利用版は同時に指定できません。")
    mode = "verification" if verification_only else "personal-use" if personal_use else "release"
    audit, sandbox_validation, sources = read_sources()
    if mode == "release":
        if audit != "complete":
            raise ValueError("対応ソースの監査が未完了です。配布用ビルドはできません。")
        if read_shift_audit_status() != "complete":
            raise ValueError("シフト関連依存の監査が未完了です。配布用ビルドはできません。")
        if sandbox_validation != "complete":
            raise ValueError("Sandbox / VM 検証が未完了です。配布用ビルドはできません。")
    snapshot = snapshot_source_files()
    verify_sources(sources, source_dir)
    sources.extend(read_cargo_sources(sources, source_dir))
    verify_sources(sources, source_dir)
    dependencies = verify_environment(
        sources,
        ortools_wheel=ortools_wheel,
        ortools_build_manifest=ortools_build_manifest,
    )
    ortools_native_binaries = (
        verify_ortools_build(ortools_wheel, ortools_build_manifest)
        if ortools_wheel is not None and ortools_build_manifest is not None
        else None
    )
    inno = (inno_compiler or _find_inno()).resolve()
    if not inno.is_file() or _inno_version(inno) != "6.7.3":
        raise ValueError("Inno Setup 6.7.3 が必要です。")
    vc_redist = _vc_redist_source(sources)
    version = _project_version()
    output_root = output_root.expanduser().resolve()
    output_root.mkdir(parents=True, exist_ok=True)
    run_directory = output_root / f"{APP_NAME}-{version}-{mode}-{uuid4().hex}"
    run_directory.mkdir()
    with ExitStack() as cleanup:
        cleanup.callback(shutil.rmtree, run_directory)
        marker = run_directory / ".build-in-progress"
        marker.touch(exist_ok=False)
        prefix = f"{APP_NAME}-{version}-{mode}"
        setup = run_directory / f"{prefix}-setup.exe"
        source_archive = run_directory / f"{prefix}-sources.zip"
        manifest_path = run_directory / f"{prefix}-manifest.json"
        with tempfile.TemporaryDirectory(prefix=".work-", dir=run_directory) as work:
            working = Path(work)
            distribution = build_windows.build(
                working, ortools_native_binaries=ortools_native_binaries
            )
            _require_current_distribution(distribution, working)
            normalize_msvcp_imports(distribution)
            stage = working / "bundle"
            _assemble_bundle(distribution, stage, snapshot, sources, source_dir)
            bundled = verify_bundle(
                stage,
                snapshot,
                vc_redist=vc_redist,
                ortools_native_binaries=ortools_native_binaries,
            )
            native_inventory = inventory_native_binaries(stage)
            subprocess.run(
                [
                    str(inno),
                    "/Q",
                    f"/DAppVersion={version}",
                    *(["/DVerificationOnly"] if verification_only else []),
                    *(["/DPersonalUse"] if personal_use else []),
                    f"/DOutputName={setup.stem}",
                    f"/DBundleDir={stage}",
                    f"/O{run_directory}",
                    str(INSTALLER),
                ],
                cwd=ROOT,
                check=True,
            )
            if not setup.is_file() or setup.stat().st_size == 0:
                raise ValueError("インストーラーの作成を確認できません。")
            write_source_archive(source_archive, snapshot, sources, source_dir)
            verify_sources(sources, source_dir)
            if snapshot_source_files() != snapshot:
                raise ValueError("ビルド中にソースが変更されました。")
        manifest = {
            "schema_version": 1,
            "build_type": "local-verification" if verification_only else mode,
            "source_audit": audit,
            "sandbox_validation": sandbox_validation,
            "application_version": version,
            "architecture": "windows-x64",
            "inno_setup": "6.7.3",
            "dependencies": dependencies,
            "dependency_sources": source_records(sources),
            "application_source_sha256": snapshot,
            "bundled_files_sha256": bundled,
            "native_binary_inventory": native_inventory,
            "setup_sha256": sha256_file(setup),
            "source_archive_sha256": sha256_file(source_archive),
        }
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        sums = run_directory / "SHA256SUMS.txt"
        sums.write_text(
            "".join(
                f"{sha256_file(path)}  {path.name}\n"
                for path in (setup, source_archive, manifest_path)
            ),
            encoding="ascii",
        )
        expected = {setup.name, source_archive.name, manifest_path.name, sums.name, marker.name}
        if {path.name for path in run_directory.iterdir()} != expected:
            raise ValueError("今回の成果物以外が出力先に含まれています。")
        marker.unlink()
        cleanup.pop_all()
    return run_directory


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--verification-only", action="store_true", help="配布禁止の検証用ビルド")
    modes.add_argument("--personal-use", action="store_true", help="本人限定・第三者への譲渡禁止")
    parser.add_argument("--source-dir", type=Path, default=SOURCE_DIRECTORY)
    parser.add_argument("--output-root", type=Path, default=ROOT / "dist" / "distribution")
    parser.add_argument("--inno-compiler", type=Path)
    parser.add_argument("--ortools-wheel", type=Path, required=True)
    parser.add_argument("--ortools-build-manifest", type=Path, required=True)
    args = parser.parse_args()
    try:
        destination = build(
            args.output_root,
            args.source_dir,
            verification_only=args.verification_only,
            personal_use=args.personal_use,
            inno_compiler=args.inno_compiler,
            ortools_wheel=args.ortools_wheel,
            ortools_build_manifest=args.ortools_build_manifest,
        )
    except (
        OSError,
        ValueError,
        RuntimeError,
        tarfile.TarError,
        subprocess.CalledProcessError,
    ) as error:
        print(f"配布資産のビルドに失敗しました: {error}", file=sys.stderr)
        return 1
    print(f"ビルドが完了しました: {destination}")
    if args.verification_only:
        print("検証用です。監査と Sandbox / VM 確認が終わるまで配布しないでください。")
    elif args.personal_use:
        print("自己利用版です。第三者への譲渡・Release への添付は禁止です。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
