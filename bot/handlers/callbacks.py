"""Inline-button handlers. Each area handler returns an alert text or None."""
from __future__ import annotations

import asyncio
import logging
import os
from html import escape

from core import images, watermark as wm_mod
from core.watermark import WMSettings

from .. import keyboards as K
from .. import pipeline
from .. import texts as T
from .. import ui
from ..state import Draft, UserState
from ..tg import Ctx, named_bytes, safe_delete, safe_edit

log = logging.getLogger("callbacks")


async def on_callback(ctx: Ctx, event) -> None:
    uid = event.sender_id
    if uid != ctx.cfg.owner_id and ctx.db.is_banned(uid):
        return await event.answer(T.BANNED, alert=True)
    data = event.data.decode(errors="ignore")
    area, _, rest = data.partition(":")
    handler = AREAS.get(area)
    if handler is None:
        return await event.answer()
    st = ctx.store.get(uid)
    alert = None
    async with st.lock:
        try:
            alert = await handler(ctx, event, st, rest)
        except Exception:  # noqa: BLE001
            log.exception("callback %r failed", data)
            alert = "حدث خطأ غير متوقع. حاول مرة أخرى."
    try:
        await event.answer(alert or None, alert=bool(alert))
    except Exception:  # noqa: BLE001 - e.g. query already answered / expired
        pass


def _need_draft(st: UserState, event, menu_bound: bool = True) -> Draft | str:
    d = st.draft
    if d is None:
        return T.SESSION_EXPIRED
    d.touch()
    if menu_bound and event.message_id != d.menu_msg_id:
        return T.STALE_MENU
    return d


# ---------------------------------------------------------------------- main
async def h_main(ctx: Ctx, event, st: UserState, rest: str):
    if rest == "help":
        await ctx.client.send_message(event.chat_id, T.HELP, parse_mode="html")
        return None
    d = _need_draft(st, event)
    if isinstance(d, str):
        return d
    cover = ui.cover_exists(ctx, d.user_id)
    if d.processing and rest not in ("cancel",):
        return T.BUSY

    if rest == "main":
        st.awaiting = None
        await ui.show_main(ctx, d)
    elif rest == "cmp":
        await ui.show_compress(ctx, d)
    elif rest == "fp":
        await ui.show_first_page(ctx, d, st.fp_image is not None)
    elif rest == "wm":
        if d.wm.kind == "text" and not d.wm.text and not d.wm_image:
            await ui.show(ctx, d, "wm_type", "💧 <b>العلامة المائية</b>\n\nاختر نوعها:", K.wm_type_menu())
        else:
            await ui.show_wm(ctx, d)
    elif rest == "cover":
        if cover:
            d.use_cover = not d.use_cover
            await ui.show_main(ctx, d)
        else:
            st.awaiting = "cover"
            await ui.show(ctx, d, "prompt_cover", T.COVER_PROMPT, K.prompt_menu("m:main"))
    elif rest == "name":
        st.awaiting = "rename"
        clear = ("🗑 إزالة الاسم الجديد", "m:noname") if d.new_name else None
        await ui.show(ctx, d, "prompt_rename", T.RENAME_PROMPT, K.prompt_menu("m:main", clear))
    elif rest == "noname":
        d.new_name, st.awaiting = None, None
        await ui.show_main(ctx, d)
    elif rest == "cap":
        st.awaiting = "caption"
        clear = ("🗑 حذف الوصف", "k:del") if d.caption else None
        await ui.show(ctx, d, "prompt_caption", T.CAPTION_PROMPT, K.prompt_menu("m:main", clear))
    elif rest == "sum":
        st.awaiting = None
        await ui.show_summary(ctx, d)
    elif rest == "reset":
        await _reset_all(ctx, st, d)
    elif rest == "cancel":
        await _cancel(ctx, st, d)
    return None


async def _reset_all(ctx: Ctx, st: UserState, d: Draft) -> None:
    d.use_cover = ui.cover_exists(ctx, d.user_id)
    d.first_page_on, d.compress, d.wm_on = False, 0, False
    d.new_name, d.caption, d.caption_pending = None, None, None
    d.wm = WMSettings(kind=d.wm.kind, text=d.wm.text)
    st.awaiting = None
    await safe_delete(ctx.client, d.chat_id, st.preview_msg_id, st.caption_preview_id)
    st.preview_msg_id = st.caption_preview_id = None
    await ui.show_main(ctx, d)


