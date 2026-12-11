"""5.9 の PyInstaller A/B/C 試作をビルド・起動・採寸する。"""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import io
import json
import os
import platform
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
PROTOTYPE = ROOT / "prototypes" / "sh_phase0"
SPEC = PROTOTYPE / "pyinstaller_spike.spec"
ISS = PROTOTYPE / "installer_spike.iss"
VARIANTS = ("A", "B", "C")
NATIVE_SUFFIXES = {".dll", ".pyd"}
DUPLICATE_ORTOOLS_DLL_NAMES = {
    "abseil_dll.dll",
    "bz2.dll",
    "highs.dll",
    "libprotobuf.dll",
    "libscip.dll",
    "libutf8_validity.dll",
    "re2.dll",
}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(f"{path.suffix}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def _print_json(payload: dict[str, object]) -> None:
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def _directory_size(directory: Path) -> int:
    return sum(path.stat().st_size for path in directory.rglob("*") if path.is_file())


def _package_breakdown(directory: Path) -> dict[str, int]:
    breakdown: dict[str, int] = {}
    for path in directory.rglob("*"):
        if not path.is_file():
            continue
        relative = path.relative_to(directory)
        if len(relative.parts) > 1 and relative.parts[0].lower() == "_internal":
            package_name = relative.parts[1]
        else:
            package_name = "root"
        breakdown[package_name] = breakdown.get(package_name, 0) + path.stat().st_size
    return dict(sorted(breakdown.items(), key=lambda item: (-item[1], item[0])))


def _bundle_path(variant_root: Path, variant: str) -> Path:
    return variant_root / variant / f"dist-{variant}" / f"sh-phase0-{variant}"


def _find_inno(compiler: Path | None) -> Path:
    if compiler is not None:
        candidate = compiler.resolve()
    else:
        candidates = (
            Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Inno Setup 6" / "ISCC.exe",
            Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"))
            / "Inno Setup 6"
            / "ISCC.exe",
        )
        candidate = next((path for path in candidates if path.is_file()), Path())
    if not candidate.is_file():
        raise FileNotFoundError("Inno Setup 6.7.3 の ISCC.exe が見つかりません")
    return candidate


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
    raise RuntimeError(f"Inno Setup の登録版を確認できません: {compiler}")


def _build_variant(output_root: Path, variant: str) -> Path:
    variant_root = output_root / variant
    work_root = variant_root / "work"
    dist_root = variant_root / f"dist-{variant}"
    if variant_root.exists():
        raise FileExistsError(f"新しい出力先が必要です: {variant_root}")
    variant_root.mkdir(parents=True)
    environment = os.environ.copy()
    environment["SH_PHASE0_VARIANT"] = variant
    subprocess.run(
        [
            sys.executable,
            "-m",
            "PyInstaller",
            "--noconfirm",
            "--clean",
            "--distpath",
            str(dist_root),
            "--workpath",
            str(work_root),
            str(SPEC),
        ],
        cwd=ROOT,
        env=environment,
        check=True,
    )
    bundle = _bundle_path(output_root, variant)
    executable = bundle / f"sh-phase0-{variant}.exe"
    if not executable.is_file():
        raise RuntimeError(f"{variant} の試作 exe がありません: {executable}")
    return bundle


def _build_installer(
    compiler: Path,
    output_root: Path,
    bundle: Path,
    variant: str,
) -> Path:
    installer_output = output_root / variant / "installer"
    installer_output.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            str(compiler),
            "/Q",
            f"/DVariant={variant}",
            f"/DBundleDir={bundle}",
            f"/DOutputDir={installer_output}",
            str(ISS),
        ],
        cwd=ROOT,
        check=True,
    )
    installer = installer_output / f"sh-phase0-{variant}-setup.exe"
    if not installer.is_file():
        raise RuntimeError(f"{variant} のインストーラーがありません: {installer}")
    return installer


