"""Run:  python -m tests.run_tests        (add --big to include the 300MB test)

No pytest needed. Every test prints PASS/FAIL; the summary is also written to
tests/RESULTS.txt. Telegram I/O itself cannot be tested offline - see README.
"""
from __future__ import annotations

import asyncio
import io
import math
import os
import resource
import shutil
import subprocess
import sys
import tempfile
import time
import traceback

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import pikepdf  # noqa: E402
from PIL import Image, ImageChops, ImageStat  # noqa: E402
from pypdf import PdfReader  # noqa: E402

from bot.db import Database  # noqa: E402
from core import caption, images, pdf_ops, processor, text_render, watermark  # noqa: E402
from core.watermark import WMSettings  # noqa: E402
from tests import fixtures as fx  # noqa: E402

TMP = tempfile.mkdtemp(prefix="pdfbot_tests_")
RESULTS: list[tuple[str, bool, str]] = []
INFO: list[str] = []


def p(name: str) -> str:
    return os.path.join(TMP, name)


def render(pdf: str, page: int = 1, dpi: int = 50) -> Image.Image:
    out = p(f"r_{os.path.basename(pdf)}_{page}_{dpi}_{time.time_ns()}")
    subprocess.run(["pdftoppm", "-png", "-r", str(dpi), "-f", str(page), "-l", str(page), "-singlefile", pdf, out],
                   check=True, capture_output=True, timeout=120)
    return Image.open(out + ".png").convert("L")


def ink(img: Image.Image, thresh: int = 250):
    """(count, centroid_x_frac, centroid_y_frac, bbox) of non-white pixels."""
    w, h = img.size
    data = img.load()
    n = sx = sy = 0
    x0, y0, x1, y1 = w, h, 0, 0
    for y in range(h):
        for x in range(w):
            v = data[x, y]
            if v < thresh:
                wgt = 255 - v
                n += 1
                sx += x * wgt
                sy += y * wgt
                x0, y0, x1, y1 = min(x0, x), min(y0, y), max(x1, x), max(y1, y)
    if not n:
        return 0, 0, 0, None
    tot = sum(255 - data[x, y] for y in range(h) for x in range(w) if data[x, y] < thresh)
    return n, sx / tot / w, sy / tot / h, (x0, y0, x1, y1)


def run(name: str):
    def deco(fn):
        t0 = time.time()
        try:
            detail = fn() or ""
            RESULTS.append((name, True, f"{detail} [{time.time() - t0:.1f}s]"))
            print(f"PASS  {name}  {detail}")
        except Exception as e:  # noqa: BLE001
            RESULTS.append((name, False, f"{type(e).__name__}: {e}"))
            print(f"FAIL  {name}\n{traceback.format_exc()}")
        return fn
    return deco


def process(**params):
    params.setdefault("output", p(f"out_{time.time_ns()}.pdf"))
    r = processor.process_pdf(params)
    assert r["ok"], r
    return r


# ------------------------------------------------------------------ fixtures
TEXT = fx.make_text_pdf(p("text.pdf"), pages=3)
GEO = fx.make_mixed_geometry_pdf(p("geo.pdf"))
SCAN_JPG = fx.make_scan_pdf(p("scan_jpg.pdf"), pages=3, fmt="jpeg")
SCAN_PNG = fx.make_scan_pdf(p("scan_png.pdf"), pages=2, px=(1600, 2260), fmt="png")   # reportlab: [ASCII85, Flate]
SCAN_DCT = fx.make_raw_scan_pdf(p("scan_dct.pdf"), pages=3, kind="dct")              # single /DCTDecode
SCAN_FLATE = fx.make_raw_scan_pdf(p("scan_flate.pdf"), pages=2, px=(1600, 2260), kind="flate")
LOGO = fx.make_logo_png(p("logo.png"))
LOGO_WHITE_BG = fx.make_logo_png(p("logo_white.png"), transparent=False)
WIDE = fx.make_wide_logo_png(p("wide.png"))
PHOTO = fx.make_photo_jpg(p("photo.jpg"))
BLANK = p("blank.pdf")
_b = pikepdf.new(); _b.add_blank_page(page_size=watermark.A4); _b.save(BLANK)