async def _cancel(ctx: Ctx, st: UserState, d: Draft) -> None:
    st.awaiting, st.draft = None, None
    d.abort = True
    d.cleanup()
    await safe_delete(ctx.client, d.chat_id, st.preview_msg_id, st.caption_preview_id)
    st.preview_msg_id = st.caption_preview_id = None
    await safe_edit(ctx.client, d.chat_id, d.menu_msg_id, "❌ تم إلغاء العملية. أرسل ملفًا جديدًا متى شئت.")


# ------------------------------------------------------------------ compress
async def h_compress(ctx: Ctx, event, st: UserState, rest: str):
    d = _need_draft(st, event)
    if isinstance(d, str):
        return d
    if rest in ("0", "1", "2", "3"):
        d.compress = int(rest)
        await ui.show_main(ctx, d)
    return None


# ---------------------------------------------------------------- first page
async def h_first_page(ctx: Ctx, event, st: UserState, rest: str):
    d = _need_draft(st, event)
    if isinstance(d, str):
        return d
    if rest == "set":
        st.awaiting = "fp"
        await ui.show(ctx, d, "prompt_fp", T.FP_PROMPT, K.prompt_menu("m:fp"))
    elif rest == "on":
        if not st.fp_image:
            return "أرسل الصورة أولًا."
        d.first_page_on = True
        await ui.show_main(ctx, d)
    elif rest == "off":
        d.first_page_on = False
        await ui.show_main(ctx, d)
    elif rest == "view" and st.fp_image:
        await ctx.client.send_file(d.chat_id, named_bytes(st.fp_image, "first_page.jpg"), caption="🖼 الصورة الحالية للصفحة الأولى")
    elif rest == "del":
        st.fp_image, d.first_page_on = None, False
        await ui.show_first_page(ctx, d, False)
    return None


# ----------------------------------------------------------------- watermark
def _wm_ready(d: Draft) -> str | None:
    if d.wm.kind == "text" and not d.wm.text:
        return "حدّد نص العلامة أولًا."
    if d.wm.kind == "image" and not d.wm_image:
        return "أرسل صورة العلامة أولًا."
    return None


