from __future__ import annotations

import hashlib
import io
from pathlib import Path

import pytest
from PIL import Image, ImageCms

from work_log_mini.core.errors import WorkLogError
from work_log_mini.core.photos import process_photo


def test_convert_transparent_png_and_strip_metadata(tmp_path: Path) -> None:
    path = tmp_path / "source.png"
    image = Image.new("RGBA", (2000, 1000), (255, 0, 0, 0))
    exif = Image.Exif()
    exif[274] = 6
    image.save(path, exif=exif)

    photo = process_photo(path)
    assert (photo.width, photo.height) == (800, 1600)
    assert photo.sha256 == hashlib.sha256(photo.image_data).hexdigest()
    assert photo.captured_at is None
    with Image.open(io.BytesIO(photo.image_data)) as result:
        assert result.format == "JPEG"
        assert result.getpixel((0, 0)) == (255, 255, 255)
        assert not result.getexif()
        assert "icc_profile" not in result.info
        assert "comment" not in result.info
        assert "xmp" not in result.info


def test_srgb_profile_and_capture_time(tmp_path: Path) -> None:
    path = tmp_path / "source.jpg"
    image = Image.new("RGB", (20, 10), "red")
    exif = Image.Exif()
    exif[0x8769] = {0x9003: "2026:12:03 09:30:00", 0x9011: "+09:00"}
    profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    image.save(path, exif=exif, icc_profile=profile)
    result = process_photo(path)
    assert (result.width, result.height) == (20, 10)
    assert result.captured_at == "2026-12-03 00:30:00"


@pytest.mark.parametrize("kind", ["invalid", "gif", "animated", "icc"])
def test_reject_invalid_images(tmp_path: Path, kind: str) -> None:
    path = tmp_path / "photo"
    image = Image.new("RGB", (10, 10))
    if kind == "invalid":
        path.write_bytes(b"not an image")
    elif kind == "gif":
        image.save(path, format="GIF")
    elif kind == "animated":
        image.save(
            path, format="PNG", save_all=True, append_images=[Image.new("RGB", (10, 10), "red")]
        )
    else:
        image.save(path, format="JPEG", icc_profile=b"invalid")
    with pytest.raises(WorkLogError):
        process_photo(path)


def test_size_and_pixel_limits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "image.png"
    Image.new("RGB", (20, 20)).save(path)
    monkeypatch.setattr("work_log_mini.core.photos.MAX_FILE_BYTES", 10)
    with pytest.raises(WorkLogError, match="サイズ"):
        process_photo(path)
    monkeypatch.setattr("work_log_mini.core.photos.MAX_FILE_BYTES", 10000)
    monkeypatch.setattr("work_log_mini.core.photos.MAX_PIXELS", 399)
    with pytest.raises(WorkLogError, match="画素数"):
        process_photo(path)
