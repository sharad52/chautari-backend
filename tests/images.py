"""Image files for tests, made on the spot."""

import io
import struct
from typing import Any

from PIL import Image, ImageCms

RED, BLUE = (200, 30, 30), (30, 30, 200)
MARKER = "SECRET-GPS-DATA"


def picture(
    fmt: str = "JPEG", size: tuple[int, int] = (600, 400), color: Any = RED, **options: Any
) -> bytes:
    mode = "RGB" if len(color) == 3 else "RGBA"
    return encode(Image.new(mode, size, color), fmt, **options)


def encode(image: Image.Image, fmt: str, **options: Any) -> bytes:
    out = io.BytesIO()
    image.save(out, fmt, **options)
    return out.getvalue()


def decode(data: bytes) -> Image.Image:
    image = Image.open(io.BytesIO(data))
    image.load()
    return image


def near(found: Any, wanted: tuple[int, ...], tolerance: int = 12) -> bool:
    return all(abs(a - b) <= tolerance for a, b in zip(found, wanted, strict=True))


def wide_colour_profile() -> bytes:
    """Display P3, as phones use it: the sRGB profile with other primary colours."""
    profile = bytearray(ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes())
    primaries = {
        b"rXYZ": (0.5151, 0.2412, -0.0011),
        b"gXYZ": (0.2919, 0.6922, 0.0419),
        b"bXYZ": (0.1572, 0.0666, 0.7841),
    }
    for index in range(struct.unpack_from(">I", profile, 128)[0]):
        name, offset, _size = struct.unpack_from(">4sII", profile, 132 + 12 * index)
        if name in primaries:
            values = (round(value * 65536) for value in primaries[name])
            struct.pack_into(">3i", profile, offset + 8, *values)
    return bytes(profile)
