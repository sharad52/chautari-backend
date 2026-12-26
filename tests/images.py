"""Image files for tests, made on the spot."""

import io
from typing import Any

from PIL import Image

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
