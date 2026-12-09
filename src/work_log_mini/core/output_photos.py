from __future__ import annotations

import hashlib
import io
import warnings
from dataclasses import dataclass

from PIL import Image, UnidentifiedImageError

from work_log_mini.core.errors import WorkLogError
from work_log_mini.core.photos import MAX_PIXELS


@dataclass(frozen=True, slots=True)
class OutputPhoto:
    image_data: bytes
    sha256: str


def create_output_photo(image_data: bytes) -> OutputPhoto:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(image_data)) as source:
                if (
                    source.format != "JPEG"
                    or source.width * source.height > MAX_PIXELS
                    or getattr(source, "n_frames", 1) != 1
                ):
                    raise WorkLogError("出力する保存済み写真が不正です。")
                image = source.convert("RGB")
                image.thumbnail((800, 800), Image.Resampling.LANCZOS)
                image.info.clear()
                output = io.BytesIO()
                image.save(output, format="JPEG", quality=75)
    except WorkLogError:
        raise
    except (
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
        UnidentifiedImageError,
        OSError,
        ValueError,
    ) as error:
        raise WorkLogError("出力する保存済み写真を読み込めません。") from error
    data = output.getvalue()
    return OutputPhoto(data, hashlib.sha256(data).hexdigest())
