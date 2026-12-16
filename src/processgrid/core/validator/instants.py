"""Instants of static validation, counted exactly in seconds since 1970 UTC.

The time of a single firing and the time of the check are RFC 3339 dates and times. The schemas
admit years 0000 to 9999, leap seconds and any number of digits of a second, which a ``datetime``
cannot always hold, so both are counted as a ``Fraction``.
"""

import re
from datetime import datetime, timedelta
from fractions import Fraction

_TIME = re.compile(
    r"([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2}):([0-9]{2})(\.[0-9]+)?"
    r"(?:Z|([+-])([0-9]{2}):([0-9]{2}))"
)
"""An RFC 3339 date and time with an offset, as the schema of a ``once`` schedule admits it."""


def _days(year: int, month: int, day: int) -> int:
    """Return the days from 1970-01-01 to a day of the proleptic Gregorian calendar, any year."""
    shifted = year - 1 if month <= 2 else year
    era = shifted // 400
    of_era = shifted - era * 400
    of_year = (153 * (month - 3 if month > 2 else month + 9) + 2) // 5 + day - 1
    return era * 146097 + of_era * 365 + of_era // 4 - of_era // 100 + of_year - 719468


def instant(written: str) -> Fraction:
    """Return the instant of an RFC 3339 date and time with an offset, in seconds since 1970 UTC.

    The schema admits years 0000 to 9999 and offsets of either sign, which a ``datetime`` cannot
    always hold, so the instant is counted exactly. A leap second, ``23:59:60``, is the instant
    after ``23:59:59``; a fraction is kept whole.
    """
    found = _TIME.fullmatch(written)
    if found is None:
        raise ValueError(f"{written!r} is not an RFC 3339 date and time with an offset")
    year, month, day, hour, minute, second = (int(found[n]) for n in range(1, 7))
    local = _days(year, month, day) * 86400 + hour * 3600 + minute * 60 + second
    fraction = Fraction(found[7]) if found[7] else Fraction(0)
    sign = -1 if found[8] == "-" else 1
    offset = sign * (int(found[9] or 0) * 3600 + int(found[10] or 0) * 60)
    return local + fraction - offset


def instant_of(now: datetime) -> Fraction:
    """Return the instant of the time of the check, in seconds since 1970 UTC; naive is UTC."""
    offset = (now.utcoffset() or timedelta(0)) // timedelta(microseconds=1)
    seconds = _days(now.year, now.month, now.day) * 86400 + now.hour * 3600 + now.minute * 60
    return Fraction((seconds + now.second) * 1_000_000 + now.microsecond - offset, 1_000_000)
