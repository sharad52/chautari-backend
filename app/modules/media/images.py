"""Turns an upload into a clean image (MU-01, MU-03, MU-04).

The upload is decoded and only its pixels are written again, in the same format. That
drops location data, scripts, anything appended, and files that only look like images.
The uploaded bytes are never stored, which is why there is no malware scan (§10).
Runs in a thread: a large photo takes seconds.
"""

import base64
import io
import warnings
from dataclasses import dataclass
from typing import Any

from PIL import Image, ImageCms

MIN_SIDE = 400
MAX_SIDE = 8000
MAX_PIXELS = 40_000_000
PREVIEW_SIDE = 16
# The site shows at most 3840 pixels, and the frontend waits 10 seconds for an upload:
# writing 40 megapixels as WebP or AVIF can take longer than that on a busy server.
STORED_SIDE = 4000

# What Pillow recognises by content -> (stored as, content type, file ending). MPO is a
# JPEG with a second picture behind it, as many phones make; only the photo is kept.
FORMATS = {
    "JPEG": ("JPEG", "image/jpeg", "jpg"),
    "MPO": ("JPEG", "image/jpeg", "jpg"),
    "PNG": ("PNG", "image/png", "png"),
    "WEBP": ("WEBP", "image/webp", "webp"),
    "AVIF": ("AVIF", "image/avif", "avif"),
}
# How a camera was held (EXIF tag 274) -> what puts the photo upright.
_ORIENTATION = 0x0112
_TURNS = {
    2: Image.Transpose.FLIP_LEFT_RIGHT,
    3: Image.Transpose.ROTATE_180,
    4: Image.Transpose.FLIP_TOP_BOTTOM,
    5: Image.Transpose.TRANSPOSE,
    6: Image.Transpose.ROTATE_270,
    7: Image.Transpose.TRANSVERSE,
    8: Image.Transpose.ROTATE_90,
}


class BadImageError(Exception):
    """The message is written for the person who uploaded the file."""


@dataclass(frozen=True)
class ProcessedImage:
    data: bytes
    mime_type: str
    extension: str
    width: int
    height: int
    blur_data_url: str


def _to_srgb(image: Image.Image, mode: str) -> Image.Image:
    profile = image.info.get("icc_profile")
    if profile:
        try:
            converted = ImageCms.profileToProfile(
                image,
                ImageCms.ImageCmsProfile(io.BytesIO(profile)),
                ImageCms.createProfile("sRGB"),
                outputMode=mode,
            )
        except (ImageCms.PyCMSError, OSError, ValueError, TypeError):
            pass  # a broken or unsuitable profile: use the numbers as they are
        else:
            if converted is not None:
                return converted
    if image.mode.startswith("I;16"):  # 16-bit grey: a plain convert would cut it off at 255
        image = image.point(lambda value: value * (1 / 256)).convert("L")
    return image if image.mode == mode else image.convert(mode)


def _turn(image: Image.Image) -> Image.Transpose | None:
    """Only this one tag: cameras write all sorts of nonsense in the others."""
    try:
        return _TURNS.get(image.getexif().get(_ORIENTATION, 1))
    except Exception:  # noqa: BLE001  # unreadable photo data: take the photo as it is
        return None


def _load_small(image: Image.Image) -> None:
    """Decode. A large JPEG is read at half size, which takes a quarter of the memory."""
    factor = STORED_SIDE / max(image.size)
    if factor < 1:
        image.draft(None, (int(image.width * factor), int(image.height * factor)))
    image.load()


def _clean(image: Image.Image) -> Image.Image:
    """Upright, in sRGB, not larger than needed, and holding nothing but pixels."""
    see_through = "A" in image.getbands() or "transparency" in image.info
    mode = "RGBA" if see_through else "RGB"
    turn = _turn(image)
    if image.mode in {"1", "P", "PA", "LA", "La", "RGBa"}:  # cannot be made smaller well
        image = image.convert(mode)
    # First smaller, then the rest: a full-size copy takes 120 to 160 MB.
    if not image.mode.startswith("I;16"):
        image.thumbnail((STORED_SIDE, STORED_SIDE), Image.Resampling.LANCZOS)  # never enlarges
    pixels = _to_srgb(image, mode)
    pixels.thumbnail((STORED_SIDE, STORED_SIDE), Image.Resampling.LANCZOS)
    if turn is not None:
        pixels = pixels.transpose(turn)
    pixels.info = {}
    return pixels


def _encoded(image: Image.Image, fmt: str) -> bytes:
    options: dict[str, Any] = {
        "JPEG": {"quality": 88, "progressive": True},
        "PNG": {"compress_level": 6},
        "WEBP": {"quality": 85, "method": 2},
        "AVIF": {"quality": 75, "speed": 9},
    }[fmt]
    out = io.BytesIO()
    image.save(out, fmt, **options)
    return out.getvalue()


def _preview(image: Image.Image) -> str:
    small = image.copy()
    small.thumbnail((PREVIEW_SIDE, PREVIEW_SIDE))
    out = io.BytesIO()
    small.save(out, "WEBP", quality=40, method=4)
    return "data:image/webp;base64," + base64.b64encode(out.getvalue()).decode()


def _check(image: Image.Image) -> None:
    """Uses the header only: nothing is decoded yet."""
    if image.format != "MPO" and getattr(image, "n_frames", 1) > 1:
        msg = "Animated images are not allowed."
        raise BadImageError(msg)
    width, height = image.size
    if min(width, height) < MIN_SIDE:
        msg = f"The image must be at least {MIN_SIDE} pixels on each side."
        raise BadImageError(msg)
    if max(width, height) > MAX_SIDE or width * height > MAX_PIXELS:
        msg = "The image must be at most 8000 pixels on each side and 40 megapixels in all."
        raise BadImageError(msg)


def process(data: bytes) -> ProcessedImage:
    try:
        with Image.open(io.BytesIO(data), formats=("JPEG", "PNG", "WEBP", "AVIF")) as image:
            fmt, mime_type, extension = FORMATS[image.format or ""]
            _check(image)
            _load_small(image)
            clean = _clean(image)
    except (BadImageError, MemoryError):
        raise
    except Exception as error:  # a damaged file can make a decoder raise almost anything
        msg = "Use a JPEG, PNG, WebP or AVIF image."
        raise BadImageError(msg) from error
    return ProcessedImage(
        data=_encoded(clean, fmt),
        mime_type=mime_type,
        extension=extension,
        width=clean.width,
        height=clean.height,
        blur_data_url=_preview(clean),
    )


# Between 89 and 179 megapixels Pillow only warns. Treat that as unreadable too.
warnings.simplefilter("error", Image.DecompressionBombWarning)
