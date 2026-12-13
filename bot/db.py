"""SQLite persistence (stdlib only). Keep the file on a Railway Volume.

Stored per user: Telegram id, username, name, first/last seen, files count,
ban flag, the permanent cover thumbnail, the saved watermark image and the
last watermark style. User PDF files are never stored here.
"""
from __future__ import annotations

import csv
import io
import json
import sqlite3
import threading
import time

_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    username TEXT,
    first_name TEXT,
    last_name TEXT,
    first_seen INTEGER NOT NULL,
    last_seen INTEGER NOT NULL,
    files_count INTEGER NOT NULL DEFAULT 0,
    banned INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS assets (
    user_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    data BLOB NOT NULL,
    updated INTEGER NOT NULL,
    PRIMARY KEY (user_id, kind)
);
CREATE TABLE IF NOT EXISTS settings (
    user_id INTEGER PRIMARY KEY,
    wm_json TEXT NOT NULL
);
"""


class Database:
    def __init__(self, path: str):
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.executescript(_SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _q(self, sql: str, args: tuple = ()):
        with self._lock:
            return self._conn.execute(sql, args)

    # ------------------------------------------------------------- users
    def upsert_user(self, uid: int, username: str | None, first: str | None, last: str | None) -> bool:
        """Insert/update. Returns True when the user is new."""
        now = int(time.time())
        row = self._q("SELECT id FROM users WHERE id=?", (uid,)).fetchone()
        if row is None:
            self._q(
                "INSERT INTO users(id,username,first_name,last_name,first_seen,last_seen) VALUES(?,?,?,?,?,?)",
                (uid, username, first, last, now, now),
            )
            return True
        self._q(
            "UPDATE users SET username=?, first_name=?, last_name=?, last_seen=? WHERE id=?",
            (username, first, last, now, uid),
        )
        return False

    def get_user(self, uid: int):
        return self._q("SELECT * FROM users WHERE id=?", (uid,)).fetchone()

    def is_banned(self, uid: int) -> bool:
        row = self._q("SELECT banned FROM users WHERE id=?", (uid,)).fetchone()
        return bool(row and row["banned"])

    def set_banned(self, uid: int, banned: bool) -> bool:
        cur = self._q("UPDATE users SET banned=? WHERE id=?", (1 if banned else 0, uid))
        return cur.rowcount > 0

    def incr_files(self, uid: int) -> None:
        self._q("UPDATE users SET files_count=files_count+1 WHERE id=?", (uid,))

    def count_users(self) -> int:
        return self._q("SELECT COUNT(*) c FROM users").fetchone()["c"]

    def list_users(self, offset: int = 0, limit: int = 8):
        return self._q(
            "SELECT * FROM users ORDER BY last_seen DESC LIMIT ? OFFSET ?", (limit, offset)
        ).fetchall()

    def stats(self) -> dict:
        now = int(time.time())
        r = self._q(
            "SELECT COUNT(*) total, COALESCE(SUM(files_count),0) files, COALESCE(SUM(banned),0) banned,"
            " COALESCE(SUM(CASE WHEN last_seen>=? THEN 1 ELSE 0 END),0) active_24h FROM users",
            (now - 86400,),
        ).fetchone()
        return dict(r)

    def export_users_csv(self) -> str:
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(["id", "username", "first_name", "last_name", "first_seen", "last_seen", "files_count", "banned"])
        for r in self._q("SELECT * FROM users ORDER BY first_seen").fetchall():
            w.writerow([r["id"], r["username"] or "", r["first_name"] or "", r["last_name"] or "",
                        time.strftime("%Y-%m-%d %H:%M", time.gmtime(r["first_seen"])),
                        time.strftime("%Y-%m-%d %H:%M", time.gmtime(r["last_seen"])),
                        r["files_count"], r["banned"]])
        return out.getvalue()

    # ------------------------------------------------------------ assets
    def set_asset(self, uid: int, kind: str, data: bytes) -> None:
        self._q(
            "INSERT INTO assets(user_id,kind,data,updated) VALUES(?,?,?,?) "
            "ON CONFLICT(user_id,kind) DO UPDATE SET data=excluded.data, updated=excluded.updated",
            (uid, kind, data, int(time.time())),
        )

    def get_asset(self, uid: int, kind: str) -> bytes | None:
        row = self._q("SELECT data FROM assets WHERE user_id=? AND kind=?", (uid, kind)).fetchone()
        return bytes(row["data"]) if row else None

    def delete_asset(self, uid: int, kind: str) -> bool:
        return self._q("DELETE FROM assets WHERE user_id=? AND kind=?", (uid, kind)).rowcount > 0

    # ---------------------------------------------------------- settings
    def get_wm_settings(self, uid: int) -> dict | None:
        row = self._q("SELECT wm_json FROM settings WHERE user_id=?", (uid,)).fetchone()
        return json.loads(row["wm_json"]) if row else None

    def set_wm_settings(self, uid: int, data: dict) -> None:
        self._q(
            "INSERT INTO settings(user_id,wm_json) VALUES(?,?) "
            "ON CONFLICT(user_id) DO UPDATE SET wm_json=excluded.wm_json",
            (uid, json.dumps(data, ensure_ascii=False)),
        )
