"""Screen rendering helpers shared by message and callback handlers."""
from __future__ import annotations

from . import keyboards as K
from . import texts as T
from .state import Draft
from .tg import Ctx, safe_edit


def cover_exists(ctx: Ctx, uid: int) -> bool:
    return ctx.db.get_asset(uid, "cover") is not None


async def show_main(ctx: Ctx, d: Draft) -> None:
    d.screen = "main"
    ce = cover_exists(ctx, d.user_id)
    await safe_edit(ctx.client, d.chat_id, d.menu_msg_id, T.main_menu(d, ce), K.main_menu(d, ce))


async def show(ctx: Ctx, d: Draft, screen: str, text: str, buttons) -> None:
    d.screen = screen
    await safe_edit(ctx.client, d.chat_id, d.menu_msg_id, text, buttons)


async def show_summary(ctx: Ctx, d: Draft) -> None:
    ce = cover_exists(ctx, d.user_id)
    await show(ctx, d, "summary", T.summary(d, ce), K.summary_menu())


async def show_compress(ctx: Ctx, d: Draft) -> None:
    await show(ctx, d, "cmp", T.COMPRESS_SCREEN, K.compress_menu(d.compress))


async def show_first_page(ctx: Ctx, d: Draft, has_image: bool) -> None:
    await show(ctx, d, "fp", T.first_page_screen(d, has_image), K.first_page_menu(d, has_image))


async def show_wm(ctx: Ctx, d: Draft) -> None:
    await show(ctx, d, "wm", T.wm_screen(d), K.wm_menu(d))


def persist_wm_style(ctx: Ctx, d: Draft) -> None:
    data = d.wm.to_dict()
    data["image_path"] = None
    ctx.db.set_wm_settings(d.user_id, data)
