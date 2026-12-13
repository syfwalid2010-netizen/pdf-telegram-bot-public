"""Runs CPU-heavy PDF jobs in worker *processes*.

Why processes: a corrupt/hostile PDF that crashes the native library, eats
memory or hangs only kills its own worker. The bot stays alive, the pool is
rebuilt, the other users are unaffected.
"""
from __future__ import annotations

import asyncio
import logging
import multiprocessing
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool

from core.processor import process_pdf, warmup

log = logging.getLogger("runner")


class JobRunner:
    def __init__(self, max_workers: int = 2, timeout: int = 900):
        self.max_workers = max_workers
        self.timeout = timeout
        self._sem = asyncio.Semaphore(max_workers)
        self._pool: ProcessPoolExecutor | None = None

    # -- pool lifecycle -------------------------------------------------
    def _new_pool(self) -> ProcessPoolExecutor:
        return ProcessPoolExecutor(
            max_workers=self.max_workers, mp_context=multiprocessing.get_context("spawn")
        )

    def _get_pool(self) -> ProcessPoolExecutor:
        if self._pool is None:
            self._pool = self._new_pool()
        return self._pool

    def _kill_pool(self) -> None:
        pool, self._pool = self._pool, None
        if pool is None:
            return
        try:
            for proc in list(getattr(pool, "_processes", {}).values()):
                proc.kill()
        except Exception:  # noqa: BLE001
            log.exception("failed to kill workers")
        pool.shutdown(wait=False, cancel_futures=True)

    async def warm_up(self) -> None:
        """Start the workers (imports pikepdf/Pillow once) so the first user is fast."""
        loop = asyncio.get_running_loop()
        pool = self._get_pool()
        await asyncio.gather(*(loop.run_in_executor(pool, warmup) for _ in range(self.max_workers)))

    def shutdown(self) -> None:
        self._kill_pool()

    # -- jobs -----------------------------------------------------------
    @property
    def busy(self) -> bool:
        return self._sem.locked()

    async def run(self, params: dict) -> dict:
        async with self._sem:
            loop = asyncio.get_running_loop()
            try:
                return await asyncio.wait_for(
                    loop.run_in_executor(self._get_pool(), process_pdf, params), timeout=self.timeout
                )
            except BrokenProcessPool:
                log.error("worker process died while processing a job; rebuilding pool")
                self._kill_pool()
                return {"ok": False, "error_code": "crash",
                        "message": "تعذّرت معالجة هذا الملف (الملف معقّد أو يتجاوز موارد الخادم). جرّب ملفًا آخر أو ضغطًا أخف."}
            except asyncio.TimeoutError:
                log.error("job timed out after %ss; rebuilding pool", self.timeout)
                self._kill_pool()
                return {"ok": False, "error_code": "timeout",
                        "message": "استغرقت المعالجة وقتًا أطول من المسموح فتم إيقافها."}
