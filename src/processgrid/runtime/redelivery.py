"""Delivering a call again when nothing answers it (``C-APPLY-8``).

What is called may have lost the call, or hang. After a time without an answer the same call is
made once more, with the same idempotency key and attempt, beside the ones before; the first answer
of any of them, a result or a failure, is the answer. The time doubles with each delivery.

Only a call that leaves the engine is delivered again: to an executor, to the code of a skill, to a
model. A run that stands in the place of a skill may wait for days, and the engine knows that it
does.
"""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from itertools import count

from processgrid.ports import Timers

DEFAULT = timedelta(minutes=15)
"""How long the first delivery has before the second."""

LONGEST = timedelta(days=365)
"""The longest time between two deliveries."""


@dataclass(frozen=True, slots=True)
class _Raised:
    """What a delivery raised. An exit of the program must not leave a task of the event loop."""

    problem: BaseException


async def _kept[T](work: Awaitable[T]) -> T | _Raised:
    try:
        return await work
    except asyncio.CancelledError:
        raise
    except BaseException as problem:
        return _Raised(problem)


class Redelivery:
    """Waits for the answers of calls, and makes a call again that has none."""

    def __init__(self, timers: Timers, after: timedelta = DEFAULT) -> None:
        """Make a call again ``after`` a time by the clock of ``timers``."""
        if not timedelta(0) < after <= LONGEST:
            raise ValueError(f"a call is delivered again after more than 0 and at most {LONGEST}")
        self._timers = timers
        self._after = after
        self._numbers = count(1)
        self._left: set[asyncio.Task[object]] = set()
        """What did not heed its cancellation yet."""

    async def answer[T](self, key: str, deliver: Callable[[], Awaitable[T]]) -> T:
        """Return the first answer to the call that each ``deliver()`` makes, or raise it.

        ``key`` names the call. Cancelling this cancels every delivery; the answer of one that does
        not heed that is returned all the same.
        """
        made: list[asyncio.Task[T | _Raised]] = []
        after = self._after
        try:
            while True:
                made.append(asyncio.create_task(_kept(deliver())))
                if await self._answered(key, made, after):
                    break
                after = min(after * 2, LONGEST)
        except asyncio.CancelledError:
            return _value(await self._given_up(made))
        else:
            return _value(next(task for task in made if task.done()))
        finally:
            for task in made:
                if not task.done():
                    self._left.add(task)
                    task.add_done_callback(self._left.discard)
                    task.cancel()

    async def _answered[T](self, key: str, made: list[asyncio.Task[T]], after: timedelta) -> bool:
        """Wait until one of ``made`` is done, at most ``after``; whether one is."""
        due = asyncio.get_running_loop().create_future()

        async def fire() -> None:
            if not due.done():
                due.set_result(None)

        timer = f"redelivery/{next(self._numbers)}"
        await self._timers.start(key, timer, self._timers.now() + after, fire)
        try:
            await asyncio.wait({*made, due}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            await self._timers.cancel(key, timer)
        return any(task.done() for task in made)

    async def _given_up[T](self, made: list[asyncio.Task[T]]) -> asyncio.Task[T]:
        """Cancel ``made``; return one that answered all the same, or else a cancelled one."""
        while True:
            for task in made:
                task.cancel()
            try:
                await asyncio.wait(made)
            except asyncio.CancelledError:
                # Asked once more: so are they.
                continue
            return next((task for task in made if not task.cancelled()), made[0])


def _value[T](task: "asyncio.Task[T | _Raised]") -> T:
    found = task.result()
    if isinstance(found, _Raised):
        raise found.problem
    return found
