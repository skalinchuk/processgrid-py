"""Settings of every test session.

The core reads nothing from the network, and neither may its tests: a name lookup fails at once,
so that code that would reach the network (such as a schema validator left without its registry
of local schemas) fails its test instead of waiting for a remote host.
"""

import socket
from typing import NoReturn


def _no_lookup(*_args: object, **_kwargs: object) -> NoReturn:
    raise OSError("the tests do not use the network")


def pytest_configure() -> None:
    """Refuse every name lookup for the whole session."""
    socket.getaddrinfo = _no_lookup
