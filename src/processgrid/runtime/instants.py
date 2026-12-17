"""The instants of timers and events, as ``datetime`` in UTC.

A ``datetime`` holds the years 1 to 9999 and microseconds. An instant that lies outside is taken as
the nearest it holds, and a finer fraction is rounded up, so that no timer fires early.
"""

import math
from datetime import UTC, datetime, timedelta

from processgrid.core.validator.instants import instant

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_MICROSECOND = timedelta(microseconds=1)
_FIRST = (datetime.min.replace(tzinfo=UTC) - _EPOCH) // _MICROSECOND
_LAST = (datetime.max.replace(tzinfo=UTC) - _EPOCH) // _MICROSECOND


def _at(microseconds: int) -> datetime:
    """Return the instant ``microseconds`` after 1970, or the nearest a ``datetime`` holds."""
    return _EPOCH + min(max(microseconds, _FIRST), _LAST) * _MICROSECOND


def after(now: datetime, milliseconds: int) -> datetime:
    """Return the instant ``milliseconds`` after ``now``."""
    return _at((now - _EPOCH) // _MICROSECOND + milliseconds * 1000)


def read(text: str) -> datetime:
    """Return the instant of ``text``, an RFC 3339 date-time."""
    return _at(math.ceil(instant(text) * 1_000_000))


def write(when: datetime) -> str:
    """Return ``when`` as the events write it: UTC with the suffix ``Z``, without trailing zeros."""
    found = when.astimezone(UTC)
    fraction = f".{found.microsecond:06d}".rstrip("0").rstrip(".")
    return found.replace(microsecond=0, tzinfo=None).isoformat() + fraction + "Z"
