"""Whether the value of a scope is valid against the schema the scope declares for it.

The value of a scope is converted to CEL by its type, which keeps only the kind of each value; the
bounds, ``const``, ``enum``, ``pattern``, ``format`` and every other assertion of the declared
schema are checked here, on the JSON value, before it is converted (``PGX306``). The schema means
what the type profile says: numbers are exact, ``pattern`` is a portable pattern, ``format`` is
asserted, and a reference (``#/$defs/...``) is resolved in the document that holds the schema.
"""

from collections.abc import Hashable, Iterator
from decimal import Decimal
from typing import TypeGuard, cast
from urllib.parse import quote

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError

# The stub leaves one parameter of create untyped (version), which this module does not pass.
from jsonschema.validators import create  # pyright: ignore[reportUnknownVariableType]
from referencing import Registry
from referencing.exceptions import Unresolvable
from referencing.jsonschema import DRAFT202012, Schema

from processgrid.core._json import JsonValue
from processgrid.core.schema.assignability.formats import FORMATS
from processgrid.core.schema.regex import compile_portable
from processgrid.core.schema.types import Type
from processgrid.core.schema.validation import is_integral, is_multiple

_DOCUMENT = "https://scope.invalid/document"
"""The name under which the document of a declared schema is registered, to resolve into it."""

_ROOT_ONLY = frozenset({"$schema", "$id"})
"""The keywords only the root of a schema document has; they would rename or redefine it."""

_STANDALONE_DROPPED = frozenset({"$schema"})
"""The keyword a schema that stands alone drops: the dialect is 2020-12 whatever it names."""


def _is_number(value: object) -> TypeGuard[int | Decimal]:
    return isinstance(value, int | Decimal) and not isinstance(value, bool)


def _integer_type(_checker: object, instance: object) -> bool:
    return _is_number(instance) and is_integral(instance)


def _multiple_of(
    _validator: object, step: object, instance: object, _schema: object
) -> Iterator[ValidationError]:
    if _is_number(instance) and _is_number(step) and not is_multiple(instance, step):
        yield ValidationError(
            f"{instance} is not a multiple of {step}"
        )  # pragma: no mutate - only validity is read


def _pattern(
    _validator: object, pattern: object, instance: object, _schema: object
) -> Iterator[ValidationError]:
    if (
        isinstance(instance, str)
        and isinstance(pattern, str)
        and not compile_portable(pattern).search(instance)
    ):
        yield ValidationError(
            f"'{instance}' does not match '{pattern}'"
        )  # pragma: no mutate - only validity is read


def _format(
    _validator: object, name: object, instance: object, _schema: object
) -> Iterator[ValidationError]:
    asserted = FORMATS.get(name) if isinstance(name, str) else None
    if isinstance(instance, str) and asserted is not None and not asserted(instance):
        yield ValidationError(
            f"'{instance}' is not a {name}"
        )  # pragma: no mutate - only validity is read


def _key(value: JsonValue) -> Hashable:
    """Return what is equal for two values exactly when they are equal as JSON data."""
    if isinstance(value, bool):
        # A boolean is never a number.
        return (bool, value)
    if isinstance(value, list):
        return (list, tuple(map(_key, value)))
    if isinstance(value, dict):
        return (dict, frozenset((name, _key(member)) for name, member in value.items()))
    return value


def _has_equal(items: list[JsonValue]) -> bool:
    return len(set(map(_key, items))) < len(items)


def _unique_items(
    _validator: object, unique: object, instance: object, _schema: object
) -> Iterator[ValidationError]:
    # The library compares every two items that it cannot sort, which takes the square of the time.
    if unique is True and isinstance(instance, list):
        items = cast("list[JsonValue]", instance)  # pragma: no mutate - for the checkers only
        if _has_equal(items):
            yield ValidationError("two items are equal")  # pragma: no mutate - only validity counts


_Validator = create(
    meta_schema=Draft202012Validator.META_SCHEMA,
    validators={
        **Draft202012Validator.VALIDATORS,
        "multipleOf": _multiple_of,
        "pattern": _pattern,
        "format": _format,
        "uniqueItems": _unique_items,
    },
    type_checker=Draft202012Validator.TYPE_CHECKER.redefine("integer", _integer_type),
)
"""JSON Schema 2020-12 with exact numbers, portable patterns and asserted formats."""


class Declared:
    """The schema at a position, ready to tell the values it admits."""

    def __init__(self, position: Type, *, standalone: bool = False) -> None:
        """Register the document of ``position``, so that its references resolve within it.

        With ``standalone``, the document is a schema that stands alone: its root keeps its
        ``$id``, which is then the base against which its references resolve.
        """
        document = position.document
        pointer = position.pointer
        contents: dict[str, JsonValue]
        if isinstance(document, dict):
            dropped = _STANDALONE_DROPPED if standalone else _ROOT_ONLY
            contents = {name: value for name, value in document.items() if name not in dropped}
        else:
            # A document that is not an object has no definitions to refer to: it is held in one.
            wrapped: dict[str, JsonValue] = {"document": document}
            contents, pointer = wrapped, "/document" + pointer
        registry = Registry[Schema]().with_resource(
            _DOCUMENT, DRAFT202012.create_resource(contents)
        )
        reference = f"{_DOCUMENT}#{quote(pointer)}"
        self._validator = _Validator({"$ref": reference}, registry=registry)

    def admits(self, value: JsonValue) -> bool:
        """Whether ``value`` is valid against the schema.

        A schema whose references do not resolve, or lead on for ever, admits nothing: the type
        profile rejects such a schema before an expression reads it. A ``pattern`` that the value
        must match and whose program is beyond the bound of this engine is neither: it raises
        ``PatternTooLargeError``.
        """
        try:
            # The stub types the instance as JSON with float numbers; the validator takes any
            # number, a Decimal included, and the type checker above decides it exactly.
            valid: bool = self._validator.is_valid(  # pyright: ignore[reportUnknownMemberType]
                value  # pyright: ignore[reportArgumentType]
            )
        except (Unresolvable, RecursionError):
            return False
        return valid