async def h_wm(ctx: Ctx, event, st: UserState, rest: str):
    d = _need_draft(st, event)
    if isinstance(d, str):
        return d
    s = d.wm
    parts = rest.split(":")
    act = parts[0]
    arg = parts[1] if len(parts) > 1 else ""

    if act == "noop":
        return None
    if act == "type":
        await ui.show(ctx, d, "wm_type", "💧 <b>نوع العلامة المائية</b>", K.wm_type_menu())
    elif act == "kt":
        s.kind = "text"
        if not s.text:
            st.awaiting = "wm_text"
            await ui.show(ctx, d, "prompt_wm_text", T.WM_TEXT_PROMPT, K.prompt_menu("w:type"))
        else:
            ui.persist_wm_style(ctx, d)
            await ui.show_wm(ctx, d)
    elif act == "ki":
        s.kind = "image"
        if not d.wm_image:
            st.awaiting = "wm_image"
            await ui.show(ctx, d, "prompt_wm_image", T.WM_IMAGE_PROMPT, K.prompt_menu("w:type"))
        else:
            ui.persist_wm_style(ctx, d)
            await ui.show_wm(ctx, d)
    elif act == "text":
        st.awaiting = "wm_text"
        await ui.show(ctx, d, "prompt_wm_text", T.WM_TEXT_PROMPT, K.prompt_menu("m:wm"))
    elif act == "img":
        st.awaiting = "wm_image"
        await ui.show(ctx, d, "prompt_wm_image", T.WM_IMAGE_PROMPT, K.prompt_menu("m:wm"))
    elif act == "pos" and not arg:
        await ui.show(ctx, d, "wm_pos", "📍 <b>اختر مكان العلامة</b> (كما تظهر على الصفحة)", K.pos_menu(s.position))
    elif act == "p" and arg in wm_mod.POSITIONS:
        s.position = arg
        ui.persist_wm_style(ctx, d)
        await ui.show_wm(ctx, d)
    elif act == "size" and not arg:
        await ui.show(ctx, d, "wm_size", "📏 <b>حجم العلامة</b> (نسبة من عرض الصفحة)", K.size_menu(s.size_pct))
    elif act == "s":
        if arg in ("+", "-"):
            s.size_pct = max(5, min(100, s.size_pct + (5 if arg == "+" else -5)))
            ui.persist_wm_style(ctx, d)
            await ui.show(ctx, d, "wm_size", "📏 <b>حجم العلامة</b> (نسبة من عرض الصفحة)", K.size_menu(s.size_pct))
        elif arg.isdigit() and int(arg) in wm_mod.SIZE_LEVELS:
            s.size_pct = wm_mod.SIZE_LEVELS[int(arg)]
            ui.persist_wm_style(ctx, d)
            await ui.show_wm(ctx, d)
    elif act == "color" and not arg:
        await ui.show(ctx, d, "wm_color", "🎨 <b>لون العلامة</b>", K.color_menu(s.color))
    elif act == "c" and arg in wm_mod.COLORS:
        s.color = wm_mod.COLORS[arg]
        ui.persist_wm_style(ctx, d)
        await ui.show_wm(ctx, d)
    elif act == "op" and not arg:
        await ui.show(
            ctx, d, "wm_op",
            "💧 <b>الشفافية</b>\n100% = ظاهرة بالكامل بلا شفافية، والنسب الأقل = أكثر شفافية.",
            K.opacity_menu(s.opacity),
        )
    elif act == "o" and arg.isdigit() and 10 <= int(arg) <= 100:
        s.opacity = int(arg)
        ui.persist_wm_style(ctx, d)
        await ui.show_wm(ctx, d)
    elif act == "rot" and not arg:
        await ui.show(ctx, d, "wm_rot", "🧭 <b>اتجاه العلامة</b>", K.rotation_menu(s.angle))
    elif act == "r" and arg in wm_mod.ROTATIONS:
        s.angle = wm_mod.ROTATIONS[arg]
        ui.persist_wm_style(ctx, d)
        await ui.show_wm(ctx, d)
    elif act == "cr":
        s.circle = not s.circle
        ui.persist_wm_style(ctx, d)
        await ui.show_wm(ctx, d)
    elif act == "rw":
        s.remove_white = not s.remove_white
        ui.persist_wm_style(ctx, d)
        await ui.show_wm(ctx, d)
    elif act == "reset":
        d.wm = WMSettings(kind=s.kind, text=s.text)
        ui.persist_wm_style(ctx, d)
        await ui.show_wm(ctx, d)
    elif act == "on":
        problem = _wm_ready(d)
        if problem:
            return problem
        d.wm_on = True
        await ui.show_main(ctx, d)
    elif act == "off":
        d.wm_on = False
        await ui.show_wm(ctx, d)
    elif act in ("prev", "prevp"):
        problem = _wm_ready(d)
        if problem:
            return problem
        if act == "prevp" and not d.download_done:
            return "انتظر اكتمال تنزيل الملف أولًا."
        return await _send_preview(ctx, st, d, real=(act == "prevp"))
    return None


async def _send_preview(ctx: Ctx, st: UserState, d: Draft, real: bool):
    settings = WMSettings.from_dict(d.wm.to_dict())
    if settings.kind == "image":
        path = os.path.join(d.work_dir, "wm_preview.png")
        with open(path, "wb") as fh:
            fh.write(d.wm_image or b"")
        settings.image_path = path
    try:
        jpeg = await asyncio.to_thread(wm_mod.render_preview, settings, d.input_path if real else None)
    except Exception:  # noqa: BLE001
        log.exception("preview failed")
        return "تعذّر إنشاء المعاينة."
    await safe_delete(ctx.client, d.chat_id, st.preview_msg_id)
    msg = await ctx.client.send_file(
        d.chat_id, named_bytes(jpeg, "preview.jpg"),
        caption=f"👁 <b>معاينة العلامة المائية</b>\n{T.wm_summary(d)}\n\n"
                + ("(فوق صفحتك الأولى الفعلية)" if real else
                   "(على صفحة رمادية لأن العلامة بيضاء)" if wm_mod.needs_dark_bg(settings) else "(على صفحة بيضاء A4)"),
        buttons=K.wm_preview_menu(), parse_mode="html",
    )
    st.preview_msg_id, d.preview_real = msg.id, real
    return None


