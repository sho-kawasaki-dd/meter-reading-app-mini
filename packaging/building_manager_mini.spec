from pathlib import Path
import sys
import os
import re

from PyInstaller.utils.hooks import (
    collect_data_files,
    collect_dynamic_libs,
    collect_all,
    collect_submodules,
    copy_metadata,
)

root = Path(SPECPATH).parent
sys.path.insert(0, str(root / "scripts"))

package = root / "src" / "meter_reading_mini"
common_package = root / "src" / "building_manager_mini"
work_log_package = root / "src" / "work_log_mini"
shift_package = root / "src" / "shift_mini"
entry_point = root / "src" / "building_manager_mini" / "__main__.py"
pango_dll_directory = Path(os.environ["WEASYPRINT_DLL_DIRECTORIES"])
pango_dll_names = tuple(
    line.strip()
    for line in (root / "packaging" / "pango-dlls.txt").read_text(encoding="utf-8").splitlines()
    if line.strip() and not line.startswith("#")
)
pango_binaries = []
for name in pango_dll_names:
    source = pango_dll_directory / name
    if not source.is_file():
        raise RuntimeError(f"MSYS2 UCRT64 の DLL がありません: {source}")
    pango_binaries.append((name, str(source), "BINARY"))

datas = [
    *[
        (
            str(common_package / "assets" / name),
            str(Path("building_manager_mini") / "assets"),
        )
        for name in (
            "building-manager-mini.ico",
            "meter-reading.png",
            "work-log.png",
            "shift.png",
        )
    ],
    (
        str(common_package / "db" / "schema.sql"),
        str(Path("building_manager_mini") / "db"),
    ),
    (
        str(common_package / "db" / "schema_v1.sql"),
        str(Path("building_manager_mini") / "db"),
    ),
    (
        str(work_log_package / "db" / "schema.sql"),
        str(Path("work_log_mini") / "db"),
    ),
    (
        str(work_log_package / "db" / "schema_v1.sql"),
        str(Path("work_log_mini") / "db"),
    ),
    (
        str(work_log_package / "db" / "schema_v2.sql"),
        str(Path("work_log_mini") / "db"),
    ),
    (
        str(work_log_package / "db" / "schema_v3.sql"),
        str(Path("work_log_mini") / "db"),
    ),
    (
        str(work_log_package / "db" / "schema_v4.sql"),
        str(Path("work_log_mini") / "db"),
    ),
    (
        str(work_log_package / "db" / "schema_v5.sql"),
        str(Path("work_log_mini") / "db"),
    ),
    (
        str(work_log_package / "db" / "schema_v6.sql"),
        str(Path("work_log_mini") / "db"),
    ),
    (
        str(work_log_package / "db" / "schema_v7.sql"),
        str(Path("work_log_mini") / "db"),
    ),
    (
        str(work_log_package / "db" / "schema_v8.sql"),
        str(Path("work_log_mini") / "db"),
    ),
    *[
        (str(package / "db" / name), str(Path("meter_reading_mini") / "db"))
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
    ],
    *[
        (str(shift_package / "db" / name), str(Path("shift_mini") / "db"))
        for name in ("schema.sql", *(f"schema_v{version}.sql" for version in range(1, 7)))
    ],
]
datas += [
    (
        str(package / "core" / "mobile_reading_assets" / name),
        str(Path("meter_reading_mini") / "core" / "mobile_reading_assets"),
    )
    for name in ("sheet.html", "sheet.css", "sheet.js")
]
datas += collect_data_files("tzdata")
datas += collect_data_files("weasyprint", include_py_files=False)
datas += [
    (
        str(common_package / "pdf_render" / "fonts" / "NotoSansJP[wght].ttf"),
        str(Path("building_manager_mini") / "pdf_render" / "fonts"),
    )
]
application_metadata = copy_metadata("building-manager-mini")
if len(application_metadata) != 1:
    raise RuntimeError("building-manager-mini の配布メタデータを一つに特定できません。")
application_metadata_source, application_metadata_destination = application_metadata[0]
application_metadata_files = {"entry_points.txt", "METADATA"}
for name in sorted(application_metadata_files):
    source = Path(application_metadata_source) / name
    if not source.is_file():
        raise RuntimeError(f"アプリの配布メタデータがありません: {source}")
    datas.append((str(source), application_metadata_destination))

