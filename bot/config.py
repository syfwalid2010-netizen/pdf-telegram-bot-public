"""Configuration, read only from environment variables (never from code)."""
from __future__ import annotations

import os
from dataclasses import dataclass


class ConfigError(RuntimeError):
    pass


@dataclass(frozen=True)
class Config:
    api_id: int
    api_hash: str
    bot_token: str
    owner_id: int
    data_dir: str = "./data"          # SQLite + Telethon session (put a Railway Volume here)
    work_dir: str = "/tmp/pdfbot"     # temporary job files (ephemeral, deleted after each job)
    max_file_mb: int = 300
    max_workers: int = 2              # parallel PDF jobs
    max_downloads: int = 3            # parallel Telegram downloads
    job_timeout_s: int = 900
    session_ttl_min: int = 45
    log_level: str = "INFO"
    notify_new_users: bool = False

    @property
    def max_file_bytes(self) -> int:
        return self.max_file_mb * 1024 * 1024


def _int(env: dict, key: str, default: int | None = None) -> int:
    raw = env.get(key)
    if raw is None or raw == "":
        if default is None:
            raise ConfigError(f"المتغير {key} مطلوب ولم يتم ضبطه.")
        return default
    try:
        return int(raw)
    except ValueError:
        raise ConfigError(f"المتغير {key} يجب أن يكون رقمًا صحيحًا (القيمة الحالية: {raw!r}).") from None


def load_config(env: dict | None = None) -> Config:
    env = dict(os.environ if env is None else env)
    missing = [k for k in ("API_ID", "API_HASH", "BOT_TOKEN", "OWNER_ID") if not env.get(k)]
    if missing:
        raise ConfigError("متغيرات البيئة التالية ناقصة: " + ", ".join(missing))
    max_mb = _int(env, "MAX_FILE_MB", 300)
    if not (1 <= max_mb <= 2000):
        raise ConfigError("MAX_FILE_MB يجب أن يكون بين 1 و 2000.")
    return Config(
        api_id=_int(env, "API_ID"),
        api_hash=env["API_HASH"].strip(),
        bot_token=env["BOT_TOKEN"].strip(),
        owner_id=_int(env, "OWNER_ID"),
        data_dir=env.get("DATA_DIR", "./data"),
        work_dir=env.get("WORK_DIR", "/tmp/pdfbot"),
        max_file_mb=max_mb,
        max_workers=max(1, _int(env, "MAX_WORKERS", 2)),
        max_downloads=max(1, _int(env, "MAX_DOWNLOADS", 3)),
        job_timeout_s=_int(env, "JOB_TIMEOUT_S", 900),
        session_ttl_min=_int(env, "SESSION_TTL_MIN", 45),
        log_level=env.get("LOG_LEVEL", "INFO").upper(),
        notify_new_users=env.get("NOTIFY_NEW_USERS", "false").lower() in ("1", "true", "yes"),
    )
