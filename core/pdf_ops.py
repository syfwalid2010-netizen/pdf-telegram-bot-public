"""Basic PDF operations."""
from __future__ import annotations

import re
import unicodedata

import pikepdf
from pikepdf import Name
from PIL import Image
import io


class PdfError(Exception):
    """code + Arabic user-facing message."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class FilenameError(ValueError):
    pass


def validate_pdf(path: str) -> int:
    """Return the page count or raise PdfError. Never trusts the extension."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(1024)
    except OSError:
        raise PdfError("io", "تعذّر قراءة الملف.") from None
    if b"%PDF-" not in head:
        raise PdfError("not_pdf", "هذا الملف ليس PDF صالحًا.")
    try:
        with pikepdf.open(path) as pdf:
            n = len(pdf.pages)
    except pikepdf.PasswordError:
        raise PdfError("encrypted", "الملف محمي بكلمة مرور، ولا يمكن معالجته. أزل الحماية أولًا.") from None
    except pikepdf.PdfError:
        raise PdfError("corrupt", "الملف تالف أو غير مكتمل ولا يمكن فتحه.") from None
    if n < 1:
        raise PdfError("empty", "الملف لا يحتوي على صفحات.")
    return n


_BAD_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f\x7f]+')


def sanitize_filename(name: str) -> str:
    """User-typed name -> safe '<name>.pdf'. Raises FilenameError if unusable."""
    name = unicodedata.normalize("NFC", name or "")
    name = _BAD_CHARS.sub(" ", name)
    name = re.sub(r"\s+", " ", name).strip()
    if name.lower().endswith(".pdf"):
        name = name[:-4]
    name = name.strip(" .")
    if not name:
        raise FilenameError("الاسم غير صالح. استخدم حروفًا أو أرقامًا ولا تستخدم الرموز  \\ / : * ? \" < > |")
    return name[:120].rstrip(" .") + ".pdf"


def _view_size(page: pikepdf.Page) -> tuple[float, float]:
    x0, y0, x1, y1 = (float(v) for v in page.cropbox)
    w, h = abs(x1 - x0), abs(y1 - y0)
    obj, rot = page.obj, 0
    while obj is not None:
        if "/Rotate" in obj:
            rot = int(obj["/Rotate"]) % 360
            break
        obj = obj.get("/Parent")
    return (h, w) if rot in (90, 270) else (w, h)


def add_first_page_image(pdf: pikepdf.Pdf, jpeg_bytes: bytes) -> None:
    """Insert a NEW first page (same size as the current first page) showing
    the image centred, aspect ratio preserved, on white."""
    vw, vh = _view_size(pdf.pages[0])
    with Image.open(io.BytesIO(jpeg_bytes)) as im:
        iw, ih = im.size
    scale = min(vw / iw, vh / ih)
    dw, dh = iw * scale, ih * scale
    x, y = (vw - dw) / 2, (vh - dh) / 2

    img = pdf.make_stream(jpeg_bytes)
    img.Type = Name.XObject
    img.Subtype = Name.Image
    img.Width, img.Height = iw, ih
    img.ColorSpace = Name.DeviceRGB
    img.BitsPerComponent = 8
    img.Filter = Name.DCTDecode

    content = pdf.make_stream(f"q\n{dw:.3f} 0 0 {dh:.3f} {x:.3f} {y:.3f} cm\n/FpImg Do\nQ\n".encode())
    page = pikepdf.Dictionary(
        Type=Name.Page,
        MediaBox=[0, 0, vw, vh],
        Resources=pikepdf.Dictionary(XObject=pikepdf.Dictionary(FpImg=img)),
        Contents=content,
    )
    pdf.pages.insert(0, pikepdf.Page(pdf.make_indirect(page)))
