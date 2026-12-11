"""5.10 のネイティブ監査採取を検査する。"""

import hashlib
from pathlib import Path

from prototypes.sh_phase0.licensing_audit_spike import audit_bundles


def _file(path: Path, value: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(value)


def test_audit_bundles_reports_added_and_changed_native_files(tmp_path: Path) -> None:
    base = tmp_path / "A"
    candidate = tmp_path / "C"
    _file(base / "_internal" / "unchanged.dll", b"same")
    _file(candidate / "_internal" / "unchanged.dll", b"same")
    _file(base / "_internal" / "changed.pyd", b"before")
    _file(candidate / "_internal" / "changed.pyd", b"after")
    _file(
        candidate / "_internal" / "ortools" / ".libs" / "highs.dll",
        b"highs",
    )
    _file(candidate / "_internal" / "readme.txt", b"ignored")

    report = audit_bundles(
        base,
        candidate,
        collect_windows_metadata=False,
    )["native_audit"]

    assert report["added_count"] == 1
    assert report["changed_count"] == 1
    assert report["metadata_status"] == "not_collected"
    assert report["unresolved_paths"] == ["_internal/changed.pyd"]
    assert report["counts_by_component"] == {
        "ortools-highs": 1,
        "unresolved": 1,
    }
    assert report["files"][0] == {
        "path": "_internal/ortools/.libs/highs.dll",
        "change": "added",
        "sha256": hashlib.sha256(b"highs").hexdigest(),
        "component": "ortools-highs",
        "component_version": "1.12.0",
        "company": None,
        "product": None,
        "file_version": None,
        "signature_status": None,
        "signer": None,
    }


def test_audit_bundles_preserves_microsoft_runtime_paths(tmp_path: Path) -> None:
    base = tmp_path / "A"
    candidate = tmp_path / "C"
    base.mkdir()
    runtime = (
        candidate / "_internal" / "numpy.libs" / "msvcp140-a4c2229bdc2a2a630acdc095b4d86008.dll"
    )
    _file(runtime, b"runtime")

    report = audit_bundles(
        base,
        candidate,
        collect_windows_metadata=False,
    )["native_audit"]

    assert report["microsoft_runtime_paths"] == [
        "_internal/numpy.libs/msvcp140-a4c2229bdc2a2a630acdc095b4d86008.dll"
    ]
    assert report["files"][0]["component"] == "microsoft-visual-cpp-runtime"
