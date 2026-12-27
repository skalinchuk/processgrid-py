"""Exact scores: every score, threshold and budget as a rational number (``H-EVAL-6``).

A number of a manifest or of the data is exact (``int`` or ``Decimal``), and so is every value
computed from it here: a ``Fraction``, never a binary floating-point number, and never rounded. A
score is written as an **exact score**, the one text each value from 0 to 1 has: ``0`` or ``1``;
``0.`` and the digits of its decimal expansion without a trailing zero, when it has a finite one;
otherwise ``n/d`` in lowest terms.
"""

import re
from collections.abc import Hashable
from decimal import Decimal
from fractions import Fraction

from processgrid.core._json import JsonValue

_EXACT_SCORE = re.compile(r"0|1|0\.[0-9]*[1-9]|[1-9][0-9]*/[1-9][0-9]*")
"""The pattern of ``schemas/common/exact-score.schema.json``."""

SIX_PLACES = 10**6
"""The places to which a metric of the standard library cuts its value."""


def exact(number: JsonValue) -> Fraction:
    """Return the exact value of a number of the data; ``TypeError`` for any other value.

    A boolean is not a number, and a float never reaches the core.
    """
    if isinstance(number, bool) or not isinstance(number, int | Decimal):
        raise TypeError(f"{number!r} is not a number")
    if isinstance(number, Decimal) and not number.is_finite():
        raise TypeError(f"{number!r} is not a finite number")
    return Fraction(number)


def is_number(value: JsonValue) -> bool:
    """Whether ``value`` is a number of the data: an integer or a finite decimal, not a boolean."""
    return (isinstance(value, int) and not isinstance(value, bool)) or (
        isinstance(value, Decimal) and value.is_finite()
    )


def count(value: JsonValue) -> int | None:
    """Return the count a value of the data gives, or ``None`` when it gives none.

    A count is a number whose exact value is a whole number, not negative: an integral decimal
    such as ``750.0`` is the integer it is, as the schemas admit it; ``750.5``, ``-1``, a boolean
    and any other value give none.
    """
    if not is_number(value):
        return None
    number = exact(value)
    if number.denominator != 1 or number < 0:
        return None
    return number.numerator


def _decimal_digits(value: Fraction) -> str | None:
    """Return the digits after the point of ``value`` in (0, 1), or ``None`` without an end."""
    # A denominator 2**a * 5**b divides 10**k for every k at or above a and b, which are both
    # below its bit length; another denominator divides no power of 10.
    places = value.denominator.bit_length()
    if 10**places % value.denominator:
        return None
    digits = str(value.numerator * 10**places // value.denominator).rjust(places, "0")
    return digits.rstrip("0")  # pragma: no mutate - any characters that strip the zeros do


def score_text(value: Fraction) -> str:
    """Return the exact score of ``value``, from 0 to 1; ``ValueError`` outside that range."""
    if not 0 <= value <= 1:
        raise ValueError(f"{value} is not a score from 0 to 1")
    if value in (0, 1):
        return str(value.numerator)
    digits = _decimal_digits(value)
    if digits is None:
        return f"{value.numerator}/{value.denominator}"
    return f"0.{digits}"


def read_score(text: str) -> Fraction:
    """Return the value of an exact score written in its one form; ``ValueError`` otherwise."""
    if _EXACT_SCORE.fullmatch(text) is None:
        raise ValueError(f"{text!r} is not an exact score")
    value = Fraction(text)
    if value > 1 or score_text(value) != text:
        raise ValueError(f"{text!r} is not an exact score in its one form")
    return value


def cut(value: Fraction) -> int | Decimal:
    """Return ``value`` cut toward zero to six decimal places, as a number of the data.

    ``1`` stays the integer ``1``; ``1999/3000`` gives ``0.666333``.
    """
    places = value.numerator * SIX_PLACES // value.denominator
    if places % SIX_PLACES == 0:
        return places // SIX_PLACES
    return (Decimal(places) / SIX_PLACES).normalize()


def json_key(value: JsonValue) -> Hashable:
    """Return a key that is equal for two values exactly when they are equal as JSON data.

    Numbers are equal by their exact value (``1`` is ``1.0``); a boolean is not a number.
    """
    # The tags only tell the kinds apart: any tags that differ do the same.
    if isinstance(value, bool) or value is None or isinstance(value, str):
        return (type(value).__name__, value)  # pragma: no mutate - see above
    if isinstance(value, list):
        items = tuple(map(json_key, value))
        return ("list", items)  # pragma: no mutate - see above
    if isinstance(value, dict):
        members = frozenset((name, json_key(item)) for name, item in value.items())
        return ("object", members)  # pragma: no mutate - see above
    return ("number", exact(value))  # pragma: no mutate - see above
