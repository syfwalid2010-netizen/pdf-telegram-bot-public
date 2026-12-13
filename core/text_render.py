"""Render text (Arabic / English / mixed) into a transparent RGBA image.

Arabic shaping (letter joining) and right-to-left layout are handled by
libraqm (HarfBuzz + FriBidi) when Pillow has it. If it is missing we fall
back to arabic-reshaper + python-bidi, so letters are never shown detached.
"""
from __future__ import annotations

import glob
import os
import re
import unicodedata
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFont, features

RAQM = features.check("raqm")

_ARABIC_RE = re.compile(r"[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF\uFB50-\uFDFF\uFE70-\uFEFF]")

# Font preference lists. Noto Naskh / Noto Sans Arabic contain ONLY Arabic glyphs:
# English text drawn with them disappears. So when the text has Latin letters or
# digits we choose a font that covers both scripts first.
_ARABIC_ONLY_PATTERNS = [
    "assets/fonts/*.ttf",
    "assets/fonts/*.otf",
    "/usr/share/fonts/**/NotoNaskhArabic-Bold.ttf",
    "/usr/share/fonts/**/NotoNaskhArabic*.ttf",
    "/usr/share/fonts/**/NotoSansArabic-Bold.ttf",
    "/usr/share/fonts/**/NotoSansArabic*.ttf",
    "/usr/share/fonts/**/Amiri-Bold.ttf",
    "/usr/share/fonts/**/Amiri*.ttf",
    "/usr/share/fonts/**/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/**/DejaVuSans.ttf",
    "/usr/local/share/fonts/**/*.ttf",
]
_BOTH_SCRIPTS_PATTERNS = [
    "assets/fonts/*.ttf",
    "assets/fonts/*.otf",
    "/usr/share/fonts/**/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/**/Amiri-Bold.ttf",
    "/usr/share/fonts/**/DejaVuSans.ttf",
    "/usr/share/fonts/**/Amiri-Regular.ttf",
    "/usr/local/share/fonts/**/*.ttf",
]
_LATIN_RE = re.compile(r"[A-Za-z0-9\u00C0-\u024F]")

MAX_TEXT_LEN = 120
MAX_LINES = 3


def needs_latin(text: str) -> bool:
    return bool(_LATIN_RE.search(text))


def pick_font(patterns: list[str], base: str | None = None) -> str | None:
    base = base or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for pattern in patterns:
        full = pattern if os.path.isabs(pattern) else os.path.join(base, pattern)
        hits = sorted(glob.glob(full, recursive=True))
        if hits:
            return hits[0]
    return None


@lru_cache(maxsize=4)
def find_font_path(latin: bool = False) -> str:
    env = os.getenv("FONT_PATH")
    if env and os.path.isfile(env):
        return env
    found = pick_font(_BOTH_SCRIPTS_PATTERNS if latin else _ARABIC_ONLY_PATTERNS)
    if found:
        return found
    raise RuntimeError("لم يتم العثور على خط يدعم العربية. ثبّت fonts-dejavu-core أو ضع ملف TTF في assets/fonts")


def has_arabic(text: str) -> bool:
    return bool(_ARABIC_RE.search(text))


def is_rtl(text: str) -> bool:
    """Base direction decided by the first strongly-directional character."""
    for ch in text:
        bidi = unicodedata.bidirectional(ch)
        if bidi in ("R", "AL"):
            return True
        if bidi == "L":
            return False
    return False


def clean_text(text: str) -> str:
    text = text.replace("\r", "")
    lines = [ln.strip() for ln in text.split("\n")]
    lines = [ln for ln in lines if ln][:MAX_LINES]
    return "\n".join(lines)[:MAX_TEXT_LEN]


def _fallback_shape(line: str) -> str:
    try:
        import arabic_reshaper  # type: ignore

        try:
            from bidi import get_display  # type: ignore  (python-bidi >= 0.5)
        except ImportError:  # pragma: no cover
            from bidi.algorithm import get_display  # type: ignore

        return get_display(arabic_reshaper.reshape(line))
    except Exception:  # pragma: no cover - libraries missing
        return line


def _font(size: int, path: str) -> ImageFont.FreeTypeFont:
    if RAQM:
        return ImageFont.truetype(path, size, layout_engine=ImageFont.Layout.RAQM)
    return ImageFont.truetype(path, size, layout_engine=ImageFont.Layout.BASIC)


def _measure(draw: ImageDraw.ImageDraw, text: str, font, direction):
    kwargs = {"align": "center", "spacing": int(font.size * 0.25)}
    if RAQM and direction:
        kwargs["direction"] = direction
    return draw.multiline_textbbox((0, 0), text, font=font, **kwargs), kwargs


def render_text(text: str, color: tuple[int, int, int], target_width_px: int) -> Image.Image:
    """Return a tightly-cropped RGBA image whose width is ~target_width_px."""
    text = clean_text(text)
    if not text:
        raise ValueError("النص فارغ")
    direction = "rtl" if is_rtl(text) else "ltr"
    if not RAQM and has_arabic(text):
        text = "\n".join(_fallback_shape(ln) for ln in text.split("\n"))
        direction = None

    path = find_font_path(needs_latin(text))
    probe = ImageDraw.Draw(Image.new("L", (8, 8)))
    base_size = 200
    bbox, _ = _measure(probe, text, _font(base_size, path), direction)
    base_w = max(1, bbox[2] - bbox[0])
    size = max(8, int(base_size * target_width_px / base_w))
    size = min(size, 2400)

    font = _font(size, path)
    bbox, kwargs = _measure(probe, text, font, direction)
    pad = max(2, size // 12)
    w = bbox[2] - bbox[0] + pad * 2
    h = bbox[3] - bbox[1] + pad * 2
    img = Image.new("RGBA", (w, h), (*color, 0))
    draw = ImageDraw.Draw(img)
    draw.multiline_text((pad - bbox[0], pad - bbox[1]), text, font=font, fill=(*color, 255), **kwargs)
    # crop transparent borders so positioning is exact
    box = img.getchannel("A").getbbox()
    return img.crop(box) if box else img
