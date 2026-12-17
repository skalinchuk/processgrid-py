"""Stores of secrets that read the memory of the process."""

import os
import re
from collections.abc import Mapping


def variable(name: str) -> str:
    """Return the environment variable that holds the secret ``name``.

    It is the name in upper case with ``_`` for every character that is not a letter or a digit:
    ``lab/prod/lims/password`` is ``LAB_PROD_LIMS_PASSWORD``.
    """
    return re.sub(r"[^A-Z0-9]", "_", name.upper())


class EnvironmentSecrets:
    """Reads secrets from environment variables (``variable``)."""

    def __init__(self, environ: Mapping[str, str] | None = None) -> None:
        """Read ``environ``, by default the environment of the process."""
        self._environ = os.environ if environ is None else environ

    async def get(self, name: str) -> str | None:
        """Return the value of the variable of ``name``."""
        return self._environ.get(variable(name))


class MemorySecrets:
    """Holds secrets by their names, for tests."""

    def __init__(self, values: Mapping[str, str]) -> None:
        """Hold ``values``."""
        self._values = dict(values)

    async def get(self, name: str) -> str | None:
        """Return the value of ``name``."""
        return self._values.get(name)
