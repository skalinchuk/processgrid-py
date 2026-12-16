"""Settings of every test session.

The core reads nothing from the network, and neither may its tests: a name lookup fails at once,
so that code that would reach the network (such as a schema validator left without its registry
of local schemas) fails its test instead of waiting for a remote host.

A session that tests a mutant has a temporary directory of its own. Otherwise every session of the
user shares one, and pytest's cleanup of it can fail when two sessions end together: both remove
the same dead link, and the error of the second hides what the tests said about the mutant.
"""

import os
import socket
import tempfile
from typing import NoReturn

import pytest


def _no_lookup(*_args: object, **_kwargs: object) -> NoReturn:
    raise OSError("the tests do not use the network")


def pytest_configure(config: pytest.Config) -> None:
    """Refuse every name lookup, and keep the files of a mutant's session apart."""
    socket.getaddrinfo = _no_lookup
    if os.environ.get("MUTANT_UNDER_TEST"):
        shared = os.environ.get("PYTEST_DEBUG_TEMPROOT")
        own = tempfile.TemporaryDirectory(prefix="mutant-", dir=shared, ignore_cleanup_errors=True)
        config.add_cleanup(own.cleanup)
        # One process may run several sessions, so each puts the setting back.
        setting = pytest.MonkeyPatch()
        setting.setenv("PYTEST_DEBUG_TEMPROOT", own.name)
        config.add_cleanup(setting.undo)
