"""Owner panel (/admin): statistics, user list with names and IDs, CSV export, ban."""
from __future__ import annotations

from html import escape

from .. import keyboards as K
from .. import texts as T
from ..state import UserState
from ..tg import Ctx, named_bytes, safe_edit

PER_PAGE = 8


def _home_text(ctx: Ctx) -> str:
    s = ctx.db.stats()
    return (
        "🛠 <b>لوحة المالك</b>\n\n"
        f"👥 المستخدمون: <b>{s['total']}</b>\n"
        f"🟢 نشطون آخر 24 ساعة: <b>{s['active_24h']}</b>\n"
        f"📄 الملفات المعالَجة: <b>{s['files']}</b>\n"
        f"🚫 المحظورون: <b>{s['banned']}</b>"
    )


async def send_admin_home(ctx: Ctx, chat_id: int) -> None:
    await ctx.client.send_message(chat_id, _home_text(ctx), buttons=K.admin_home(), parse_mode="html")


def _user_line(i: int, u) -> str:
    name = escape(" ".join(x for x in (u["first_name"], u["last_name"]) if x) or "—")
    un = f"@{escape(u['username'])}" if u["username"] else "—"
    ban = " 🚫" if u["banned"] else ""
    return (f"{i}. {name} · {un}{ban}\n   🆔 <code>{u['id']}</code> · 📄 {u['files_count']} · "
            f"آخر ظهور {T.fmt_time(u['last_seen'])}")


async def h_admin(ctx: Ctx, event, st: UserState, rest: str):
    if st.uid != ctx.cfg.owner_id:
        return "هذه اللوحة للمالك فقط."
    chat, mid = event.chat_id, event.message_id
    parts = rest.split(":")
    act = parts[0]
    if act == "home":
        st.awaiting = None
        await safe_edit(ctx.client, chat, mid, _home_text(ctx), K.admin_home())
    elif act == "u":
        page = max(0, int(parts[1])) if len(parts) > 1 and parts[1].isdigit() else 0
        total = ctx.db.count_users()
        rows = ctx.db.list_users(page * PER_PAGE, PER_PAGE)
        body = "\n\n".join(_user_line(page * PER_PAGE + i + 1, u) for i, u in enumerate(rows)) or "لا يوجد مستخدمون بعد."
        pages = max(1, -(-total // PER_PAGE))
        await safe_edit(ctx.client, chat, mid, f"👥 <b>المستخدمون</b> (صفحة {page + 1}/{pages})\n\n{body}",
                        K.admin_users(page, total, PER_PAGE))
    elif act == "csv":
        data = ctx.db.export_users_csv().encode("utf-8-sig")  # BOM so Excel shows Arabic names correctly
        await ctx.client.send_file(chat, named_bytes(data, "users.csv"), caption="📤 قائمة المستخدمين", force_document=True)
    elif act == "ban":
        st.awaiting = "ban_id"
        await safe_edit(ctx.client, chat, mid, "🚫 أرسل <b>رقم ID</b> المستخدم لحظره أو فك حظره.", K.admin_users(0, 0, PER_PAGE))
    return None


async def handle_ban_id(ctx: Ctx, event, st: UserState, text: str) -> None:
    if st.uid != ctx.cfg.owner_id:
        st.awaiting = None
        return
    if not text.lstrip("-").isdigit():
        return await event.respond("⚠️ أرسل رقم ID فقط.")
    target = int(text)
    if target == ctx.cfg.owner_id:
        return await event.respond("لا يمكنك حظر نفسك.")
    user = ctx.db.get_user(target)
    st.awaiting = None
    if user is None:
        return await event.respond("⚠️ لا يوجد مستخدم بهذا الرقم (لم يستخدم البوت بعد).")
    now_banned = not bool(user["banned"])
    ctx.db.set_banned(target, now_banned)
    await event.respond(("🚫 تم حظر" if now_banned else "✅ تم فك حظر") + f" <code>{target}</code>", parse_mode="html")
