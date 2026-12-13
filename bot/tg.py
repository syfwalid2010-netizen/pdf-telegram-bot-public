"""Thin helpers around Telethon so handlers stay readable and never crash on
harmless Telegram errors (message not modified, flood waits, deleted messages)."""
from __future__ import annotations

import io
import logging
from dataclasses import dataclass
from typing import Any

from telethon import errors, types

from .config import Config
from .db import Database
from .runner import JobRunner
from .state import StateStore

log = logging.getLogger("tg")


@dataclass
class Ctx:
    client: Any
    db: Database
    runner: JobRunner
    cfg: Config
    store: StateStore
    download_sem: Any = None  # asyncio.Semaphore limiting parallel downloads


# ---------------------------------------------------------------- entities
_TO_TL = {
    "bold": types.MessageEntityBold,
    "italic": types.MessageEntityItalic,
    "underline": types.MessageEntityUnderline,
    "strike": types.MessageEntityStrike,
    "code": types.MessageEntityCode,
    "spoiler": types.MessageEntitySpoiler,
}


def to_telethon_entities(entities: list[dict]) -> list | None:
    out = []
    for e in entities or []:
        off, ln, kind = e["offset"], e["length"], e["type"]
        if kind in _TO_TL:
            out.append(_TO_TL[kind](off, ln))
        elif kind == "pre":
            out.append(types.MessageEntityPre(off, ln, e.get("language", "")))
        elif kind == "url":
            out.append(types.MessageEntityTextUrl(off, ln, e["url"]))
        elif kind == "blockquote":
            out.append(types.MessageEntityBlockquote(off, ln))
    return out or None


def from_telethon_entities(entities) -> list[dict]:
    out = []
    for e in entities or []:
        name = type(e).__name__
        base = {"offset": e.offset, "length": e.length}
        if name == "MessageEntityBold":
            out.append({"type": "bold", **base})
        elif name == "MessageEntityItalic":
            out.append({"type": "italic", **base})
        elif name == "MessageEntityUnderline":
            out.append({"type": "underline", **base})
        elif name == "MessageEntityStrike":
            out.append({"type": "strike", **base})
        elif name == "MessageEntityCode":
            out.append({"type": "code", **base})
        elif name == "MessageEntityPre":
            out.append({"type": "pre", "language": getattr(e, "language", "") or "", **base})
        elif name == "MessageEntityTextUrl":
            out.append({"type": "url", "url": e.url, **base})
        elif name == "MessageEntityBlockquote":
            out.append({"type": "blockquote", **base})
        elif name == "MessageEntitySpoiler":
            out.append({"type": "spoiler", **base})
    return out


# ------------------------------------------------------------------- safe IO
async def safe_edit(client, chat_id: int, msg_id: int | None, text: str, buttons=None) -> bool:
    if msg_id is None:
        return False
    try:
        await client.edit_message(chat_id, msg_id, text, buttons=buttons, parse_mode="html")
        return True
    except errors.MessageNotModifiedError:
        return True
    except errors.FloodWaitError as e:
        log.warning("flood wait %ss while editing", getattr(e, "seconds", "?"))
    except (errors.MessageIdInvalidError, errors.MessageEditTimeExpiredError):
        pass
    except Exception:  # noqa: BLE001
        log.exception("edit failed")
    return False


async def safe_delete(client, chat_id: int, *ids: int | None) -> None:
    ids = [i for i in ids if i]
    if not ids:
        return
    try:
        await client.delete_messages(chat_id, ids)
    except Exception:  # noqa: BLE001 - deleting is best-effort
        pass


def named_bytes(data: bytes, name: str) -> io.BytesIO:
    bio = io.BytesIO(data)
    bio.name = name
    return bio
