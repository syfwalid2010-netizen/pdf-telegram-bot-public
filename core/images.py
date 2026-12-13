"""Validation and normalisation of user-supplied images."""
from __future__ import annotations

import io

from PIL import Image, ImageOps, UnidentifiedImageError

Image.MAX_IMAGE_PIXELS = 60_000_000  # guard against decompression bombs

MAX_IMAGE_BYTES = 20 * 1024 * 1024
THUMB_MAX_SIDE = 320          # Telegram: thumbnail max 320x320
THUMB_MAX_BYTES = 200 * 1024  # Telegram: thumbnail max 200 KB, JPEG


class ImageError(ValueError):
    """Raised with an Arabic, user-facing message."""


def _open(data: bytes) -> Image.Image:
    if len(data) > MAX_IMAGE_BYTES:
        raise ImageError("الصورة كبيرة جدًا (الحد 20MB).")
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
        raise ImageError("تعذّر قراءة الصورة. أرسل صورة بصيغة JPG أو PNG أو WEBP.") from None
    return ImageOps.exif_transpose(img)


def make_cover_thumbnail(data: bytes) -> bytes:
    """JPEG, longest side <= 320px, <= 200KB (Telegram thumbnail rules)."""
    img = _open(data)
    if img.mode in ("RGBA", "LA", "P"):
        img = img.convert("RGBA")
        bg = Image.new("RGB", img.size, (255, 255, 255))
        bg.paste(img, mask=img.getchannel("A"))
        img = bg
    else:
        img = img.convert("RGB")
    img.thumbnail((THUMB_MAX_SIDE, THUMB_MAX_SIDE), Image.LANCZOS)
    for quality in (90, 80, 70, 60, 50, 40):
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=quality, optimize=True)
        if buf.tell() <= THUMB_MAX_BYTES:
            return buf.getvalue()
    raise ImageError("تعذّر تصغير الصورة ضمن الحد المسموح.")


def normalize_watermark_image(data: bytes, max_side: int = 1600) -> bytes:
    """PNG with alpha (transparency preserved), longest side <= max_side."""
    img = _open(data).convert("RGBA")
    if max(img.size) > max_side:
        img.thumbnail((max_side, max_side), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    return buf.getvalue()


def normalize_first_page_image(data: bytes, max_side: int = 2400) -> bytes:
    """JPEG (RGB, white background for transparent images), longest side <= max_side."""
    img = _open(data)
    if img.mode in ("RGBA", "LA", "P"):
        img = img.convert("RGBA")
        bg = Image.new("RGB", img.size, (255, 255, 255))
        bg.paste(img, mask=img.getchannel("A"))
        img = bg
    else:
        img = img.convert("RGB")
    if max(img.size) > max_side:
        img.thumbnail((max_side, max_side), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=88, optimize=True)
    return buf.getvalue()
