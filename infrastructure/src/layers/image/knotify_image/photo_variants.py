"""Turn one uploaded photo into the five WebP files the app serves.

Pure module: bytes in, bytes out. No AWS, no database, no environment.

Files produced (longest side in pixels, never enlarged):

    clear_thumb 200   clear_card 800   clear_full 1440
    blur_thumb  200   blur_card  800

A blurred file is built from a 24 px shrink of the photo that is enlarged and
smoothed, so the detail is gone from the pixels. It is never a light blur of
the full-size image, which could be sharpened back.

EXIF orientation is applied, then every piece of metadata (EXIF, GPS, ICC,
XMP) is dropped: output images are rebuilt from pixels only.
"""

from __future__ import annotations

import io
from dataclasses import dataclass

from PIL import Image, ImageFilter, ImageOps

MAX_PIXELS = 40_000_000
BLUR_SOURCE_LONGEST_SIDE = 24
START_QUALITY = 80
MIN_QUALITY = 60
QUALITY_STEP = 5
ACCEPTED_FORMATS = frozenset({"JPEG", "PNG", "WEBP"})

THUMB_LONGEST_SIDE = 200
CARD_LONGEST_SIDE = 800
FULL_LONGEST_SIDE = 1440

THUMB_BUDGET_BYTES = 25 * 1024
CARD_BUDGET_BYTES = 120 * 1024
FULL_BUDGET_BYTES = 300 * 1024


class InvalidImage(ValueError):
    """The bytes are not a photo this module accepts."""


@dataclass(frozen=True)
class VariantSpec:
    name: str
    longest_side: int
    budget_bytes: int
    blurred: bool


VARIANT_SPECS = (
    VariantSpec("clear_thumb", THUMB_LONGEST_SIDE, THUMB_BUDGET_BYTES, False),
    VariantSpec("clear_card", CARD_LONGEST_SIDE, CARD_BUDGET_BYTES, False),
    VariantSpec("clear_full", FULL_LONGEST_SIDE, FULL_BUDGET_BYTES, False),
    VariantSpec("blur_thumb", THUMB_LONGEST_SIDE, THUMB_BUDGET_BYTES, True),
    VariantSpec("blur_card", CARD_LONGEST_SIDE, CARD_BUDGET_BYTES, True),
)


def make_variants(data: bytes) -> dict[str, bytes]:
    """Return {variant name: WebP bytes} for the five variants.

    Raises InvalidImage for non-images, truncated files and images above
    MAX_PIXELS. The pixel limit is checked from the header, before any decode.
    """
    source = _decode_clean_rgb(data)
    return {spec.name: _render(source, spec) for spec in VARIANT_SPECS}


def _decode_clean_rgb(data: bytes) -> Image.Image:
    try:
        image = Image.open(io.BytesIO(data))
    except (OSError, Image.DecompressionBombError) as error:
        raise InvalidImage("not a readable image") from error
    if image.format not in ACCEPTED_FORMATS:
        raise InvalidImage(f"unsupported format {image.format}")
    width, height = image.size
    if width * height > MAX_PIXELS:
        raise InvalidImage(f"{width}x{height} exceeds {MAX_PIXELS} pixels")
    try:
        image.load()
    except (OSError, SyntaxError, ValueError) as error:
        raise InvalidImage("truncated or corrupt image") from error
    oriented = ImageOps.exif_transpose(image)
    return _flatten_to_rgb(oriented)


def _flatten_to_rgb(image: Image.Image) -> Image.Image:
    """Composite onto white and return a fresh RGB image with empty metadata."""
    rgba = image.convert("RGBA")
    canvas = Image.new("RGB", rgba.size, (255, 255, 255))
    canvas.paste(rgba, mask=rgba.getchannel("A"))
    return canvas


def _fit(image: Image.Image, longest_side: int) -> Image.Image:
    scale = longest_side / max(image.size)
    if scale >= 1:
        return image
    size = (max(1, round(image.width * scale)), max(1, round(image.height * scale)))
    return image.resize(size, Image.Resampling.LANCZOS)


def _blur(source: Image.Image, target: Image.Image) -> Image.Image:
    tiny = _fit(source, BLUR_SOURCE_LONGEST_SIDE)
    enlarged = tiny.resize(target.size, Image.Resampling.BICUBIC)
    return enlarged.filter(ImageFilter.GaussianBlur(radius=max(target.size) / 50))


def _render(source: Image.Image, spec: VariantSpec) -> bytes:
    fitted = _fit(source, spec.longest_side)
    image = _blur(source, fitted) if spec.blurred else fitted
    return _encode_within_budget(image, spec.budget_bytes)


def _encode_within_budget(image: Image.Image, budget_bytes: int) -> bytes:
    encoded = b""
    for quality in range(START_QUALITY, MIN_QUALITY - 1, -QUALITY_STEP):
        buffer = io.BytesIO()
        image.save(buffer, format="WEBP", quality=quality)
        encoded = buffer.getvalue()
        if len(encoded) <= budget_bytes:
            break
    return encoded
