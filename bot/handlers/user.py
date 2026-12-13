"""Incoming messages: commands, PDF files, images and free-text answers."""
from __future__ import annotations

import asyncio
import logging
import os
import shutil
import time
from html import escape

from core import caption as cap
from core import images, pdf_ops, text_render
from core.watermark import WMSettings

from .. import keyboards as K
from .. import pipeline
from .. import texts as T
from .. import ui
from ..state import Draft, UserState
from ..tg import Ctx, from_telethon_entities, named_bytes, safe_delete, to_telethon_entities

log = logging.getLogger("user")
MAX_IMAGE_BYTES = images.MAX_IMAGE_BYTES


async def on_message(ctx: Ctx, event) -> None:
    if not event.is_private:
        return
    uid = event.sender_id
    sender = await event.get_sender()
    if getattr(sender, "bot", False):
        return
    is_new = ctx.db.upsert_user(uid, sender.username, sender.first_name, sender.last_name)
    if is_new and ctx.cfg.notify_new_users and uid != ctx.cfg.owner_id:
        name = escape(" ".join(x for x in (sender.first_name, sender.last_name) if x) or "—")
        un = f"@{sender.username}" if sender.username else "—"
        try:
            await ctx.client.send_message(ctx.cfg.owner_id, f"👤 مستخدم جديد: {name} · {escape(un)} · <code>{uid}</code>", parse_mode="html")
        except Exception:  # noqa: BLE001
            pass
    if uid != ctx.cfg.owner_id and ctx.db.is_banned(uid):
        await event.respond(T.BANNED)
        return

    st = ctx.store.get(uid)
    text = (event.raw_text or "").strip()
    async with st.lock:
        if event.photo or (event.file and (event.file.mime_type or "").startswith("image/")):
            return await _on_image(ctx, event, st)
        if event.file:
            name = (event.file.name or "").lower()
            if (event.file.mime_type or "") == "application/pdf" or name.endswith(".pdf"):
                return await _on_pdf(ctx, event, st)
            return await event.respond(T.NOT_PDF)
        if text.startswith("/"):
            return await _on_command(ctx, event, st, text)
        if text:
            return await _on_text(ctx, event, st, text)


# ---------------------------------------------------------------- commands
async def _on_command(ctx: Ctx, event, st: UserState, text: str) -> None:
    cmd = text.split()[0].split("@")[0].lower()
    uid = event.sender_id
    if cmd in ("/start", "/menu"):
        st.awaiting = None
        await event.respond(T.WELCOME, buttons=K.start_menu(), parse_mode="html")
    elif cmd == "/help":
        await event.respond(T.HELP, parse_mode="html")
    elif cmd == "/cover":
        await send_cover_screen(ctx, event.chat_id, uid)
    elif cmd == "/cancel":
        st.awaiting = None
        d = st.draft
        if d and not d.processing:
            d.cleanup()
            st.draft = None
            await safe_delete(ctx.client, d.chat_id, st.preview_msg_id, st.caption_preview_id)
            await event.respond("❌ تم إلغاء العملية الحالية.")
        elif d:
            await event.respond(T.BUSY)
        else:
            await event.respond("لا توجد عملية جارية.")
    elif cmd == "/admin" and uid == ctx.cfg.owner_id:
        from .admin import send_admin_home
        await send_admin_home(ctx, event.chat_id)
    else:
        await event.respond(T.HELP, parse_mode="html")


async def send_cover_screen(ctx: Ctx, chat_id: int, uid: int) -> None:
    cover = ctx.db.get_asset(uid, "cover")
    if cover:
        await ctx.client.send_file(
            chat_id, named_bytes(cover, "cover.jpg"),
            caption="📎 <b>غلافك الثابت الحالي</b>\nيُستخدم تلقائيًا مع كل ملف ترسله لك.",
            buttons=K.cover_menu(True), parse_mode="html",
        )
    else:
        await ctx.client.send_message(
            chat_id, "📎 <b>الغلاف الثابت</b>\n\nلا توجد صورة غلاف بعد.",
            buttons=K.cover_menu(False), parse_mode="html",
        )


