"""In-memory per-user state. Nothing here is shared between users."""
from __future__ import annotations

import asyncio
import os
import shutil
import time
from dataclasses import dataclass, field
from typing import Any

from core.watermark import WMSettings


@dataclass
class Draft:
    """One PDF the user sent and is configuring / processing."""
    user_id: int
    chat_id: int
    file_name: str
    file_size: int
    message: Any                      # Telethon message holding the document
    work_dir: str
    input_path: str
    pages: int = 0
    # download
    download_task: asyncio.Task | None = None
    download_done: bool = False
    download_error: str | None = None
    progress: tuple[int, int] = (0, 0)
    # ui
    menu_msg_id: int | None = None
    screen: str = "main"
    last_edit: float = 0.0
    # options (every one optional and independent)
    use_cover: bool = True
    first_page_on: bool = False
    compress: int = 0                 # 0 none, 1 light, 2 medium, 3 high
    wm_on: bool = False
    wm: WMSettings = field(default_factory=WMSettings)
    wm_image: bytes | None = None     # normalised PNG
    new_name: str | None = None       # already sanitised, with .pdf
    caption: tuple[str, list[dict]] | None = None
    caption_pending: tuple[str, list[dict]] | None = None
    # runtime
    preview_real: bool = False         # last watermark preview was drawn over the real first page
    processing: bool = False
    abort: bool = False
    current_task: asyncio.Task | None = None
    created: float = field(default_factory=time.time)
    touched: float = field(default_factory=time.time)

    def touch(self) -> None:
        self.touched = time.time()

    def cleanup(self) -> None:
        for t in (self.download_task, self.current_task):
            if t and not t.done():
                t.cancel()
        shutil.rmtree(self.work_dir, ignore_errors=True)


@dataclass
class UserState:
    uid: int
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    draft: Draft | None = None
    awaiting: str | None = None        # cover | fp | wm_image | wm_text | rename | caption | ban_id
    fp_image: bytes | None = None      # temporary first-page image (kept until deleted/changed)
    pending_image: bytes | None = None # an image sent with no pending purpose
    preview_msg_id: int | None = None
    caption_preview_id: int | None = None
    touched: float = field(default_factory=time.time)


class StateStore:
    def __init__(self, work_dir: str, ttl_minutes: int):
        self._users: dict[int, UserState] = {}
        self.work_dir = work_dir
        self.ttl = ttl_minutes * 60

    def get(self, uid: int) -> UserState:
        st = self._users.get(uid)
        if st is None:
            st = self._users[uid] = UserState(uid)
        st.touched = time.time()
        return st

    def drafts(self) -> list[Draft]:
        return [s.draft for s in self._users.values() if s.draft]

    def sweep(self) -> list[Draft]:
        """Remove idle drafts and stale work dirs. Returns the drafts dropped."""
        now = time.time()
        dropped = []
        for st in self._users.values():
            d = st.draft
            if d and not d.processing and now - d.touched > self.ttl:
                d.cleanup()
                st.draft, st.awaiting = None, None
                dropped.append(d)
        active = {d.work_dir for d in self.drafts()}
        if os.path.isdir(self.work_dir):
            for name in os.listdir(self.work_dir):
                path = os.path.join(self.work_dir, name)
                if path not in active and now - os.path.getmtime(path) > 2 * 3600:
                    shutil.rmtree(path, ignore_errors=True)
        # forget users with nothing in memory for a day
        for uid in [u for u, s in self._users.items() if not s.draft and now - s.touched > 86400]:
            del self._users[uid]
        return dropped
