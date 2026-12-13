"""All user-facing Arabic text. HTML parse mode; user strings are always escaped."""
from __future__ import annotations

import time
from html import escape

from core import caption as cap
from core import compress as cmp_mod
from core import watermark as wm_mod
from core.text_render import clean_text

from .state import Draft

POS_LABELS = {
    "tl": "↖️ أعلى اليسار", "tc": "⬆️ أعلى المنتصف", "tr": "↗️ أعلى اليمين",
    "ml": "⬅️ منتصف اليسار", "mc": "⏺ منتصف الصفحة", "mr": "➡️ منتصف اليمين",
    "bl": "↙️ أسفل اليسار", "bc": "⬇️ أسفل المنتصف", "br": "↘️ أسفل اليمين",
}
ROT_LABELS = {"h": "↔️ أفقي", "d": "↗️ مائل", "v": "↕️ رأسي"}
COLOR_LABELS = {
    "black": "⚫ أسود", "white": "⚪ أبيض", "gray": "🔘 رمادي", "blue": "🔵 أزرق", "navy": "🟦 كحلي",
    "red": "🔴 أحمر", "green": "🟢 أخضر", "orange": "🟠 برتقالي", "purple": "🟣 بنفسجي", "brown": "🟤 بني",
}
SIZE_LABELS = {1: "صغير جدًا", 2: "صغير", 3: "متوسط", 4: "كبير", 5: "كبير جدًا"}
CMP_LABELS = {0: "بدون ضغط", 1: "ضغط خفيف", 2: "ضغط متوسط", 3: "ضغط عالٍ"}

WELCOME = (
    "👋 <b>أهلًا بك في بوت معالجة PDF</b>\n\n"
    "أرسل لي ملف PDF، ثم اختر ما تريده بالأزرار:\n"
    "🗜 ضغط · 💧 علامة مائية · 🖼 صورة أولى · ✏️ اسم جديد · 📝 وصف · 📎 غلاف ثابت\n\n"
    "كل عملية اختيارية، ولن يُنفَّذ شيء قبل تأكيدك.\n"
    "🔒 لا أحتفظ بملفاتك: تُحذف فور انتهاء المعالجة. أحفظ فقط رقم حسابك واسمك ويوزرك، وصورة الغلاف التي ترسلها."
)
HELP = (
    "ℹ️ <b>طريقة الاستخدام</b>\n\n"
    "1️⃣ أرسل ملف PDF\n"
    "2️⃣ اختر العمليات من القائمة (كلها اختيارية)\n"
    "3️⃣ راجع الملخص ثم اضغط «تنفيذ»\n\n"
    "📎 <b>الغلاف الثابت:</b> صورة مصغرة تظهر مع كل ملف ترسله لك. أرسل صورة من /cover.\n"
    "🖼 <b>صورة الصفحة الأولى:</b> تُضاف كصفحة جديدة في بداية الملف.\n"
    "💧 <b>العلامة المائية:</b> نص (عربي/إنجليزي) أو صورة، مع معاينة قبل التنفيذ.\n"
    "📝 <b>الوصف:</b> يدعم عريض/مائل/رابط… أو وسوم HTML المدعومة من تيليجرام.\n\n"
    "💡 للشعارات الشفافة أرسل الصورة <b>كملف (File)</b> بصيغة PNG حتى لا تفقد الشفافية.\n"
    "الأوامر: /start · /cover · /cancel · /help"
)
SESSION_EXPIRED = "⌛ انتهت جلسة هذا الملف. أرسل الملف من جديد."
NO_FILE = "📄 أرسل ملف PDF أولًا."
BUSY = "⏳ هناك ملف قيد المعالجة الآن، انتظر حتى ينتهي."
STALE_MENU = "هذه القائمة قديمة. استخدم القائمة الأحدث."
NOT_PDF = "⚠️ هذا النوع من الملفات غير مدعوم. أرسل ملف PDF أو صورة."
ONLY_PRIVATE = "هذا البوت يعمل في المحادثة الخاصة فقط."
BANNED = "🚫 تم حظر حسابك من استخدام البوت."


def fmt_size(n: int | float) -> str:
    n = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def fmt_time(ts: int) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.gmtime(ts)) + " UTC"