# ============================================================ 1. pass-through
@run("1  استقبال PDF وإرساله دون تعديل")
def _():
    r = process(input=TEXT)
    assert r["output"] == TEXT and not r["rewritten"] and r["size_in"] == r["size_out"]
    assert pdf_ops.validate_pdf(TEXT) == 3
    return f"pages={r['pages']} الملف لم يُمَس"


# ============================================================ 2/3. cover
@run("2-3 الغلاف: إنشاء/تغيير/حذف (+ قيود تيليجرام للصورة المصغرة)")
def _():
    db = Database(p("t.db"))
    big = io.BytesIO(); fx.photo_like(2000, 1200, 3).save(big, "JPEG", quality=95)
    th = images.make_cover_thumbnail(big.getvalue())
    im = Image.open(io.BytesIO(th))
    assert im.format == "JPEG" and max(im.size) <= 320 and len(th) <= 200 * 1024, (im.format, im.size, len(th))
    png_th = images.make_cover_thumbnail(open(LOGO, "rb").read())  # transparent PNG
    assert Image.open(io.BytesIO(png_th)).getpixel((2, 2))[:3] == (255, 255, 255)  # white, not black
    db.upsert_user(1, "a", "A", None); db.upsert_user(2, "b", "B", None)
    assert db.get_asset(1, "cover") is None
    db.set_asset(1, "cover", th)
    assert db.get_asset(1, "cover") == th
    db.set_asset(1, "cover", png_th)                       # change
    assert db.get_asset(1, "cover") == png_th
    assert db.get_asset(2, "cover") is None                # isolation between users
    assert db.delete_asset(1, "cover") and db.get_asset(1, "cover") is None
    db.close()
    return f"thumb={im.size} {len(th) // 1024}KB، التغيير والحذف وعزل المستخدمين تعمل"


# ============================================================ 4. first page
@run("4  إضافة صورة إلى الصفحة الأولى (صفحة جديدة بنفس المقاس)")
def _():
    fp = p("fp.jpg"); open(fp, "wb").write(images.normalize_first_page_image(open(PHOTO, "rb").read()))
    r = process(input=GEO, first_page_image=fp)
    with pikepdf.open(r["output"]) as pdf:
        assert len(pdf.pages) == 5
        a = [float(v) for v in pdf.pages[0].mediabox]; b = [float(v) for v in pdf.pages[1].cropbox]
        assert abs((a[2] - a[0]) - (b[2] - b[0])) < 0.5 and abs((a[3] - a[1]) - (b[3] - b[1])) < 0.5
    img = render(r["output"], 1)
    n = ink(img)[0]
    assert n > img.size[0] * img.size[1] * 0.3, "الصورة لا تظهر في الصفحة الأولى"
    assert "Page size" in PdfReader(r["output"]).pages[1].extract_text()  # original content intact
    return "5 صفحات، الصورة ظاهرة، المحتوى الأصلي سليم"


# ============================================================ 5. compression
def psnr(a: Image.Image, b: Image.Image) -> float:
    diff = ImageChops.difference(a.convert("RGB"), b.convert("RGB"))
    mse = sum(ImageStat.Stat(diff).mean[i] ** 2 for i in range(3)) / 3
    mse = max(mse, 1e-9)
    return 10 * math.log10(255 * 255 / mse)


