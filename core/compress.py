"""PDF compression (pikepdf + Pillow, no external binaries).

Text and vector content are never rasterised: only embedded raster images are
downsampled / re-encoded as JPEG, and only when that really makes them
smaller. Colour profiles are kept (we replace the image data, not the
/ColorSpace entry). Everything else is rewritten with object streams.

Levels (1 light, 2 medium, 3 high):
    max_dpi - images above this effective resolution are downsampled
    quality - JPEG quality used when re-encoding
"""
from __future__ import annotations

import base64
import binascii
import io
import os
import re
import zlib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import pikepdf
from pikepdf import Name
from PIL import Image

LEVELS = {
    1: {"name": "خفيف", "max_dpi": 300, "quality": 85},
    2: {"name": "متوسط", "max_dpi": 150, "quality": 72},
    3: {"name": "عالٍ", "max_dpi": 110, "quality": 58},
}
MIN_IMAGE_BYTES = 30_000   # smaller images are not worth touching
DEFAULT_PAGE_WIDTH_PT = 595.0


@dataclass
class CompressStats:
    images_total: int = 0
    images_recompressed: int = 0
    image_bytes_before: int = 0
    image_bytes_after: int = 0


def _components(obj: pikepdf.Object) -> int | None:
    """Number of colour components if the colour space is simple, else None."""
    cs = obj.get("/ColorSpace")
    if cs is None:
        return None
    if isinstance(cs, pikepdf.Name):
        return {"/DeviceGray": 1, "/DeviceRGB": 3}.get(str(cs))
    try:
        kind = str(cs[0])
    except Exception:
        return None
    if kind == "/ICCBased":
        n = int(cs[1].get("/N", 0))
        return n if n in (1, 3) else None
    if kind == "/CalGray":
        return 1
    if kind == "/CalRGB":
        return 3
    return None  # Indexed, Separation, Lab, CMYK ... left untouched


_GENERAL = {"/ASCII85Decode", "/ASCIIHexDecode", "/FlateDecode", "/LZWDecode", "/RunLengthDecode"}


def _filters(obj: pikepdf.Object) -> list[str]:
    f = obj.get("/Filter")
    if f is None:
        return []
    if isinstance(f, pikepdf.Array):
        return [str(x) for x in f]
    return [str(f)]


def _kind(obj: pikepdf.Object) -> str | None:
    """'jpeg' = ends in DCT (possibly behind lossless wrappers), 'raw' = pixel data
    behind lossless filters only. Anything else (JPX, JBIG2, CCITT...) -> None."""
    fl = _filters(obj)
    if fl and fl[-1] == "/DCTDecode" and all(x in _GENERAL for x in fl[:-1]):
        if len(fl) > 1 and "/DecodeParms" in obj:
            return None  # wrapped JPEG with predictors: not worth the risk
        return "jpeg"
    if all(x in _GENERAL for x in fl):
        return "raw"
    return None


def _eligible(obj: pikepdf.Object) -> tuple[str, int] | None:
    """(kind, components) if we can safely re-encode this image."""
    if obj.get("/ImageMask", False):
        return None
    if "/Mask" in obj or "/Decode" in obj:
        return None
    smask = obj.get("/SMask")
    if smask is not None and "/Matte" in smask:
        return None
    kind = _kind(obj)
    if kind is None:
        return None
    comps = _components(obj)
    if comps is None:
        return None
    if kind == "raw" and int(obj.get("/BitsPerComponent", 8)) != 8:
        return None
    return kind, comps


def _jpeg_bytes(obj: pikepdf.Object) -> bytes:
    """JPEG bytes of an image stream, undoing ASCII85/Hex/Flate wrappers."""
    data = bytes(obj.read_raw_bytes())
    for f in _filters(obj)[:-1]:
        if f == "/ASCII85Decode":
            data = base64.a85decode(data.strip().removesuffix(b"~>"))
        elif f == "/ASCIIHexDecode":
            data = binascii.unhexlify(re.sub(rb"\s", b"", data).rstrip(b">"))
        elif f == "/FlateDecode":
            data = zlib.decompress(data)
        else:
            raise ValueError(f"unsupported wrapper {f}")
    return data


