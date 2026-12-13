"""download (background, starts when the PDF arrives) -> process -> upload -> cleanup."""
from __future__ import annotations

import asyncio
import io
import logging
import os
import shutil
import time

from core import pdf_ops

from . import keyboards as K
from . import texts as T
from .state import Draft
from .tg import Ctx, named_bytes, safe_delete, safe_edit, to_telethon_entities

log = logging.getLogger("pipeline")

PROGRESS_EVERY = 3.0  # seconds between status edits (Telegram flood limits)


# ---------------------------------------------------------------- download
async def start_download(ctx: Ctx, d: Draft, refresh) -> None:
    """Runs as a task. `refresh` is an async callable that redraws the main menu."""
    last = 0.0

    def on_progress(cur: int, total: int) -> None:
        nonlocal last
        d.progress = (cur, total)
        now = time.time()
        if d.screen == "main" and not d.processing and now - last >= PROGRESS_EVERY:
            last = now
            asyncio.ensure_future(refresh())

    try:
        async with ctx.download_sem:
            await ctx.client.download_media(d.message, file=d.input_path, progress_callback=on_progress)
        pages = await asyncio.to_thread(pdf_ops.validate_pdf, d.input_path)
        d.pages, d.download_done = pages, True
    except pdf_ops.PdfError as e:
        d.download_error = e.message
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001
        log.exception("download failed for user %s", d.user_id)
        d.download_error = "تعذّر تنزيل الملف من تيليجرام. أعد إرساله."
    if d.screen == "main" and not d.processing:
        await refresh()


# ----------------------------------------------------------------- execute
def _final_name(d: Draft) -> str:
    if d.new_name:
        return d.new_name
    try:
        return pdf_ops.sanitize_filename(d.file_name)
    except pdf_ops.FilenameError:
        return "document.pdf"


async def execute(ctx: Ctx, d: Draft, show_main) -> None:
    """Whole job after the user pressed 'execute'. Never raises."""
    uid, chat = d.user_id, d.chat_id
    st = ctx.store.get(uid)
    final_name = _final_name(d)
    sent_ok = False
    keep = False  # keep the draft alive so the user can retry after a non-fatal error

    async def status(text: str, buttons=None) -> None:
        await safe_edit(ctx.client, chat, d.menu_msg_id, text, buttons)

    try:
        # 1) wait for the background download
        if d.download_task and not d.download_task.done():
            await status("⏳ بانتظار اكتمال تنزيل الملف…", K.status_menu())
            await asyncio.wait({d.download_task})
        if d.abort:
            raise asyncio.CancelledError
        if d.download_error:
            await status(f"❌ {d.download_error}")
            st.draft = None
            d.cleanup()
            return

        # 2) build job params (images go to disk for the worker process)
        params = {
            "input": d.input_path,
            "output": os.path.join(d.work_dir, "processed.pdf"),
            "compress_level": d.compress,
            "workers": None,
        }
        if d.first_page_on and st.fp_image:
            fp = os.path.join(d.work_dir, "first_page.jpg")
            with open(fp, "wb") as fh:
                fh.write(st.fp_image)
            params["first_page_image"] = fp
        if d.wm_on:
            wm = d.wm
            if wm.kind == "image":
                wm_path = os.path.join(d.work_dir, "wm.png")
                with open(wm_path, "wb") as fh:
                    fh.write(d.wm_image or b"")
                wm.image_path = wm_path
            params["watermark"] = wm.to_dict()

        # 3) process in a worker process
        await status("⚙️ جارٍ معالجة الملف…")
        res = await ctx.runner.run(params)
        if d.abort:
            raise asyncio.CancelledError
        if not res["ok"]:
            if res.get("detail"):
                log.error("job failed for user %s: %s", uid, res["detail"])
            fatal = res.get("error_code") in ("not_pdf", "corrupt", "encrypted", "empty")
            if fatal:
                await status(f"❌ {res['message']}")
                st.draft = None
                d.cleanup()
            else:
                keep = True
                d.processing = False
                d.screen = "main"
                await status(f"❌ {res['message']}\n\nيمكنك تعديل الاختيارات والمحاولة من جديد.")
                await asyncio.sleep(2)
                await show_main()
            return

        # 4) the file Telegram will receive carries the final name
        out_dir = os.path.join(d.work_dir, "send")
        os.makedirs(out_dir, exist_ok=True)
        send_path = os.path.join(out_dir, final_name)
        shutil.move(res["output"], send_path)

        # 5) upload
        cover = ctx.db.get_asset(uid, "cover") if d.use_cover else None
        thumb = named_bytes(cover, "cover.jpg") if cover else None
        entities = to_telethon_entities(d.caption[1]) if d.caption else None
        last = 0.0

        def on_up(cur: int, total: int) -> None:
            nonlocal last
            now = time.time()
            if now - last >= PROGRESS_EVERY:
                last = now
                asyncio.ensure_future(status("📤 جارٍ الرفع… " + T.bar(cur, total), K.status_menu()))

        await status("📤 جارٍ الرفع…", K.status_menu())
        d.current_task = asyncio.ensure_future(ctx.client.send_file(
            chat, send_path,
            caption=d.caption[0] if d.caption else None,
            formatting_entities=entities,
            thumb=thumb,
            force_document=True,
            progress_callback=on_up,
            part_size_kb=512,
        ))
        await d.current_task
        sent_ok = True
        ctx.db.incr_files(uid)
        await status(T.result_text(res, d, final_name, used_cover=bool(cover)))
    except asyncio.CancelledError:
        await status("❌ تم إلغاء العملية.")
    except Exception:  # noqa: BLE001
        log.exception("pipeline failed for user %s", uid)
        await status("❌ حدث خطأ أثناء الإرسال. أعد المحاولة، وإن تكرر الأمر أخبر المسؤول.")
    finally:
        d.processing = False
        if not keep:
            if st.draft is d:
                st.draft = None
            d.cleanup()
        if sent_ok:
            log.info("job done user=%s name=%s", uid, final_name)