# -------------------------------------------------------------------- PDF
async def _on_pdf(ctx: Ctx, event, st: UserState) -> None:
    uid, chat = event.sender_id, event.chat_id
    size = event.file.size or 0
    if size <= 0:
        return await event.respond("⚠️ الملف فارغ.")
    if size > ctx.cfg.max_file_bytes:
        return await event.respond(
            f"⚠️ الملف كبير: {T.fmt_size(size)}. الحد الأقصى المسموح حاليًا {ctx.cfg.max_file_mb}MB."
        )
    old = st.draft
    if old and old.processing:
        return await event.respond(T.BUSY)
    os.makedirs(ctx.cfg.work_dir, exist_ok=True)
    free = shutil.disk_usage(ctx.cfg.work_dir).free
    if free < size * 3:
        log.warning("not enough disk for %s bytes (free=%s)", size, free)
        return await event.respond("⚠️ مساحة الخادم لا تكفي لمعالجة هذا الملف الآن. حاول لاحقًا أو أرسل ملفًا أصغر.")

    replaced = False
    if old:
        old.cleanup()
        await safe_delete(ctx.client, chat, old.menu_msg_id, st.preview_msg_id, st.caption_preview_id)
        replaced = True
    st.awaiting = None

    work = os.path.join(ctx.cfg.work_dir, f"{uid}_{int(time.time() * 1000)}")
    os.makedirs(work, exist_ok=True)
    d = Draft(
        user_id=uid, chat_id=chat, file_name=event.file.name or "document.pdf", file_size=size,
        message=event.message, work_dir=work, input_path=os.path.join(work, "input.pdf"),
    )
    saved = ctx.db.get_wm_settings(uid)
    if saved:
        d.wm = WMSettings.from_dict(saved)
        d.wm.image_path = None
    d.wm_image = ctx.db.get_asset(uid, "wm_image")
    if d.wm.kind == "image" and not d.wm_image:
        d.wm.kind = "text"
    d.use_cover = ui.cover_exists(ctx, uid)
    st.draft = d

    note = "ℹ️ استُبدل الملف السابق بهذا الملف.\n\n" if replaced else ""
    ce = d.use_cover
    msg = await ctx.client.send_message(
        chat, note + T.main_menu(d, ce), buttons=K.main_menu(d, ce), parse_mode="html"
    )
    d.menu_msg_id = msg.id

    async def refresh() -> None:
        if st.draft is d and d.screen == "main" and not d.processing:
            await ui.show_main(ctx, d)

    d.download_task = asyncio.create_task(pipeline.start_download(ctx, d, refresh))


# ------------------------------------------------------------------ images
async def _on_image(ctx: Ctx, event, st: UserState) -> None:
    size = (event.file.size if event.file else 0) or 0
    if size > MAX_IMAGE_BYTES:
        return await event.respond("⚠️ الصورة كبيرة جدًا (الحد 20MB).")
    data = await event.download_media(file=bytes)
    if not data:
        return await event.respond("⚠️ تعذّر استلام الصورة، أعد إرسالها.")
    purpose = {"cover": "cover", "fp": "fp", "wm_image": "wm"}.get(st.awaiting or "")
    if purpose is None:
        st.pending_image = data
        return await event.respond("🖼 ما الغرض من هذه الصورة؟", buttons=K.image_purpose_menu())
    await apply_image(ctx, st, purpose, data, event.chat_id, event.id)


