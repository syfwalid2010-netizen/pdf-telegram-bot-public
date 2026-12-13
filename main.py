"""Entry point:  python main.py"""
from __future__ import annotations

import asyncio
import logging
import os
import shutil
import sys

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:  # python-dotenv is optional (Railway injects variables itself)
    pass

from bot.config import ConfigError, load_config


async def amain() -> None:
    from telethon import TelegramClient, errors

    from bot.app import janitor, register
    from bot.db import Database
    from bot.runner import JobRunner
    from bot.state import StateStore
    from bot.tg import Ctx

    cfg = load_config()
    logging.basicConfig(level=cfg.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s", stream=sys.stdout)
    log = logging.getLogger("main")
    logging.getLogger("telethon").setLevel(logging.WARNING)

    from core import text_render
    try:
        log.info("Arabic shaping: raqm=%s font=%s", text_render.RAQM, text_render.find_font_path())
        if not text_render.RAQM:
            log.warning("libraqm غير متاح؛ سيُستخدم arabic-reshaper + python-bidi كبديل")
    except RuntimeError as e:
        log.error("%s", e)

    os.makedirs(cfg.data_dir, exist_ok=True)
    shutil.rmtree(cfg.work_dir, ignore_errors=True)  # leftovers of a previous run
    os.makedirs(cfg.work_dir, exist_ok=True)

    db = Database(os.path.join(cfg.data_dir, "bot.db"))
    client = TelegramClient(
        os.path.join(cfg.data_dir, "bot_session"), cfg.api_id, cfg.api_hash,
        connection_retries=5, retry_delay=2, auto_reconnect=True, flood_sleep_threshold=60,
    )
    client.parse_mode = "html"
    while True:  # Telegram rate-limits repeated logins; wait instead of crashing and re-trying in a loop
        try:
            await client.start(bot_token=cfg.bot_token)
            break
        except errors.FloodWaitError as e:
            wait = int(getattr(e, "seconds", 60)) + 5
            log.warning("Telegram asked to wait %ss before login; waiting (no restart needed)", wait)
            await asyncio.sleep(wait)
    me = await client.get_me()
    log.info("logged in as @%s (id=%s); max file %sMB; workers=%s", me.username, me.id, cfg.max_file_mb, cfg.max_workers)

    runner = JobRunner(cfg.max_workers, cfg.job_timeout_s)
    await runner.warm_up()
    ctx = Ctx(client=client, db=db, runner=runner, cfg=cfg,
              store=StateStore(cfg.work_dir, cfg.session_ttl_min),
              download_sem=asyncio.Semaphore(cfg.max_downloads))
    register(ctx)
    asyncio.create_task(janitor(ctx))
    log.info("bot is running")
    try:
        await client.run_until_disconnected()
    finally:
        runner.shutdown()
        db.close()


if __name__ == "__main__":
    try:
        asyncio.run(amain())
    except ConfigError as e:
        print(f"خطأ في الإعدادات: {e}", file=sys.stderr)
        sys.exit(2)
    except KeyboardInterrupt:
        pass
