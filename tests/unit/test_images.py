"""Uploaded images are decoded and written again (MU-01, MU-03, MU-04)."""

import base64
import contextlib
import struct
import time
import zlib

import pytest
from PIL import Image

from app.modules.media.images import BadImageError, process
from tests.images import BLUE, MARKER, RED, decode, encode, near, picture, wide_colour_profile


@pytest.mark.parametrize(
    ("fmt", "mime"),
    [
        ("JPEG", "image/jpeg"),
        ("PNG", "image/png"),
        ("WEBP", "image/webp"),
        ("AVIF", "image/avif"),
    ],
)
def test_each_format_is_written_again_without_metadata(fmt: str, mime: str) -> None:
    exif = Image.Exif()
    exif[0x010E] = MARKER
    original = picture(fmt, exif=exif)
    assert MARKER.encode() in original
    result = process(original)
    assert (result.mime_type, result.width, result.height) == (mime, 600, 400)
    assert MARKER.encode() not in result.data
    again = decode(result.data)
    assert again.format == fmt
    assert not again.getexif()
    assert near(again.convert("RGB").getpixel((300, 200)), RED)


def test_the_preview_is_a_small_picture() -> None:
    preview = process(picture()).blur_data_url
    assert preview.startswith("data:image/webp;base64,")
    assert len(preview) <= 1400
    small = decode(base64.b64decode(preview.split(",")[1]))
    assert max(small.size) <= 16


def test_what_follows_or_hides_in_the_picture_is_gone() -> None:
    script = b"<script>alert(1)</script>"
    assert script not in process(picture() + script).data
    assert script not in process(picture("JPEG", comment=script)).data


@pytest.mark.parametrize("fmt", ["TIFF", "GIF", "BMP", "ICO", "PDF", "PPM"])
def test_other_formats_are_refused(fmt: str) -> None:
    with pytest.raises(BadImageError):
        process(picture(fmt))


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"hello",
        b"<svg xmlns='http://www.w3.org/2000/svg'/>",
        b"%PDF-1.7",
        b"\xff\xd8\xff\xe0" + b"\x00" * 100,
        picture()[:-2000],
        picture("PNG")[:200],
    ],
)
def test_what_is_no_whole_picture_is_refused(data: bytes) -> None:
    with pytest.raises(BadImageError):
        process(data)


@pytest.mark.parametrize("fmt", ["PNG", "WEBP", "AVIF"])
def test_animations_are_refused(fmt: str) -> None:
    second = Image.new("RGB", (600, 400), BLUE)
    with pytest.raises(BadImageError):
        process(picture(fmt, save_all=True, append_images=[second]))


def test_a_phone_photo_with_a_second_picture_inside_is_accepted() -> None:
    """Phones store a depth or brightness map behind the photo (MPO)."""
    second = Image.new("RGB", (600, 400), BLUE)
    result = process(picture("MPO", save_all=True, append_images=[second]))
    assert result.mime_type == "image/jpeg"
    assert decode(result.data).format == "JPEG"


@pytest.mark.parametrize("size", [(399, 500), (500, 399), (8001, 400), (400, 8001), (7000, 6000)])
def test_sizes_out_of_range_are_refused(size: tuple[int, int]) -> None:
    with pytest.raises(BadImageError):
        process(picture("PNG", size))


def test_the_smallest_size_is_accepted() -> None:
    assert process(picture("PNG", (400, 400))).width == 400


def _huge_png() -> bytes:
    """A few bytes that claim 60,000 x 60,000 pixels."""

    def chunk(kind: bytes, body: bytes) -> bytes:
        checksum = struct.pack(">I", zlib.crc32(kind + body))
        return struct.pack(">I", len(body)) + kind + body + checksum

    header = struct.pack(">IIBBBBB", 60_000, 60_000, 8, 2, 0, 0, 0)
    body = zlib.compress(b"\x00" * 1000)
    return (
        b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", body) + chunk(b"IEND", b"")
    )


def test_a_decompression_bomb_is_refused_before_decoding() -> None:
    started = time.perf_counter()
    with pytest.raises(BadImageError):
        process(_huge_png())
    assert time.perf_counter() - started < 0.5


def test_a_photo_taken_sideways_is_turned_upright() -> None:
    image = Image.new("RGB", (600, 400), RED)
    image.paste(BLUE, (0, 0, 300, 400))
    exif = Image.Exif()
    exif[0x0112] = 6  # shown turned a quarter clockwise
    result = process(encode(image, "JPEG", exif=exif, quality=95))
    assert (result.width, result.height) == (400, 600)
    upright = decode(result.data)
    assert near(upright.getpixel((200, 100)), BLUE)
    assert near(upright.getpixel((200, 500)), RED)


