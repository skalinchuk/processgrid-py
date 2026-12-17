"""The instant a wait step waits for, as a command writes it (``I-WAIT-2``)."""

import re
from datetime import datetime, timedelta

_DATE_TIME = re.compile(
    r"([0-9]{4})-([0-9]{2})-([0-9]{2})[Tt]([0-9]{2}):([0-9]{2}):([0-9]{2})(?:\.([0-9]+))?"
    r"(?:[Zz]|([+-])([0-9]{2}):([0-9]{2}))"
)
_CYCLE = 400
"""The years after which the days of the Gregorian calendar repeat."""
LEAP_AFTER_RANGE = (9999, 12, 31, "60")
"""The leap second that would follow the last second of the range."""
_DIGITS = 9
"""The digits of a fraction that are kept: the precision is a nanosecond."""


def in_utc(written: str) -> str | None:
    """Return the RFC 3339 date-time ``written`` in UTC with the suffix ``Z``.

    The digits of the fraction after the ninth are dropped, and so are the zeros that then end it.
    A leap second stays the second 60 where it can be one, at 23:59 UTC; anywhere else it is the
    second after 59. ``None`` for an instant outside the range of a timestamp of the expression
    profile: the years 0001 to 9999 in UTC, whose last second is 9999-12-31T23:59:59.
    """
    found = _DATE_TIME.fullmatch(written)
    # The schema of the step, or static validation of the expression, admits nothing else.
    assert found is not None  # noqa: S101 - see above
    year, month, day, hour, minute = (int(found[n]) for n in range(1, 6))
    # A datetime holds the years 1 to 9999 only, so the day is moved to the cycle from 2000 on.
    moved = 2000 - year // _CYCLE * _CYCLE
    local = datetime(year + moved, month, day, hour, minute)
    offset = timedelta(hours=int(found[9] or 0), minutes=int(found[10] or 0))
    at = local + offset if found[8] == "-" else local - offset
    second = found[6]
    if second == "60" and (at.hour, at.minute) != (23, 59):
        at += timedelta(minutes=1)
        second = "00"
    year = at.year - moved
    if year not in range(1, 10_000) or (year, at.month, at.day, second) == LEAP_AFTER_RANGE:
        return None
    kept = (found[7] or "")[:_DIGITS]
    # Stripping letters beside the zeros would strip nothing more, as there are digits alone.
    digits = kept.rstrip("0")  # pragma: no mutate - see above
    fraction = f".{digits}" if digits else ""
    return f"{year:04d}-{at:%m-%dT%H:%M}:{second}{fraction}Z"
