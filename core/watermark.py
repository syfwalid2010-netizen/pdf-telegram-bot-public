"""Text / image watermarks for PDF pages (pikepdf + Pillow).

Pipeline (one code path for preview *and* final output, so they match):

1. Render the watermark to a transparent RGBA bitmap (text via text_render,
   image via the user's PNG/JPG), relative to the page width.
2. Rotate (0 / 45 / 90 ...), bake the opacity into the alpha channel, and
   clamp so it never leaves the page.
3. Embed it ONCE per distinct page geometry as an image XObject with a soft
   mask (real transparency - no white box) and draw it on top of every page.
   Pages with /Rotate and non-zero crop-box origins are handled.
"""
from __future__ import annotations

import io
import os
import shutil
import subprocess
import tempfile
import zlib
from dataclasses import asdict, dataclass, field

import pikepdf
from pikepdf import Name
from PIL import Image, ImageChops, ImageDraw

from . import text_render

PX_PER_PT = 4.0      # raster resolution of the watermark bitmap (~288 dpi)
MAX_WM_PX = 3000
MARGIN_RATIO = 0.04  # distance from the page edge for corner/edge positions

POSITIONS = ("tl", "tc", "tr", "ml", "mc", "mr", "bl", "bc", "br")
ROTATIONS = {"h": 0, "d": 45, "v": 90}

SIZE_LEVELS = {1: 10, 2: 20, 3: 30, 4: 45, 5: 65}  # % of page width
COLORS = {
    "black": "#000000", "gray": "#808080", "white": "#FFFFFF", "blue": "#1E64E6",
    "navy": "#0B2A6F", "red": "#D62828", "green": "#1B8A3A", "orange": "#F77F00",
    "purple": "#7B2CBF", "brown": "#7F4F24",
}


@dataclass
class WMSettings:
    kind: str = "text"            # "text" | "image"
    text: str = ""
    image_path: str | None = None
    position: str = "mc"
    size_pct: int = 30            # width of the (unrotated) watermark, % of page width
    color: str = "#808080"
    opacity: int = 40             # 10..100 (%)
    angle: int = 45               # degrees, counter-clockwise
    remove_white: bool = False    # image: make near-white pixels transparent
    circle: bool = False          # image: keep only the inscribed circle (drops square corners)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "WMSettings":
        known = {k: v for k, v in d.items() if k in cls.__dataclass_fields__}
        return cls(**known)

    def validate(self) -> None:
        if self.kind not in ("text", "image"):
            raise ValueError("نوع العلامة غير صالح")
        if self.position not in POSITIONS:
            raise ValueError("موضع غير صالح")
        if not (1 <= self.size_pct <= 100):
            raise ValueError("حجم غير صالح")
        if not (1 <= self.opacity <= 100):
            raise ValueError("شفافية غير صالحة")
        if self.kind == "text" and not text_render.clean_text(self.text):
            raise ValueError("نص العلامة المائية فارغ")
        if self.kind == "image" and not (self.image_path and os.path.isfile(self.image_path)):
            raise ValueError("صورة العلامة المائية غير موجودة")


def hex_to_rgb(value: str) -> tuple[int, int, int]:
    value = value.lstrip("#")
    return int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16)


# --------------------------------------------------------------------- bitmap
def _remove_white(img: Image.Image) -> Image.Image:
    r, g, b, a = img.split()
    darkest = ImageChops.darker(ImageChops.darker(r, g), b)
    keep = darkest.point(lambda v: 0 if v >= 245 else min(255, (245 - v) * 5))
    img.putalpha(ImageChops.multiply(a, keep))
    return img


def _circle_crop(img: Image.Image) -> Image.Image:
    """Centre-crop to a square and keep only the inscribed circle (anti-aliased)."""
    side = min(img.size)
    left, top = (img.width - side) // 2, (img.height - side) // 2
    img = img.crop((left, top, left + side, top + side))
    ss, inset = 4, max(1, round(side * 0.01))
    mask = Image.new("L", (side * ss, side * ss), 0)
    ImageDraw.Draw(mask).ellipse((inset * ss, inset * ss, (side - inset) * ss - 1, (side - inset) * ss - 1), fill=255)
    mask = mask.resize((side, side), Image.LANCZOS)
    img.putalpha(ImageChops.multiply(img.getchannel("A"), mask))
    return img