shift_dependency_datas = []
shift_dependency_binaries = collect_dynamic_libs("ortools")
shift_dependency_hiddenimports = collect_submodules("ortools.sat")
for dependency in (
    "google.protobuf",
    "absl",
    "immutabledict",
    "dateutil",
    "jpholiday",
    "openpyxl",
    "et_xmlfile",
):
    dependency_datas, dependency_binaries, dependency_hiddenimports = collect_all(dependency)
    shift_dependency_datas.extend(
        entry
        for entry in dependency_datas
        if not any(part.casefold().endswith(".dist-info") for part in Path(entry[1]).parts)
    )
    shift_dependency_binaries.extend(dependency_binaries)
    shift_dependency_hiddenimports.extend(dependency_hiddenimports)
datas.extend(shift_dependency_datas)

analysis = Analysis(
    [str(entry_point)],
    pathex=[str(root / "src")],
    binaries=shift_dependency_binaries,
    datas=datas,
    hiddenimports=[
        "building_manager_mini.core.settings_service",
        "building_manager_mini.db.migrations",
        "building_manager_mini.db.settings_repository",
        "meter_reading_mini.app",
        *collect_submodules("meter_reading_mini.public_api"),
        "work_log_mini.app",
        "shift_mini.app",
        *collect_submodules("shift_mini"),
        "work_log_mini.core.journal_document",
        "work_log_mini.core.output_html",
        "work_log_mini.core.output_photos",
        "work_log_mini.core.output_service",
        "work_log_mini.core.photos",
        "work_log_mini.db.mail_repository",
        *shift_dependency_hiddenimports,
        *collect_submodules("weasyprint"),
        *collect_submodules("tzdata.zoneinfo"),
    ],
    # dev 依存の pytest が PyInstaller hook 経由で同梱されないようにする。
    excludes=[
        "pytest",
        "_pytest",
        "pluggy",
        "iniconfig",
        "py",
        "pygments",
        "colorama",
    ],
    hookspath=[],
    runtime_hooks=[],
    noarchive=False,
)
analysis.binaries += collect_dynamic_libs("PIL") + pango_binaries

excluded_names = {
    "_imagingft.cp313-win_amd64.pyd",
    "api-ms-win-core-fibers-l1-1-0.dll",
    "qt6pdf.dll",
    "qt6qml.dll",
    "qt6qmlmeta.dll",
    "qt6qmlmodels.dll",
    "qt6qmlworkerscript.dll",
    "qt6quick.dll",
    "qt6virtualkeyboard.dll",
    "qt6network.dll",
    "qtnetwork.pyd",
    "opengl32sw.dll",
    "qpdf.dll",
    "qicns.dll",
    "qtga.dll",
    "qtiff.dll",
    "qwbmp.dll",
    "qwebp.dll",
    "qdirect2d.dll",
    "qminimal.dll",
    "qoffscreen.dll",
}
excluded_directories = (
    "pyside6/translations/",
    "pyside6/plugins/tls/",
    "pyside6/plugins/networkinformation/",
    "pyside6/plugins/generic/",
    "pyside6/plugins/platforminputcontexts/",
)
runtime_metadata_directory = "pydantic-2.14.1.dist-info"


def is_app_local_microsoft_runtime(filename):
    name = filename.rsplit("/", 1)[-1].casefold()
    return (
        name == "ucrtbase.dll"
        or name.startswith("api-ms-win-crt-")
        or re.fullmatch(r"(?:msvcp140(?:_[12])?|vcruntime140(?:_[12])?)\.dll", name)
        is not None
        or re.fullmatch(r"msvcp140-[0-9a-f]{32}\.dll", name) is not None
    )


def included(entry):
    destination = str(entry[0]).replace("\\", "/").lower()
    # PyInstaller hooks が集める metadata は、アプリと実行時に使う Pydantic だけを残す。
    if destination.startswith(f"{application_metadata_destination.lower()}/"):
        return destination.rsplit("/", 1)[-1] in {"entry_points.txt", "metadata"}
    if any(part.endswith(".dist-info") for part in destination.split("/")):
        return runtime_metadata_directory in destination.split("/")
    return (
        not is_app_local_microsoft_runtime(destination)
        and
        destination.rsplit("/", 1)[-1] not in excluded_names
        and not destination.startswith(excluded_directories)
    )


analysis.binaries = [entry for entry in analysis.binaries if included(entry)]
analysis.datas = [entry for entry in analysis.datas if included(entry)]
# ZIP・旧単体のバックアップ／復元モジュールは通常 import で PYZ に収録し、build_windows.py で照合する。
pyz = PYZ(analysis.pure)
exe = EXE(
    pyz,
    analysis.scripts,
    [],
    icon=str(common_package / "assets" / "building-manager-mini.ico"),
    exclude_binaries=True,
    name="building-manager-mini",
    console=False,
    upx=False,
)
coll = COLLECT(
    exe,
    analysis.binaries,
    analysis.datas,
    strip=False,
    upx=False,
    name="building-manager-mini",
)
