"""Values from outside the engine as JSON data of the core, and JSON data as text.

What the code of a skill returns, and what a caller passes, may be any Python value, and its owner
may change it later. ``json_data`` copies it into the data the core holds: exact numbers, strings
that can be written, objects with string members, and no more nesting than the engine works with.
"""

import json
import math
from collections.abc import Mapping
from decimal import Decimal

from processgrid.core._json import JsonObject, JsonValue

DEPTH = 100
"""The deepest nesting of arrays and objects that is taken from outside."""

_BITS = 4096
"""The longest integer that is taken from outside, in bits: Python refuses to write very long ones
(``sys.set_int_max_str_digits``)."""


class NotJsonError(ValueError):
    """A value that is not JSON data; the message says what it holds, without quoting it."""


def _text(value: str) -> str:
    try:
        value.encode()
    except UnicodeEncodeError:
        raise NotJsonError("a string with a lone surrogate") from None
    # A member of an enumeration of strings is taken as the plain string.
    return str.__str__(value)


def _number(value: float | Decimal) -> JsonValue:
    if not math.isfinite(value):
        raise NotJsonError("a number that is not finite")
    # A float is written as the shortest text that reads back as it.
    return Decimal(float.__repr__(value)) if isinstance(value, float) else value


def json_data(value: object, depth: int = DEPTH) -> JsonValue:
    """Return a copy of ``value`` as JSON data; ``NotJsonError`` when it is none."""
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, str):
        return _text(value)
    if isinstance(value, int):
        if value.bit_length() > _BITS:
            raise NotJsonError("an integer that is too long")
        return int(value)
    if isinstance(value, float | Decimal):
        return _number(value)
    if depth == 0:
        raise NotJsonError(f"arrays or objects nested more than {DEPTH} deep")
    return _collection(value, depth - 1)


def _collection(value: object, depth: int) -> JsonValue:
    if isinstance(value, list | tuple):
        items: list[object] = list(value)  # pyright: ignore[reportUnknownArgumentType]
        return [json_data(item, depth) for item in items]
    if isinstance(value, Mapping):
        members: dict[object, object] = dict(value)  # pyright: ignore[reportUnknownArgumentType]
        found: JsonObject = {}
        for name, member in members.items():
            if not isinstance(name, str):
                kind = type(name).__name__
                raise NotJsonError(f"an object with a member name of the type {kind}")
            found[_text(name)] = json_data(member, depth)
        return found
    raise NotJsonError(f"a value of the type {type(value).__name__}")


def write_json(value: JsonValue) -> str:
    """Return JSON data as JSON text on one line; a number keeps its exact value."""
    if isinstance(value, dict):
        members = (f"{json.dumps(name)}:{write_json(item)}" for name, item in value.items())
        return "{" + ",".join(members) + "}"
    if isinstance(value, list):
        return "[" + ",".join(map(write_json, value)) + "]"
    return str(value) if isinstance(value, Decimal) else json.dumps(value)
