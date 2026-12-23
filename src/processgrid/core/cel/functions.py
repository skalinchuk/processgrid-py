"""The values and functions of the profile that are more than an operator of Python.

Timestamps and durations, with their syntax and the text they are written as; the text of a
``double`` in the number form of ECMAScript; the ASCII case functions; and the portable patterns
of ``matches``, which are the type profile's.
"""

import datetime
import math
import re
from dataclasses import dataclass
from decimal import MAX_EMAX, MIN_EMIN, ROUND_DOWN, Context, Decimal

from processgrid.core.schema.regex import compile_portable
from processgrid.core.schema.regex_syntax import NotPortableError

NANOS = 10**9
"""Nanoseconds in a second."""

_EPOCH = datetime.date(1970, 1, 1).toordinal()
_DAY = 86_400
MIN_TIMESTAMP = (datetime.date(1, 1, 1).toordinal() - _EPOCH) * _DAY * NANOS
"""0001-01-01T00:00:00Z, in nanoseconds from the epoch."""
MAX_TIMESTAMP = (datetime.date(9999, 12, 31).toordinal() - _EPOCH + 1) * _DAY * NANOS - 1
"""9999-12-31T23:59:59.999999999Z, in nanoseconds from the epoch."""
_TRAILING_ZEROS = re.compile("0+$")
MAX_DURATION = 315_576_000_000 * NANOS + NANOS - 1
"""The longest duration, in nanoseconds: 10,000 years of 365.25 days, and less than a second."""


@dataclass(frozen=True, slots=True, order=True)
class Timestamp:
    """An instant, in nanoseconds from 1970-01-01T00:00:00Z."""

    nanos: int


@dataclass(frozen=True, slots=True, order=True)
class Duration:
    """A signed span of time, in nanoseconds."""

    nanos: int


_TIMESTAMP = re.compile(
    r"([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2}):([0-9]{2})(?:\.([0-9]{1,9}))?"
    r"(Z|([+-])([0-9]{2}):([0-9]{2}))"
)
_DURATION = re.compile(r"-?(?:[0-9]+(?:\.[0-9]+)?(?:h|ms|m|s|us|ns))+")
_DURATION_PART = re.compile(r"([0-9]+(?:\.[0-9]+)?)(h|ms|m|s|us|ns)")
_PRODUCT = Context(
    prec=40,  # pragma: no mutate - any precision that keeps the 34 integer digits is the same
    rounding=ROUND_DOWN,
    Emin=MIN_EMIN,
    Emax=MAX_EMAX,
    traps=[],
)
"""The context of the product of a number of a duration and its unit, whatever the caller's.

The product is below 10**34 (the longest duration in hours, in nanoseconds), so 40 digits rounded
down lose only digits of its fraction, which ``int`` truncates in any case.
"""
_UNITS = {
    "h": 3600 * NANOS,
    "m": 60 * NANOS,
    "s": NANOS,
    "ms": 10**6,
    "us": 10**3,
    "ns": 1,
}


def timestamp_in_range(nanos: int) -> Timestamp | None:
    """Return the timestamp of ``nanos``, or ``None`` outside the range of timestamps."""
    return Timestamp(nanos) if MIN_TIMESTAMP <= nanos <= MAX_TIMESTAMP else None


def duration_in_range(nanos: int) -> Duration | None:
    """Return the duration of ``nanos``, or ``None`` outside the range of durations."""
    return Duration(nanos) if -MAX_DURATION <= nanos <= MAX_DURATION else None


def parse_timestamp(text: str) -> Timestamp | None:
    """Return the timestamp an RFC 3339 date-time denotes; ``None`` when it does not parse.

    The ``T`` and the ``Z`` are upper case; a numeric offset is ``+hh:mm`` or ``-hh:mm``.
    """
    match = _TIMESTAMP.fullmatch(text)
    if match is None:
        return None
    year, month, day, hour, minute, second = (int(match.group(i)) for i in range(1, 7))
    fraction = match.group(7) or ""
    try:
        date = datetime.date(year, month, day)
    except ValueError:
        return None
    if hour > 23 or minute > 59 or second > 59:
        return None
    offset = 0
    if match.group(8) != "Z":
        offset_hours, offset_minutes = int(match.group(10)), int(match.group(11))
        if offset_hours > 23 or offset_minutes > 59:
            return None
        offset = (offset_hours * 3600 + offset_minutes * 60) * (-1 if match.group(9) == "-" else 1)
    seconds = (date.toordinal() - _EPOCH) * _DAY + hour * 3600 + minute * 60 + second - offset
    return timestamp_in_range(seconds * NANOS + int(fraction.ljust(9, "0")))


