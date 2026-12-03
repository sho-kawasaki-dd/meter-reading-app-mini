"""写真操作の手動確認用に、隔離された業務日誌データを作成する。"""

from __future__ import annotations

import argparse
import os
import tempfile
from contextlib import closing
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from shlex import quote
from uuid import uuid4
from zoneinfo import ZoneInfo

from PIL import Image, ImageDraw
from platformdirs import user_data_dir

from building_manager_mini.core.settings_contracts import Client, Staff
from building_manager_mini.core.timeutil import utc_now
from building_manager_mini.db.migrations import (
    open_database as open_common_database,
)
from building_manager_mini.db.migrations import (
    open_database_readonly,
)
from building_manager_mini.db.settings_repository import SQLiteSettingsRepository, transaction
from building_manager_mini.paths import AppPaths, ensure_dirs
from work_log_mini.core.contracts import (
    ClientRecord,
    IncidentInput,
    JournalFieldInput,
    StaffRecord,
    TemplateFieldRecord,
)
from work_log_mini.core.service import WorkLogService
from work_log_mini.db.integrity import validate_against_common
from work_log_mini.db.migrations import open_database
from work_log_mini.db.repositories import SQLiteJournalRepository

DEFAULT_MAX_PHOTO_COUNT = 3
PHOTO_SAMPLE_DIRECTORY = "manual-photo-samples"


@dataclass(frozen=True, slots=True)
class ManualPhotoDataSummary:
    data_dir: Path
    work_log_database: Path
    sample_directory: Path
    business_date: str
    client_name: str
    staff_name: str
    incident_id: str
    journal_revision: int
    max_photo_count: int


class _CommonSettingsReader:
    def __init__(self, repository: SQLiteSettingsRepository) -> None:
        self._repository = repository

    def list_clients(self, *, include_inactive: bool = False) -> list[ClientRecord]:
        return [
            ClientRecord(item.client_id, item.display_name, item.display_order, item.is_active)
            for item in self._repository.list_clients(include_inactive=include_inactive)
        ]

    def list_staff(self, *, include_inactive: bool = False) -> list[StaffRecord]:
        return [
            StaffRecord(item.staff_id, item.display_name, item.is_active)
            for item in self._repository.list_staff(include_inactive=include_inactive)
        ]

    def get_timezone(self) -> str:
        return self._repository.get_timezone()


def _overlaps(first: Path, second: Path) -> bool:
    first_parts = tuple(part.casefold() for part in first.parts)
    second_parts = tuple(part.casefold() for part in second.parts)
    common_length = min(len(first_parts), len(second_parts))
    return first_parts[:common_length] == second_parts[:common_length]


def _require_isolated_directory(data_dir: Path, paths: AppPaths) -> None:
    existing_databases = [
        path
        for path in (paths.common_db_path, paths.db_path, paths.work_log_db_path)
        if path.exists()
    ]
    if existing_databases:
        raise FileExistsError(
            "既存 DB を上書きしません: " + ", ".join(map(str, existing_databases))
        )

    protected_roots = [
        Path(__file__).resolve().parents[1],
        Path(user_data_dir("building-manager-mini", appauthor=False, roaming=True)),
        Path(user_data_dir("meter-reading-mini", appauthor=False, roaming=True)),
    ]
    configured_data_dir = os.environ.get("BUILDING_MANAGER_MINI_DATA_DIR")
    if configured_data_dir:
        protected_roots.append(Path(configured_data_dir).expanduser())

    if any(_overlaps(data_dir, root.resolve()) for root in protected_roots):
        raise ValueError("実データ・リポジトリと重ならない一時保存先を指定してください。")


