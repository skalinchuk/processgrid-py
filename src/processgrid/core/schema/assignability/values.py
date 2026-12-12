"""JSON values as assignability compares them: exact numbers, and equality as JSON data.

Values are compared as JSON data: ``true`` is not ``1``, ``1`` is ``1.0``, and ``"1"`` is neither.
Numbers are compared as the exact rationals they stand for, never as binary floating point.
"""

from decimal import Decimal, localcontext
from fractions import Fraction
from typing import TypeGuard

from processgrid.core._json import JsonValue

type Number = int | Decimal
"""A JSON number as the core holds it."""


def is_number(value: JsonValue) -> TypeGuard[Number]:
    """Tell whether ``value`` is a JSON number (a boolean is not)."""
    return isinstance(value, int | Decimal) and not isinstance(value, bool)


def exact(number: Number) -> Fraction:
    """Return the exact rational value of a JSON number."""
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