async def h_preview(ctx: Ctx, event, st: UserState, rest: str):
    d = _need_draft(st, event, menu_bound=False)
    if isinstance(d, str):
        return d
    if rest == "again":
        return await _send_preview(ctx, st, d, d.preview_real)
    await safe_delete(ctx.client, d.chat_id, st.preview_msg_id)
    st.preview_msg_id = None
    if rest == "ok":
        d.wm_on = True
        await ui.show_main(ctx, d)
    elif rest == "edit":
        await ui.show_wm(ctx, d)
    elif rest == "reset":
        d.wm = WMSettings(kind=d.wm.kind, text=d.wm.text)
        d.wm_on = False
        ui.persist_wm_style(ctx, d)
        await ui.show_wm(ctx, d)
    elif rest == "cancel":
        await _cancel(ctx, st, d)
    return None


# ------------------------------------------------------------------- caption
async def h_caption(ctx: Ctx, event, st: UserState, rest: str):
    d = _need_draft(st, event, menu_bound=False)
    if isinstance(d, str):
        return d
    await safe_delete(ctx.client, d.chat_id, st.caption_preview_id)
    st.caption_preview_id = None
    if rest == "ok":
        if d.caption_pending:
            d.caption, d.caption_pending = d.caption_pending, None
        st.awaiting = None
        await ui.show_main(ctx, d)
    elif rest == "edit":
        st.awaiting = "caption"
        clear = ("🗑 حذف الوصف", "k:del") if d.caption else None
        await ui.show(ctx, d, "prompt_caption", T.CAPTION_PROMPT, K.prompt_menu("m:main", clear))
    elif rest == "del":
        d.caption = d.caption_pending = None
        st.awaiting = None
        await ui.show_main(ctx, d)
    return None


# ------------------------------------------------------------------- execute
async def h_execute(ctx: Ctx, event, st: UserState, rest: str):
    d = _need_draft(st, event, menu_bound=False)
    if isinstance(d, str):
        return d
    if rest == "go":
        if d.processing:
            return T.BUSY
        d.processing, d.abort = True, False
        st.awaiting = None

        async def back_to_main() -> None:
            if st.draft is d:
                await ui.show_main(ctx, d)

        asyncio.create_task(pipeline.execute(ctx, d, back_to_main))
    elif rest == "abort":
        d.abort = True
        for t in (d.download_task, d.current_task):
            if t and not t.done():
                t.cancel()
        await safe_edit(ctx.client, d.chat_id, d.menu_msg_id, "⏳ جارٍ الإلغاء…")
    return None


# --------------------------------------------------------------------- cover
async def h_cover(ctx: Ctx, event, st: UserState, rest: str):
    uid, chat = st.uid, event.chat_id
    if rest in ("open", "home"):
        from .user import send_cover_screen
        if rest == "home":
            await safe_edit(ctx.client, chat, event.message_id, T.WELCOME, K.start_menu())
        else:
            await send_cover_screen(ctx, chat, uid)
    elif rest == "set":
        st.awaiting = "cover"
        await ctx.client.send_message(chat, T.COVER_PROMPT, parse_mode="html")
    elif rest == "del":
        ctx.db.delete_asset(uid, "cover")
        if st.draft:
            st.draft.use_cover = False
        await safe_delete(ctx.client, chat, event.message_id)
        await ctx.client.send_message(
            chat, "🗑 حُذف الغلاف. ستُرسَل الملفات بالشكل الافتراضي.",
            buttons=K.cover_menu(False), parse_mode="html",
        )
        if st.draft:
            await ui.show_main(ctx, st.draft)
    return None


# ----------------------------------------------------------- image purpose
async def h_image(ctx: Ctx, event, st: UserState, rest: str):
    from .user import apply_image
    data = st.pending_image
    await safe_delete(ctx.client, event.chat_id, event.message_id)
    if rest == "drop" or not data:
        st.pending_image = None
        return None if rest == "drop" else "انتهت صلاحية الصورة، أعد إرسالها."
    await apply_image(ctx, st, rest, data, event.chat_id, None)
    return None


from .admin import h_admin  # noqa: E402  (after helpers to avoid cycles)

AREAS = {
    "m": h_main, "c": h_compress, "f": h_first_page, "w": h_wm, "p": h_preview,
    "k": h_caption, "x": h_execute, "v": h_cover, "i": h_image, "a": h_admin,
}
