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