async def apply_image(ctx: Ctx, st: UserState, purpose: str, data: bytes, chat_id: int, user_msg_id: int | None) -> None:
    uid, d = st.uid, st.draft
    try:
        if purpose == "cover":
            thumb = await asyncio.to_thread(images.make_cover_thumbnail, data)
            ctx.db.set_asset(uid, "cover", thumb)
            in_draft = bool(d and d.screen == "prompt_cover")
            st.awaiting = None
            if in_draft:
                d.use_cover = True
                await ui.show_main(ctx, d)
            else:
                await ctx.client.send_file(
                    chat_id, named_bytes(thumb, "cover.jpg"),
                    caption="✅ <b>تم حفظ الغلاف.</b>\nسيُستخدم مع كل ملف تلقائيًا حتى تغيّره أو تحذفه.",
                    buttons=K.cover_menu(True), parse_mode="html",
                )
                if d:
                    d.use_cover = True
        elif purpose == "fp":
            st.fp_image = await asyncio.to_thread(images.normalize_first_page_image, data)
            st.awaiting = None
            if d:
                await ui.show_first_page(ctx, d, True)
            else:
                await ctx.client.send_message(chat_id, "✅ حُفظت صورة الصفحة الأولى مؤقتًا. أرسل ملف PDF ثم اختر «🖼 الصفحة الأولى».")
        elif purpose == "wm":
            png = await asyncio.to_thread(images.normalize_watermark_image, data)
            ctx.db.set_asset(uid, "wm_image", png)
            st.awaiting = None
            if d:
                d.wm_image = png
                d.wm.kind = "image"
                ui.persist_wm_style(ctx, d)
                await ui.show_wm(ctx, d)
            else:
                await ctx.client.send_message(chat_id, "✅ حُفظت صورة العلامة المائية. ستجدها جاهزة عند اختيار علامة «صورة».")
        await safe_delete(ctx.client, chat_id, user_msg_id)
    except images.ImageError as e:
        await ctx.client.send_message(chat_id, f"⚠️ {e}")
    finally:
        st.pending_image = None


# -------------------------------------------------------------------- text
async def _on_text(ctx: Ctx, event, st: UserState, text: str) -> None:
    d, chat, aw = st.draft, event.chat_id, st.awaiting
    if aw == "ban_id":
        from .admin import handle_ban_id
        return await handle_ban_id(ctx, event, st, text)
    if d is None or aw not in ("rename", "caption", "wm_text"):
        if d:
            return await event.respond("استخدم الأزرار في القائمة أعلاه 👆")
        return await event.respond("📄 أرسل ملف PDF للبدء، أو اضغط /start.")

    if aw == "rename":
        try:
            d.new_name = pdf_ops.sanitize_filename(text)
        except pdf_ops.FilenameError as e:
            return await event.respond(f"⚠️ {e}")
        st.awaiting = None
        await safe_delete(ctx.client, chat, event.id)
        await ui.show_main(ctx, d)

    elif aw == "wm_text":
        cleaned = text_render.clean_text(text)
        if not cleaned:
            return await event.respond("⚠️ النص فارغ.")
        d.wm.text, d.wm.kind = cleaned, "text"
        ui.persist_wm_style(ctx, d)
        st.awaiting = None
        await safe_delete(ctx.client, chat, event.id)
        await ui.show_wm(ctx, d)

    elif aw == "caption":
        entities = from_telethon_entities(event.message.entities)
        try:
            body, ents = cap.parse_user_caption(event.raw_text, entities)
        except cap.CaptionError as e:
            return await event.respond(f"⚠️ {escape(str(e))}\n\nصحّح الوصف وأرسله مرة أخرى.", parse_mode="html")
        d.caption_pending = (body, ents)
        st.awaiting = None
        await safe_delete(ctx.client, chat, st.caption_preview_id)
        prev = await ctx.client.send_message(
            chat, body, formatting_entities=to_telethon_entities(ents), parse_mode=None,
            buttons=K.caption_preview_menu(), link_preview=False,
        )
        st.caption_preview_id = prev.id
        html = escape(cap.entities_to_html(body, ents))
        await ui.show(
            ctx, d, "caption_review",
            f"📝 <b>معاينة الوصف</b> — الرسالة أدناه تظهر بنفس شكل الوصف النهائي ({len(body)}/{cap.MAX_CAPTION_LEN} حرف).\n\n"
            f"HTML المكافئ:\n<pre>{html}</pre>\nاضغط «اعتماد» تحت المعاينة، أو عدّل الوصف.",
            K.prompt_menu("m:main"),
        )
        await safe_delete(ctx.client, chat, event.id)
