from pathlib import Path
import sys
import os

from PyInstaller.utils.hooks import (
    collect_data_files,
    collect_dynamic_libs,
    collect_submodules,
    copy_metadata,
)

root = Path(SPECPATH).parent
sys.path.insert(0, str(root / "scripts"))
from build_windows import without_shift_application_entry_point

package = root / "src" / "meter_reading_mini"
common_package = root / "src" / "building_manager_mini"
work_log_package = root / "src" / "work_log_mini"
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
filtered_metadata_directory = Path(workpath) / "shift-filtered-metadata"
filtered_metadata_directory.mkdir(parents=True, exist_ok=True)
filtered_entry_points = filtered_metadata_directory / "entry_points.txt"
filtered_entry_points.write_text(
    without_shift_application_entry_point(
        (Path(application_metadata_source) / "entry_points.txt").read_text(encoding="utf-8")
    ),
    encoding="utf-8",
)
for name in sorted(application_metadata_files):
    source = Path(application_metadata_source) / name
    if not source.is_file():
        raise RuntimeError(f"アプリの配布メタデータがありません: {source}")
    if name == "entry_points.txt":
        source = filtered_entry_points
    datas.append((str(source), application_metadata_destination))

analysis = Analysis(
    [str(entry_point)],
    pathex=[str(root / "src")],
    binaries=[],
    datas=datas,
    hiddenimports=[
        "building_manager_mini.core.settings_service",
        "building_manager_mini.db.migrations",
        "building_manager_mini.db.settings_repository",
        "meter_reading_mini.app",
        "work_log_mini.app",
        "work_log_mini.core.journal_document",
        "work_log_mini.core.output_html",
        "work_log_mini.core.output_photos",
        "work_log_mini.core.output_service",
        "work_log_mini.core.photos",
        "work_log_mini.db.mail_repository",
        *collect_submodules("weasyprint"),
        *collect_submodules("tzdata.zoneinfo"),
    ],
    hookspath=[],
    runtime_hooks=[],
    excludes=[
        "shift_mini",
        "jpholiday",
        "ortools",
        "numpy",
        "pandas",
        "google.protobuf",
        "absl",
        "immutabledict",
        "dateutil",
        "openpyxl",
        "et_xmlfile",
    ],
    noarchive=False,
)
analysis.binaries += collect_dynamic_libs("PIL") + pango_binaries

excluded_names = {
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


def included(entry):
    destination = str(entry[0]).replace("\\", "/").lower()
    # ZIP manifest の版数取得が自動収集する開発環境のメタデータを除外する。
    if destination.startswith(f"{application_metadata_destination.lower()}/"):
        return destination.rsplit("/", 1)[-1] in {"entry_points.txt", "metadata"}
    return (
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
