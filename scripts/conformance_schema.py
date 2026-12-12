"""Validate JSON data against the specification's schemas, as JSON Schema 2020-12 reads them.

The runner validates cases and its result with these, and the comparator the diagnostics that an
engine reports. JSON data comes in with exact numbers (``Decimal``); the validator takes floats,
and a ``pattern`` is rewritten so that Python's ``re`` reads it as ECMA 262 does.
"""

from decimal import Decimal

from jsonschema import Draft202012Validator
from referencing import Registry
from referencing.jsonschema import Schema, SchemaRegistry

from processgrid.core.documents import JsonObject, JsonValue

type Plain = bool | int | float | str | list[Plain] | dict[str, Plain] | None
"""JSON data as the schema validator takes it: a number that is not an integer is a float."""

DATA_KEYWORDS = frozenset({"const", "enum", "default", "examples"})
"""The keywords whose value is data, not a schema: a ``pattern`` member in it is not a keyword."""


def ecma_pattern(pattern: str) -> str:
    r"""Return a schema pattern for Python's ``re``: ``$`` outside a class becomes ``\Z``.

    In ECMA 262, which JSON Schema patterns follow, ``$`` matches only at the very end of the
    string; in Python it matches before a final line break too.
    """
    out: list[str] = []
    in_class = escaped = False
    for char in pattern:
        if escaped:
            escaped = False
        elif char == "\\":
            escaped = True
        elif char in "[]":
            in_class = char == "["
        elif char == "$" and not in_class:
            out.append(r"\Z")
            continue
        out.append(char)
    return "".join(out)


def plain(value: JsonValue, *, schema: bool = False) -> Plain:
    """Return ``value`` as the validator takes it; in a schema, patterns as ECMA 262 reads them."""
    if isinstance(value, dict):
        return {
            name: (
                ecma_pattern(item)
                if schema and name == "pattern" and isinstance(item, str)
                else plain(item, schema=schema and name not in DATA_KEYWORDS)
            )
            for name, item in value.items()
        }
    if isinstance(value, list):
        return [plain(item, schema=schema) for item in value]
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    return value


def schema_validator(
    schema: JsonObject, registry: SchemaRegistry | None = None
) -> Draft202012Validator:
    """Return a JSON Schema 2020-12 validator of ``schema``, its patterns read as by ECMA 262.

    A ``$ref`` resolves among the schemas of ``registry``; without one, only within ``schema``.
    """
    rewritten = plain(schema, schema=True)
    if not isinstance(rewritten, dict):  # pragma: no cover - an object stays an object
        raise TypeError("a schema object is an object")
    return Draft202012Validator(rewritten, registry=registry or Registry[Schema]())


def schema_errors(validator: Draft202012Validator, value: JsonValue) -> list[str]:
    """Return every way ``value`` breaks the validator's schema, each with its place."""
    # The stub's second overload of iter_errors, deprecated and untyped, makes the member partly
    # unknown; the one-argument call used here is typed.
    errors = validator.iter_errors(plain(value))  # pyright: ignore[reportUnknownMemberType]
    return sorted(f"{error.json_path}: {error.message}" for error in errors)
