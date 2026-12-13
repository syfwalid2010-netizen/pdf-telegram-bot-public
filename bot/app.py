"""Wires Telethon events to the handlers. Every handler is wrapped so one
failing update can never stop the bot."""
from __future__ import annotations

import asyncio
import logging

from telethon import events

from .handlers.callbacks import on_callback
from .handlers.user import on_message
from .tg import Ctx

log = logging.getLogger("app")


def register(ctx: Ctx) -> None:
    client = ctx.client

    @client.on(events.NewMessage(incoming=True))
    async def _message(event):  # noqa: ANN001
        try:
            await on_message(ctx, event)
        except Exception:  # noqa: BLE001
            log.exception("message handler failed")
            try:
                await event.respond("⚠️ حدث خطأ غير متوقع. حاول مرة أخرى أو اضغط /start.")
            except Exception:  # noqa: BLE001
                pass

    @client.on(events.CallbackQuery())
    async def _callback(event):  # noqa: ANN001
        try:
            await on_callback(ctx, event)
        except Exception:  # noqa: BLE001
            log.exception("callback handler failed")


async def janitor(ctx: Ctx, every: int = 300) -> None:
    """Periodic cleanup of idle drafts and stale temp directories."""
    while True:
        await asyncio.sleep(every)
        try:
            for d in ctx.store.sweep():
                log.info("expired draft of user %s removed", d.user_id)
        except Exception:  # noqa: BLE001
            log.exception("janitor failed")
