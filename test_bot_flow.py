"""Offline test of the Telegram layer (handlers, menus, state, pipeline).

Telegram itself is replaced by FakeClient, so this proves OUR logic (button
flows, state isolation, caption/rename validation, job execution, cleanup,
admin panel) - not network behaviour. Run:  python -m tests.test_bot_flow
"""
from __future__ import annotations

import asyncio
import io
import os
import shutil
import sys
import tempfile
import time
import traceback

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
try:
    import telethon  # noqa: F401
    USING_STUB = False
except ImportError:
    sys.path.insert(0, os.path.join(ROOT, "tests", "stubs"))
    USING_STUB = True

from telethon import types  # noqa: E402

import pikepdf  # noqa: E402
from bot.config import Config  # noqa: E402
from bot.db import Database  # noqa: E402
from bot.handlers.callbacks import on_callback  # noqa: E402
from bot.handlers.user import on_message  # noqa: E402
from bot.runner import JobRunner  # noqa: E402
from bot.state import StateStore  # noqa: E402
from bot.tg import Ctx  # noqa: E402
from bot import texts as T  # noqa: E402
from core import pdf_ops  # noqa: E402
from tests import fixtures as fx  # noqa: E402

OWNER, ALICE, BOB = 1000, 2001, 2002


# ------------------------------------------------------------------ fakes
class FakeFile:
    def __init__(self, name, mime, size):
        self.name, self.mime_type, self.size = name, mime, size


class FakeMessage:
    def __init__(self, mid, entities=None, fake_path=None, fake_bytes=None):
        self.id, self.entities = mid, entities or []
        self.fake_path, self.fake_bytes = fake_path, fake_bytes


class FakeClient:
    def __init__(self):
        self.next_id = 100
        self.msgs: dict[int, dict] = {}
        self.sent_files: list[dict] = []
        self.deleted: list[int] = []
        self.download_delay = 0.0

    def _new(self, chat, text, buttons, kind):
        self.next_id += 1
        self.msgs[self.next_id] = {"chat": chat, "text": text, "buttons": buttons, "kind": kind}
        return type("M", (), {"id": self.next_id})()

    async def send_message(self, chat, text, buttons=None, **kw):
        m = self._new(chat, text, buttons, "text")
        self.msgs[m.id].update(kw)
        return m

    async def edit_message(self, chat, mid, text, buttons=None, **kw):
        if mid not in self.msgs:
            raise Exception("message gone")
        self.msgs[mid].update({"text": text, "buttons": buttons})

    async def delete_messages(self, chat, ids):
        for i in ids:
            self.msgs.pop(i, None)
            self.deleted.append(i)

    async def send_file(self, chat, file, caption=None, buttons=None, progress_callback=None, **kw):
        rec = {"chat": chat, "caption": caption, "buttons": buttons, **kw}
        if isinstance(file, str):
            rec["path"], rec["name"] = file, os.path.basename(file)
            rec["size"] = os.path.getsize(file)
            rec["bytes"] = open(file, "rb").read()
            if progress_callback:
                progress_callback(rec["size"] // 2, rec["size"])
                await asyncio.sleep(0)
                progress_callback(rec["size"], rec["size"])
        else:
            rec["name"] = getattr(file, "name", "unnamed")
            rec["bytes"] = file.getvalue() if hasattr(file, "getvalue") else file
        self.sent_files.append(rec)
        m = self._new(chat, caption, buttons, "file")
        return m

    async def download_media(self, message, file=None, progress_callback=None):
        if file is bytes:
            return message.fake_bytes
        total = os.path.getsize(message.fake_path)
        if self.download_delay:
            await asyncio.sleep(self.download_delay)
        shutil.copyfile(message.fake_path, file)
        if progress_callback:
            progress_callback(total, total)
        return file


class FakeSender:
    def __init__(self, uid, username, first, last=None):
        self.id, self.username, self.first_name, self.last_name, self.bot = uid, username, first, last, False


class FakeEvent:
    def __init__(self, client, sender, text="", file=None, photo=False, message=None):
        self.client, self._sender = client, sender
        self.is_private, self.sender_id, self.chat_id = True, sender.id, sender.id
        client.next_id += 1
        self.id = client.next_id
        self.raw_text = text
        self.file, self.photo = file, photo
        self.message = message or FakeMessage(self.id)
        self.responses: list[dict] = []

    async def get_sender(self):
        return self._sender

    async def respond(self, text, **kw):
        self.responses.append({"text": text, **kw})
        return await self.client.send_message(self.chat_id, text, **kw)

    async def download_media(self, file=None, **kw):
        return await self.client.download_media(self.message, file=file)


class FakeCB:
    def __init__(self, sender, data, message_id):
        self.sender_id, self.chat_id, self.message_id = sender.id, sender.id, message_id
        self.data = data.encode()
        self.answer_text, self.alert = None, False

    async def answer(self, message=None, alert=False):
        self.answer_text, self.alert = message, alert


# ---------------------------------------------------------------- harness
RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, cond: bool, detail: str = ""):
    RESULTS.append((name, bool(cond), detail))
    print(("PASS  " if cond else "FAIL  ") + name + (f"  {detail}" if detail else ""))