def _native_dependency_map(bundle: Path) -> dict[str, object]:
    try:
        import pefile
    except ImportError as exc:
        raise RuntimeError("PE 依存関係の解析に PyInstaller の pefile が必要です") from exc

    candidates = sorted(
        path
        for path in bundle.rglob("*")
        if path.is_file()
        and path.suffix.lower() in NATIVE_SUFFIXES
        and (
            "ortools" in str(path).lower()
            or path.name.lower() in {"libscip.dll", "highs.dll", "libprotobuf.dll"}
        )
    )
    by_filename: dict[str, list[Path]] = {}
    for path in bundle.rglob("*"):
        if path.is_file():
            by_filename.setdefault(path.name.lower(), []).append(path)
    records = []
    for path in candidates:
        pe = pefile.PE(str(path), fast_load=True)
        pe.parse_data_directories(
            directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_IMPORT"]]
        )
        imports = sorted(
            {
                entry.dll.decode("ascii", errors="replace")
                for entry in getattr(pe, "DIRECTORY_ENTRY_IMPORT", ())
            }
        )
        records.append(
            {
                "path": path.relative_to(bundle).as_posix(),
                "imports": imports,
                "bundled_imports": {
                    name: [
                        match.relative_to(bundle).as_posix()
                        for match in by_filename.get(name.lower(), [])
                    ]
                    for name in imports
                    if name.lower() in by_filename
                },
            }
        )
    return {"files": records}


def _run_bundle(
    bundle: Path,
    variant: str,
    run_number: int,
    *,
    output_root: Path,
    scenario: str,
) -> dict[str, object]:
    executable = bundle / f"sh-phase0-{variant}.exe"
    result_path = output_root / variant / "runs" / f"run-{run_number}.json"
    marker_path = output_root / variant / "runs" / f"import-{run_number}.json"
    result_path.parent.mkdir(parents=True, exist_ok=True)
    marker_path.unlink(missing_ok=True)
    command = [
        str(executable),
        "--profile",
        variant,
        "--scenario",
        scenario,
        "--workers",
        "4",
        "--time-limit",
        "10",
        "--output",
        str(result_path),
        "--import-marker",
        str(marker_path),
    ]
    if variant == "C" and run_number == 2:
        command.extend(["--load-order", "solver-first"])
    started = time.perf_counter()
    environment = os.environ.copy()
    runtime_path = os.environ.get("SH_PHASE0_RUNTIME_PATH")
    if runtime_path:
        environment["PATH"] = runtime_path
    stderr_path = output_root / variant / "runs" / f"stderr-{run_number}.txt"
    with stderr_path.open("w", encoding="utf-8") as stderr_stream:
        process = subprocess.Popen(  # noqa: S603
            command,
            cwd=ROOT,
            env=environment,
            stdout=subprocess.DEVNULL,
            stderr=stderr_stream,
            text=True,
        )
        startup_to_import_seconds: float | None = None
        while process.poll() is None:
            if startup_to_import_seconds is None and marker_path.is_file():
                startup_to_import_seconds = time.perf_counter() - started
            time.sleep(0.005)
        process_wall_seconds = time.perf_counter() - started
    stderr = stderr_path.read_text(encoding="utf-8", errors="replace")
    if process.returncode != 0:
        raise RuntimeError(
            f"{variant} の試作 exe ({run_number} 回目) が失敗しました: {stderr.strip()}"
        )
    if not marker_path.is_file() or not result_path.is_file():
        raise RuntimeError(f"{variant} の計測ファイルが作成されませんでした")
    result = json.loads(result_path.read_text(encoding="utf-8"))
    marker = json.loads(marker_path.read_text(encoding="utf-8"))
    if not result["process"]["frozen"]:
        raise RuntimeError(f"{variant} が PyInstaller の実行形式として起動していません")
    if variant in {"B", "C"} and not (
        result["solver"]["mandatory_checks_passed"] and result["solver"]["score_consistent"]
    ):
        raise RuntimeError(f"{variant} の求解結果が独立評価に合格しませんでした")
    if variant == "C" and (
        not result["full"]["holiday_report"]["passed"]
        or result["full"]["holiday_report"]["holiday_count"] != 52
        or result["full"]["xlsx_bytes"] <= 0
    ):
        raise RuntimeError("C の jpholiday 5.11・openpyxl smoke test に失敗しました")
    if variant in {"B", "C"}:
        evidence = result["native_module_evidence"]
        if not all(evidence[name] for name in ("qt_charts", "pango", "ortools", "zlib1")):
            raise RuntimeError(f"{variant} の共存 DLL の実読込パスが不足しています")
    startup_to_first_solution_seconds = None
    if startup_to_import_seconds is not None and result["solver"] is not None:
        startup_to_first_solution_seconds = (
            startup_to_import_seconds
            + float(result["solver"]["model_build_seconds"])
            + float(result["solver"]["first_solution_seconds"])
        )
    return {
        "run": run_number,
        "startup_to_import_seconds": startup_to_import_seconds,
        "startup_to_first_solution_seconds": startup_to_first_solution_seconds,
        "process_wall_seconds": process_wall_seconds,
        "marker": marker,
        "result": result,
    }


