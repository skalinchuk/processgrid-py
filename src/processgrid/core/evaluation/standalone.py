"""Whether an output is valid against a schema that stands alone, as ``schema-validity`` reads it.

The dialect of the metric is JSON Schema 2020-12 standing alone (the specification's
``library/std/metrics.md``), and not the type profile of the positions an expression reads:

- numbers are exact: an ``int`` or a ``decimal.Decimal`` is never converted to a float, a number
  without a fractional part is an integer however it is written, and ``multipleOf`` is decided in
  exact arithmetic;
- ``format`` and the content keywords are annotations: no format is asserted;
- a ``pattern``, and a name of ``patternProperties``, is a regular expression of ECMA-262 read with
  the flag ``u`` (``processgrid.core.schema.ecma``); one that is not makes the schema not valid.

The caller has checked the schema against the meta-schema and its references (``metrics``).
"""

from collections.abc import Iterator
from decimal import Decimal
from typing import TypeGuard

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError

# The stub leaves one parameter of create untyped (version), which this module does not pass.
from jsonschema.validators import create  # pyright: ignore[reportUnknownVariableType]
from referencing import Registry
from referencing.exceptions import Unresolvable

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.schema.ecma import InvalidPatternError, translate
from processgrid.core.schema.validation import is_integral, is_multiple

_ONE = frozenset(
    {"additionalProperties", "unevaluatedProperties", "items", "unevaluatedItems", "contains"}
    | {"propertyNames", "not", "if", "then", "else", "contentSchema"}
)
_LISTS = frozenset({"allOf", "anyOf", "oneOf", "prefixItems"})
_MAPS = frozenset({"properties", "patternProperties", "$defs", "definitions", "dependentSchemas"})
"""Where a schema holds schemas, whose patterns are read as ECMA-262: the places the metric looks
its references up in (``metrics``)."""


def _translated(schema: JsonValue) -> JsonValue:
    return _translated_object(schema) if isinstance(schema, dict) else schema


def _translated_object(schema: JsonObject) -> JsonObject:
    """Return ``schema`` with every pattern and name of ``patternProperties`` translated for ``re``.

    ``InvalidPatternError`` when one is not a regular expression of ECMA-262.
    """
    result: JsonObject = {}
    for name, value in schema.items():
        if name in _ONE:
            result[name] = _translated(value)
        elif name in _LISTS and isinstance(value, list):
            result[name] = [_translated(item) for item in value]
        elif name in _MAPS and isinstance(value, dict):
            result[name] = {
                translate(key) if name == "patternProperties" else key: _translated(item)
                for key, item in value.items()
            }
        elif name == "pattern" and isinstance(value, str):
            result[name] = translate(value)
        else:
            result[name] = value
    return result


def _is_number(value: object) -> TypeGuard[int | Decimal]:
    return isinstance(value, int | Decimal) and not isinstance(value, bool)


def _integer_type(_checker: object, instance: object) -> bool:
    return _is_number(instance) and is_integral(instance)


def _multiple_of(
    _validator: object, step: object, instance: object, _schema: object
) -> Iterator[ValidationError]:
    if _is_number(instance) and _is_number(step) and not is_multiple(instance, step):
        yield ValidationError("not a multiple")  # pragma: no mutate - only validity is read


_Validator = create(
    meta_schema=Draft202012Validator.META_SCHEMA,
    validators={**Draft202012Validator.VALIDATORS, "multipleOf": _multiple_of},
    type_checker=Draft202012Validator.TYPE_CHECKER.redefine("integer", _integer_type),
)
"""JSON Schema 2020-12 with exact numbers; patterns are translated before it reads them."""


def admits(schema: JsonObject, value: JsonValue) -> bool:
    """Whether ``value`` is valid against ``schema``, a schema of the dialect that stands alone.

    A schema with a pattern that is not one of ECMA-262 admits nothing, whatever the value, and so
    do a reference that does not resolve and references that lead on for ever. A pattern of
    ECMA-262 that this engine cannot match raises ``UnsupportedPatternError``, which is not a
    verdict on the schema.
    """
    try:
        translated = _translated_object(schema)
    except InvalidPatternError:
        return False
    # No format checker: every format is an annotation.
    validator = _Validator(
        translated,
        # Nothing is fetched. The caller admits no schema with a reference outside it, so the
        # default registry would resolve nothing more: an empty one only makes that certain.
        registry=Registry(),  # pragma: no mutate - equivalent for the schemas the caller admits
    )
    try:
        # The stub types the instance as JSON with float numbers; the validator takes any
        # number, a Decimal included, and the type checker above decides it exactly.
        valid: bool = validator.is_valid(  # pyright: ignore[reportUnknownMemberType]
            value  # pyright: ignore[reportArgumentType]
        )
    except (Unresolvable, RecursionError):
        return False
    return valid
