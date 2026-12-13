"""Inline keyboards. Callback data: '<area>:<action>[:<arg>]' (well under 64 bytes).

areas: m main · c compression · f first page · w watermark · p preview
       k caption · x execute · v cover · a admin · i image-purpose
"""
from __future__ import annotations

from telethon import Button

from core import watermark as wm_mod

from . import texts as T
from .state import Draft


def B(text: str, data: str):
    return Button.inline(text, data.encode())


def back(to: str = "m:main"):
    return [B("🔙 رجوع", to)]


def start_menu():
    return [
        [B("📎 الغلاف الثابت", "v:open")],
        [B("ℹ️ مساعدة", "m:help")],
    ]


def main_menu(d: Draft, cover_exists: bool):
    cover_btn = (
        f"📎 الغلاف: {'✅' if d.use_cover else '🚫'}" if cover_exists else "📎 إضافة غلاف"
    )
    return [
        [B(f"🖼 الصفحة الأولى {'✅' if d.first_page_on else ''}".strip(), "m:fp"),
         B(f"🗜 الضغط {'✅' if d.compress else ''}".strip(), "m:cmp")],
        [B(f"💧 علامة مائية {'✅' if d.wm_on else ''}".strip(), "m:wm"), B(cover_btn, "m:cover")],
        [B(f"✏️ اسم الملف {'✅' if d.new_name else ''}".strip(), "m:name"),
         B(f"📝 وصف {'✅' if d.caption else ''}".strip(), "m:cap")],
        [B("✅ متابعة للملخص", "m:sum")],
        [B("🔄 إعادة ضبط", "m:reset"), B("❌ إلغاء", "m:cancel")],
    ]


def summary_menu():
    return [
        [B("🚀 تنفيذ", "x:go")],
        [B("✏️ تعديل الاختيارات", "m:main"), B("❌ إلغاء", "m:cancel")],
    ]


def compress_menu(current: int):
    def lab(level: int) -> str:
        return ("● " if current == level else "") + T.CMP_LABELS[level]
    return [
        [B(lab(0), "c:0")],
        [B(lab(1), "c:1"), B(lab(2), "c:2"), B(lab(3), "c:3")],
        back(),
    ]


def first_page_menu(d: Draft, has_image: bool):
    rows = [[B("🔁 تغيير الصورة" if has_image else "➕ إرسال صورة", "f:set")]]
    if has_image:
        rows.append([B("✅ إضافتها لهذا الملف", "f:on"), B("🚫 عدم الإضافة", "f:off")])
        rows.append([B("👁 عرض الصورة", "f:view"), B("🗑 حذف الصورة", "f:del")])
    rows.append(back())
    return rows


def wm_type_menu():
    return [[B("🔤 نص", "w:kt"), B("🖼 صورة", "w:ki")], back()]


def wm_menu(d: Draft):
    s = d.wm
    change = [B("🔤 تغيير النص", "w:text")] if s.kind == "text" else [B("🖼 تغيير الصورة", "w:img")]
    switch = B("🔀 نص/صورة", "w:type")
    rows = [
        [change[0], switch],
        [B("📍 المكان", "w:pos"), B("📏 الحجم", "w:size")],
        [B("💧 الشفافية", "w:op"), B("🧭 الاتجاه", "w:rot")],
    ]
    if s.kind == "text":
        rows.append([B("🎨 اللون", "w:color")])
    else:
        rows.append([B(f"⭕ قص دائري: {'نعم' if s.circle else 'لا'}", "w:cr")])
        rows.append([B(f"⬜ إزالة الخلفية البيضاء: {'نعم' if s.remove_white else 'لا'}", "w:rw")])
    rows.append([B("👁 معاينة", "w:prev"), B("👁 فوق صفحتي", "w:prevp")])
    rows.append([B("🔄 إعادة ضبط", "w:reset")])
    rows.append([B("🚫 تعطيل" if d.wm_on else "✅ تفعيل", "w:off" if d.wm_on else "w:on")])
    rows.append(back())
    return rows


