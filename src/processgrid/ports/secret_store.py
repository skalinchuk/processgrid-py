"""The port of secrets."""

from typing import Protocol


class SecretStore(Protocol):
    """Supplies the values of secrets, when an invocation that needs them is delivered."""

    async def get(self, name: str) -> str | None:
        """Return the value of the secret ``name``, prefix included; ``None`` without one."""
        ...
