"""Windows x64 用の隔離された PyInstaller ビルドを作成する。"""

from __future__ import annotations

import argparse
import configparser
import hashlib
import importlib.machinery
import os
import platform
import re
import shutil
import struct
import subprocess
import sys
import sysconfig
import tempfile
from contextlib import ExitStack
from email.parser import BytesHeaderParser
from importlib.metadata import version
from pathlib import Path
from uuid import uuid4

from PyInstaller.archive.readers import CArchiveReader

ROOT = Path(__file__).resolve().parents[1]
SPEC = ROOT / "packaging" / "building_manager_mini.spec"
APP_NAME = "building-manager-mini"
APP_DISTRIBUTION_NAME = "building-manager-mini"
APP_VERSION = version(APP_DISTRIBUTION_NAME)
PACKAGE = ROOT / "src" / "meter_reading_mini"
COMMON_PACKAGE = ROOT / "src" / "building_manager_mini"
INTERNAL = Path("_internal")
APP_ENTRY_POINTS = INTERNAL / f"building_manager_mini-{APP_VERSION}.dist-info" / "entry_points.txt"
APP_METADATA = APP_ENTRY_POINTS.with_name("METADATA")
METER_READING_ENTRY_POINT = "meter-reading = meter_reading_mini.app:register_application"
WORK_LOG_ENTRY_POINT = "work-log = work_log_mini.app:register_application"
SHIFT_ENTRY_POINT = "shift = shift_mini.app:register_application"
APPLICATION_ENTRY_POINT_GROUP = "building_manager_mini.application"
EXPECTED_APPLICATION_ENTRY_POINTS = {
    name.strip(): target.strip()
    for name, target in (
        METER_READING_ENTRY_POINT.split("=", maxsplit=1),
        WORK_LOG_ENTRY_POINT.split("=", maxsplit=1),
        SHIFT_ENTRY_POINT.split("=", maxsplit=1),
    )
}
WORK_LOG_SCHEMA = Path("db") / "schema.sql"
WORK_LOG_SCHEMA_V1 = Path("db") / "schema_v1.sql"
WORK_LOG_SCHEMA_V4 = Path("db") / "schema_v4.sql"
WORK_LOG_SCHEMA_V5 = Path("db") / "schema_v5.sql"
WORK_LOG_SCHEMA_V6 = Path("db") / "schema_v6.sql"
WORK_LOG_SCHEMA_V7 = Path("db") / "schema_v7.sql"
WORK_LOG_SCHEMA_V8 = Path("db") / "schema_v8.sql"
COMMON_PDF_FONT = Path("pdf_render") / "fonts" / "NotoSansJP[wght].ttf"
PIL_EXTENSION_SUFFIX = importlib.machinery.EXTENSION_SUFFIXES[0]
COMMON_RESOURCES = (
    Path("assets") / "building-manager-mini.ico",
    Path("assets") / "meter-reading.png",
    Path("assets") / "work-log.png",
    Path("assets") / "shift.png",
)
APP_RESOURCES = (
    *(
        Path("db") / name
        for name in (
            "schema.sql",
            "schema_v1.sql",
            "schema_v3.sql",
            "schema_v4.sql",
            "schema_v5.sql",
            "schema_v6.sql",
            "schema_v7.sql",
            "schema_v8.sql",
        )
    ),
    *(
        Path("core") / "mobile_reading_assets" / name
        for name in ("sheet.html", "sheet.css", "sheet.js")
    ),
)
SHIFT_RESOURCES = (
    Path("db") / "schema.sql",
    *(Path("db") / f"schema_v{version}.sql" for version in range(1, 7)),
)
REQUIRED_ORTOOLS_NATIVE_FILES = frozenset(
    {
        "ortools/.libs/ortools.dll",
        "ortools/sat/python/cp_model_helper.cp313-win_amd64.pyd",
    }
)
PANGO_DLL_NAMES = tuple(
    line.strip()
    for line in (ROOT / "packaging" / "pango-dlls.txt").read_text(encoding="utf-8").splitlines()
    if line.strip() and not line.startswith("#")
)
PANGO_REQUIRED_FILES = tuple(INTERNAL / name for name in PANGO_DLL_NAMES)
HASHED_MSVCP_PATTERN = re.compile(r"msvcp140-[0-9a-f]{32}\.dll", re.IGNORECASE)
REQUIRED_HASHED_MSVCP_FILES = tuple(
    INTERNAL / relative.name / path.name
    for relative in (Path("numpy.libs"), Path("pandas.libs"), Path("zopfli.libs"))
    for path in sorted((Path(sysconfig.get_path("platlib")) / relative).glob("*.dll"))
    if HASHED_MSVCP_PATTERN.fullmatch(path.name)
)
REQUIRED_FILES = (
    Path(f"{APP_NAME}.exe"),
    APP_ENTRY_POINTS,
    APP_METADATA,
    INTERNAL / "building_manager_mini" / "db" / "schema.sql",
    INTERNAL / "building_manager_mini" / "db" / "schema_v1.sql",
    *(INTERNAL / "building_manager_mini" / name for name in COMMON_RESOURCES),
    INTERNAL / "work_log_mini" / WORK_LOG_SCHEMA,
    INTERNAL / "work_log_mini" / WORK_LOG_SCHEMA_V1,
    INTERNAL / "work_log_mini" / "db" / "schema_v2.sql",
    INTERNAL / "work_log_mini" / "db" / "schema_v3.sql",
    INTERNAL / "work_log_mini" / WORK_LOG_SCHEMA_V4,
    INTERNAL / "work_log_mini" / WORK_LOG_SCHEMA_V5,
    INTERNAL / "work_log_mini" / WORK_LOG_SCHEMA_V6,
    INTERNAL / "work_log_mini" / WORK_LOG_SCHEMA_V7,
    INTERNAL / "work_log_mini" / WORK_LOG_SCHEMA_V8,
    INTERNAL / "shift_mini" / "db" / "schema.sql",
    *(INTERNAL / "shift_mini" / "db" / f"schema_v{version}.sql" for version in range(1, 7)),
    INTERNAL / "building_manager_mini" / COMMON_PDF_FONT,
    INTERNAL / "weasyprint" / "css" / "html5_ua.css",
    INTERNAL / "weasyprint" / "pdf" / "sRGB2014.icc",
    *PANGO_REQUIRED_FILES,
    *(INTERNAL / "meter_reading_mini" / name for name in APP_RESOURCES),
    *(INTERNAL / "shift_mini" / name for name in SHIFT_RESOURCES),
    INTERNAL / "tzdata" / "zoneinfo" / "Asia" / "Tokyo",
    INTERNAL / "tzdata" / "zoneinfo" / "America" / "New_York",
    INTERNAL / "PySide6" / "Qt6Charts.dll",
    INTERNAL / "PySide6" / "plugins" / "platforms" / "qwindows.dll",
    *(
        INTERNAL / "PIL" / f"{name}{PIL_EXTENSION_SUFFIX}"
        for name in ("_avif", "_imaging", "_imagingcms", "_imagingtk", "_webp")
    ),
)
REQUIRED_BACKUP_MODULES = frozenset(
    {
        "building_manager_mini.core.backup_bundle",
        "building_manager_mini.core.backup_restore_service",
        "building_manager_mini.core.legacy_restore",
        "building_manager_mini.core.timeutil",
        "building_manager_mini.db.backup_bundle",
        "building_manager_mini.db.backup_bundle_recovery",
        "building_manager_mini.db.backup_bundle_restore",
        "building_manager_mini.db.legacy_restore",
        "building_manager_mini.ui.backup_restore_dialog",
        "shift_mini.runtime",
    }
)
REQUIRED_RUNTIME_MODULES = frozenset(
    {
        "typing_extensions",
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
)
REQUIRED_PDF_MODULES = frozenset(
    {
        "building_manager_mini.pdf_render.weasy_renderer",
        "work_log_mini.pdf_render.diagnostic",
        "weasyprint",
        "weasyprint.css",
    }
)
REQUIRED_MAIL_MODULES = frozenset(
    {
        "work_log_mini.core.mail_contracts",
        "work_log_mini.core.mail_validation",
        "work_log_mini.db.mail_repository",
    }
)
REMOVED_BACKUP_MODULES = frozenset(
    {
        "meter_reading_mini.core.backup_restore_contracts",
        "meter_reading_mini.core.backup_restore_service",
        "meter_reading_mini.db.restore",
        "meter_reading_mini.ui.dialogs.backup_restore_dialog",
    }
)


def _validate_executable(path: Path) -> None:
    with path.open("rb") as executable:
        dos_header = executable.read(64)
        if len(dos_header) != 64 or dos_header[:2] != b"MZ":
            raise RuntimeError(f"実行可能ファイルの形式が不正です: {path}")
        pe_offset = struct.unpack_from("<I", dos_header, 60)[0]
        executable.seek(pe_offset)
        pe_header = executable.read(6)
    if len(pe_header) != 6 or pe_header[:4] != b"PE\0\0":
        raise RuntimeError(f"実行可能ファイルの形式が不正です: {path}")
    if struct.unpack_from("<H", pe_header, 4)[0] != 0x8664:
        raise RuntimeError(f"実行可能ファイルが Windows x64 用ではありません: {path}")


def _validate_distribution(
    directory: Path,
    *,
    ortools_native_binaries: dict[str, str] | None = None,
    require_hashed_msvcp: bool = True,
) -> None:
    missing = [name for name in REQUIRED_FILES if not (directory / name).is_file()]
    if missing:
        raise RuntimeError(f"実行時資産が不足しています: {', '.join(map(str, missing))}")

    entry_points = configparser.ConfigParser(interpolation=None)
    entry_points.read_string((directory / APP_ENTRY_POINTS).read_text(encoding="utf-8"))
    application_entry_points = (
        dict(entry_points.items(APPLICATION_ENTRY_POINT_GROUP))
        if entry_points.has_section(APPLICATION_ENTRY_POINT_GROUP)
        else {}
    )
    if application_entry_points != EXPECTED_APPLICATION_ENTRY_POINTS:
        raise RuntimeError(
            "配布用アプリ起動登録が不正です。検針・業務日誌・シフトの 3 アプリが必要です。"
        )

    metadata_directory = directory / APP_METADATA.parent
    metadata_files = {path.name for path in metadata_directory.iterdir()}
    if metadata_files != {APP_METADATA.name, APP_ENTRY_POINTS.name}:
        raise RuntimeError(f"実行時メタデータに不要な項目があります: {metadata_directory}")
    metadata = BytesHeaderParser().parsebytes((directory / APP_METADATA).read_bytes())
    if metadata.get("Version") != APP_VERSION:
        raise RuntimeError("ZIP の作成に必要なアプリ版が配布メタデータと一致しません。")

    executable = directory / f"{APP_NAME}.exe"
    _validate_executable(executable)
    modules = set(CArchiveReader(str(executable)).open_embedded_archive("PYZ.pyz").toc)
    internal = directory / INTERNAL
    missing_modules = sorted(REQUIRED_BACKUP_MODULES - modules)
    removed_modules = sorted(REMOVED_BACKUP_MODULES & modules)
    if missing_modules or removed_modules:
        raise RuntimeError(
            f"バックアップ・復元モジュールの収録が不正です: "
            f"不足={missing_modules}、廃止済み={removed_modules}"
        )
    missing_runtime_modules = sorted(REQUIRED_RUNTIME_MODULES - modules)
    if missing_runtime_modules:
        raise RuntimeError(f"実行時モジュールが不足しています: {missing_runtime_modules}")
    missing_pdf_modules = sorted(REQUIRED_PDF_MODULES - modules)
    if missing_pdf_modules:
        raise RuntimeError(f"PDF 診断・組版モジュールが不足しています: {missing_pdf_modules}")
    missing_mail_modules = sorted(REQUIRED_MAIL_MODULES - modules)
    if missing_mail_modules:
        raise RuntimeError(f"メール送付 DB モジュールが不足しています: {missing_mail_modules}")
    required_runtime_native_files = (
        internal / "ortools" / ".libs" / "ortools.dll",
        internal
        / "ortools"
        / "sat"
        / "python"
        / f"cp_model_helper{importlib.machinery.EXTENSION_SUFFIXES[0]}",
    )
    missing_runtime_native_files = [
        path.relative_to(internal).as_posix()
        for path in required_runtime_native_files
        if not path.is_file()
    ]
    if missing_runtime_native_files:
        raise RuntimeError(
            f"OR-Tools の実行時ネイティブ資産がありません: {missing_runtime_native_files}"
        )
    if require_hashed_msvcp:
        missing_hashed_msvcp_files = [
            path.relative_to(internal).as_posix()
            for relative in REQUIRED_HASHED_MSVCP_FILES
            if not (path := directory / relative).is_file()
        ]
        if missing_hashed_msvcp_files:
            raise RuntimeError(
                f"NumPy 等の実行時ネイティブ資産がありません: {missing_hashed_msvcp_files}"
            )
    if ortools_native_binaries is not None:
        expected_native_paths = set(ortools_native_binaries)
        packaged_native_paths = {
            path.relative_to(internal).as_posix()
            for package in ("ortools", "pybind11_abseil")
            for path in (internal / package).rglob("*")
            if path.is_file() and path.suffix.casefold() in {".dll", ".pyd"}
        }
        unexpected_native_paths = sorted(packaged_native_paths - expected_native_paths)
        if unexpected_native_paths:
            raise RuntimeError(
                f"自前 OR-Tools wheel にないネイティブ資産を検出しました: {unexpected_native_paths}"
            )
        required_native_paths = REQUIRED_ORTOOLS_NATIVE_FILES
        for name in sorted(required_native_paths):
            if name not in expected_native_paths:
                raise RuntimeError(f"自前 OR-Tools の必須ネイティブ記録がありません: {name}")
        for name, expected_digest in ortools_native_binaries.items():
            path = internal.joinpath(*Path(name).parts)
            if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() != expected_digest:
                raise RuntimeError(f"自前 OR-Tools のネイティブ資産が一致しません: {name}")
        missing_required = sorted(
            name
            for name in required_native_paths
            if not (internal.joinpath(*Path(name).parts)).is_file()
        )
        if missing_required:
            raise RuntimeError(
                f"自前 OR-Tools の必須ネイティブ資産がありません: {missing_required}"
            )

    for name in COMMON_RESOURCES:
        bundled = directory / INTERNAL / "building_manager_mini" / name
        if bundled.read_bytes() != (COMMON_PACKAGE / name).read_bytes():
            raise RuntimeError(f"実行時資産が現在のソースと一致しません: {bundled}")

    for name in APP_RESOURCES:
        bundled = directory / INTERNAL / "meter_reading_mini" / name
        if bundled.read_bytes() != (PACKAGE / name).read_bytes():
            raise RuntimeError(f"実行時資産が現在のソースと一致しません: {bundled}")

    shift_package = ROOT / "src" / "shift_mini"
    for name in SHIFT_RESOURCES:
        bundled = directory / INTERNAL / "shift_mini" / name
        if bundled.read_bytes() != (shift_package / name).read_bytes():
            raise RuntimeError(f"実行時資産が現在のソースと一致しません: {bundled}")

    bundled_font = directory / INTERNAL / "building_manager_mini" / COMMON_PDF_FONT
    source_font = ROOT / "src" / "building_manager_mini" / COMMON_PDF_FONT
    if bundled_font.read_bytes() != source_font.read_bytes():
        raise RuntimeError(f"PDF 用フォントが現在のソースと一致しません: {bundled_font}")

    common_schema = directory / INTERNAL / "building_manager_mini" / "db" / "schema.sql"
    if common_schema.read_bytes() != (COMMON_PACKAGE / "db" / "schema.sql").read_bytes():
        raise RuntimeError(f"実行時資産が現在のソースと一致しません: {common_schema}")
    common_schema_v1 = directory / INTERNAL / "building_manager_mini" / "db" / "schema_v1.sql"
    if common_schema_v1.read_bytes() != (COMMON_PACKAGE / "db" / "schema_v1.sql").read_bytes():
        raise RuntimeError(f"実行時資産が現在のソースと一致しません: {common_schema_v1}")
    work_log_schema = directory / INTERNAL / "work_log_mini" / WORK_LOG_SCHEMA
    if (
        work_log_schema.read_bytes()
        != (ROOT / "src" / "work_log_mini" / WORK_LOG_SCHEMA).read_bytes()
    ):
        raise RuntimeError(f"実行時資産が現在のソースと一致しません: {work_log_schema}")
    work_log_schema_v1 = directory / INTERNAL / "work_log_mini" / WORK_LOG_SCHEMA_V1
    if (
        work_log_schema_v1.read_bytes()
        != (ROOT / "src" / "work_log_mini" / WORK_LOG_SCHEMA_V1).read_bytes()
    ):
        raise RuntimeError(f"実行時資産が現在のソースと一致しません: {work_log_schema_v1}")
    work_log_schema_v2 = directory / INTERNAL / "work_log_mini" / "db" / "schema_v2.sql"
    source_work_log_schema_v2 = ROOT / "src" / "work_log_mini" / "db" / "schema_v2.sql"
    if work_log_schema_v2.read_bytes() != source_work_log_schema_v2.read_bytes():
        raise RuntimeError(f"実行時資産が現在のソースと一致しません: {work_log_schema_v2}")
    work_log_schema_v3 = directory / INTERNAL / "work_log_mini" / "db" / "schema_v3.sql"
    source_work_log_schema_v3 = ROOT / "src" / "work_log_mini" / "db" / "schema_v3.sql"
    if work_log_schema_v3.read_bytes() != source_work_log_schema_v3.read_bytes():
        raise RuntimeError(f"実行時資産が現在のソースと一致しません: {work_log_schema_v3}")
    work_log_schema_v4 = directory / INTERNAL / "work_log_mini" / WORK_LOG_SCHEMA_V4
    source_work_log_schema_v4 = ROOT / "src" / "work_log_mini" / WORK_LOG_SCHEMA_V4
    if work_log_schema_v4.read_bytes() != source_work_log_schema_v4.read_bytes():
        raise RuntimeError(f"実行時資産が現在のソースと一致しません: {work_log_schema_v4}")
    work_log_schema_v5 = directory / INTERNAL / "work_log_mini" / WORK_LOG_SCHEMA_V5
    source_work_log_schema_v5 = ROOT / "src" / "work_log_mini" / WORK_LOG_SCHEMA_V5
    if work_log_schema_v5.read_bytes() != source_work_log_schema_v5.read_bytes():
        raise RuntimeError(f"実行時資産が現在のソースと一致しません: {work_log_schema_v5}")
    work_log_schema_v6 = directory / INTERNAL / "work_log_mini" / WORK_LOG_SCHEMA_V6
    source_work_log_schema_v6 = ROOT / "src" / "work_log_mini" / WORK_LOG_SCHEMA_V6
    if work_log_schema_v6.read_bytes() != source_work_log_schema_v6.read_bytes():
        raise RuntimeError(f"実行時資産が現在のソースと一致しません: {work_log_schema_v6}")
    work_log_schema_v7 = directory / INTERNAL / "work_log_mini" / WORK_LOG_SCHEMA_V7
    source_work_log_schema_v7 = ROOT / "src" / "work_log_mini" / WORK_LOG_SCHEMA_V7
    if work_log_schema_v7.read_bytes() != source_work_log_schema_v7.read_bytes():
        raise RuntimeError(f"実行時資産が現在のソースと一致しません: {work_log_schema_v7}")
    work_log_schema_v8 = directory / INTERNAL / "work_log_mini" / WORK_LOG_SCHEMA_V8
    source_work_log_schema_v8 = ROOT / "src" / "work_log_mini" / WORK_LOG_SCHEMA_V8
    if work_log_schema_v8.read_bytes() != source_work_log_schema_v8.read_bytes():
        raise RuntimeError(f"実行時資産が現在のソースと一致しません: {work_log_schema_v8}")

    for path in directory.rglob("*"):
        if not path.is_file():
            continue
        name = path.name.casefold()
        if (
            name.endswith(
                (".db", ".db-wal", ".db-shm", ".db-journal", ".sqlite", ".sqlite3", ".bak")
            )
            or re.search(r"\.log(?:\.\d+)?$", name)
            or name == "ui_settings.json"
            or (name.startswith("meter_reading_") and name.endswith((".html", ".json")))
            or any(
                part.casefold() in {"backups", "logs"} for part in path.relative_to(directory).parts
            )
        ):
            raise RuntimeError(f"業務データの可能性があるファイルを検出しました: {path}")


def _require_windows_x64() -> None:
    if (
        sys.platform != "win32"
        or platform.machine().casefold() not in {"amd64", "x86_64"}
        or struct.calcsize("P") != 8
    ):
        raise RuntimeError("ビルドには Windows x64 の Python が必要です。")


def _find_pango_dll_directory() -> Path:
    configured = os.environ.get("WEASYPRINT_DLL_DIRECTORIES", "")
    candidates = [Path(value) for value in configured.split(os.pathsep) if value]
    candidates.append(Path(r"C:\msys64\ucrt64\bin"))
    checked: set[Path] = set()
    for candidate in candidates:
        resolved = candidate.expanduser().resolve()
        if resolved in checked:
            continue
        checked.add(resolved)
        if all((resolved / name).is_file() for name in PANGO_DLL_NAMES):
            return resolved
    raise RuntimeError(
        "MSYS2 UCRT64 の Pango DLL 一式がありません。"
        " WEASYPRINT_DLL_DIRECTORIES に UCRT64 の bin を指定してください。"
    )


def build(output_root: Path, *, ortools_native_binaries: dict[str, str] | None = None) -> Path:
    _require_windows_x64()
    pango_directory = _find_pango_dll_directory()
    output_root = output_root.expanduser().resolve()
    output_root.mkdir(parents=True, exist_ok=True)
    run_directory = output_root / f"{APP_NAME}-{uuid4().hex}"
    run_directory.mkdir()
    with ExitStack() as cleanup:
        cleanup.callback(shutil.rmtree, run_directory)
        marker = run_directory / ".build-in-progress"
        marker.touch(exist_ok=False)
        with tempfile.TemporaryDirectory(prefix=".pyinstaller-work-", dir=output_root) as temporary:
            previous_pango_directories = os.environ.get("WEASYPRINT_DLL_DIRECTORIES")
            os.environ["WEASYPRINT_DLL_DIRECTORIES"] = str(pango_directory)
            try:
                subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "PyInstaller",
                        "--noconfirm",
                        "--distpath",
                        str(run_directory),
                        "--workpath",
                        str(Path(temporary) / "work"),
                        str(SPEC),
                    ],
                    cwd=ROOT,
                    check=True,
                )
            finally:
                if previous_pango_directories is None:
                    os.environ.pop("WEASYPRINT_DLL_DIRECTORIES", None)
                else:
                    os.environ["WEASYPRINT_DLL_DIRECTORIES"] = previous_pango_directories
            distribution = run_directory / APP_NAME
            _validate_distribution(distribution, ortools_native_binaries=ortools_native_binaries)
        marker.unlink()
        cleanup.pop_all()
    return distribution


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output-root",
        type=Path,
        default=ROOT / "dist" / "pyinstaller",
        help="ビルドごとに新しい成果物ディレクトリを作る親ディレクトリ",
    )
    args = parser.parse_args()
    try:
        destination = build(args.output_root)
    except (OSError, RuntimeError, subprocess.CalledProcessError) as error:
        print(f"ビルドに失敗しました: {error}", file=sys.stderr)
        return 1
    print(f"ビルドが完了しました: {destination / f'{APP_NAME}.exe'}")
    print("これは開発検証用です。配布には法的監査とインストール検証が必要です。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