def _draw_sample(path: Path, image: Image.Image, *, image_format: str, **options: object) -> None:
    draw = ImageDraw.Draw(image)
    width, height = image.size
    draw.rectangle((0, 0, width // 2, height), fill="#e05252")
    draw.rectangle((width // 2, 0, width, height), fill="#4267b2")
    image.save(path, format=image_format, **options)


def _create_photo_samples(directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=False)

    jpeg_path = directory / "01-jpeg-exif-orientation-6.jpg"
    jpeg = Image.new("RGB", (640, 360), "white")
    exif = jpeg.getexif()
    exif[274] = 6
    _draw_sample(jpeg_path, jpeg, image_format="JPEG", quality=90, exif=exif)

    png = Image.new("RGBA", (640, 360), (255, 255, 255, 0))
    png_draw = ImageDraw.Draw(png)
    png_draw.ellipse((50, 50, 310, 310), fill=(224, 82, 82, 255))
    png_draw.rectangle((360, 90, 590, 270), fill=(66, 103, 178, 180))
    png.save(directory / "02-transparent.png", format="PNG")

    webp = Image.new("RGB", (640, 360), "white")
    _draw_sample(directory / "03-webp.webp", webp, image_format="WEBP", quality=90)


def create_manual_photo_test_data(
    data_dir: Path,
    *,
    max_photo_count: int = DEFAULT_MAX_PHOTO_COUNT,
) -> ManualPhotoDataSummary:
    if type(max_photo_count) is not int or not 1 <= max_photo_count <= 50:
        raise ValueError("max_photo_count は 1〜50 の範囲で指定してください。")

    resolved_dir = data_dir.expanduser().resolve()
    paths = AppPaths.from_root(resolved_dir)
    _require_isolated_directory(resolved_dir, paths)
    sample_directory = resolved_dir / PHOTO_SAMPLE_DIRECTORY
    if sample_directory.exists():
        raise FileExistsError(f"既存の写真サンプルを上書きしません: {sample_directory}")

    ensure_dirs(paths)
    paths.common_db_path.parent.mkdir(parents=True, exist_ok=True)
    _create_photo_samples(sample_directory)

    staff = Staff(str(uuid4()), "写真確認担当", True, "")
    client = Client(str(uuid4()), "写真確認用クライアント", 0, True)
    with closing(open_common_database(paths.common_db_path)) as common_writer:
        settings = SQLiteSettingsRepository(common_writer)
        with transaction(common_writer):
            settings.insert_staff(staff)
            settings.insert_client(client)

    with (
        closing(open_database_readonly(paths.common_db_path)) as common_reader,
        closing(open_database(paths.work_log_db_path)) as work_log_connection,
    ):
        common_settings = SQLiteSettingsRepository(common_reader)
        service = WorkLogService(
            _CommonSettingsReader(common_settings),
            SQLiteJournalRepository(work_log_connection),
        )
        service.set_max_photo_count(max_photo_count)
        field_id = str(uuid4())
        service.replace_template_fields(
            client.client_id,
            [TemplateFieldRecord(field_id, "当日の作業", "text", 0)],
        )

        timezone = ZoneInfo(common_settings.get_timezone())
        business_now = utc_now().astimezone(timezone)
        business_date = business_now.date()
        journal = service.create_journal(client.client_id, business_date, staff.staff_id)
        journal = service.save_journal(
            journal.journal_id,
            [JournalFieldInput(field_id, "写真取込の手動確認", None)],
            staff.staff_id,
        )
        starts_at = business_now.replace(
            tzinfo=None,
            hour=9,
            minute=0,
            second=0,
            microsecond=0,
        )
        incident = service.create_incident(
            client.client_id,
            IncidentInput(
                starts_at=starts_at,
                ends_at=starts_at + timedelta(minutes=30),
                content="JPEG・PNG・WebP、提出対象、写真上限、削除の確認",
                staff_ids=(staff.staff_id,),
            ),
            staff.staff_id,
        )
        journal = service.get_journal(client.client_id, business_date)
        if journal is None:
            raise RuntimeError("手動確認用の日誌を読み込めません。")

    validate_against_common(paths.work_log_db_path, paths.common_db_path)
    return ManualPhotoDataSummary(
        data_dir=resolved_dir,
        work_log_database=paths.work_log_db_path,
        sample_directory=sample_directory,
        business_date=business_date.isoformat(),
        client_name=client.display_name,
        staff_name=staff.display_name,
        incident_id=incident.incident_id,
        journal_revision=journal.revision,
        max_photo_count=max_photo_count,
    )


def _quote_powershell(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _format_launch_instructions(data_dir: Path, executable: Path | None) -> str:
    if os.name == "nt":
        command = (
            f"& {_quote_powershell(str(executable))}"
            if executable is not None
            else "uv run --locked python -m building_manager_mini"
        )
        return (
            f"$env:BUILDING_MANAGER_MINI_DATA_DIR = {_quote_powershell(str(data_dir))}\n{command}"
        )
    command = (
        quote(str(executable))
        if executable is not None
        else ("uv run --locked python -m building_manager_mini")
    )
    return f"export BUILDING_MANAGER_MINI_DATA_DIR={quote(str(data_dir))}\n{command}"


def main() -> None:
    parser = argparse.ArgumentParser(
        description="実データと分離した業務日誌写真の手動確認用データを新規作成します。"
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        help="作成先 (既定: OS の一時フォルダー内に新規作成)",
    )
    parser.add_argument(
        "--max-photo-count",
        type=int,
        default=DEFAULT_MAX_PHOTO_COUNT,
        help=f"写真の上限枚数 (1〜50、既定: {DEFAULT_MAX_PHOTO_COUNT})",
    )
    parser.add_argument(
        "--executable",
        type=Path,
        help="起動コマンドに出力する Windows exe のパス",
    )
    args = parser.parse_args()
    if type(args.max_photo_count) is not int or not 1 <= args.max_photo_count <= 50:
        parser.error("--max-photo-count は 1 から 50 の範囲で指定してください。")
    executable = args.executable.expanduser().resolve() if args.executable else None
    if executable is not None and not executable.is_file():
        parser.error(f"--executable が見つかりません: {executable}")
    data_dir = args.data_dir or (
        Path(tempfile.gettempdir()) / f"building-manager-mini-photo-{uuid4().hex}"
    )

    try:
        summary = create_manual_photo_test_data(
            data_dir,
            max_photo_count=args.max_photo_count,
        )
    except (FileExistsError, OSError, ValueError, RuntimeError) as error:
        parser.error(str(error))

    print(f"手動確認用 DB: {summary.work_log_database}")
    print(f"業務日: {summary.business_date}")
    print(f"クライアント: {summary.client_name}")
    print(f"担当者: {summary.staff_name}")
    print(f"写真なしの個別対応事項: 1 件 (ID: {summary.incident_id})")
    print(f"日誌の初期版: {summary.journal_revision}")
    print(f"写真上限: {summary.max_photo_count} 枚")
    print(f"合成サンプル画像: {summary.sample_directory}")
    print("次の画像を個別対応事項の編集画面から追加してください:")
    print("  01-jpeg-exif-orientation-6.jpg (横長元画像、向き情報により縦長表示)")
    print("  02-transparent.png (透過部分が白背景になることを確認)")
    print("  03-webp.webp")
    print("次のコマンドで起動してください:")
    print(_format_launch_instructions(summary.data_dir, executable))


if __name__ == "__main__":
    main()
