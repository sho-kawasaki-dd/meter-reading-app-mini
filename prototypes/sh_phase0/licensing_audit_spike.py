"""5.9 の A/C 配布物から 5.10 のネイティブ監査証拠を生成する。"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

NATIVE_SUFFIXES = {".dll", ".pyd"}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _native_files(root: Path) -> dict[str, Path]:
    if not root.is_dir():
        raise FileNotFoundError(f"配布ディレクトリがありません: {root}")
    return {
        path.relative_to(root).as_posix(): path
        for path in sorted(root.rglob("*"))
        if path.is_file() and path.suffix.lower() in NATIVE_SUFFIXES
    }


def _component_for_path(path: str) -> dict[str, str]:
    lower = path.lower()
    if lower.startswith("_internal/ortools/.libs/"):
        name = Path(path).name.lower()
        components = {
            "abseil_dll.dll": ("ortools-abseil-cpp", "20250814.1"),
            "bz2.dll": ("ortools-bzip2", "未固定"),
            "highs.dll": ("ortools-highs", "1.12.0"),
            "libprotobuf.dll": ("ortools-protobuf-cpp", "33.1"),
            "libscip.dll": ("ortools-scip", "10.0.0"),
            "libutf8_validity.dll": ("ortools-protobuf-utf8-validity", "33.1"),
            "ortools.dll": ("ortools-cpp", "9.15"),
            "re2.dll": ("ortools-re2", "2025-08-12"),
            "zlib1.dll": ("ortools-zlib", "1.3.1"),
        }
        component = components.get(name, ("ortools-unclassified", "9.15"))
        return {"package": component[0], "version": component[1]}
    if lower.startswith("_internal/ortools/"):
        return {"package": "ortools-python-extension", "version": "9.15.6755"}
    if lower.startswith("_internal/pybind11_abseil/"):
        return {"package": "ortools-pybind11-abseil", "version": "v202402.0"}
    if lower.startswith("_internal/numpy/"):
        return {"package": "numpy", "version": "2.5.5"}
    if lower.startswith("_internal/numpy.libs/"):
        if Path(path).name.lower().startswith("msvcp140"):
            return {
                "package": "microsoft-visual-cpp-runtime",
                "version": "14.40.33810.0",
            }
        return {"package": "numpy-openblas", "version": "未固定"}
    if "libscipy_openblas" in lower:
        return {"package": "numpy-openblas", "version": "未固定"}
    if lower.startswith("_internal/pandas.libs/") and Path(path).name.lower().startswith(
        "msvcp140"
    ):
        return {"package": "microsoft-visual-cpp-runtime", "version": "14.40.33810.0"}
    if lower.startswith("_internal/pandas/"):
        return {"package": "pandas", "version": "3.1.2"}
    if lower.startswith("_internal/google/_upb/"):
        return {"package": "protobuf-python-upb", "version": "6.33.6"}
    if lower.startswith("_internal/pil/"):
        return {"package": "pillow", "version": "13.0.0"}
    if lower in {
        "_internal/_sqlite3.pyd",
        "_internal/_zoneinfo.pyd",
        "_internal/sqlite3.dll",
    }:
        return {"package": "python-cpython", "version": "3.13.17"}
    return {"package": "unresolved", "version": "未特定"}


def _powershell_executable() -> str:
    for name in ("pwsh.exe", "powershell.exe"):
        executable = shutil.which(name)
        if executable:
            return executable
    raise RuntimeError("Windows 版情報の取得に PowerShell が必要です")


def _windows_metadata(files: list[dict[str, Any]]) -> dict[str, dict[str, str | None]]:
    script = r"""
$items = [Console]::In.ReadToEnd() | ConvertFrom-Json
$items | ForEach-Object {
    $item = Get-Item -LiteralPath $_.absolute_path
    $version = $item.VersionInfo
    $signature = Get-AuthenticodeSignature -LiteralPath $item.FullName
    [pscustomobject]@{
        path = $_.path
        company = $version.CompanyName
        product = $version.ProductName
        file_version = $version.FileVersion
        signature_status = $signature.Status.ToString()
        signer = if ($signature.SignerCertificate) {
            $signature.SignerCertificate.Subject
        } else {
            $null
        }
    }
} | ConvertTo-Json -Compress
"""
    completed = subprocess.run(  # noqa: S603
        [
            _powershell_executable(),
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            script,
        ],
        input=json.dumps(files, ensure_ascii=False),
        text=True,
        encoding="utf-8",
        capture_output=True,
        check=True,
    )
    payload = json.loads(completed.stdout)
    if isinstance(payload, dict):
        payload = [payload]
    return {item["path"]: item for item in payload}


def audit_bundles(
    base: Path,
    candidate: Path,
    *,
    collect_windows_metadata: bool = True,
    base_label: str | None = None,
    candidate_label: str | None = None,
    source_artifact_id: str | None = None,
) -> dict[str, Any]:
    base_files = _native_files(base)
    candidate_files = _native_files(candidate)
    additions = sorted(set(candidate_files) - set(base_files))
    changed = sorted(
        path
        for path in set(candidate_files) & set(base_files)
        if _sha256(candidate_files[path]) != _sha256(base_files[path])
    )
    differences = additions + changed
    metadata_input = [
        {"path": path, "absolute_path": str(candidate_files[path].resolve())}
        for path in differences
    ]
    metadata: dict[str, dict[str, str | None]] = {}
    metadata_status = "not_collected"
    if collect_windows_metadata:
        if os.name != "nt":
            raise RuntimeError("Windows 版情報の取得は Windows で実行してください")
        metadata = _windows_metadata(metadata_input)
        metadata_status = "collected"

    records = []
    for path in differences:
        component = _component_for_path(path)
        record = {
            "path": path,
            "change": "added" if path in additions else "changed",
            "sha256": _sha256(candidate_files[path]),
            "component": component["package"],
            "component_version": component["version"],
            "company": None,
            "product": None,
            "file_version": None,
            "signature_status": None,
            "signer": None,
        }
        record.update(metadata.get(path, {}))
        records.append(record)

    unresolved = sorted(
        {record["path"] for record in records if record["component"] == "unresolved"}
    )
    microsoft_runtime = sorted(
        {
            record["path"]
            for record in records
            if record["component"] == "microsoft-visual-cpp-runtime"
        }
    )
    by_component: dict[str, int] = {}
    for record in records:
        component = str(record["component"])
        by_component[component] = by_component.get(component, 0) + 1

    return {
        "native_audit": {
            "base": base_label or str(base.resolve()),
            "candidate": candidate_label or str(candidate.resolve()),
            "source_artifact_id": source_artifact_id,
            "metadata_status": metadata_status,
            "added_count": len(additions),
            "changed_count": len(changed),
            "unresolved_paths": unresolved,
            "microsoft_runtime_paths": microsoft_runtime,
            "counts_by_component": dict(sorted(by_component.items())),
            "files": records,
        }
    }


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(f"{path.suffix}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path, required=True)
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--skip-windows-metadata",
        action="store_true",
        help="署名・版情報を取得せず、ファイル差分だけを記録する",
    )
    parser.add_argument("--base-label")
    parser.add_argument("--candidate-label")
    parser.add_argument("--source-artifact-id")
    args = parser.parse_args()
    payload = audit_bundles(
        args.base.resolve(),
        args.candidate.resolve(),
        collect_windows_metadata=not args.skip_windows_metadata,
        base_label=args.base_label,
        candidate_label=args.candidate_label,
        source_artifact_id=args.source_artifact_id,
    )
    _write_json(args.output.resolve(), payload)


if __name__ == "__main__":
    main()
