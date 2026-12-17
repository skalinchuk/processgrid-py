"""The port of telemetry."""

from typing import Protocol

from processgrid.core._json import JsonObject


class Telemetry(Protocol):
    """Receives what happens in the runs of an engine, for people and tools outside it.

    The copies are reduced as the payload capture of the environment says, and hold no secret. The
    engine waits for the receiver before it goes on; a receiver that raises is logged and ignored.
    """

    async def event(self, run: str, event: JsonObject) -> None:
        """Receive a copy of ``event``, just recorded in the history of ``run``."""
        ...