class Bot:
    def __init__(self, tmp: str, max_mb: int = 50):
        self.tmp = tmp
        self.client = FakeClient()
        self.cfg = Config(api_id=1, api_hash="x", bot_token="t", owner_id=OWNER,
                          data_dir=os.path.join(tmp, "data"), work_dir=os.path.join(tmp, "work"),
                          max_file_mb=max_mb, max_workers=1)
        os.makedirs(self.cfg.data_dir); os.makedirs(self.cfg.work_dir)
        self.db = Database(os.path.join(self.cfg.data_dir, "bot.db"))
        self.runner = JobRunner(1, 120)
        self.store = StateStore(self.cfg.work_dir, 45)
        self.ctx = Ctx(client=self.client, db=self.db, runner=self.runner, cfg=self.cfg,
                       store=self.store, download_sem=asyncio.Semaphore(2))
        self.senders = {
            OWNER: FakeSender(OWNER, "owner", "المالك"),
            ALICE: FakeSender(ALICE, "alice", "أليس", "س"),
            BOB: FakeSender(BOB, None, "بوب"),
        }

    def sender(self, uid):
        return self.senders[uid]

    async def say(self, uid, text="", entities=None):
        ev = FakeEvent(self.client, self.sender(uid), text=text, message=FakeMessage(0, entities))
        ev.message.id = ev.id
        await on_message(self.ctx, ev)
        return ev

    async def send_pdf(self, uid, path, name=None):
        size = os.path.getsize(path)
        msg = FakeMessage(0, fake_path=path)
        ev = FakeEvent(self.client, self.sender(uid), file=FakeFile(name or os.path.basename(path), "application/pdf", size), message=msg)
        msg.id = ev.id
        await on_message(self.ctx, ev)
        return ev

    async def send_image(self, uid, data, name="logo.png", mime="image/png", photo=False):
        msg = FakeMessage(0, fake_bytes=data)
        ev = FakeEvent(self.client, self.sender(uid), file=FakeFile(name, mime, len(data)), photo=photo, message=msg)
        msg.id = ev.id
        await on_message(self.ctx, ev)
        return ev

    async def press(self, uid, data, message_id=None):
        st = self.store.get(uid)
        mid = message_id or (st.draft.menu_msg_id if st.draft else 0)
        cb = FakeCB(self.sender(uid), data, mid)
        await on_callback(self.ctx, cb)
        return cb

    def menu_text(self, uid):
        d = self.store.get(uid).draft
        return self.client.msgs[d.menu_msg_id]["text"]

    async def wait_download(self, uid):
        d = self.store.get(uid).draft
        await asyncio.wait({d.download_task}, timeout=30)

    async def wait_job(self, uid, timeout=90):
        t0 = time.time()
        while self.store.get(uid).draft is not None and time.time() - t0 < timeout:
            await asyncio.sleep(0.1)