@pytest.mark.parametrize("fmt", ["JPEG", "PNG", "WEBP", "AVIF"])
def test_colours_are_converted_to_the_web_standard(fmt: str) -> None:
    """The same numbers mean a stronger colour in a phone's profile; ours are sRGB."""
    photo = Image.new("RGB", (400, 400), (200, 100, 50))
    result = decode(process(encode(photo, fmt, icc_profile=wide_colour_profile())).data)
    assert near(result.convert("RGB").getpixel((5, 5)), (215, 93, 31), 5)
    assert "icc_profile" not in result.info


def test_a_broken_colour_profile_is_ignored() -> None:
    odd = process(encode(Image.new("RGB", (400, 400), RED), "PNG", icc_profile=b"nonsense"))
    assert near(decode(odd.data).getpixel((5, 5)), RED, 2)


def _tiff_exif(*tags: tuple[int, int, int, bytes]) -> bytes:
    """An EXIF block with exactly these (tag, type, count, value) entries."""
    table, data, start = b"", b"", 8 + 2 + 12 * len(tags) + 4
    for tag, kind, number, value in tags:
        if len(value) > 4:
            cell = struct.pack(">I", start + len(data))
            data += value
        else:
            cell = value.ljust(4, b"\0")
        table += struct.pack(">HHI", tag, kind, number) + cell
    return b"Exif\0\0MM\0*\0\0\0\x08" + struct.pack(">H", len(tags)) + table + bytes(4) + data


@pytest.mark.parametrize(
    "odd_tag",
    [
        (0x010E, 5, 1, struct.pack(">II", 1, 3)),  # a description that is a fraction
        (0x011A, 2, 6, b"wrong\0"),  # a resolution that is a text
    ],
)
def test_odd_photo_data_does_not_matter(odd_tag: tuple[int, int, int, bytes]) -> None:
    exif = _tiff_exif(odd_tag, (0x0112, 3, 1, struct.pack(">H", 6)))
    result = process(picture(size=(600, 400), exif=exif))
    assert (result.width, result.height) == (400, 600)


def test_damaged_files_are_never_a_server_error() -> None:
    noise = Image.effect_noise((420, 420), 60).convert("RGB")
    for fmt in ("AVIF", "WEBP", "JPEG", "PNG"):
        good = encode(noise, fmt)
        for at in range(0, len(good), max(1, len(good) // 60)):
            damaged = bytearray(good)
            damaged[at] ^= 0xFF
            with contextlib.suppress(BadImageError):
                process(bytes(damaged))


def test_other_colour_modes_are_converted() -> None:
    cmyk = Image.new("RGB", (400, 400), RED).convert("CMYK")
    assert decode(process(encode(cmyk, "JPEG", quality=95)).data).mode == "RGB"
    clear = decode(process(picture("PNG", color=(10, 20, 30, 0))).data)
    assert (clear.mode, clear.getpixel((5, 5))) == ("RGBA", (10, 20, 30, 0))
    deep = encode(Image.new("I;16", (400, 400), 32768), "PNG")
    assert near(decode(process(deep).data).getpixel((5, 5)), (128, 128, 128), 2)
    palette = Image.new("RGB", (400, 400), RED).convert("P")
    assert decode(process(encode(palette, "PNG")).data).mode == "RGB"


@pytest.fixture(scope="module")
def largest() -> Image.Image:
    return Image.effect_noise((1000, 800), 30).resize((8000, 5000)).convert("RGB")


def fixed_work(picture: Image.Image) -> float:
    """How long this machine needs for the same work now: about 1.7 s when it is idle."""
    started = time.perf_counter()
    encode(picture, "WEBP", method=4)
    encode(picture, "AVIF", speed=8)
    return time.perf_counter() - started


# On a busy machine everything takes longer, so the limit is a multiple of `fixed_work`:
# about 8 seconds on an idle one. Normal is 0.4 for JPEG and 2 for the others.
@pytest.mark.parametrize("fmt", ["JPEG", "WEBP", "AVIF"])
def test_the_largest_photo_is_made_smaller_well_within_ten_seconds(
    fmt: str, largest: Image.Image
) -> None:
    options = {"JPEG": {}, "WEBP": {"method": 0}, "AVIF": {"speed": 10}}[fmt]
    original = encode(largest, fmt, **options)
    small = largest.resize((2000, 1250))
    before = fixed_work(small)
    started = time.perf_counter()
    result = process(original)
    used = time.perf_counter() - started
    assert used / ((before + fixed_work(small)) / 2) < 4.5
    assert (result.width, result.height) == (4000, 2500)
    assert decode(result.data).size == (4000, 2500)


def test_a_photo_of_the_stored_size_is_not_resized() -> None:
    result = process(picture(size=(400, 4000)))
    assert (result.width, result.height) == (400, 4000)
    assert process(picture("PNG", (8000, 400))).height == 200
