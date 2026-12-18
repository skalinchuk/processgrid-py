"""Values from outside the engine as JSON data of the core, and JSON data as text.

What the code of a skill returns, and what a caller passes, may be any Python value, and its owner
may change it later. ``json_data`` copies it into the data the core holds: exact numbers, strings
that can be written, objects with string members, and no more nesting and no more values than the
engine works with.
"""

import json
import math
from collections.abc import Iterable, Mapping
from decimal import Decimal
from typing import cast

from processgrid.core._json import JsonObject, JsonValue

DEPTH = 100
"""The deepest nesting of arrays and objects that is taken from outside."""

VALUES = 50_000
"""The most values that are taken from outside in one piece of data: every string, number, boolean,
``null``, array and object counts, and one that appears in several places counts in each. The event
loop does nothing else, and no timeout fires, while the data is copied, checked and recorded."""

_BITS = 4096
"""The longest integer that is taken from outside, in bits: Python refuses to write very long ones
(``sys.set_int_max_str_digits``)."""


class NotJsonError(ValueError):
    """A value that is not JSON data; the message says what it holds, without quoting it."""


def _text(value: str) -> str:
    # Of a subclass, such as a member of an enumeration of strings, the plain string is taken.
    plain = str.__str__(value)
    try:
        plain.encode()
    except UnicodeEncodeError:
        raise NotJsonError("a string with a lone surrogate") from None
    return plain


def _integer(value: int) -> int:
    plain = int.__int__(value)
    if plain.bit_length() > _BITS:
        raise NotJsonError("an integer that is too long")
    return plain


def _number(value: float | Decimal) -> Decimal:
    # A float is written as the shortest text that reads back as it.
    plain = Decimal(float.__repr__(value) if isinstance(value, float) else value)
    if not plain.is_finite():
        raise NotJsonError("a number that is not finite")
    if not math.isfinite(float(plain)):
        # Canonical JSON, and so a digest, has no form for it.
        raise NotJsonError("a number beyond the range of a double")
    return plain


class _Copier:
    """Copies one piece of data, and counts its values."""

    def __init__(self) -> None:
        self._left = VALUES

    def copy(self, value: object, depth: int) -> JsonValue:
        if self._left == 0:
            raise NotJsonError(f"more than {VALUES} values")
        self._left -= 1
        if value is None or isinstance(value, bool):
            return value
        if isinstance(value, str):
            return _text(value)
        if isinstance(value, int):
            return _integer(value)
        if isinstance(value, float | Decimal):
            return _number(value)
        if depth == 0:
            raise NotJsonError(f"arrays or objects nested more than {DEPTH} deep")
        # Both are read one by one, so that one without an end is not read for ever.
        if isinstance(value, list | tuple):
            items = cast("Iterable[object]", value)
            return [self.copy(item, depth - 1) for item in items]
        if isinstance(value, Mapping):
            members = cast("Mapping[object, object]", value)
            return self._object(members.items(), depth - 1)
        raise NotJsonError(f"a value of the type {type(value).__name__}")

    def _object(self, members: Iterable[tuple[object, object]], depth: int) -> JsonObject:
        found: JsonObject = {}
        for name, member in members:
            if not isinstance(name, str):
                kind = type(name).__name__
                raise NotJsonError(f"an object with a member name of the type {kind}")
            found[_text(name)] = self.copy(member, depth)
        return found


def json_data(value: object) -> JsonValue:
    """Return a copy of ``value`` as JSON data; ``NotJsonError`` when it is none.

    A list, a mapping or a number may be of a class of its owner, whose code runs when it is read.
    What it raises makes the value one that cannot be read.
    """
    try:
        return _Copier().copy(value, DEPTH)
    except NotJsonError:
        raise
    except Exception as problem:
        kind = type(problem).__name__
        raise NotJsonError(f"a value that cannot be read ({kind})") from None


def copied(value: JsonValue) -> JsonValue:
    """Return a copy of JSON data of the core, for somebody who may change it."""
    if isinstance(value, dict):
        return {name: copied(item) for name, item in value.items()}
    return [copied(item) for item in value] if isinstance(value, list) else value


def write_json(value: JsonValue) -> str:
    """Return JSON data as JSON text on one line; a number keeps its exact value."""
    if isinstance(value, dict):
        members = (f"{json.dumps(name)}:{write_json(item)}" for name, item in value.items())
        return "{" + ",".join(members) + "}"
    if isinstance(value, list):
        return "[" + ",".join(map(write_json, value)) + "]"
    return str(value) if isinstance(value, Decimal) else json.dumps(value)