def _installer_summary(installer: Path) -> dict[str, object]:
    return {"path": installer.name, "bytes": installer.stat().st_size, "sha256": _sha256(installer)}


def _timing_summary(run_records: dict[str, list[dict[str, object]]]) -> dict[str, object]:
    summary: dict[str, object] = {}
    for variant in VARIANTS:
        records = run_records[variant]
        warm = records[1:]
        first = records[0]
        summary[variant] = {
            "first_run": {
                "startup_to_import_seconds": first["startup_to_import_seconds"],
                "startup_to_first_solution_seconds": first["startup_to_first_solution_seconds"],
                "process_wall_seconds": first["process_wall_seconds"],
                "ortools_import_seconds_inside_process": first["result"][
                    "ortools_import_seconds_inside_process"
                ],
            },
            "runs_2_to_5": {
                "count": len(warm),
                "startup_to_import_average_seconds": (
                    sum(float(item["startup_to_import_seconds"]) for item in warm) / len(warm)
                    if warm
                    else None
                ),
                "startup_to_import_min_seconds": (
                    min(float(item["startup_to_import_seconds"]) for item in warm) if warm else None
                ),
                "startup_to_import_max_seconds": (
                    max(float(item["startup_to_import_seconds"]) for item in warm) if warm else None
                ),
                "startup_to_first_solution_average_seconds": (
                    sum(
                        float(item["startup_to_first_solution_seconds"])
                        for item in warm
                        if item["startup_to_first_solution_seconds"] is not None
                    )
                    / sum(
                        1 for item in warm if item["startup_to_first_solution_seconds"] is not None
                    )
                    if any(item["startup_to_first_solution_seconds"] is not None for item in warm)
                    else None
                ),
                "process_wall_average_seconds": (
                    sum(float(item["process_wall_seconds"]) for item in warm) / len(warm)
                    if warm
                    else None
                ),
                "process_wall_min_seconds": (
                    min(float(item["process_wall_seconds"]) for item in warm) if warm else None
                ),
                "process_wall_max_seconds": (
                    max(float(item["process_wall_seconds"]) for item in warm) if warm else None
                ),
            },
        }
    return summary