@run("5  الضغط بالمستويات الثلاثة (JPEG مفرد، JPEG داخل ASCII85، Flate خام، نص)")
def _():
    lines = []
    cases = (("dct", SCAN_DCT, 3), ("a85+dct", SCAN_JPG, 3), ("flate", SCAN_FLATE, 2), ("a85+flate", SCAN_PNG, 2))
    for label, src, npages in cases:
        orig = os.path.getsize(src)
        sizes = [orig]
        ref = render(src, 1, 40)
        for lvl in (1, 2, 3):
            r = process(input=src, compress_level=lvl)
            assert pdf_ops.validate_pdf(r["output"]) == npages
            assert r["images_recompressed"] == npages, (label, lvl, r)   # compression really ran
            sizes.append(r["size_out"])
            q = psnr(ref, render(r["output"], 1, 40))
            lines.append(f"{label} L{lvl}: {orig // 1024}KB→{r['size_out'] // 1024}KB ({100 - 100 * r['size_out'] / orig:.0f}%, PSNR={q:.0f}dB)")
            assert q > 28, f"جودة منخفضة جدًا {q}"
        assert sizes[3] < sizes[2] < sizes[1] < sizes[0], (label, sizes)   # strictly stronger each level
    # text-only PDF: must stay text (not rasterised), and the tool must be honest if no gain
    before = PdfReader(TEXT).pages[0].extract_text()
    r = process(input=TEXT, compress_level=3)
    after = PdfReader(r["output"]).pages[0].extract_text()
    assert after == before, "النص تغيّر بعد الضغط"
    if r["notes"] == ["no_gain"]:
        assert r["output"] == TEXT
        txt = "لا مكسب → أُرجع الأصل وأُبلغ المستخدم"
    else:
        assert r["size_out"] < r["size_in"]
        txt = f"{r['size_in']}→{r['size_out']} بايت (تحسين البنية فقط)، النص كما هو"
    INFO.extend(lines)
    return " | ".join(lines) + " | text-pdf: " + txt


@run("5b الضغط يحافظ على النص كنص (بعد إضافة مكوّنات أخرى) ويقبل الصفحات المدوّرة")
def _():
    r = process(input=GEO, compress_level=2, watermark=WMSettings(text="X").to_dict())
    assert "Page size" in PdfReader(r["output"]).pages[0].extract_text()
    return "extract_text يعمل بعد الضغط"


# ============================================================ 6/7. text wm
def wm_text(**kw) -> WMSettings:
    d = dict(kind="text", text="Confidential", position="mc", size_pct=40, color="#000000", opacity=100, angle=0)
    d.update(kw)
    return WMSettings(**d)


@run("6  علامة نصية عربية (اتصال الحروف + RTL)")
def _():
    assert text_render.RAQM, "libraqm غير متاح"
    s = wm_text(text="مرحباً بكم في قناتنا", color="#D62828", opacity=60, angle=0)
    r = process(input=BLANK, watermark=s.to_dict())
    img = render(r["output"], 1, 100)
    open(p("ar_preview.jpg"), "wb").write(watermark.render_preview(s))
    n, cx, cy, bbox = ink(img)
    assert n > 200 and 0.4 < cx < 0.6 and 0.4 < cy < 0.6
    # shaped text must differ from the isolated-letter rendering (letters joined)
    shaped = text_render.render_text("بكم", (0, 0, 0), 300).width
    isolated = sum(text_render.render_text(ch, (0, 0, 0), 300).width for ch in "بكم")
    assert shaped != isolated
    return "الحروف متصلة (راجع ar_preview.jpg)، الموضع في المنتصف"


@run("7  علامة نصية إنجليزية (بدون تقطيع) + نص مختلط")
def _():
    for t in ("Confidential", "سري - Confidential 2026"):
        r = process(input=BLANK, watermark=wm_text(text=t).to_dict())
        n, cx, cy, _ = ink(render(r["output"], 1, 100))
        assert n > 200 and 0.4 < cx < 0.6
    return "OK"


