"""JSON values as assignability compares them: exact numbers, and equality as JSON data.

Values are compared as JSON data: ``true`` is not ``1``, ``1`` is ``1.0``, and ``"1"`` is neither.
Numbers are compared as the exact rationals they stand for, never as binary floating point. The
exact integers grow with the exponents of the numbers, so a number beyond ``MAX_EXPONENT`` stops
the comparison: ``TooLargeNumberError``, which the comparison answers as over its limits. The limit
is on the value, not on how it is written: insignificant zeroes are not counted.
"""

from decimal import Decimal, localcontext
from fractions import Fraction
from typing import TypeGuard

from processgrid.core._json import JsonValue

type Number = int | Decimal
"""A JSON number as the core holds it."""

MAX_EXPONENT = 1000
"""The largest power of ten of a number compared exactly, and the most decimal places it has.

The decimal places are those of its value: ``1.000`` has none, and ``0.0100`` has two.

It is the limit the profile's own check puts on the exponents it computes with exactly. Within it
the exact integers have a few thousand digits at most, and every step of the comparison is quick.
"""

_TOO_LARGE = 10 ** (MAX_EXPONENT + 1)


class TooLargeNumberError(Exception):
    """A number is too large, or has too many decimal places, to be compared exactly."""


def is_number(value: JsonValue) -> TypeGuard[Number]:
    """Tell whether ``value`` is a JSON number (a boolean is not)."""
    return isinstance(value, int | Decimal) and not isinstance(value, bool)


def significand(number: Decimal) -> tuple[int, int, int]:
    """Return a finite number as its coefficient, the number of its digits and its exponent.

    The coefficient has no insignificant zeroes: ``1.000`` is 1, 1 digit and exponent 0, and
    ``0.00`` is 0, no digit and exponent 0. It is built from the digits of the decimal, never by
    reading a decimal string as an ``int``, which the interpreter refuses beyond its limit. A
    number that is not finite is no JSON number: ``ValueError``.
    """
    if not number.is_finite():
        raise ValueError(f"{number} is not a finite number")
    sign, digits, exponent = number.as_tuple()
    # Counted by a bounded walk, not a loop on a condition, so that no change to it runs for ever.
    zeroes = next((index for index, digit in enumerate(reversed(digits)) if digit), len(digits))
    kept = len(digits) - zeroes
    if not kept:
        return 0, 0, 0
    # The conversion of a decimal of exponent 0 to an int is exact, and writes no text.
    coefficient = int(Decimal((sign, digits[:kept], 0)))
    return coefficient, kept, int(exponent) + len(digits) - kept


def exact(number: Number) -> Fraction:
    """Return the exact rational value of a JSON number.

    A number of 10 to the power ``MAX_EXPONENT`` + 1 or more, or with more than ``MAX_EXPONENT``
    decimal places, raises ``TooLargeNumberError``: its exact value is not computed. Both are
    measured on the value, without its insignificant zeroes.
    """
    if isinstance(number, Decimal):
        coefficient, length, exponent = significand(number)
        # The power of ten of the first digit, the same as the decimal's ``adjusted``.
        if length - 1 + exponent > MAX_EXPONENT or -exponent > MAX_EXPONENT:
            raise TooLargeNumberError
        return Fraction(coefficient) * Fraction(10) ** exponent
    if abs(number) >= _TOO_LARGE:
        raise TooLargeNumberError
    return Fraction(number)


def kind(value: JsonValue) -> str:
    """Return the JSON type of ``value``; ``integer`` for a number with no fractional part."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return "integer" if exact(value).denominator == 1 else "number"


def json_equal(left: JsonValue, right: JsonValue) -> bool:
    """Tell whether two values are equal as JSON data."""
    if is_number(left) and is_number(right):
        return exact(left) == exact(right)
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(map(json_equal, left, right))
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(json_equal(left[k], right[k]) for k in left)
    return type(left) is type(right) and left == right


def identity(value: JsonValue) -> object:
    """Return a hashable key of a scalar: equal keys for values equal as JSON data.

    A number is its exact value; any other scalar its ``repr``, which tells a string from a
    boolean and from ``null``.
    """
    return exact(value) if is_number(value) else repr(value)


def to_json_number(value: Fraction) -> Number:
    """Return the JSON number of exactly this value: an ``int``, or a ``Decimal`` of its digits.

    The value is a sum of multiples of decimals, so its expansion in base ten ends, and it is
    computed with enough digits that nothing is rounded.
    """
    if value.denominator == 1:
        return value.numerator
    # The quotient has at most as many places as the denominator has bits, so this precision
    # holds every digit of it: the division is exact.
    with localcontext() as context:
        context.prec = len(str(value.numerator)) + value.denominator.bit_length()
        return Decimal(value.numerator) / Decimal(value.denominator)
