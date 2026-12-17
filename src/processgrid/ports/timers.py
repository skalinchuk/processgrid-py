"""The port of time: what time it is, and when a timer is due."""

from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Protocol

type Fire = Callable[[], Awaitable[None]]
"""What is called, once, when a timer is due."""


class Timers(Protocol):
    """The clock of an engine and its running timers, each known by its run and its identifier."""

    def now(self) -> datetime:
        """Return the time, with a time zone."""
        ...

    async def start(self, run: str, timer: str, due: datetime, fire: Fire) -> None:
        """Call ``fire`` once ``now`` is at or after ``due``, at once when it already is.

        The call does not wait for ``fire``. A timer that is running already is replaced.
        """
        ...

    async def cancel(self, run: str, timer: str) -> None:
        """Forget a timer, so that it is not fired; one that is not running is ignored."""
        ...
