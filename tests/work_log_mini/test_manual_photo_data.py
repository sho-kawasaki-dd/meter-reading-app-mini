from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from shlex import quote

from PIL import Image

from building_manager_mini.paths import AppPaths

SCRIPT_PATH = Path(__file__).resolve().parents[2] / "scripts" / "create_work_log_photo_test_data.py"


def _run_generator(
    data_dir: Path,
    executable: Path,
    *,
    max_photo_count: int = 3,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            str(SCRIPT_PATH),
            "--data-dir",
            str(data_dir),
            "--max-photo-count",
            str(max_photo_count),
            "--executable",
            str(executable),
        ],
        capture_output=True,
        check=False,
        text=True,
        encoding="utf-8",
        env={**os.environ, "PYTHONUTF8": "1"},
    )


def test_generator_creates_valid_photo_manual_data_and_images(tmp_path: Path) -> None:
    data_dir = tmp_path / "photo-check"
    executable = tmp_path / "building-manager-mini.exe"
    executable.write_bytes(b"test executable path")
    result = _run_generator(data_dir, executable)
    paths = AppPaths.from_root(data_dir)
    sample_dir = data_dir / "manual-photo-samples"

    assert result.returncode == 0, result.stderr
    assert "写真確認用クライアント" in result.stdout
    assert "写真確認担当" in result.stdout
    assert "写真上限: 3 枚" in result.stdout
    if os.name == "nt":
        assert f"$env:BUILDING_MANAGER_MINI_DATA_DIR = '{data_dir.resolve()}'" in result.stdout
        assert f"& '{executable.resolve()}'" in result.stdout
    else:
        assert (
            f"export BUILDING_MANAGER_MINI_DATA_DIR={quote(str(data_dir.resolve()))}"
            in result.stdout
        )
        assert quote(str(executable.resolve())) in result.stdout

    with closing(sqlite3.connect(paths.common_db_path)) as common:
        assert common.execute("SELECT display_name FROM clients").fetchone() == (
            "写真確認用クライアント",
        )
        assert common.execute("SELECT display_name FROM staff").fetchone() == ("写真確認担当",)
    with closing(sqlite3.connect(paths.work_log_db_path)) as work_log:
        assert work_log.execute(
            "SELECT max_photo_count FROM work_log_settings WHERE singleton = 1"
        ).fetchone() == (3,)
        journal = work_log.execute("SELECT business_date, revision FROM journals").fetchone()
        assert journal is not None
        assert journal[1] == 3
        assert work_log.execute("SELECT COUNT(*) FROM incidents").fetchone() == (1,)
        assert work_log.execute("SELECT COUNT(*) FROM incident_photos").fetchone() == (0,)

    with Image.open(sample_dir / "01-jpeg-exif-orientation-6.jpg") as jpeg:
        assert jpeg.format == "JPEG"
        assert jpeg.size == (640, 360)
        assert jpeg.getexif().get(274) == 6
    with Image.open(sample_dir / "02-transparent.png") as png:
        assert png.format == "PNG"
        alpha_extrema = png.getchannel("A").getextrema()
        assert alpha_extrema[0] == 0 and alpha_extrema[1] == 255
    with Image.open(sample_dir / "03-webp.webp") as webp:
        assert webp.format == "WEBP"


def test_generator_refuses_to_overwrite_manual_data(tmp_path: Path) -> None:
    data_dir = tmp_path / "photo-check"
    executable = tmp_path / "building-manager-mini.exe"
    executable.write_bytes(b"test executable path")
    assert _run_generator(data_dir, executable).returncode == 0

    result = _run_generator(data_dir, executable)

    assert result.returncode != 0
    assert "既存 DB を上書きしません" in result.stderr