def bar(cur: int, total: int, width: int = 10) -> str:
    frac = 0 if total <= 0 else min(1.0, cur / total)
    filled = int(frac * width)
    return "▓" * filled + "░" * (width - filled) + f" {frac * 100:.0f}%"


def wm_summary(d: Draft) -> str:
    s = d.wm
    if s.kind == "text":
        what = f"نص «{escape(clean_text(s.text))}»" if s.text else "نص (لم يُحدَّد بعد)"
    else:
        what = "صورة" if d.wm_image else "صورة (لم تُرسَل بعد)"
        if s.circle:
            what += " ⭕ دائرية"
    size = next((SIZE_LABELS[k] for k, v in wm_mod.SIZE_LEVELS.items() if v == s.size_pct), f"{s.size_pct}%")
    rot = next((ROT_LABELS[k] for k, v in wm_mod.ROTATIONS.items() if v == s.angle), f"{s.angle}°")
    color = ""
    if s.kind == "text":
        name = next((COLOR_LABELS[k] for k, v in wm_mod.COLORS.items() if v.lower() == s.color.lower()), s.color)
        color = f" · اللون {name}"
    return f"{what} · {POS_LABELS[s.position]} · الحجم {size} · الشفافية {s.opacity}%{color} · {rot}"


def option_lines(d: Draft, cover_exists: bool) -> str:
    fp = "✅ ستُضاف" if d.first_page_on else "🚫 لا"
    cover = ("✅ مفعّل" if d.use_cover else "🚫 معطّل") if cover_exists else "— لا توجد صورة (/cover)"
    wm = ("✅ " + wm_summary(d)) if d.wm_on else "🚫 لا"
    name = f"<code>{escape(d.new_name)}</code>" if d.new_name else "كما هو"
    capt = f"✅ {len(d.caption[0])} حرف" if d.caption else "🚫 لا"
    return (
        f"📎 الغلاف الثابت: {cover}\n"
        f"🖼 صورة الصفحة الأولى: {fp}\n"
        f"🗜 الضغط: {CMP_LABELS[d.compress]}\n"
        f"💧 العلامة المائية: {wm}\n"
        f"✏️ الاسم: {name}\n"
        f"📝 الوصف: {capt}"
    )


def download_line(d: Draft) -> str:
    if d.download_error:
        return f"❌ {escape(d.download_error)}"
    if d.download_done:
        return f"✅ تم التنزيل · {d.pages} صفحة"
    cur, tot = d.progress
    return "⬇️ جارٍ التنزيل في الخلفية… " + bar(cur, tot or d.file_size)


def main_menu(d: Draft, cover_exists: bool) -> str:
    return (
        f"📄 <b>{escape(d.file_name)}</b>\n"
        f"الحجم: {fmt_size(d.file_size)}\n{download_line(d)}\n\n"
        "اختر ما تريد (كلها اختيارية):\n\n" + option_lines(d, cover_exists)
    )


def summary(d: Draft, cover_exists: bool) -> str:
    final = d.new_name or d.file_name
    return (
        "📋 <b>الملخص النهائي</b>\n\n"
        f"📄 الملف: <code>{escape(final)}</code> ({fmt_size(d.file_size)})\n\n"
        + option_lines(d, cover_exists)
        + "\n\n⚙️ ترتيب التنفيذ: ضغط ← صفحة أولى ← علامة مائية.\nهل تريد التنفيذ؟"
    )


COMPRESS_SCREEN = (
    "🗜 <b>ضغط الملف</b>\n\n"
    "• <b>بدون ضغط:</b> يبقى الملف كما هو.\n"
    "• <b>خفيف:</b> تقليل بسيط للحجم، الصور شبه كما هي.\n"
    "• <b>متوسط:</b> توازن بين الحجم والجودة (صور ~150 dpi).\n"
    "• <b>عالٍ:</b> أقصى تقليل مع جودة مقبولة للقراءة (صور ~110 dpi).\n\n"
    "النصوص لا تتحول إلى صور أبدًا. الضغط يُصغِّر الصور فقط، وبالتالي يفقد جزءًا من جودتها. "
    "إن لم يُحقق الضغط تقليلًا فعليًا سأخبرك وأرسل الملف الأصلي."
)