def _base_bitmap(s: WMSettings, view_w_pt: float) -> Image.Image:
    target_px = int(max(16, min(MAX_WM_PX, s.size_pct / 100.0 * view_w_pt * PX_PER_PT)))
    if s.kind == "text":
        return text_render.render_text(s.text, hex_to_rgb(s.color), target_px)
    img = Image.open(s.image_path).convert("RGBA")
    if s.circle:
        img = _circle_crop(img)
    if s.remove_white:
        img = _remove_white(img)
    box = img.getchannel("A").getbbox()  # trim empty transparent borders
    if box:
        img = img.crop(box)
    ratio = target_px / img.width  # keep aspect ratio exactly
    new_size = (target_px, max(1, round(img.height * ratio)))
    return img.resize(new_size, Image.LANCZOS)


def _finish_bitmap(img: Image.Image, s: WMSettings, page_rot: int) -> Image.Image:
    if s.angle % 360:
        img = img.rotate(s.angle, expand=True, resample=Image.BICUBIC)
    if page_rot:  # cancel the page's own display rotation so the mark looks upright
        img = img.rotate(page_rot, expand=True)
    if s.opacity < 100:
        a = img.getchannel("A").point(lambda v: v * s.opacity // 100)
        img.putalpha(a)
    return img


# --------------------------------------------------------------- geometry
def _page_rotation(page: pikepdf.Page) -> int:
    obj = page.obj
    while obj is not None:
        if "/Rotate" in obj:
            r = int(obj["/Rotate"]) % 360
            return r if r in (0, 90, 180, 270) else 0
        obj = obj.get("/Parent")
    return 0


def _page_box(page: pikepdf.Page) -> tuple[float, float, float, float]:
    x0, y0, x1, y1 = (float(v) for v in page.cropbox)
    return min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)


@dataclass
class Placement:
    bitmap: Image.Image
    x: float      # lower-left corner in user space (pt)
    y: float
    w: float      # drawn size in user space (pt)
    h: float


def compute_placement(s: WMSettings, x0: float, y0: float, wu: float, hu: float, rot: int) -> Placement:
    """wu/hu: unrotated page size; rot: page /Rotate."""
    vw, vh = (hu, wu) if rot in (90, 270) else (wu, hu)  # what the reader sees
    base = _base_bitmap(s, vw)
    # build in *view* orientation, then compensate the page rotation
    view_bitmap = _finish_bitmap(base, s, 0)
    rw, rh = view_bitmap.width / PX_PER_PT, view_bitmap.height / PX_PER_PT

    margin = MARGIN_RATIO * min(vw, vh)
    fit = min(1.0, (vw - 2 * margin) / rw, (vh - 2 * margin) / rh)
    rw, rh = rw * fit, rh * fit

    col, row = s.position[1], s.position[0]  # e.g. "tl" -> row t, col l
    cx = {"l": margin + rw / 2, "c": vw / 2, "r": vw - margin - rw / 2}[col]
    cy = {"t": vh - margin - rh / 2, "m": vh / 2, "b": margin + rh / 2}[row]

    # view coords (origin bottom-left of what the reader sees) -> user space
    if rot == 0:
        ux, uy = cx, cy
    elif rot == 90:
        ux, uy = wu - cy, cx
    elif rot == 180:
        ux, uy = wu - cx, hu - cy
    else:  # 270
        ux, uy = cy, hu - cx

    bitmap = view_bitmap.rotate(rot, expand=True) if rot else view_bitmap
    dw, dh = (rh, rw) if rot in (90, 270) else (rw, rh)
    return Placement(bitmap, x0 + ux - dw / 2, y0 + uy - dh / 2, dw, dh)