def _encode(raw: bytes, flt: str, comps: int, width: int, height: int,
            target_w: int, quality: int) -> tuple[bytes, int, int] | None:
    """Decode -> (maybe) downscale -> JPEG. Runs in a worker thread."""
    if flt == "jpeg":
        img = Image.open(io.BytesIO(raw))
        if img.mode not in ("RGB", "L"):
            return None
        if target_w < width:
            img.draft(img.mode, (target_w, max(1, round(height * target_w / width))))  # fast DCT downscale
        img.load()
    else:
        mode = "L" if comps == 1 else "RGB"
        if len(raw) < width * height * comps:
            return None
        img = Image.frombytes(mode, (width, height), raw[: width * height * comps])
        # screenshots / logos / line-art: Flate already does well, JPEG would hurt
        if img.getcolors(maxcolors=256) is not None:
            return None
    if target_w < img.width:
        new_h = max(1, round(img.height * target_w / img.width))
        img = img.resize((target_w, new_h), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=quality, optimize=False)
    return buf.getvalue(), img.width, img.height


def compress_images(pdf: pikepdf.Pdf, level: int, workers: int | None = None) -> CompressStats:
    cfg = LEVELS[level]
    workers = workers or max(1, min(4, os.cpu_count() or 1))
    stats = CompressStats()

    # widest page each image is used on (conservative effective-dpi estimate)
    page_width: dict[tuple[int, int], float] = {}
    for page in pdf.pages:
        try:
            x0, y0, x1, y1 = (float(v) for v in page.cropbox)
            w = abs(x1 - x0)
        except Exception:
            w = DEFAULT_PAGE_WIDTH_PT
        try:
            for img in page.images.values():
                page_width[img.objgen] = max(page_width.get(img.objgen, 0), w)
        except Exception:
            continue

    jobs = []
    for obj in pdf.objects:
        if not isinstance(obj, pikepdf.Stream) or obj.get("/Subtype") != "/Image":
            continue
        stats.images_total += 1
        info = _eligible(obj)
        if info is None:
            continue
        try:
            if int(obj.Length) < MIN_IMAGE_BYTES:
                continue
        except Exception:
            pass
        jobs.append((obj, info))

    def prepare(item):
        """Main thread only: pikepdf objects are not touched from worker threads."""
        obj, (flt, comps) = item
        width, height = int(obj.Width), int(obj.Height)
        pw = page_width.get(obj.objgen, DEFAULT_PAGE_WIDTH_PT)
        dpi = width / (pw / 72.0)
        target_w = width if dpi <= cfg["max_dpi"] else max(16, int(width * cfg["max_dpi"] / dpi))
        try:
            raw = _jpeg_bytes(obj) if flt == "jpeg" else bytes(obj.read_bytes())
        except Exception:  # undecodable stream -> leave the image untouched
            return obj, 0, None
        original = int(obj.Length) if "/Length" in obj else len(raw)
        return obj, original, (raw, flt, comps, width, height, target_w, cfg["quality"])

    def work(args):
        try:
            return _encode(*args)
        except Exception:
            return None

    # bounded window so we never hold every decoded image in memory at once
    with ThreadPoolExecutor(max_workers=workers) as pool:
        window = workers * 2
        for start in range(0, len(jobs), window):
            prepared = [prepare(j) for j in jobs[start:start + window]]
            results = list(pool.map(lambda a: work(a) if a else None, [p[2] for p in prepared]))
            for (obj, original, _), res in zip(prepared, results):
                if res is None:
                    continue
                data, w, h = res
                if len(data) >= original * 0.95:  # no real gain -> keep original
                    continue
                obj.write(data, filter=Name.DCTDecode)
                obj.Width, obj.Height = w, h
                obj.BitsPerComponent = 8
                if "/DecodeParms" in obj:
                    del obj["/DecodeParms"]
                stats.images_recompressed += 1
                stats.image_bytes_before += original
                stats.image_bytes_after += len(data)
    return stats
