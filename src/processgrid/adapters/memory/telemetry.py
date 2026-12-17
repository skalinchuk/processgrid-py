"""Telemetry kept in the memory of the process."""

from processgrid.core._json import JsonObject


class MemoryTelemetry:
    """Keeps every event it receives, for tests."""

    def __init__(self) -> None:
        """Hold nothing yet."""
        self.events: list[tuple[str, JsonObject]] = []
        """The run and the event of every call, in order."""

    async def event(self, run: str, event: JsonObject) -> None:
        """Keep ``event``."""
        self.events.append((run, event))