# ============================================================ 8. image wm
@run("8  علامة مصورة: شفافية PNG، نسب الأبعاد، لا إطار أبيض")
def _():
    s = WMSettings(kind="image", image_path=LOGO, position="mc", size_pct=40, opacity=100, angle=0)
    r = process(input=BLANK, watermark=s.to_dict())
    img = render(r["output"], 1, 100)
    n, cx, cy, bbox = ink(img)
    w, h = bbox[2] - bbox[0], bbox[3] - bbox[1]
    assert abs(w / h - 1) < 0.05, ("دائرة يجب أن تبقى دائرة", w, h)
    # corner of the logo's square bounding box is transparent -> page stays white there
    assert img.getpixel((bbox[0] + 2, bbox[1] + 2)) >= 250, "ظهر مربع/إطار حول الشعار"
    # wide 3:1 logo keeps ratio
    s2 = WMSettings(kind="image", image_path=WIDE, position="mc", size_pct=50, opacity=100, angle=0)
    img2 = render(process(input=BLANK, watermark=s2.to_dict())["output"], 1, 100)
    b2 = ink(img2)[3]
    ratio = (b2[2] - b2[0]) / (b2[3] - b2[1])
    assert abs(ratio - 3.0) < 0.2, ratio
    # opaque (white background) logo: optional white removal
    s3 = WMSettings(kind="image", image_path=LOGO_WHITE_BG, position="mc", size_pct=40, opacity=100, angle=0, remove_white=True)
    img3 = render(process(input=BLANK, watermark=s3.to_dict())["output"], 1, 100)
    b3 = ink(img3)[3]
    assert img3.getpixel((b3[0] + 2, b3[1] + 2)) >= 250
    return f"دائرة {w}x{h}، شعار عريض ratio={ratio:.2f}، إزالة الخلفية البيضاء تعمل"


# ============================================================ 9. nine positions
@run("9  المواضع التسعة")
def _():
    expect = {"t": (0.0, 0.34), "m": (0.33, 0.67), "b": (0.66, 1.0)}
    expx = {"l": (0.0, 0.34), "c": (0.33, 0.67), "r": (0.66, 1.0)}
    for pos in watermark.POSITIONS:
        s = wm_text(text="XX", position=pos, size_pct=12)
        _, cx, cy, _ = ink(render(process(input=BLANK, watermark=s.to_dict())["output"], 1, 40))
        ry, rx = expect[pos[0]], expx[pos[1]]
        assert rx[0] <= cx <= rx[1] and ry[0] <= cy <= ry[1], (pos, round(cx, 2), round(cy, 2))
    return "كل موضع في خانته الصحيحة من الشبكة 3×3"


