from __future__ import annotations

import hashlib
import io
import re
import warnings
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

from PIL import Image, ImageCms, ImageOps, UnidentifiedImageError

from work_log_mini.core.contracts import ProcessedPhoto
from work_log_mini.core.errors import WorkLogError

MAX_FILE_BYTES = 50 * 1024 * 1024
MAX_PIXELS = 100_000_000
Image.MAX_IMAGE_PIXELS = MAX_PIXELS


def _capture_time(image: Image.Image) -> str | None:
    exif = image.getexif()
    details = exif.get_ifd(0x8769)
    date_value = details.get(0x9003, exif.get(0x9003))
    offset_value = details.get(0x9011, exif.get(0x9011))
    if not isinstance(date_value, str) or not isinstance(offset_value, str):
        return None
    match = re.fullmatch(r"([+-])(\d{2}):(\d{2})", offset_value)
    if match is None:
        return None
    hours, minutes = int(match[2]), int(match[3])
    if hours > 23 or minutes > 59:
        return None
    offset = timedelta(hours=hours, minutes=minutes)
    if match[1] == "-":
        offset = -offset
    try:
        parsed = datetime.strptime(date_value, "%Y:%m:%d %H:%M:%S")
        return parsed.replace(tzinfo=timezone(offset)).astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S")
    except (ValueError, OverflowError):
        return None


def rotate_processed_photo(photo: ProcessedPhoto, quarter_turns: int) -> ProcessedPhoto:
    """変換済み JPEG を時計回りに 90° × quarter_turns 回転し、同じ形式で再符号化する。"""
    turns = quarter_turns % 4
    if turns == 0:
        return photo
    transpose = {
        1: Image.Transpose.ROTATE_270,
        2: Image.Transpose.ROTATE_180,
        3: Image.Transpose.ROTATE_90,
    }[turns]
    try:
        with Image.open(io.BytesIO(photo.image_data)) as source:
            if source.format != "JPEG":
                raise WorkLogError("回転する写真が JPEG ではありません。")
            rotated = source.convert("RGB").transpose(transpose)
    except WorkLogError:
        raise
    except (Image.DecompressionBombError, UnidentifiedImageError, OSError, ValueError) as error:
        raise WorkLogError("写真を回転できません。") from error
    output = io.BytesIO()
    rotated.save(output, format="JPEG", quality=80)
    encoded = output.getvalue()
    return ProcessedPhoto(
        encoded,
        rotated.width,
        rotated.height,
        hashlib.sha256(encoded).hexdigest(),
        photo.original_filename,
        photo.captured_at,
    )


def process_photo(path: Path) -> ProcessedPhoto:
    try:
        with path.open("rb") as source:
            data = source.read(MAX_FILE_BYTES + 1)
        if len(data) > MAX_FILE_BYTES:
            raise WorkLogError("写真のファイルサイズは 50 MB 以下にしてください。")
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as original:
                if original.format not in {"JPEG", "PNG", "WEBP"}:
                    raise WorkLogError(
                        "JPEG・PNG・WebP を選択してください。"
                        "HEIC・HEIF は JPEG・PNG・WebP に変換してください。"
                    )
                if original.width * original.height > MAX_PIXELS:
                    raise WorkLogError("写真の画素数は 1 億以下にしてください。")
                if getattr(original, "n_frames", 1) != 1:
                    raise WorkLogError("アニメーション画像は取り込めません。")
                captured_at = _capture_time(original)
                profile = original.info.get("icc_profile")
                original.load()
                oriented = ImageOps.exif_transpose(original)
                if profile is not None:
                    if not isinstance(profile, bytes):
                        raise WorkLogError("写真の ICC プロファイルが不正です。")
                    try:
                        source_profile = ImageCms.ImageCmsProfile(io.BytesIO(profile))
                        target_profile = ImageCms.createProfile("sRGB")  # pyright: ignore[reportUnknownVariableType, reportUnknownMemberType]
                        converted = ImageCms.profileToProfile(
                            oriented,
                            source_profile,
                            target_profile,  # pyright: ignore[reportUnknownArgumentType]
                            outputMode="RGBA",
                        )
                    except (ImageCms.PyCMSError, OSError, ValueError) as error:
                        raise WorkLogError("写真の ICC プロファイルを変換できません。") from error
                    if converted is None:
                        raise WorkLogError("写真の ICC プロファイルを変換できません。")
                    oriented = converted
                rgba = oriented.convert("RGBA")
                background = Image.new("RGB", rgba.size, "white")
                background.paste(rgba, mask=rgba.getchannel("A"))
                background.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
                output = io.BytesIO()
                background.save(output, format="JPEG", quality=80)
                encoded = output.getvalue()
                return ProcessedPhoto(
                    encoded,
                    background.width,
                    background.height,
                    hashlib.sha256(encoded).hexdigest(),
                    path.name,
                    captured_at,
                )
    except WorkLogError:
        raise
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as error:
        raise WorkLogError("写真の画素数が上限を超えています。") from error
    except UnidentifiedImageError as error:
        if path.suffix.casefold() in {".heic", ".heif"}:
            raise WorkLogError(
                "HEIC・HEIF は直接取り込めません。JPEG・PNG・WebP に変換してください。"
            ) from error
        raise WorkLogError("写真を読み込めません。形式や画像の破損を確認してください。") from error
    except (OSError, ValueError, SyntaxError) as error:
        raise WorkLogError("写真を読み込めません。形式や画像の破損を確認してください。") from error
