"""Centralized asyncio min-heap scheduler for clock timeouts, rematch expiry, and room TTL reaping."""

from __future__ import annotations

import asyncio
import heapq
import logging
from typing import Any, Callable, Coroutine, List, Optional, Tuple

logger = logging.getLogger("xiangqi.scheduler")


class RoomScheduler:
    """Single-loop heapq timer + periodic TTL reaper (replaces per-offer threading.Timer)."""

    def __init__(
        self,
        on_clock_timeout: Callable[[str], Coroutine[Any, Any, None]],
        on_rematch_expire: Callable[[str], Coroutine[Any, Any, None]],
        on_reap_rooms: Callable[[], Coroutine[Any, Any, int]],
        on_countdown_complete: Optional[Callable[[str], Coroutine[Any, Any, None]]] = None,
        reaper_interval_sec: float = 60.0,
    ) -> None:
        self._on_clock_timeout = on_clock_timeout
        self._on_rematch_expire = on_rematch_expire
        self._on_reap_rooms = on_reap_rooms
        self._on_countdown_complete = on_countdown_complete
        self._reaper_interval_sec = reaper_interval_sec

        self._heap: List[Tuple[float, int, str, str]] = []
        self._seq = 0
        self._wakeup: Optional[asyncio.Event] = None
        self._timer_task: Optional[asyncio.Task[None]] = None
        self._reaper_task: Optional[asyncio.Task[None]] = None
        self._running = False

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._wakeup = asyncio.Event()
        self._timer_task = asyncio.create_task(self._timer_loop(), name="room-scheduler")
        self._reaper_task = asyncio.create_task(self._reaper_loop(), name="room-reaper")

    async def stop(self) -> None:
        self._running = False
        if self._wakeup is not None:
            self._wakeup.set()
        for task in (self._timer_task, self._reaper_task):
            if task is not None and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        self._timer_task = None
        self._reaper_task = None
        self._heap.clear()

    def schedule_clock_timeout(self, room_id: str, delay_sec: float) -> None:
        self._push(delay_sec, "clock_timeout", room_id)

    def schedule_rematch_expire(self, room_id: str, delay_sec: float) -> None:
        self._push(delay_sec, "rematch_expire", room_id)

    def schedule_countdown_complete(self, room_id: str, delay_sec: float) -> None:
        self._push(delay_sec, "countdown_complete", room_id)

    def _push(self, delay_sec: float, kind: str, room_id: str) -> None:
        if not self._running:
            return
        loop = asyncio.get_running_loop()
        fire_at = loop.time() + max(0.0, delay_sec)
        self._seq += 1
        heapq.heappush(self._heap, (fire_at, self._seq, kind, room_id))
        if self._wakeup is not None:
            self._wakeup.set()

    async def _timer_loop(self) -> None:
        assert self._wakeup is not None
        loop = asyncio.get_running_loop()
        while self._running:
            self._wakeup.clear()
            if not self._heap:
                await self._wakeup.wait()
                continue

            now = loop.time()
            fire_at, _, kind, room_id = self._heap[0]
            wait_sec = fire_at - now
            if wait_sec > 0:
                try:
                    await asyncio.wait_for(self._wakeup.wait(), timeout=wait_sec)
                except asyncio.TimeoutError:
                    pass
                continue

            heapq.heappop(self._heap)
            try:
                if kind == "clock_timeout":
                    await self._on_clock_timeout(room_id)
                elif kind == "rematch_expire":
                    await self._on_rematch_expire(room_id)
                elif kind == "countdown_complete" and self._on_countdown_complete is not None:
                    await self._on_countdown_complete(room_id)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Error executing scheduled task %s for room %s", kind, room_id)

    async def _reaper_loop(self) -> None:
        while self._running:
            try:
                await asyncio.sleep(self._reaper_interval_sec)
                if not self._running:
                    break
                removed = await self._on_reap_rooms()
                if removed:
                    logger.info("Reaped %d expired rooms", removed)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Error in room TTL reaper")
