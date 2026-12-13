"""Single-pass PDF job. Executed in a separate worker process (see bot/runner.py)
so a crash or a hostile file can never take the bot down.

Order inside the pass:
    1. compress original images   (so the watermark is never recompressed)
    2. prepend the first-page image
    3. draw the watermark on every page
    4. save once
"""
from __future__ import annotations

import os
import time
import traceback

import pikepdf

from . import compress as compress_mod
from . import pdf_ops, watermark


def process_pdf(params: dict) -> dict:
    """params keys:
        input, output           : file paths
        compress_level          : 0 (none) .. 3
        first_page_image        : path to a JPEG or None
        watermark               : WMSettings dict or None
    Returns a plain dict (picklable): ok, sizes, notes, or error_code/message.
    """
    t0 = time.time()
    src, dst = params["input"], params["output"]
    level = int(params.get("compress_level") or 0)
    fp_image = params.get("first_page_image")
    wm = params.get("watermark")
    notes: list[str] = []
    try:
        size_in = os.path.getsize(src)
        pages = pdf_ops.validate_pdf(src)
        needs_rewrite = bool(level or fp_image or wm)
        if not needs_rewrite:
            return {"ok": True, "rewritten": False, "pages": pages, "size_in": size_in,
                    "size_out": size_in, "output": src, "notes": notes, "seconds": time.time() - t0}

        stats = None
        with pikepdf.open(src) as pdf:
            if level:
                stats = compress_mod.compress_images(pdf, level, workers=params.get("workers"))
            if fp_image:
                with open(fp_image, "rb") as fh:
                    pdf_ops.add_first_page_image(pdf, fh.read())
            wm_pages = 0
            if wm:
                settings = watermark.WMSettings.from_dict(wm)
                wm_pages = watermark.apply_watermark(pdf, settings)
            save_kwargs = {"compress_streams": True}
            if level:
                save_kwargs["object_stream_mode"] = pikepdf.ObjectStreamMode.generate
                save_kwargs["recompress_flate"] = level >= 2
            pdf.save(dst, **save_kwargs)

        size_out = os.path.getsize(dst)
        output = dst
        only_compress = level and not fp_image and not wm
        if only_compress and size_out >= size_in:
            # honest result: compression did not help -> hand back the original untouched
            os.remove(dst)
            output, size_out = src, size_in
            notes.append("no_gain")
        return {
            "ok": True, "rewritten": output == dst, "pages": pages + (1 if fp_image else 0),
            "size_in": size_in, "size_out": size_out, "output": output, "notes": notes,
            "images_total": getattr(stats, "images_total", 0),
            "images_recompressed": getattr(stats, "images_recompressed", 0),
            "watermarked_pages": wm_pages, "seconds": time.time() - t0,
        }
    except pdf_ops.PdfError as e:
        return {"ok": False, "error_code": e.code, "message": e.message}
    except MemoryError:
        return {"ok": False, "error_code": "memory", "message": "الملف أكبر مما تسمح به ذاكرة الخادم لهذه العملية."}
    except Exception as e:  # noqa: BLE001 - never let a worker exception escape unreported
        return {"ok": False, "error_code": "internal",
                "message": "حدث خطأ غير متوقع أثناء المعالجة.",
                "detail": f"{type(e).__name__}: {e}\n{traceback.format_exc()}"}


def warmup() -> bool:
    """Called once per worker at startup so heavy imports are already done."""
    return True
