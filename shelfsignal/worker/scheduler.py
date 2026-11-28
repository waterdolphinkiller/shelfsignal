"""Built-in lightweight AsyncIO Scheduler (runs due monitors automatically inside `shelfsignal serve`)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from shelfsignal.schema.models import utc_now_iso
from shelfsignal.storage.database import ShelfSignalDB
from shelfsignal.worker.async_runner import AsyncShelfSignalWorker


def _parse_iso(ts: Optional[str]) -> Optional[datetime]:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except Exception:
        return None


class ShelfSignalScheduler:
    """Zero-dependency in-process async scheduler for single-node SMEs and agencies."""

    def __init__(
        self,
        db: ShelfSignalDB,
        worker: AsyncShelfSignalWorker,
        poll_interval_sec: float = 60.0,
        max_concurrency: int = 8,
    ) -> None:
        self.db = db
        self.worker = worker
        self.poll_interval_sec = poll_interval_sec
        self.max_concurrency = max_concurrency
        self._task: Optional[asyncio.Task] = None
        self._running: bool = False
        self.last_tick_at: Optional[str] = None
        self.total_ticks: int = 0
        self.total_monitors_run: int = 0

    def find_due_monitors(self, now: Optional[datetime] = None) -> List[Dict[str, Any]]:
        """Return active monitors across all workspaces whose frequency window has elapsed."""
        ref = now or datetime.now(timezone.utc)
        due: List[Dict[str, Any]] = []
        for ws in self.db.list_workspaces():
            for mon in self.db.list_monitors(ws["id"]):
                if mon["status"] != "active":
                    continue
                last = _parse_iso(mon.get("last_checked_at"))
                freq = max(1, int(mon.get("frequency_minutes", 1440)))
                if last is None or (ref - last) >= timedelta(minutes=freq):
                    due.append(mon)
        return due

    async def tick(self, now: Optional[datetime] = None) -> Dict[str, Any]:
        """Run one scheduler tick, executing all due monitors concurrently."""
        due = self.find_due_monitors(now=now)
        self.total_ticks += 1
        self.last_tick_at = utc_now_iso()
        if not due:
            return {"due_count": 0, "ran_count": 0, "tick_at": self.last_tick_at}

        sem = asyncio.Semaphore(self.max_concurrency)

        async def _run_one(mid: str):
            async with sem:
                return await self.worker.run_monitor(mid)

        async with self.worker.fetcher:
            outcomes = await asyncio.gather(*(_run_one(m["id"]) for m in due), return_exceptions=True)

        ran = sum(1 for o in outcomes if not isinstance(o, Exception))
        self.total_monitors_run += ran
        return {"due_count": len(due), "ran_count": ran, "tick_at": self.last_tick_at}

    async def _loop(self) -> None:
        while self._running:
            try:
                await self.tick()
            except Exception:
                pass
            await asyncio.sleep(self.poll_interval_sec)

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        self._running = False
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    def status(self) -> Dict[str, Any]:
        return {
            "running": self._running,
            "poll_interval_sec": self.poll_interval_sec,
            "total_ticks": self.total_ticks,
            "total_monitors_run": self.total_monitors_run,
            "last_tick_at": self.last_tick_at,
            "currently_due": len(self.find_due_monitors()),
        }