def pos_menu(current: str):
    # physical layout == the page: left column = left side of the page
    order = [["tl", "tc", "tr"], ["ml", "mc", "mr"], ["bl", "bc", "br"]]
    rows = []
    for row in order:
        rows.append([B(("● " if current == p else "") + T.POS_LABELS[p], f"w:p:{p}") for p in row])
    rows.append(back("m:wm"))
    return rows


def size_menu(current_pct: int):
    levels = list(wm_mod.SIZE_LEVELS.items())
    rows = [[B(("● " if current_pct == pct else "") + T.SIZE_LABELS[lv], f"w:s:{lv}") for lv, pct in levels[:3]],
            [B(("● " if current_pct == pct else "") + T.SIZE_LABELS[lv], f"w:s:{lv}") for lv, pct in levels[3:]],
            [B("➖ 5%", "w:s:-"), B(f"{current_pct}%", "w:noop"), B("➕ 5%", "w:s:+")],
            back("m:wm")]
    return rows


def color_menu(current_hex: str):
    names = list(T.COLOR_LABELS)
    rows = []
    for i in range(0, len(names), 3):
        rows.append([
            B(("● " if wm_mod.COLORS[n].lower() == current_hex.lower() else "") + T.COLOR_LABELS[n], f"w:c:{n}")
            for n in names[i:i + 3]
        ])
    rows.append(back("m:wm"))
    return rows


def opacity_menu(current: int):
    vals = list(range(10, 101, 10))
    rows = [[B(("● " if v == current else "") + f"{v}%", f"w:o:{v}") for v in vals[:5]],
            [B(("● " if v == current else "") + f"{v}%", f"w:o:{v}") for v in vals[5:]],
            back("m:wm")]
    return rows


def rotation_menu(current: int):
    return [[B(("● " if wm_mod.ROTATIONS[k] == current else "") + T.ROT_LABELS[k], f"w:r:{k}") for k in ("h", "d", "v")],
            back("m:wm")]


def wm_preview_menu():
    return [
        [B("✅ موافق وتفعيل", "p:ok")],
        [B("✏️ تعديل", "p:edit"), B("👁 إعادة المعاينة", "p:again")],
        [B("🔄 إعادة ضبط", "p:reset"), B("❌ إلغاء", "p:cancel")],
    ]


def prompt_menu(back_to: str, clear: tuple[str, str] | None = None):
    rows = []
    if clear:
        rows.append([B(clear[0], clear[1])])
    rows.append(back(back_to))
    return rows


def caption_preview_menu():
    return [[B("✅ اعتماد", "k:ok")], [B("✏️ تعديل", "k:edit"), B("🗑 حذف الوصف", "k:del")]]


def status_menu():
    return [[B("❌ إلغاء", "x:abort")]]


def cover_menu(exists: bool):
    rows = [[B("🔁 تغيير الصورة" if exists else "➕ إضافة صورة", "v:set")]]
    if exists:
        rows.append([B("🗑 حذف والعودة للوضع الافتراضي", "v:del")])
    rows.append([B("🔙 رجوع", "v:home")])
    return rows


def image_purpose_menu():
    return [
        [B("📎 غلاف ثابت", "i:cover")],
        [B("🖼 صورة الصفحة الأولى", "i:fp"), B("💧 علامة مائية", "i:wm")],
        [B("❌ تجاهل", "i:drop")],
    ]


def admin_home():
    return [
        [B("👥 المستخدمون", "a:u:0"), B("📤 تصدير CSV", "a:csv")],
        [B("🚫 حظر/فك حظر مستخدم", "a:ban"), B("🔄 تحديث", "a:home")],
    ]


def admin_users(page: int, total: int, per_page: int):
    nav = []
    if page > 0:
        nav.append(B("◀️ السابق", f"a:u:{page - 1}"))
    if (page + 1) * per_page < total:
        nav.append(B("التالي ▶️", f"a:u:{page + 1}"))
    rows = [nav] if nav else []
    rows.append([B("🔙 لوحة المالك", "a:home")])
    return rows
