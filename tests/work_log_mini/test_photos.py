from __future__ import annotations

import hashlib
import io
import struct
from pathlib import Path

import pytest
from PIL import Image, ImageCms, JpegImagePlugin

from work_log_mini.core.contracts import ProcessedPhoto
from work_log_mini.core.errors import WorkLogError
from work_log_mini.core.output_photos import create_output_photo
from work_log_mini.core.photos import process_photo, rotate_processed_photo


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


def test_webp_is_accepted(tmp_path: Path) -> None:
    path = tmp_path / "source.webp"
    Image.new("RGB", (30, 20), (35, 90, 150)).save(path, format="WEBP")

    photo = process_photo(path)

    assert (photo.width, photo.height) == (30, 20)
    with Image.open(io.BytesIO(photo.image_data)) as result:
        assert result.format == "JPEG"


@pytest.mark.parametrize("extension", [".heic", ".heif"])
def test_heic_has_conversion_guidance(tmp_path: Path, extension: str) -> None:
    path = tmp_path / f"source{extension}"
    path.write_bytes(b"unreadable HEIC fixture")

    with pytest.raises(WorkLogError, match="HEIC・HEIF.*変換"):
        process_photo(path)


def _non_srgb_profile() -> bytes:
    profile = bytearray(ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes())
    tag_count = struct.unpack_from(">I", profile, 128)[0]
    for index in range(tag_count):
        record = 132 + index * 12
        if profile[record : record + 4] == b"rXYZ":
            offset = struct.unpack_from(">I", profile, record + 4)[0]
            # Red primary を変更し、有効な別の RGB ICC プロファイルを作る。
            struct.pack_into(">iii", profile, offset + 8, 32768, 13107, 655)
            return bytes(profile)
    raise AssertionError("sRGB ICC に rXYZ タグがありません。")


def test_non_srgb_profile_is_converted_to_srgb(tmp_path: Path) -> None:
    profiled_path = tmp_path / "profiled.jpg"
    plain_path = tmp_path / "plain.jpg"
    image = Image.new("RGB", (64, 64), (150, 100, 50))
    image.save(profiled_path, icc_profile=_non_srgb_profile())
    image.save(plain_path)

    profiled = process_photo(profiled_path)
    plain = process_photo(plain_path)

    with (
        Image.open(io.BytesIO(profiled.image_data)) as converted,
        Image.open(io.BytesIO(plain.image_data)) as unprofiled,
    ):
        assert converted.getpixel((32, 32)) != unprofiled.getpixel((32, 32))


def test_image_without_icc_profile_is_treated_as_srgb(tmp_path: Path) -> None:
    path = tmp_path / "source.png"
    color = (180, 70, 30)
    Image.new("RGB", (40, 30), color).save(path)

    photo = process_photo(path)

    with Image.open(io.BytesIO(photo.image_data)) as result:
        converted_color = result.getpixel((20, 15))
    assert isinstance(converted_color, tuple)
    assert len(converted_color) == 3
    assert all(
        abs(actual - expected) <= 5 for actual, expected in zip(converted_color, color, strict=True)
    )


def test_small_image_is_not_enlarged(tmp_path: Path) -> None:
    path = tmp_path / "small.png"
    Image.new("RGB", (60, 40), "blue").save(path)

    photo = process_photo(path)

    assert (photo.width, photo.height) == (60, 40)


@pytest.mark.parametrize("threshold", [399, 199], ids=["warning", "error"])
def test_decompression_bomb_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, threshold: int
) -> None:
    path = tmp_path / "source.png"
    Image.new("RGB", (20, 20)).save(path)
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", threshold)

    with pytest.raises(WorkLogError, match="画素数"):
        process_photo(path)


def test_source_metadata_is_removed_from_jpeg(tmp_path: Path) -> None:
    path = tmp_path / "source.jpg"
    image = Image.new("RGB", (40, 30), (60, 100, 140))
    exif = Image.Exif()
    exif[274] = 1
    profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    image.save(
        path,
        exif=exif,
        icc_profile=profile,
        xmp=b"<x:xmpmeta>private metadata</x:xmpmeta>",
        comment=b"private comment",
    )
    with Image.open(path) as source:
        assert source.getexif()
        assert "icc_profile" in source.info
        assert "xmp" in source.info
        assert "comment" in source.info

    photo = process_photo(path)

    with Image.open(io.BytesIO(photo.image_data)) as result:
        assert not result.getexif()
        assert "icc_profile" not in result.info
        assert "xmp" not in result.info
        assert "comment" not in result.info