# ============================================================ 10. opacity
@run("10 مستويات الشفافية (10%..100%) ولا تمس محتوى الصفحة")
def _():
    prev = 256
    vals = []
    for op in range(10, 101, 10):
        s = wm_text(text="WWWW", size_pct=40, opacity=op)
        img = render(process(input=BLANK, watermark=s.to_dict())["output"], 1, 60)
        darkest = img.getextrema()[0]
        expected = 255 * (1 - op / 100)
        assert abs(darkest - expected) < 22, (op, darkest, expected)
        assert darkest <= prev
        prev = darkest; vals.append(darkest)
    # page content outside the watermark area is bit-identical
    base = render(TEXT, 1, 60)
    s = wm_text(text="TOP", position="tl", size_pct=10, opacity=50)
    marked = render(process(input=TEXT, watermark=s.to_dict())["output"], 1, 60)
    w, h = base.size
    lower_a, lower_b = base.crop((0, h // 3, w, h)), marked.crop((0, h // 3, w, h))
    assert ImageChops.difference(lower_a, lower_b).getbbox() is None, "الصفحة الأصلية تغيّرت"
    return f"أغمق بكسل: {vals}"


# ============================================================ 11. rotation
@run("11 الاتجاهات: أفقي / مائل / رأسي")
def _():
    dims = {}
    for key, ang in watermark.ROTATIONS.items():
        s = wm_text(text="ROTATE ME", size_pct=45, angle=ang)
        b = ink(render(process(input=BLANK, watermark=s.to_dict())["output"], 1, 60))[3]
        dims[key] = (b[2] - b[0], b[3] - b[1])
    assert dims["h"][0] > dims["h"][1] * 3
    assert dims["v"][1] > dims["v"][0] * 3
    assert 0.6 < dims["d"][0] / dims["d"][1] < 1.7
    return str(dims)


# ============================================================ 12. preview
@run("12 المعاينة مطابقة للنتيجة الفعلية")
def _():
    s = wm_text(text="Preview Match", color="#1E64E6", opacity=50, angle=45, position="br", size_pct=45)
    prev = Image.open(io.BytesIO(watermark.render_preview(s, dpi=90))).convert("L")
    final = render(process(input=BLANK, watermark=s.to_dict())["output"], 1, 90)
    assert prev.size == final.size
    diff = ImageStat.Stat(ImageChops.difference(prev, final)).mean[0]
    assert diff < 1.0, diff
    # preview over the real first page of a document
    over = Image.open(io.BytesIO(watermark.render_preview(s, base_pdf=TEXT))).convert("L")
    assert over.size == prev.size and ink(over)[0] > ink(prev)[0]
    return f"فرق المتوسط={diff:.3f} (0 = مطابق تمامًا)، المعاينة فوق الصفحة الحقيقية تعمل"


# ============================================================ geometry
@run("12b العلامة على صفحات مختلفة المقاس / مدوّرة 90° / CropBox مزاح")
def _():
    s = wm_text(text="CENTER", size_pct=40, position="mc", angle=0)
    r = process(input=GEO, watermark=s.to_dict())
    out = r["output"]
    assert r["watermarked_pages"] == 4
    for page in (1, 2, 3, 4):
        img = render(out, page, 50)
        base = render(GEO, page, 50)
        diff = ImageChops.difference(img, base)
        n, cx, cy, bbox = ink(ImageChops.invert(diff), thresh=235)
        assert n > 30 and 0.4 < cx < 0.6 and 0.4 < cy < 0.6, (page, n, cx, cy)
        bw, bh = bbox[2] - bbox[0], bbox[3] - bbox[1]
        assert bw > bh, (page, "النص يجب أن يبقى أفقيًا كما يراه القارئ", bw, bh)
    return "الصفحات الأربع: في المنتصف وبالاتجاه الصحيح كما يراها القارئ"


# ============================================================ 13. rename
@run("13 تغيير اسم الملف")
def _():
    s = pdf_ops.sanitize_filename
    assert s("تقرير نهائي") == "تقرير نهائي.pdf"
    assert s("My Book.PDF") == "My Book.pdf"
    assert s('a/b\\c:d*e?"f<g>h|i') == "a b c d e f g h i.pdf"
    assert s("  ..x..  ") == "x.pdf"
    assert s("x" * 500).endswith(".pdf") and len(s("x" * 500)) <= 124
    for bad in ("", "   ", "...", "///", ".pdf"):
        try:
            s(bad); raise AssertionError(f"قبل اسمًا غير صالح: {bad!r}")
        except pdf_ops.FilenameError:
            pass
    return "الامتداد محفوظ، الرموز الممنوعة تُنظَّف، الأسماء الفارغة تُرفض"


# ============================================================ 14. caption
@run("14 الوصف بتنسيق HTML (تحليل، Escape، أخطاء)")
def _():
    t, e = caption.html_to_entities("<b>مرحبا</b> 😀 <i>x</i> <a href=\"https://e.com/?a=1&amp;b=2\">link</a>")
    assert t == "مرحبا 😀 x link"
    kinds = [(x["type"], x["offset"], x["length"]) for x in e]
    assert kinds[0] == ("bold", 0, 5) and kinds[1] == ("italic", 9, 1), kinds  # emoji = 2 UTF-16 units
    assert e[2]["url"] == "https://e.com/?a=1&b=2"
    # round trip + escaping of special characters
    html = caption.entities_to_html("a < b & c > d <b>", [{"type": "bold", "offset": 0, "length": 1}])
    assert html == "<b>a</b> &lt; b &amp; c &gt; d &lt;b&gt;", html
    t2, e2 = caption.html_to_entities(caption.entities_to_html(t, e))
    assert (t2, e2) == (t, e)
    # nested + pre/code language + blockquote + spoiler
    t3, e3 = caption.html_to_entities('<pre><code class="language-python">print(1)</code></pre><blockquote>q</blockquote><tg-spoiler>s</tg-spoiler>')
    assert [x["type"] for x in e3] == ["pre", "blockquote", "spoiler"] and e3[0]["language"] == "python"
    # plain text containing < > is NOT html and stays safe
    assert caption.parse_user_caption("5 < 6 and 7 > 3 & done") == ("5 < 6 and 7 > 3 & done", [])
    # user formatting via Telegram entities wins (no HTML parsing of literal text)
    assert caption.parse_user_caption("<b>literal</b>", [{"type": "bold", "offset": 0, "length": 3}])[0] == "<b>literal</b>"
    errors = 0
    for bad in ("<h1>x</h1>", "a<br>b", "<b>x", "</i>", "<b><i>x</b></i>", '<a href="javascript:alert(1)">x</a>',
                '<a>x</a>', "<script>x</script>", '<span style="x">y</span>', "x" * 1025, "   "):
        try:
            caption.parse_user_caption(bad); raise AssertionError(f"قبل HTML غير صالح: {bad[:20]!r}")
        except caption.CaptionError as ex:
            errors += 1
            assert ex.args[0]
    return f"{errors} حالة خطأ تُرفض برسالة عربية، الرموز الخاصة تُعالَج، الإيموجي (UTF-16) صحيح"


# ============================================================ 15. invalid files
@run("15 ملفات غير صالحة لا توقف المعالجة")
def _():
    cases = {}
    cases["random"] = os.urandom(5000)
    cases["text_as_pdf"] = b"hello world, not a pdf"
    cases["empty"] = b""
    good = open(TEXT, "rb").read()
    cases["truncated"] = good[: len(good) // 3]
    for name, data in cases.items():
        path = p(f"bad_{name}.pdf"); open(path, "wb").write(data)
        r = processor.process_pdf({"input": path, "output": p("x.pdf"), "compress_level": 2})
        assert r["ok"] is False and r["message"], (name, r)
    enc = p("enc.pdf")
    with pikepdf.open(TEXT) as pdf:
        pdf.save(enc, encryption=pikepdf.Encryption(user="u", owner="o"))
    r = processor.process_pdf({"input": enc, "output": p("x.pdf"), "compress_level": 1})
    assert r["ok"] is False and r["error_code"] == "encrypted", r
    return "عشوائي/نص/فارغ/مقطوع/مشفّر → رسائل خطأ واضحة بلا استثناءات"


@run("15b انهيار عامل المعالجة لا يوقف البوت")
def _():
    sys.path.insert(0, ROOT)
    code = r'''
import asyncio, os, sys
sys.path.insert(0, %r)
from concurrent.futures import ProcessPoolExecutor
from bot.runner import JobRunner
import core.processor as pr

def crash(params):
    os._exit(1)

async def main():
    r = JobRunner(2, 120)
    await r.warm_up()
    import bot.runner as br
    # simulate a worker crash through the same recovery path
    br.process_pdf = crash
    res1 = await r.run({"input": %r, "output": %r})
    br.process_pdf = pr.process_pdf
    res2 = await r.run({"input": %r, "output": %r, "compress_level": 1})
    res3 = await asyncio.gather(*[r.run({"input": %r, "output": %r + str(i), "watermark": {"kind":"text","text":"Z"}}) for i in range(3)])
    print(res1["ok"], res1["error_code"], res2["ok"], [x["ok"] for x in res3])
    r.shutdown()

if __name__ == "__main__":
    asyncio.run(main())
''' % (ROOT, TEXT, p("c1.pdf"), SCAN_JPG, p("c2.pdf"), TEXT, p("c3_"))
    script = p("crash_test.py"); open(script, "w").write(code)
    out = subprocess.run([sys.executable, script], capture_output=True, text=True, timeout=240, cwd=ROOT)
    assert out.stdout.strip().endswith("False crash True [True, True, True]"), out.stdout + out.stderr[-800:]
    return "بعد الانهيار: أُعيد بناء المجموعة ونجحت المهام التالية (3 مهام متزامنة)"


# ============================================================ db / admin
@run("16b قاعدة البيانات: المستخدمون، الحظر، العزل، CSV")
def _():
    db = Database(p("u.db"))
    assert db.upsert_user(10, "ali", "Ali", "K") is True
    assert db.upsert_user(10, "ali2", "Ali", "K") is False
    db.upsert_user(11, None, "Sara", None)
    db.incr_files(10); db.incr_files(10)
    assert db.set_banned(11, True) and db.is_banned(11) and not db.is_banned(10)
    st = db.stats()
    assert st["total"] == 2 and st["files"] == 2 and st["banned"] == 1
    csv_text = db.export_users_csv()
    assert "ali2" in csv_text and "Sara" in csv_text
    db.set_wm_settings(10, {"text": "مرحبا", "opacity": 30})
    assert db.get_wm_settings(10)["text"] == "مرحبا" and db.get_wm_settings(11) is None
    db.close()
    return "OK"


# ============================================================ 16. big file
def build_big_pdf(path: str, target_mb: int) -> int:
    jpg = fx.jpeg_bytes(fx.photo_like(2480, 3508, 5), 93)
    per = len(jpg)
    n = max(2, int(target_mb * 1024 * 1024 / per))
    pdf = pikepdf.new()
    for _ in range(n):
        img = pdf.make_stream(jpg)
        img.Type = pikepdf.Name.XObject; img.Subtype = pikepdf.Name.Image
        img.Width, img.Height = 2480, 3508
        img.ColorSpace = pikepdf.Name.DeviceRGB; img.BitsPerComponent = 8; img.Filter = pikepdf.Name.DCTDecode
        page = pdf.add_blank_page(page_size=watermark.A4)
        page.Resources = pikepdf.Dictionary(XObject=pikepdf.Dictionary(Im0=img))
        page.Contents = pdf.make_stream(b"q 595.276 0 0 841.89 0 0 cm /Im0 Do Q")
    pdf.save(path)
    return n


@run("17 ملف كبير (محاكاة عملية 300MB: ضغط + علامة + صفحة أولى)")
def _():
    mb = int(os.getenv("BIG_MB", "300" if "--big" in sys.argv else "120"))
    big = p("big.pdf")
    pages = build_big_pdf(big, mb)
    size = os.path.getsize(big) / 1024 / 1024
    fp = p("fp_big.jpg"); open(fp, "wb").write(images.normalize_first_page_image(open(PHOTO, "rb").read()))
    s = WMSettings(kind="image", image_path=LOGO, position="br", size_pct=20, opacity=40, angle=0)
    code = (
        "import sys,json,time;sys.path.insert(0,%r);from core.processor import process_pdf;"
        "import resource;r=process_pdf(json.loads(sys.argv[1]));r['peak_mb']=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1024;print(json.dumps(r))"
    ) % ROOT
    import json
    params = {"input": big, "output": p("big_out.pdf"), "compress_level": 2, "first_page_image": fp, "watermark": s.to_dict()}
    before = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    t0 = time.time()
    out = subprocess.run([sys.executable, "-c", code, json.dumps(params)], capture_output=True, text=True, timeout=3000)
    dt = time.time() - t0
    assert out.returncode == 0, out.stderr[-1500:]
    r = json.loads(out.stdout.strip().splitlines()[-1])
    assert r["ok"], r
    peak = r['peak_mb']
    assert pdf_ops.validate_pdf(big_out := p("big_out.pdf")) == pages + 1
    outsize = os.path.getsize(big_out) / 1024 / 1024
    msg = (f"{pages} صفحة، {size:.0f}MB → {outsize:.0f}MB في {dt:.0f} ثانية، "
           f"أقصى ذاكرة للعملية ≈ {peak:.0f}MB (على {os.cpu_count()} معالج)")
    INFO.append(msg)
    return msg


# ------------------------------------------------------------------- summary
if __name__ == "__main__":
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    lines = [f"{'PASS' if ok else 'FAIL'}  {n}\n      {d}" for n, ok, d in RESULTS]
    summary = f"\n=== {passed}/{len(RESULTS)} اختبارًا نجح ===\n" + "\n".join(lines)
    print(summary)
    with open(os.path.join(ROOT, "tests", "RESULTS.txt"), "w", encoding="utf-8") as fh:
        fh.write(summary + "\n")
    shutil.copy(p("ar_preview.jpg"), os.path.join(ROOT, "tests", "ar_preview.jpg")) if os.path.exists(p("ar_preview.jpg")) else None
    sys.exit(0 if passed == len(RESULTS) else 1)
