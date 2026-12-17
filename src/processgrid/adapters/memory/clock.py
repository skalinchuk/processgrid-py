"""The clocks that drive the timers of the memory adapters."""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Protocol

_LONGEST = timedelta(days=1)
"""The longest sleep in one piece: an event loop refuses very long ones, and a system clock may be
set while the loop sleeps."""


class Clock(Protocol):
    """Says what time it is, and waits until a time."""

    def now(self) -> datetime:
        """Return the time, with a time zone."""
        ...

    async def sleep_until(self, due: datetime) -> None:
        """Return once ``now`` is at or after ``due``."""
        ...


class SystemClock:
    """The clock of the system, in UTC."""

    def now(self) -> datetime:
        """Return the time of the system."""
        return datetime.now(UTC)

    async def sleep_until(self, due: datetime) -> None:
        """Sleep until the system's clock is at or after ``due``."""
        while (left := due - self.now()) > timedelta(0):
            await asyncio.sleep(min(left, _LONGEST).total_seconds())


class ManualClock:
    """A clock that stands still until it is told to go on, for tests of runs that wait."""

    def __init__(self, start: datetime = datetime(2026, 1, 1, tzinfo=UTC)) -> None:
        """Stand at ``start``, a time with a time zone."""
        self._now = start
        self._sleepers: list[tuple[datetime, asyncio.Future[None]]] = []

    def now(self) -> datetime:
        """Return the time the clock stands at."""
        return self._now

    def advance(self, by: timedelta) -> None:
        """Go ``by`` further, and wake what slept until a time that has come, the earliest first."""
        self._now += by
        due = [sleeper for sleeper in self._sleepers if sleeper[0] <= self._now]
        self._sleepers = [sleeper for sleeper in self._sleepers if sleeper[0] > self._now]
        for _, woken in sorted(due, key=lambda sleeper: sleeper[0]):
            if not woken.done():
                woken.set_result(None)

    async def sleep_until(self, due: datetime) -> None:
        """Wait until ``advance`` has brought the clock to ``due``."""
        if due > self._now:
            woken = asyncio.get_running_loop().create_future()
            self._sleepers.append((due, woken))
            await woken
