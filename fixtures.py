"""Generate test PDFs / images (no external files needed)."""
from __future__ import annotations

import io
import os
import random

import pikepdf
from PIL import Image, ImageDraw, ImageFilter
from reportlab.lib.pagesizes import A4, letter, landscape
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas


def photo_like(w: int, h: int, seed: int = 0) -> Image.Image:
    """Smooth, photo-ish content (gradients + blobs + mild noise)."""
    rnd = random.Random(seed)
    img = Image.new("RGB", (w, h))
    px = img.load()
    # cheap gradient background
    small = Image.new("RGB", (64, 64))
    sp = small.load()
    for y in range(64):
        for x in range(64):
            sp[x, y] = (int(255 * x / 64), int(255 * y / 64), (x * y) % 256)
    img = small.resize((w, h), Image.BICUBIC)
    d = ImageDraw.Draw(img)
    for _ in range(25):
        x, y = rnd.randrange(w), rnd.randrange(h)
        r = rnd.randrange(w // 12, w // 4)
        d.ellipse((x - r, y - r, x + r, y + r), fill=(rnd.randrange(256), rnd.randrange(256), rnd.randrange(256)))
    img = img.filter(ImageFilter.GaussianBlur(w // 150))
    noise = Image.effect_noise((w, h), 18).convert("RGB")
    return Image.blend(img, noise, 0.08)


def jpeg_bytes(img: Image.Image, q: int = 95) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=q)
    return buf.getvalue()


def make_text_pdf(path: str, pages: int = 3, size=A4) -> str:
    c = canvas.Canvas(path, pagesize=size)
    w, h = size
    for p in range(pages):
        c.setFont("Helvetica-Bold", 22)
        c.drawString(60, h - 80, f"Test document - page {p + 1}")
        c.setFont("Helvetica", 11)
        y = h - 120
        for i in range(40):
            c.drawString(60, y, f"Line {i + 1}: The quick brown fox jumps over the lazy dog 0123456789")
            y -= 16
        c.rect(50, 50, w - 100, h - 100)
        c.showPage()
    c.save()
    return path


def make_mixed_geometry_pdf(path: str) -> str:
    """A4 + Letter landscape + a /Rotate 90 page + a page with an offset CropBox."""
    tmp = path + ".tmp.pdf"
    c = canvas.Canvas(tmp, pagesize=A4)
    for size in (A4, landscape(letter), A4, A4):
        c.setPageSize(size)
        c.setFont("Helvetica", 20)
        c.drawString(80, size[1] - 100, f"Page size {int(size[0])}x{int(size[1])}")
        c.rect(40, 40, size[0] - 80, size[1] - 80)
        c.showPage()
    c.save()
    with pikepdf.open(tmp) as pdf:
        pdf.pages[2].obj["/Rotate"] = 90
        pdf.pages[3].obj["/CropBox"] = [50, 60, 500, 780]
        pdf.save(path)
    os.remove(tmp)
    return path


def make_scan_pdf(path: str, pages: int = 3, px=(2480, 3508), fmt: str = "jpeg", seed: int = 1) -> str:
    """Image-only pages like a scanned book (A4 @ 300 dpi by default)."""
    c = canvas.Canvas(path, pagesize=A4)
    for p in range(pages):
        img = photo_like(px[0], px[1], seed + p)
        if fmt == "jpeg":
            reader = ImageReader(io.BytesIO(jpeg_bytes(img, 93)))
        else:
            buf = io.BytesIO()
            img.save(buf, "PNG", compress_level=1)
            reader = ImageReader(io.BytesIO(buf.getvalue()))
        c.drawImage(reader, 0, 0, width=A4[0], height=A4[1])
        c.showPage()
    c.save()
    return path


def make_logo_png(path: str, size: int = 400, transparent: bool = True) -> str:
    """Round logo with transparent corners (or white background when not transparent)."""
    bg = (0, 0, 0, 0) if transparent else (255, 255, 255, 255)
    img = Image.new("RGBA", (size, size), bg)
    d = ImageDraw.Draw(img)
    d.ellipse((10, 10, size - 10, size - 10), fill=(200, 30, 30, 255))
    d.ellipse((size // 4, size // 4, size * 3 // 4, size * 3 // 4), fill=(255, 255, 255, 255))
    d.rectangle((size // 2 - 15, size // 4, size // 2 + 15, size * 3 // 4), fill=(30, 30, 200, 255))
    img.save(path)
    return path


def make_wide_logo_png(path: str) -> str:
    """Non-square logo (3:1) to test aspect-ratio preservation."""
    img = Image.new("RGBA", (900, 300), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((0, 0, 899, 299), radius=60, fill=(20, 120, 60, 255))
    d.ellipse((30, 30, 270, 270), fill=(255, 255, 255, 255))
    img.save(path)
    return path


def make_photo_jpg(path: str, w=1200, h=800) -> str:
    photo_like(w, h, 7).save(path, "JPEG", quality=90)
    return path


def make_raw_scan_pdf(path: str, pages: int = 3, px=(2480, 3508), kind: str = "dct", seed: int = 11) -> str:
    """Scan-like PDF as real scanners/office tools write it: ONE image filter
    (DCTDecode) or raw Flate pixels. No ASCII85 wrapper (unlike reportlab)."""
    import zlib

    pdf = pikepdf.new()
    for i in range(pages):
        im = photo_like(px[0], px[1], seed + i)
        if kind == "dct":
            data, flt = jpeg_bytes(im, 93), pikepdf.Name.DCTDecode
        else:
            data, flt = zlib.compress(im.tobytes(), 1), pikepdf.Name.FlateDecode
        img = pdf.make_stream(data)
        img.Type = pikepdf.Name.XObject
        img.Subtype = pikepdf.Name.Image
        img.Width, img.Height = px
        img.ColorSpace = pikepdf.Name.DeviceRGB
        img.BitsPerComponent = 8
        img.Filter = flt
        page = pdf.add_blank_page(page_size=A4)
        page.Resources = pikepdf.Dictionary(XObject=pikepdf.Dictionary(Im0=img))
        page.Contents = pdf.make_stream(b"q 595.276 0 0 841.89 0 0 cm /Im0 Do Q")
    pdf.save(path)
    return path
