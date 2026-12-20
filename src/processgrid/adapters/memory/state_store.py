"""A store of histories in the memory of the process."""

from collections.abc import Sequence
from copy import deepcopy

from processgrid.core._json import JsonObject
from processgrid.ports import StoreConflictError


class MemoryStore:
    """Keeps the histories of runs in a dictionary."""

    def __init__(self) -> None:
        """Hold no run."""
        self._histories: dict[str, list[JsonObject]] = {}
        self._results: dict[str, JsonObject] = {}

    async def append(self, run: str, events: Sequence[JsonObject]) -> None:
        """Append ``events``, whose sequences follow those of the history without a gap."""
        history = self._histories.get(run, [])
        kept = deepcopy(list(events))
        expected = range(len(history) + 1, len(history) + len(events) + 1)
        if [event.get("sequence") for event in events] != list(expected):
            raise StoreConflictError(
                f"the history of the run {run} has {len(history)} events; the events to append do"
                " not follow the last one"
            )
        self._histories.setdefault(run, []).extend(kept)

    async def read(self, run: str) -> tuple[JsonObject, ...]:
        """Return a copy of the history of ``run``."""
        return tuple(deepcopy(self._histories.get(run, [])))

    async def reduce(
        self, run: str, events: Sequence[JsonObject], result: JsonObject | None = None
    ) -> None:
        """Keep ``events`` in place of the history of ``run``, and ``result`` beside it."""
        if len(events) != len(self._histories.get(run, [])):
            raise StoreConflictError(f"the history of the run {run} has another number of events")
        self._histories[run] = deepcopy(list(events))
        self._results.pop(run, None)
        if result is not None:
            self._results[run] = deepcopy(result)

    async def result(self, run: str) -> JsonObject | None:
        """Return a copy of the result that is kept for ``run``."""
        return deepcopy(self._results.get(run))

    async def forget(self, run: str) -> None:
        """Drop the result that is kept for ``run``."""
        self._results.pop(run, None)
