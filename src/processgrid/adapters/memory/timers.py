"""Timers in the memory of the process."""

import asyncio
from datetime import datetime

from processgrid.adapters.memory.clock import Clock, SystemClock
from processgrid.ports import Fire


class MemoryTimers:
    """Timers of the running event loop, driven by a clock: each is a task that sleeps."""

    def __init__(self, clock: Clock | None = None) -> None:
        """Read the time from ``clock``, by default that of the system."""
        self._clock = clock or SystemClock()
        self._running: dict[tuple[str, str], asyncio.Task[None]] = {}
        self._firing: set[asyncio.Task[None]] = set()

    def now(self) -> datetime:
        """Return the time of the clock."""
        return self._clock.now()

    async def start(self, run: str, timer: str, due: datetime, fire: Fire) -> None:
        """Start a task that calls ``fire`` when the clock is at ``due``."""
        await self.cancel(run, timer)
        self._running[run, timer] = asyncio.create_task(self._wait((run, timer), due, fire))

    async def cancel(self, run: str, timer: str) -> None:
        """Stop the task of a timer that has not fired."""
        task = self._running.pop((run, timer), None)
        if task is not None:
            task.cancel()

    async def _wait(self, key: tuple[str, str], due: datetime, fire: Fire) -> None:
        await self._clock.sleep_until(due)
        # From here on the timer is not running any more: what firing it leads to cannot cancel it.
        task = self._running.pop(key)
        self._firing.add(task)
        task.add_done_callback(self._firing.discard)
        await fire()