def parse_duration(text: str) -> Duration | None:
    """Return the duration that ``text`` denotes, as in CEL: ``"1h30m"``, ``"-1.5h"``, ``"90s"``.

    ``None`` when it does not parse or lies outside the range of durations. Fractions of a
    nanosecond are truncated.
    """
    if _DURATION.fullmatch(text) is None:
        return None
    total = 0
    for written, unit in _DURATION_PART.findall(text):
        number = Decimal(written)
        # A number that is still beyond the longest duration in nanoseconds once its fraction of
        # a nanosecond is truncated is out of range in every unit; it is refused before it is
        # multiplied, which would make an integer of every one of its digits.
        if number >= MAX_DURATION + 1:  # pragma: no mutate - '>' gives None at the bound too
            return None
        total += int(_PRODUCT.multiply(number, _UNITS[unit]))
    return duration_in_range(-total if text.startswith("-") else total)


def _fraction(nanos: int) -> str:
    """Return the fraction of a second ``nanos`` with the digits that are needed."""
    return _TRAILING_ZEROS.sub("", f"{nanos:09d}")


def format_timestamp(value: Timestamp) -> str:
    """Write ``value`` in RFC 3339, in UTC with ``Z``, with 0, 3, 6 or 9 fractional digits."""
    seconds, nanos = divmod(value.nanos, NANOS)
    days, rest = divmod(seconds, _DAY)
    date = datetime.date.fromordinal(_EPOCH + days)
    hour, rest = divmod(rest, 3600)
    minute, second = divmod(rest, 60)
    text = f"{date.year:04d}-{date.month:02d}-{date.day:02d}T{hour:02d}:{minute:02d}:{second:02d}"
    if nanos:
        digits = len(_fraction(nanos))
        width = math.ceil(digits / 3) * 3
        text += "." + f"{nanos:09d}"[:width]
    return text + "Z"


def format_duration(value: Duration) -> str:
    """Write ``value`` as seconds with the fractional digits needed and ``s``: ``"1.5s"``."""
    seconds, nanos = divmod(abs(value.nanos), NANOS)
    sign = "-" if value.nanos < 0 else ""
    return f"{sign}{seconds}" + (f".{_fraction(nanos)}" if nanos else "") + "s"


def format_double(value: float) -> str:  # noqa: PLR0911 - one return for each form
    """Write ``value`` as ECMAScript's ``Number::toString``: the shortest decimal that is it."""
    if math.isnan(value):
        return "NaN"
    if value == 0:
        return "0"
    sign = "-" if repr(value).startswith("-") else ""
    if math.isinf(value):
        return sign + "Infinity"
    # The digits of the shortest form, read exactly: normalize() would round to the caller's
    # decimal context.
    written = Decimal(repr(abs(value))).as_tuple()
    exponent = written.exponent
    assert isinstance(exponent, int)  # noqa: S101 - a finite number has an integer exponent
    digits = "".join(map(str, written.digits))
    significant = digits.rstrip("0")  # pragma: no mutate - digits hold no other character
    exponent += len(digits) - len(significant)
    digits = significant
    k = len(digits)
    n = k + exponent
    if n > 21 or n <= -6:
        mantissa = digits if k == 1 else digits[0] + "." + digits[1:]
        return f"{sign}{mantissa}e{n - 1:+d}"
    if n >= k:
        return sign + digits + "0" * (n - k)
    if n > 0:
        return sign + digits[:n] + "." + digits[n:]
    return sign + "0." + "0" * -n + digits


def lower_ascii(text: str) -> str:
    """Replace each code point from ``A`` to ``Z`` by the one from ``a`` to ``z``."""
    return "".join(chr(ord(c) + 32) if "A" <= c <= "Z" else c for c in text)


def upper_ascii(text: str) -> str:
    """Replace each code point from ``a`` to ``z`` by the one from ``A`` to ``Z``."""
    return "".join(chr(ord(c) - 32) if "a" <= c <= "z" else c for c in text)


def pattern_problem(pattern: str) -> str | None:
    """Return why ``pattern`` is outside the portable subset of patterns, or ``None``.

    The subset and its meaning are the type profile's; the reason names the offset in the pattern.
    """
    try:
        compile_portable(pattern)
    except NotPortableError as error:
        return str(error)
    return None


def search(pattern: str, text: str) -> bool:
    """Whether the portable ``pattern`` matches a substring of ``text``.

    The checker has accepted ``pattern``; a pattern outside the subset raises ``NotPortableError``,
    and one whose program is beyond the bound of this engine ``PatternTooLargeError``.
    """
    return compile_portable(pattern).search(text)
