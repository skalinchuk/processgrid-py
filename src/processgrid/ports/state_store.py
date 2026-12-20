"""The port of histories."""

from collections.abc import Sequence
from typing import Protocol

from processgrid.core._json import JsonObject


class StoreConflictError(Exception):
    """The store does not hold what the writer expects: the history was written by another."""


class StateStore(Protocol):
    """Keeps the history of every run: its events, oldest first, as JSON data.

    A history is append-only. What the store returns is a copy, and so is what it keeps: a change
    of either by its holder never changes a history. A history as it is kept has every payload in
    full until its run has ended, so nothing but the engine reads the store.
    """

    async def append(self, run: str, events: Sequence[JsonObject]) -> None:
        """Append ``events`` to the history of ``run``: all of them, or none.

        The history begins with the event of the sequence 1. ``StoreConflictError`` when the first
        of ``events`` does not follow the last event of the history.
        """
        ...

    async def read(self, run: str) -> tuple[JsonObject, ...]:
        """Return the history of ``run``, empty for a run the store does not know."""
        ...

    async def reduce(
        self, run: str, events: Sequence[JsonObject], result: JsonObject | None = None
    ) -> None:
        """Put ``events``, the same events with payloads reduced, in place of an ended history.

        In the same change, keep ``result`` beside the history and not in it: the final event in
        full, which the run that waits for this one has not recorded yet. Without it nothing is
        kept. ``StoreConflictError`` when the store holds another number of events for ``run``.
        """
        ...

    async def result(self, run: str) -> JsonObject | None:
        """Return the final event that ``reduce`` kept for ``run``, ``None`` when there is none."""
        ...

    async def forget(self, run: str) -> None:
        """Keep the result of ``run`` no longer, if one is kept: nobody needs it any more."""
        ...