# ------------------------------------------------------------------ PDF I/O
def _bitmap_to_xobject(pdf: pikepdf.Pdf, bitmap: Image.Image) -> pikepdf.Object:
    rgb = bitmap.convert("RGB")
    alpha = bitmap.getchannel("A")
    smask = pdf.make_stream(zlib.compress(alpha.tobytes(), 3))
    smask.Type = Name.XObject
    smask.Subtype = Name.Image
    smask.Width, smask.Height = alpha.width, alpha.height
    smask.ColorSpace = Name.DeviceGray
    smask.BitsPerComponent = 8
    smask.Filter = Name.FlateDecode

    img = pdf.make_stream(zlib.compress(rgb.tobytes(), 3))
    img.Type = Name.XObject
    img.Subtype = Name.Image
    img.Width, img.Height = rgb.width, rgb.height
    img.ColorSpace = Name.DeviceRGB
    img.BitsPerComponent = 8
    img.Filter = Name.FlateDecode
    img.SMask = smask
    return img


def apply_watermark(pdf: pikepdf.Pdf, s: WMSettings) -> int:
    """Draw the watermark on every page. Returns the number of pages marked."""
    s.validate()
    cache: dict[tuple, tuple[pikepdf.Object, Placement]] = {}
    count = 0
    for page in pdf.pages:
        x0, y0, x1, y1 = _page_box(page)
        wu, hu = x1 - x0, y1 - y0
        if wu <= 0 or hu <= 0:
            continue
        rot = _page_rotation(page)
        key = (round(x0, 1), round(y0, 1), round(wu, 1), round(hu, 1), rot)
        if key not in cache:
            pl = compute_placement(s, x0, y0, wu, hu, rot)
            cache[key] = (_bitmap_to_xobject(pdf, pl.bitmap), pl)
        xobj, pl = cache[key]
        name = page.add_resource(xobj, Name.XObject, prefix="BotWM")
        page.contents_add(pdf.make_stream(b"q\n"), prepend=True)
        page.contents_add(
            pdf.make_stream(
                f"Q\nq\n{pl.w:.3f} 0 0 {pl.h:.3f} {pl.x:.3f} {pl.y:.3f} cm\n{name} Do\nQ\n".encode()
            )
        )
        count += 1
    return count


# ------------------------------------------------------------------- preview
A4 = (595.276, 841.89)


def needs_dark_bg(s: WMSettings) -> bool:
    """A white text watermark would be invisible on the white preview page."""
    if s.kind != "text":
        return False
    return min(hex_to_rgb(s.color)) >= 225


def render_preview(s: WMSettings, base_pdf: str | None = None, dpi: int = 90) -> bytes:
    """JPEG preview of the real result on a blank A4 page (or on the first
    page of `base_pdf`). Uses the exact code path of the final output."""
    s.validate()
    with tempfile.TemporaryDirectory(prefix="wmprev_") as tmp:
        pdf_path = os.path.join(tmp, "p.pdf")
        if base_pdf:
            with pikepdf.open(base_pdf) as src:
                dst = pikepdf.new()
                dst.pages.append(src.pages[0])
                apply_watermark(dst, s)
                dst.save(pdf_path)
        else:
            dst = pikepdf.new()
            page = dst.add_blank_page(page_size=A4)
            if needs_dark_bg(s):
                page.contents_add(dst.make_stream(f"0.45 g 0 0 {A4[0]} {A4[1]} re f\n".encode()))
            apply_watermark(dst, s)
            dst.save(pdf_path)

        if shutil.which("pdftoppm"):
            out_prefix = os.path.join(tmp, "out")
            subprocess.run(
                ["pdftoppm", "-jpeg", "-jpegopt", "quality=85", "-r", str(dpi), "-f", "1", "-l", "1",
                 "-singlefile", pdf_path, out_prefix],
                check=True, timeout=60, capture_output=True,
            )
            with open(out_prefix + ".jpg", "rb") as fh:
                return fh.read()

        # Fallback (no poppler): composite with Pillow using the same layout.
        W, H = A4
        pl = compute_placement(s, 0, 0, W, H, 0)
        scale = dpi / 72.0
        canvas = Image.new("RGB", (round(W * scale), round(H * scale)), (115, 115, 115) if needs_dark_bg(s) else "white")
        bm = pl.bitmap.resize((max(1, round(pl.w * scale)), max(1, round(pl.h * scale))), Image.LANCZOS)
        canvas.paste(bm, (round(pl.x * scale), round((H - pl.y - pl.h) * scale)), bm)
        buf = io.BytesIO()
        canvas.save(buf, "JPEG", quality=85)
        return buf.getvalue()
