"""Validity of a scalar against a profile schema, as the algorithm needs it.

The algorithm validates only scalars: the values a source lists by ``const`` or ``enum``, the
points of a finite set of numbers, the empty string, and the names of a record's properties. This
validator decides exactly that, by the type profile: numbers are exact, every recognised format is
asserted. It is the comparison's own until the engine's schema validation can take its place.

A ``pattern`` is matched with the meaning of the portable subset; a pattern outside the subset
stops the comparison as "not decided".
"""

from processgrid.core._json import JsonValue
from processgrid.core.schema.assignability.bounds import count, declared, keyword, lower, upper
from processgrid.core.schema.assignability.formats import FORMATS
from processgrid.core.schema.assignability.positions import Node, follow
from processgrid.core.schema.assignability.values import (
    Number,
    exact,
    is_number,
    json_equal,
    kind,
)
from processgrid.core.schema.regex import PortablePattern, compile_portable
from processgrid.core.schema.regex_syntax import NotPortableError


def literal_values(schema: dict[str, JsonValue]) -> list[JsonValue] | None:
    """Return the values a schema lists by ``const`` or ``enum``, or ``None`` when it lists none.

    With both, the value of ``const`` when ``enum`` has it, and no value otherwise.
    """
    listed = schema.get("enum")
    values = listed if isinstance(listed, list) else None
    if "const" not in schema:
        return values
    const = schema["const"]
    if values is not None and not any(json_equal(const, value) for value in values):
        return []
    return [const]


def valid(value: JsonValue, node: Node) -> bool:
    """Tell whether the scalar ``value`` is valid against the schema at ``node``.

    An array or an object, which a profile schema never lists, stops the comparison.
    """
    node, _ = follow(node)
    if isinstance(value, list | dict):
        raise node.undecided("a value that is not a scalar is not validated")
    schema = node.schema
    for union in ("anyOf", "oneOf"):
        branches = schema.get(union)
        if isinstance(branches, list):
            matched = [valid(value, node.child(union, index)) for index in range(len(branches))]
            return matched.count(True) == 1 if union == "oneOf" else any(matched)
    names = declared(schema)
    have = kind(value)
    if names and have not in names and not (have == "integer" and "number" in names):
        return False
    listed = literal_values(schema)
    if listed is not None and not any(json_equal(value, other) for other in listed):
        return False
    if isinstance(value, str):
        return _string(value, node)
    if is_number(value):
        return _number(value, schema)
    return True


def _string(text: str, node: Node) -> bool:
    schema = node.schema
    length = len(text)
    least, most = count(schema, "minLength"), count(schema, "maxLength")
    if (least is not None and length < least) or (most is not None and length > most):
        return False
    name = schema.get("format")
    if isinstance(name, str):
        if name not in FORMATS:
            raise node.undecided(f"the format {name!r} is not a recognised format")
        if not FORMATS[name](text):
            return False
    return "pattern" not in schema or pattern_of(node).search(text)


def pattern_of(node: Node) -> PortablePattern:
    """Return the ``pattern`` of a string schema, compiled; stop when it is not portable."""
    written = node.schema["pattern"]
    if not isinstance(written, str):
        raise node.undecided("the pattern is not a string")
    try:
        return compile_portable(written)
    except NotPortableError as error:
        raise node.undecided(f"the pattern is not portable: {error}") from error


def _number(number: Number, schema: dict[str, JsonValue]) -> bool:
    value = exact(number)
    low, high = lower(schema), upper(schema)
    if low is not None and (value < low.value or (low.open and value == low.value)):
        return False
    if high is not None and (value > high.value or (high.open and value == high.value)):
        return False
    multiple = keyword(schema, "multipleOf")
    return multiple is None or (value / multiple).denominator == 1