@pytest.mark.parametrize(("size", "expected"), [((1600, 800), (800, 400)), ((50, 100), (50, 100))])
def test_output_photo_resizes_and_removes_metadata(
    size: tuple[int, int], expected: tuple[int, int]
) -> None:
    source = io.BytesIO()
    exif = Image.Exif()
    exif[274] = 1
    Image.new("RGB", size, "red").save(
        source, format="JPEG", exif=exif, comment=b"private", icc_profile=b"private"
    )
    result = create_output_photo(source.getvalue())
    assert result.sha256 == hashlib.sha256(result.image_data).hexdigest()
    reference = io.BytesIO()
    Image.new("RGB", expected, "red").save(reference, format="JPEG", quality=75)
    with (
        Image.open(io.BytesIO(result.image_data)) as image,
        Image.open(reference) as expected_image,
    ):
        assert image.format == "JPEG"
        assert image.size == expected
        assert not image.getexif()
        assert not {"icc_profile", "comment", "xmp"} & image.info.keys()
        assert isinstance(image, JpegImagePlugin.JpegImageFile)
        assert isinstance(expected_image, JpegImagePlugin.JpegImageFile)
        assert image.quantization == expected_image.quantization


@pytest.mark.parametrize("data", [b"broken", b""])
def test_output_photo_rejects_corrupt_images(data: bytes) -> None:
    with pytest.raises(WorkLogError, match="写真"):
        create_output_photo(data)


def test_output_photo_rejects_non_jpeg() -> None:
    source = io.BytesIO()
    Image.new("RGB", (20, 20)).save(source, format="PNG")
    with pytest.raises(WorkLogError, match="写真"):
        create_output_photo(source.getvalue())


@pytest.mark.parametrize(
    ("date_value", "offset_value"),
    [
        ("2026:12:03 09:30:00", None),
        ("2026:02:30 09:30:00", "+09:00"),
        ("2026:12:03 09:30:00", "+24:00"),
        ("2026:12:03 09:30:00", "+09:60"),
    ],
    ids=["no-offset", "invalid-date", "offset-hour-out-of-range", "offset-minute-out-of-range"],
)
def test_invalid_capture_time_is_null(
    tmp_path: Path, date_value: str, offset_value: str | None
) -> None:
    path = tmp_path / "capture.jpg"
    exif = Image.Exif()
    details = {0x9003: date_value}
    if offset_value is not None:
        details[0x9011] = offset_value
    exif[0x8769] = details
    Image.new("RGB", (10, 10)).save(path, exif=exif)

    assert process_photo(path).captured_at is None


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


def _jpeg_photo(width: int = 40, height: int = 20) -> ProcessedPhoto:
    image = Image.new("RGB", (width, height), "white")
    image.paste((255, 0, 0), (0, 0, 10, 10))
    output = io.BytesIO()
    image.save(output, format="JPEG", quality=95)
    data = output.getvalue()
    return ProcessedPhoto(
        data, width, height, hashlib.sha256(data).hexdigest(), "site.jpg", "2026-04-01 00:00:00"
    )


def test_rotate_processed_photo_turns_clockwise_and_keeps_metadata() -> None:
    photo = _jpeg_photo()

    rotated = rotate_processed_photo(photo, 1)

    assert (rotated.width, rotated.height) == (20, 40)
    assert rotated.sha256 == hashlib.sha256(rotated.image_data).hexdigest()
    assert (rotated.original_filename, rotated.captured_at) == ("site.jpg", "2026-04-01 00:00:00")
    with Image.open(io.BytesIO(rotated.image_data)) as image:
        assert image.format == "JPEG"
        red, green, _blue = image.convert("RGB").getpixel((15, 4))  # pyright: ignore[reportGeneralTypeIssues, reportAssignmentType]
        assert red > 200 and green < 80
    counter_clockwise = rotate_processed_photo(photo, -1)
    with Image.open(io.BytesIO(counter_clockwise.image_data)) as image:
        red, green, _blue = image.convert("RGB").getpixel((4, 35))  # pyright: ignore[reportGeneralTypeIssues, reportAssignmentType]
        assert red > 200 and green < 80
    assert rotate_processed_photo(photo, 4) is photo
    assert (rotate_processed_photo(photo, 2).width, rotate_processed_photo(photo, 2).height) == (
        40,
        20,
    )


def test_rotate_processed_photo_rejects_non_jpeg_and_broken_data() -> None:
    png = io.BytesIO()
    Image.new("RGB", (2, 2)).save(png, format="PNG")
    for data in (png.getvalue(), b"broken"):
        photo = ProcessedPhoto(data, 2, 2, hashlib.sha256(data).hexdigest(), "x", None)
        with pytest.raises(WorkLogError):
            rotate_processed_photo(photo, 1)