def first_page_screen(d: Draft, has_image: bool) -> str:
    state = "✅ هناك صورة محفوظة مؤقتًا" if has_image else "لا توجد صورة بعد. اضغط «إرسال/تغيير الصورة» ثم أرسلها."
    on = "✅ ستُضاف كصفحة جديدة في بداية الملف" if d.first_page_on else "🚫 لن تُضاف لهذا الملف"
    return f"🖼 <b>صورة الصفحة الأولى</b>\n\n{state}\n{on}\n\nهذا الخيار مستقل عن الغلاف الثابت."


def wm_screen(d: Draft) -> str:
    on = "✅ مفعّلة" if d.wm_on else "🚫 غير مفعّلة"
    return (
        f"💧 <b>العلامة المائية</b> — {on}\n\n{wm_summary(d)}\n\n"
        "عدّل أي خيار، ثم اضغط «👁 معاينة» قبل التفعيل."
    )


CAPTION_PROMPT = (
    "📝 <b>أرسل الوصف الآن</b>\n\n"
    "• نسّقه من تيليجرام نفسه (عريض/مائل/رابط…) وسأحافظ على التنسيق، أو اكتب وسوم HTML.\n"
    f"• الوسوم المدعومة فقط: <code>{escape(cap.ALLOWED_TAGS_TEXT)}</code>\n"
    "• لا يوجد دعم لعناوين <code>&lt;h1&gt;</code> أو قوائم؛ استخدم الأسطر والرموز.\n"
    f"• الحد الأقصى {cap.MAX_CAPTION_LEN} حرفًا."
)
RENAME_PROMPT = (
    "✏️ <b>أرسل الاسم الجديد للملف</b>\n\n"
    "بدون امتداد (سأضيف .pdf تلقائيًا). لا تستخدم الرموز: <code>\\ / : * ? \" &lt; &gt; |</code>"
)
WM_TEXT_PROMPT = "🔤 <b>أرسل نص العلامة المائية</b> (عربي أو إنجليزي، حتى 120 حرفًا و3 أسطر)."
WM_IMAGE_PROMPT = (
    "🖼 <b>أرسل صورة العلامة المائية</b>\n\n"
    "💡 للشعار الشفاف أرسله <b>كملف (File)</b> بصيغة PNG؛ إرساله كصورة عادية يُلغي الشفافية."
)
FP_PROMPT = "🖼 <b>أرسل الصورة</b> التي تريدها في الصفحة الأولى."
COVER_PROMPT = (
    "📎 <b>أرسل صورة الغلاف</b>\n\n"
    "ستُستخدم تلقائيًا مع كل ملف ترسله لك حتى تغيّرها أو تحذفها."
)


def result_text(res: dict, d: Draft, final_name: str, used_cover: bool) -> str:
    lines = [f"✅ <b>تم!</b> <code>{escape(final_name)}</code>"]
    size_in, size_out = res["size_in"], res["size_out"]
    if d.compress:
        if "no_gain" in res.get("notes", []):
            lines.append(f"🗜 الضغط لم يُحقق تقليلًا فعليًا للحجم ({fmt_size(size_in)})، فأُرسل الملف الأصلي كما هو.")
        else:
            saved = 100 - 100 * size_out / size_in if size_in else 0
            lines.append(f"🗜 الحجم: {fmt_size(size_in)} ← {fmt_size(size_out)}")
            if size_out < size_in:
                lines.append(f"📉 نسبة التوفير: {saved:.0f}%")
            else:
                lines.append("⚠️ الحجم النهائي لم ينخفض (بسبب العناصر المضافة).")
            n = res.get("images_recompressed", 0)
            if n:
                lines.append(f"ℹ️ أُعيد ضغط {n} صورة داخل الملف، وهذا يقلل جودتها بدرجة تتناسب مع المستوى المختار.")
            else:
                lines.append("ℹ️ لا توجد صور قابلة للضغط؛ حُسّنت بنية الملف فقط دون أي فقدان.")
    elif size_out != size_in:
        lines.append(f"الحجم: {fmt_size(size_in)} ← {fmt_size(size_out)}")
    if res.get("watermarked_pages"):
        lines.append(f"💧 علامة مائية على {res['watermarked_pages']} صفحة")
    if d.first_page_on:
        lines.append("🖼 أُضيفت صفحة أولى جديدة")
    if used_cover:
        lines.append("📎 مع الغلاف الثابت")
    lines.append(f"⏱ {res.get('seconds', 0):.1f} ث معالجة")
    return "\n".join(lines)