def run_all(
    output_root: Path,
    *,
    compiler: Path,
    runs: int,
    reuse_builds: bool = False,
    environment_label: str = "unspecified",
    report_name: str = "report.json",
) -> dict[str, object]:
    if runs < 2:
        raise ValueError("2 通りの読込順を確認するため run 数は 2 以上でなければなりません")
    if not environment_label.strip():
        raise ValueError("計測環境のラベルは空にできません")
    report_path = Path(report_name)
    if report_path.name != report_name or report_path.suffix.lower() != ".json":
        raise ValueError("レポート名は拡張子 .json のファイル名だけを指定してください")
    if os.name != "nt":
        raise RuntimeError("5.9 のビルドは Windows で実行してください")
    inno_version = _inno_version(compiler)
    if inno_version != "6.7.3":
        raise ValueError(f"Inno Setup 6.7.3 が必要です: {inno_version}")
    if not reuse_builds and output_root.exists() and any(output_root.iterdir()):
        raise FileExistsError(f"新しい空の出力先が必要です: {output_root}")
    output_root.mkdir(parents=True, exist_ok=True)
    bundles: dict[str, Path] = {}
    installers: dict[str, Path] = {}
    run_records: dict[str, list[dict[str, object]]] = {}
    for variant in VARIANTS:
        if reuse_builds:
            bundle = _bundle_path(output_root, variant)
            executable = bundle / f"sh-phase0-{variant}.exe"
            if not executable.is_file():
                raise FileNotFoundError(f"再利用する {variant} の exe がありません")
        else:
            bundle = _build_variant(output_root, variant)
        bundles[variant] = bundle
        installer = output_root / variant / "installer" / f"sh-phase0-{variant}-setup.exe"
        if reuse_builds and installer.is_file():
            installers[variant] = installer
        else:
            installers[variant] = _build_installer(compiler, output_root, bundle, variant)
        scenario = "small" if variant == "A" else "standard"
        run_records[variant] = [
            _run_bundle(
                bundle,
                variant,
                run_number,
                output_root=output_root,
                scenario=scenario,
            )
            for run_number in range(1, runs + 1)
        ]

    sizes = {
        variant: {
            "expanded_bytes": _directory_size(bundles[variant]),
            "installer": _installer_summary(installers[variant]),
            "package_bytes": _package_breakdown(bundles[variant]),
        }
        for variant in VARIANTS
    }
    base_expanded = int(sizes["A"]["expanded_bytes"])
    base_installer = int(sizes["A"]["installer"]["bytes"])
    for variant in VARIANTS:
        sizes[variant]["expanded_delta_from_a_bytes"] = (
            int(sizes[variant]["expanded_bytes"]) - base_expanded
        )
        sizes[variant]["installer_delta_from_a_bytes"] = (
            int(sizes[variant]["installer"]["bytes"]) - base_installer
        )

    native_files = {
        variant: {
            path.relative_to(bundles[variant]).as_posix(): _sha256(path)
            for path in bundles[variant].rglob("*")
            if path.is_file() and path.suffix.lower() in NATIVE_SUFFIXES
        }
        for variant in VARIANTS
    }
    coexistence_orders = {
        record["result"]["load_order"]: record["result"]["native_module_evidence"]
        for record in run_records["C"]
        if record["result"].get("native_module_evidence")
    }
    if set(coexistence_orders) != {"base-first", "solver-first"}:
        raise RuntimeError("C の試作 exe で 2 通りの読込順を確認できませんでした")
    result = {
        "passed": True,
        "measurement": {
            "environment_label": environment_label,
            "build_reused": reuse_builds,
            "runs": runs,
            "runtime_path": os.environ.get("SH_PHASE0_RUNTIME_PATH"),
            "defender_scan_effect": "未分離 (1 回目と 2〜5 回目の差だけを記録)",
        },
        "environment": {
            "platform": platform.platform(),
            "python": platform.python_version(),
            "machine": platform.machine(),
        },
        "pyinstaller": {
            "pyinstaller": importlib.metadata.version("pyinstaller"),
            "pyinstaller_hooks_contrib": importlib.metadata.version("pyinstaller-hooks-contrib"),
        },
        "inno_setup": inno_version,
        "collection": {
            "format": "onedir",
            "upx": False,
            "ortools": "pyinstaller-hooks-contrib + collect_all(ortools)",
            "dynamic_local_imports": "hiddenimports に checker/scenario/solver_spike を指定",
            "duplicate_root_dll_exclusions": sorted(DUPLICATE_ORTOOLS_DLL_NAMES),
        },
        "sizes": sizes,
        "runs": run_records,
        "timing_summary": _timing_summary(run_records),
        "native_additions": {
            "B_minus_A": sorted(set(native_files["B"]) - set(native_files["A"])),
            "B_changed_from_A": sorted(
                path
                for path in set(native_files["B"]) & set(native_files["A"])
                if native_files["B"][path] != native_files["A"][path]
            ),
            "C_minus_A": sorted(set(native_files["C"]) - set(native_files["A"])),
            "C_changed_from_A": sorted(
                path
                for path in set(native_files["C"]) & set(native_files["A"])
                if native_files["C"][path] != native_files["A"][path]
            ),
        },
        "coexistence": coexistence_orders,
        "ortools_native_dependencies": {
            "B": _native_dependency_map(bundles["B"]),
            "C": _native_dependency_map(bundles["C"]),
        },
    }
    _write_json(output_root / report_path, result)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output-root",
        type=Path,
        default=PROTOTYPE / "out" / "pyinstaller",
    )
    parser.add_argument("--inno-compiler", type=Path)
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--reuse-builds", action="store_true")
    parser.add_argument("--environment-label", default="unspecified")
    parser.add_argument("--report-name", default="report.json")
    args = parser.parse_args()
    compiler = _find_inno(args.inno_compiler)
    result = run_all(
        args.output_root.resolve(),
        compiler=compiler,
        runs=args.runs,
        reuse_builds=args.reuse_builds,
        environment_label=args.environment_label,
        report_name=args.report_name,
    )
    _print_json(result)


if __name__ == "__main__":
    main()