def bold(offset, length):
    return types.MessageEntityBold(offset, length)


async def scenario(tmp: str):
    bot = Bot(tmp)
    await bot.runner.warm_up()
    c, db = bot.client, bot.db
    fixtures = os.path.join(tmp, "fx"); os.makedirs(fixtures)
    pdf = fx.make_raw_scan_pdf(os.path.join(fixtures, "تقرير.pdf"), pages=3, kind="dct")
    logo = fx.make_logo_png(os.path.join(fixtures, "logo.png"))
    photo = fx.make_photo_jpg(os.path.join(fixtures, "p.jpg"))
    logo_b, photo_b = open(logo, "rb").read(), open(photo, "rb").read()

    # ---- start / users
    ev = await bot.say(ALICE, "/start")
    check("start: رسالة الترحيب + تسجيل المستخدم", T.WELCOME in ev.responses[0]["text"] and db.get_user(ALICE)["username"] == "alice")

    # ---- cover: add (as a file, any time), change, delete
    await bot.say(ALICE, "/cover")
    await bot.press(ALICE, "v:set", message_id=c.next_id)
    check("cover: الانتظار لصورة", bot.store.get(ALICE).awaiting == "cover")
    await bot.send_image(ALICE, photo_b, "cover.jpg", "image/jpeg")
    cover1 = db.get_asset(ALICE, "cover")
    check("cover: حُفظ كصورة مصغرة JPEG ≤200KB", cover1 and len(cover1) <= 200 * 1024)
    check("cover: لا يؤثر على مستخدم آخر", db.get_asset(BOB, "cover") is None)

    # image sent with no purpose -> purpose question, then choose
    ev = await bot.send_image(ALICE, logo_b)
    q = ev.responses[0]
    check("صورة بدون غرض: يسأل عن الغرض", "الغرض" in q["text"])
    await bot.press(ALICE, "i:cover", message_id=c.next_id)
    check("اختيار غرض الصورة يغيّر الغلاف", db.get_asset(ALICE, "cover") != cover1)

    # ---- PDF arrives: menu + background download
    c.download_delay = 0.3
    ev = await bot.send_pdf(ALICE, pdf, "تقرير.pdf")
    st = bot.store.get(ALICE)
    check("PDF: قائمة العمليات تظهر فورًا والتنزيل يبدأ بالخلفية", st.draft and st.draft.download_task and not st.draft.download_done)
    await bot.wait_download(ALICE)
    check("PDF: اكتمل التنزيل والتحقق (3 صفحات)", st.draft.download_done and st.draft.pages == 3, bot.menu_text(ALICE).splitlines()[2])

    # stale menu
    cb = await bot.press(ALICE, "c:2", message_id=999999)
    check("قائمة قديمة تُرفض", cb.answer_text == T.STALE_MENU and st.draft.compress == 0)

    # ---- compression
    await bot.press(ALICE, "m:cmp"); await bot.press(ALICE, "c:2")
    check("ضغط متوسط يُحفظ ويعود للقائمة", st.draft.compress == 2 and st.draft.screen == "main")

    # ---- watermark flow
    await bot.press(ALICE, "m:wm")
    check("علامة: أول مرة يسأل عن النوع", st.draft.screen == "wm_type")
    await bot.press(ALICE, "w:kt")
    check("علامة نصية: ينتظر النص", st.awaiting == "wm_text")
    await bot.say(ALICE, "سري للغاية")
    check("علامة: النص محفوظ ويعرض شاشة العلامة", st.draft.wm.text == "سري للغاية" and st.draft.screen == "wm")
    for data in ("w:pos", "w:p:br", "w:size", "w:s:3", "w:op", "w:o:50", "w:rot", "w:r:d", "w:color", "w:c:red"):
        await bot.press(ALICE, data)
    s = st.draft.wm
    check("علامة: المكان/الحجم/الشفافية/الاتجاه/اللون", (s.position, s.size_pct, s.opacity, s.angle, s.color) == ("br", 30, 50, 45, "#D62828"), str(s.to_dict()))
    check("علامة: الإعدادات محفوظة في قاعدة البيانات", db.get_wm_settings(ALICE)["position"] == "br")
    before = len(c.sent_files)
    await bot.press(ALICE, "w:prev")
    prev = c.sent_files[-1]
    check("معاينة: صورة JPEG مرسلة مع أزرار الموافقة", len(c.sent_files) == before + 1 and prev["bytes"][:2] == b"\xff\xd8" and prev["buttons"])
    check("معاينة: لم يُفعَّل شيء بعد", st.draft.wm_on is False)
    await bot.press(ALICE, "w:prevp")
    check("معاينة فوق الصفحة الحقيقية", len(c.sent_files) == before + 2)
    await bot.press(ALICE, "p:again", message_id=st.preview_msg_id)
    await bot.press(ALICE, "p:ok", message_id=st.preview_msg_id)
    check("موافق على المعاينة → التفعيل + حذف رسالة المعاينة", st.draft.wm_on and st.preview_msg_id is None)

    # ---- rename
    await bot.press(ALICE, "m:name")
    ev = await bot.say(ALICE, 'a/b:c')
    check("اسم غير صالح جزئيًا يُنظَّف", st.draft.new_name == "a b c.pdf")
    await bot.press(ALICE, "m:name")
    ev = await bot.say(ALICE, "...")
    check("اسم غير صالح يُرفض ويبقى ينتظر", "غير صالح" in ev.responses[0]["text"] and st.awaiting == "rename")
    await bot.say(ALICE, "تقرير نهائي")
    check("اسم جديد بامتداد pdf", st.draft.new_name == "تقرير نهائي.pdf")

    # ---- caption: invalid then valid (user formatting) + preview + approve
    await bot.press(ALICE, "m:cap")
    ev = await bot.say(ALICE, "<h1>عنوان</h1>")
    check("وصف HTML غير مدعوم يُرفض برسالة واضحة", "h1" in ev.responses[0]["text"] and st.awaiting == "caption")
    ev = await bot.say(ALICE, "مرحبا بكم 😀", entities=[bold(0, 5)])
    check("وصف: معاينة مرسلة + لم يُعتمد بعد", st.caption_preview_id and st.draft.caption is None and st.draft.caption_pending)
    prev_msg = c.msgs[st.caption_preview_id]
    check("وصف: المعاينة بنفس النص ومع التنسيق", prev_msg["text"] == "مرحبا بكم 😀" and prev_msg["formatting_entities"][0].length == 5)
    await bot.press(ALICE, "k:ok", message_id=st.caption_preview_id or 0)
    check("وصف: اعتماد", st.draft.caption and st.draft.caption[1][0]["type"] == "bold")
    await bot.press(ALICE, "m:cap")
    await bot.say(ALICE, "نص <b>عريض</b> و<a href=\"https://example.com\">رابط</a>")
    check("وصف: HTML مدعوم يُحوَّل إلى كيانات", st.draft.caption_pending and [e["type"] for e in st.draft.caption_pending[1]] == ["bold", "url"])
    await bot.press(ALICE, "k:del", message_id=st.caption_preview_id or 0)
    check("وصف: الحذف", st.draft.caption is None)
    await bot.press(ALICE, "m:cap")
    await bot.say(ALICE, "الوصف النهائي <i>مائل</i>")
    await bot.press(ALICE, "k:ok", message_id=st.caption_preview_id)

    # ---- first page image
    await bot.press(ALICE, "m:fp"); await bot.press(ALICE, "f:set")
    await bot.send_image(ALICE, photo_b, "p.jpg", "image/jpeg", photo=True)
    check("صورة الصفحة الأولى: محفوظة مؤقتًا", st.fp_image is not None and st.draft.screen == "fp")
    await bot.press(ALICE, "f:on")
    check("صورة الصفحة الأولى: مفعّلة لهذا الملف", st.draft.first_page_on)

    # ---- summary + isolation from Bob
    await bot.press(ALICE, "m:sum")
    summ = bot.menu_text(ALICE)
    check("الملخص يعرض كل الخيارات", all(x in summ for x in ("تقرير نهائي.pdf", "ضغط متوسط", "سري للغاية", "الصفحة الأولى")))
    check("عزل المستخدمين: Bob بلا ملف/إعدادات", bot.store.get(BOB).draft is None and db.get_wm_settings(BOB) is None)
    cb = await bot.press(BOB, "x:go", message_id=1)
    check("عزل: Bob لا يستطيع تنفيذ ملف Alice", cb.answer_text == T.SESSION_EXPIRED)

    # ---- execute
    work = st.draft.work_dir
    await bot.press(ALICE, "x:go")
    await bot.wait_job(ALICE)
    out = c.sent_files[-1]
    check("تنفيذ: اسم الملف المرسل = الاسم الجديد", out["name"] == "تقرير نهائي.pdf", out["name"])
    check("تنفيذ: الوصف والتنسيق والغلاف أُرسلت", out["caption"] == "الوصف النهائي مائل" and out["formatting_entities"] and out["thumb"].name == "cover.jpg" and out["force_document"])
    with open(os.path.join(tmp, "result.pdf"), "wb") as fh:
        fh.write(out["bytes"])
    with pikepdf.open(os.path.join(tmp, "result.pdf")) as r:
        pages = len(r.pages)
    check("تنفيذ: الصفحات = 3 + صفحة أولى جديدة", pages == 4, f"{os.path.getsize(pdf)//1024}KB → {len(out['bytes'])//1024}KB")
    check("تنفيذ: أصغر من الأصل (ضغط متوسط)", len(out["bytes"]) < os.path.getsize(pdf))
    final_status = [m["text"] for m in c.msgs.values() if m["text"] and "نسبة التوفير" in m["text"]]
    check("تنفيذ: رسالة النتيجة فيها الحجم قبل/بعد والنسبة", bool(final_status), (final_status or [""])[0].replace("\n", " | ")[:120])
    check("تنفيذ: حُذفت الملفات المؤقتة وانتهت الجلسة", not os.path.exists(work) and st.draft is None)
    check("تنفيذ: عدّاد ملفات المستخدم", db.get_user(ALICE)["files_count"] == 1)

    # ---- no-op path: just resend with cover (no rewrite)
    c.download_delay = 0
    await bot.send_pdf(ALICE, pdf, "x.pdf")
    await bot.wait_download(ALICE)
    await bot.press(ALICE, "m:sum"); await bot.press(ALICE, "x:go"); await bot.wait_job(ALICE)
    out = c.sent_files[-1]
    check("بدون عمليات: يُرسل الملف كما هو (نفس البايتات)", out["bytes"] == open(pdf, "rb").read() and out["name"] == "x.pdf")

    # ---- invalid files
    bad = os.path.join(fixtures, "bad.pdf"); open(bad, "wb").write(b"not a pdf at all")
    await bot.send_pdf(BOB, bad, "bad.pdf")
    await bot.wait_download(BOB)
    check("ملف غير PDF: رسالة خطأ واضحة", "ليس PDF" in bot.menu_text(BOB), bot.menu_text(BOB).splitlines()[2])
    cb = await bot.press(BOB, "m:sum")
    await bot.press(BOB, "x:go")
    await bot.wait_job(BOB)
    check("ملف غير PDF: التنفيذ يفشل بأمان ولا يرسل شيئًا", all(f["name"] != "bad.pdf" for f in c.sent_files) and bot.store.get(BOB).draft is None)
    ev = await bot.say(BOB, "")  # empty text -> nothing
    ev = await bot.send_image(BOB, b"junk", "x.bin", "application/octet-stream")
    check("ملف غير مدعوم (غير PDF/صورة) يُرفض", ev.responses and ev.responses[0]["text"] == T.NOT_PDF)
    big = os.path.join(fixtures, "big.pdf")
    with open(big, "wb") as fh:
        fh.write(b"%PDF-1.4\n" + b"0" * (bot.cfg.max_file_bytes + 10))
    ev = await bot.send_pdf(BOB, big, "big.pdf")
    check("حد الحجم: ملف أكبر من الحد يُرفض قبل التنزيل", "الحد الأقصى" in ev.responses[0]["text"] and bot.store.get(BOB).draft is None)
    os.remove(big)

    # ---- abort during download
    c.download_delay = 2.0
    await bot.send_pdf(ALICE, pdf, "slow.pdf")
    work = st.draft.work_dir
    await bot.press(ALICE, "m:sum"); await bot.press(ALICE, "x:go")
    await asyncio.sleep(0.3)
    await bot.press(ALICE, "x:abort", message_id=st.draft.menu_msg_id if st.draft else 0)
    await bot.wait_job(ALICE, 10)
    check("إلغاء أثناء التنزيل: تنظيف كامل", st.draft is None and not os.path.exists(work))
    c.download_delay = 0

    # ---- cancel / replace / reset
    await bot.send_pdf(ALICE, pdf, "a.pdf"); await bot.wait_download(ALICE)
    first_menu = st.draft.menu_msg_id
    await bot.send_pdf(ALICE, pdf, "b.pdf"); await bot.wait_download(ALICE)
    check("PDF جديد يستبدل القديم وينظّف", st.draft.file_name == "b.pdf" and first_menu in c.deleted)
    await bot.press(ALICE, "m:cmp"); await bot.press(ALICE, "c:3"); await bot.press(ALICE, "m:reset")
    check("إعادة ضبط الاختيارات", st.draft.compress == 0 and not st.draft.wm_on and not st.draft.first_page_on)
    work = st.draft.work_dir
    await bot.press(ALICE, "m:cancel")
    check("إلغاء: حذف الجلسة والملفات", st.draft is None and not os.path.exists(work))

    # ---- admin
    ev = await bot.say(ALICE, "/admin")
    check("/admin لغير المالك: لا لوحة", not any("لوحة المالك" in (m["text"] or "") for m in c.msgs.values()))
    await bot.say(OWNER, "/admin")
    panel_id = c.next_id
    cb = await bot.press(OWNER, "a:u:0", message_id=panel_id)
    listing = c.msgs[panel_id]["text"]
    check("لوحة المالك: قائمة المستخدمين بالأسماء والـ ID", str(ALICE) in listing and "alice" in listing and str(BOB) in listing, "")
    cb = await bot.press(ALICE, "a:u:0", message_id=panel_id)
    check("أزرار اللوحة لغير المالك مرفوضة", cb.answer_text == "هذه اللوحة للمالك فقط.")
    await bot.press(OWNER, "a:csv", message_id=panel_id)
    check("تصدير CSV", c.sent_files[-1]["name"] == "users.csv" and str(ALICE).encode() in c.sent_files[-1]["bytes"])
    await bot.press(OWNER, "a:ban", message_id=panel_id)
    await bot.say(OWNER, str(BOB))
    check("حظر مستخدم", db.is_banned(BOB))
    ev = await bot.say(BOB, "/start")
    check("المحظور لا يستطيع استخدام البوت", ev.responses and ev.responses[0]["text"] == T.BANNED)
    await bot.press(OWNER, "a:ban", message_id=panel_id)
    await bot.say(OWNER, str(BOB))
    check("فك الحظر", not db.is_banned(BOB))

    bot.runner.shutdown(); db.close()


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="pdfbot_flow_")
    try:
        asyncio.run(scenario(tmp))
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        RESULTS.append(("scenario crashed", False, "see traceback"))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    ok = sum(1 for _, p, _ in RESULTS if p)
    print(f"\n=== {ok}/{len(RESULTS)} فحصًا نجح (Telethon: {'محاكاة' if USING_STUB else 'حقيقية'}) ===")
    with open(os.path.join(ROOT, "tests", "RESULTS_FLOW.txt"), "w", encoding="utf-8") as fh:
        for n, p_, d in RESULTS:
            fh.write(("PASS  " if p_ else "FAIL  ") + n + (f"  {d}" if d else "") + "\n")
        fh.write(f"\n{ok}/{len(RESULTS)}\n")
    return 0 if ok == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
