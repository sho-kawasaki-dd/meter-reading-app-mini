import os
from pathlib import Path

from PyInstaller.utils.hooks import (
    collect_all,
    collect_data_files,
    collect_dynamic_libs,
    collect_submodules,
)

root = Path(SPECPATH).parents[1]
prototype = root / "prototypes" / "sh_phase0"
variant = os.environ["SH_PHASE0_VARIANT"]
if variant not in {"A", "B", "C"}:
    raise RuntimeError(f"不明な試作構成です: {variant}")

entry_point = prototype / "exe_entry.py"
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
    pango_binaries.append((str(source), "."))

datas = collect_data_files("weasyprint", include_py_files=False)
binaries = collect_dynamic_libs("PIL") + pango_binaries
hiddenimports = [
    "prototypes.sh_phase0.checker",
    "prototypes.sh_phase0.coexistence_spike",
    "prototypes.sh_phase0.problem",
    "prototypes.sh_phase0.scenario",
    *collect_submodules("weasyprint"),
]
if variant in {"B", "C"}:
    hiddenimports.append("prototypes.sh_phase0.solver_spike")
    ortools_datas, ortools_binaries, ortools_hiddenimports = collect_all("ortools")
    datas += ortools_datas
    binaries += ortools_binaries
    hiddenimports += ortools_hiddenimports
if variant == "C":
    for package_name in ("jpholiday", "openpyxl"):
        package_datas, package_binaries, package_hiddenimports = collect_all(package_name)
        datas += package_datas
        binaries += package_binaries
        hiddenimports += package_hiddenimports

excluded_modules = [
    "matplotlib",
    "scipy",
    "sklearn",
]
if variant == "A":
    excluded_modules.extend(
        [
            "ortools",
            "numpy",
            "pandas",
            "protobuf",
            "google.protobuf",
            "jpholiday",
            "openpyxl",
        ]
    )
elif variant == "B":
    excluded_modules.extend(["jpholiday", "openpyxl"])

analysis = Analysis(
    [str(entry_point)],
    pathex=[str(root)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=excluded_modules,
    noarchive=False,
)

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
duplicate_ortools_dll_names = {
    "abseil_dll.dll",
    "bz2.dll",
    "highs.dll",
    "libprotobuf.dll",
    "libscip.dll",
    "libutf8_validity.dll",
    "re2.dll",
}


def included(entry):
    destination = str(entry[0]).replace("\\", "/").lower()
    parts = destination.split("/")
    if (
        variant in {"B", "C"}
        and len(parts) == 1
        and parts[0] in duplicate_ortools_dll_names
    ):
        return False
    return destination.rsplit("/", 1)[-1] not in excluded_names and not destination.startswith(
        excluded_directories
    )


analysis.binaries = [entry for entry in analysis.binaries if included(entry)]
analysis.datas = [entry for entry in analysis.datas if included(entry)]
pyz = PYZ(analysis.pure)
exe = EXE(
    pyz,
    analysis.scripts,
    [],
    exclude_binaries=True,
    name=f"sh-phase0-{variant}",
    console=True,
    upx=False,
)
coll = COLLECT(
    exe,
    analysis.binaries,
    analysis.datas,
    strip=False,
    upx=False,
    name=f"sh-phase0-{variant}",
)
