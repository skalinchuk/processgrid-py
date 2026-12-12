"""JSON data as the core holds it: the value a manifest or any other document stands for.

Integers are ``int`` and every other number is a ``decimal.Decimal`` with the exact value it was
written with, so that no number is rounded to binary floating point. A value read from a document
may share parts with itself (a YAML alias names its anchor's value), so a value is treated as
immutable once it has been read.
"""

from decimal import Decimal

type JsonValue = bool | int | Decimal | str | list[JsonValue] | dict[str, JsonValue] | None
"""A JSON value: null, a boolean, a number, a string, an array or an object."""

type JsonObject = dict[str, JsonValue]
"""A JSON object."""


def json_equal(left: JsonValue, right: JsonValue) -> bool:
    """Whether two values are equal as JSON data.

    Numbers are equal when they are equal mathematically (``1`` is ``1.0``); a boolean is never a
    number (``true`` is not ``1``); arrays are equal item by item and objects member by member.
    """
    if isinstance(left, bool) or isinstance(right, bool):
        return left is right
    if isinstance(left, int | Decimal):
        # A number is never equal to a string, an array, an object or null.
        return left == right
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(map(json_equal, left, right))
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(json_equal(left[k], right[k]) for k in left)
    return type(left) is type(right) and left == right
