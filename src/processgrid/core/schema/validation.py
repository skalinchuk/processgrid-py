"""Schema validation: a manifest, or any document of the specification, against its schema.

The schemas are the specification's own, handed in as data (``SchemaSet``): the core reads no file.
A value is validated with ``jsonschema`` as JSON Schema 2020-12 reads it, with three meanings that
the specification fixes where the library's own differ:

- numbers are exact: an ``int`` or a ``decimal.Decimal`` is never converted to a float, a number
  without a fractional part is an integer however it is written, and ``multipleOf`` is decided in
  exact arithmetic;
- ``pattern`` has the meaning the type profile gives it (``processgrid.core.schema.regex``);
- nothing is fetched: a reference resolves among the schemas of the set, by their ``$id``.

The failures are reduced to one diagnostic per mistake (``processgrid.core.schema.reduction``).
A manifest is validated against the schema its ``kind`` selects, and a document that names no kind
of manifest against the envelope, which reports what is wrong with it.
"""

import re
from collections.abc import Iterator, Mapping
from decimal import Decimal
from functools import lru_cache
from typing import TypeGuard

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError

# The stub leaves one parameter of create untyped (version), which this module does not pass.
from jsonschema.validators import create  # pyright: ignore[reportUnknownVariableType]
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012, Schema

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.diagnostics import Diagnostic
from processgrid.core.schema.reduction import FALSE_KEYWORD, DiagnosticTable, Reducer, data
from processgrid.core.schema.regex import PortablePattern, compile_portable

TABLE = "schemas/common/schema-diagnostics.json"
"""The path of the table of the codes of schema violations."""

INDEX = "schemas/index.json"
"""The path of the index of the schemas, by name."""

ENVELOPE = "schemas/common/envelope.schema.json"
"""The path of the schema of the envelope every manifest has."""

SCHEMA_SUFFIX = ".schema.json"

TOO_DEEP = "the document is nested too deeply to be validated"

_SINGLE = frozenset(
    {"additionalProperties", "unevaluatedProperties", "items", "unevaluatedItems", "contains"}
    | {"propertyNames", "not", "if", "then", "else", "contentSchema"}
)
_LISTS = frozenset({"allOf", "anyOf", "oneOf", "prefixItems"})
_MAPS = frozenset({"properties", "patternProperties", "$defs", "dependentSchemas"})
# Where the validator itself reports a ``false`` schema at the object or array that holds it.
_CLOSING = frozenset({"additionalProperties", "unevaluatedProperties", "items", "unevaluatedItems"})


def _digits(number: Decimal) -> tuple[int, int, int]:
    """Return a finite number as its coefficient, the number of its digits and its exponent."""
    _, digits, exponent = number.as_tuple()
    coefficient = int("".join(map(str, digits)))
    return coefficient, len(digits), int(exponent)


def is_integral(number: int | Decimal) -> bool:
    """Whether ``number`` has no fractional part, however it is written: ``1.0`` is integral."""
    # Rounding to an integer is exact whatever the precision of the decimal context.
    return isinstance(number, int) or number == number.to_integral_value()


def is_multiple(number: int | Decimal, step: int | Decimal) -> bool:
    """Whether ``number`` is an integer multiple of ``step`` (not zero), decided exactly."""
    value, length, exponent = _digits(Decimal(number))
    divisor, _, step_exponent = _digits(Decimal(step))
    if value == 0:
        return True
    shift = exponent - step_exponent
    if shift >= 0:  # pragma: no mutate - at a shift of 0 both ways compute value % divisor
        # value * 10**shift, without writing out a power of any size.
        power: int = pow(10, shift, divisor)  # pragma: no mutate - the modulus bounds the size only
        return value * power % divisor == 0
    # The value is below 10**-shift, so no multiple of divisor * 10**-shift but 0: and the power
    # is never written out, whatever its size.
    if -shift > length:  # pragma: no mutate - at equality the remainder is the value, never 0
        return False
    scale: int = 10**-shift
    return value % (divisor * scale) == 0


def _is_number(value: object) -> TypeGuard[int | Decimal]:
    return isinstance(value, int | Decimal) and not isinstance(value, bool)


def _integer_type(_checker: object, instance: object) -> bool:
    return _is_number(instance) and is_integral(instance)


def _multiple_of(
    _validator: object, step: object, instance: object, _schema: object
) -> Iterator[ValidationError]:
    if _is_number(instance) and _is_number(step) and step > 0 and not is_multiple(instance, step):
        yield ValidationError(f"{instance} is not a multiple of {step}")


@lru_cache(maxsize=1024)  # pragma: no mutate - the size of a cache changes no answer
def _compiled(pattern: str) -> PortablePattern:
    return compile_portable(pattern)


def _pattern(
    _validator: object, pattern: object, instance: object, _schema: object
) -> Iterator[ValidationError]:
    if (
        isinstance(instance, str)
        and isinstance(pattern, str)
        and not _compiled(pattern).search(instance)
    ):
        yield ValidationError(f"'{instance}' does not match '{pattern}'")


def _false(
    _validator: object, _value: object, _instance: object, _schema: object
) -> Iterator[ValidationError]:
    yield ValidationError("no value is allowed here")


_Validator = create(
    meta_schema=Draft202012Validator.META_SCHEMA,
    validators={
        **Draft202012Validator.VALIDATORS,
        "multipleOf": _multiple_of,
        "pattern": _pattern,
        FALSE_KEYWORD: _false,
    },
    type_checker=Draft202012Validator.TYPE_CHECKER.redefine("integer", _integer_type),
)
"""JSON Schema 2020-12 with exact numbers and portable patterns.

It is registered for no dialect: the prepared schemas have no ``$schema``, so that the validator
keeps this class wherever a reference leads, and no other user of the library is affected.
"""


def _prepare(schema: JsonValue, closing: bool = False) -> JsonValue:
    """Return a copy of ``schema`` for the validator: no ``$schema``, a ``false`` subschema marked.

    ``closing`` tells that the schema is the value of a keyword that reports a ``false`` schema at
    the object or array that holds it (``_CLOSING``).
    """
    if schema is False and not closing:
        return {FALSE_KEYWORD: True}  # pragma: no mutate - the value of the marker is not read
    if not isinstance(schema, dict):
        return schema
    prepared: JsonObject = {}
    for name, value in schema.items():
        if name == "$schema":
            continue
        if name in _SINGLE:
            prepared[name] = _prepare(value, name in _CLOSING)
        elif name in _LISTS and isinstance(value, list):
            prepared[name] = [_prepare(item) for item in value]
        elif name in _MAPS and isinstance(value, dict):
            prepared[name] = {key: _prepare(item) for key, item in value.items()}
        else:
            prepared[name] = value
    return prepared


def _kind_name(kind: str) -> str:
    """Return the name of a kind in the index of schemas: ``EvalSuite`` is ``eval-suite``."""
    return re.sub(r"(?<!^)(?=[A-Z])", "-", kind).lower()


class SchemaSet:
    """The schemas of the specification, prepared for validation and resolvable among themselves.

    ``files`` maps the path of each file of the specification (``schemas/process.schema.json``) to
    its data. Every ``*.schema.json`` is registered under its ``$id``; the table of schema
    diagnostics, the index of the schemas and the envelope must be among the files. A file that is
    missing or malformed is a defect of whoever loaded the files, refused with ``ValueError``.
    """

    def __init__(self, files: Mapping[str, JsonValue]) -> None:
        """Prepare every schema of ``files`` and read the table, the index and the kinds."""
        for required in (TABLE, INDEX, ENVELOPE):
            if required not in files:
                raise ValueError(f"the schemas lack {required}")
        self.table = DiagnosticTable.of(files[TABLE])
        self.schemas: dict[str, JsonObject] = {}
        resources: list[tuple[str, Resource[Schema]]] = []
        for path, content in files.items():
            if not path.endswith(SCHEMA_SUFFIX):
                continue
            prepared = _prepare(content)
            identifier = prepared.get("$id") if isinstance(prepared, dict) else None
            if not isinstance(prepared, dict) or not isinstance(identifier, str):
                raise ValueError(f"the schema {path} is not an object with an $id")
            self.schemas[path] = prepared
            resources.append((identifier, DRAFT202012.create_resource(prepared)))
        self.registry = Registry[Schema]().with_resources(resources).crawl()
        # The base URI of every schema object, so that a reference in it can be followed.
        self._bases: dict[int, str] = {}
        for schema in self.schemas.values():
            _record_bases(schema, str(schema["$id"]), self._bases)
        self.kinds = self._kinds(files[INDEX])

    def _kinds(self, index: JsonValue) -> dict[str, str]:
        """Return the schema of each kind the envelope names, by the index of the schemas."""
        definitions = self.schemas[ENVELOPE].get("$defs")
        kind = definitions.get("kind") if isinstance(definitions, dict) else None
        listed = kind.get("enum") if isinstance(kind, dict) else None
        if not isinstance(index, dict) or not isinstance(listed, list):
            raise ValueError("the index or the kinds of the envelope are malformed")
        kinds: dict[str, str] = {}
        for name in listed:
            path = index.get(_kind_name(str(name)))
            if not isinstance(path, str) or path not in self.schemas:
                raise ValueError(f"the index names no schema of the kind {name}")
            kinds[str(name)] = path
        return kinds

    def schema_of(self, manifest: JsonValue) -> str:
        """Return the path of the schema of ``manifest``: its kind's, or else the envelope."""
        kind = manifest.get("kind") if isinstance(manifest, dict) else None
        return self.kinds.get(kind, ENVELOPE) if isinstance(kind, str) else ENVELOPE

    def _follow(self, schema: JsonObject) -> JsonValue | None:
        """Return the schema the ``$ref`` of ``schema`` names; every reference is absolute here."""
        reference = schema.get("$ref")
        if not isinstance(reference, str):
            return None
        # Every schema object of the set has its base recorded when the set is made.
        base = self._bases[id(schema)]
        resolved = self.registry.resolver(base).lookup(reference)
        return data(resolved.contents)

    def validate(
        self, instance: JsonValue, path: str, *, source: str | None = None
    ) -> tuple[Diagnostic, ...]:
        """Return the diagnostics of ``instance`` against the schema at ``path``: none if valid."""
        schema = self.schemas[path]
        validator = _Validator(schema, registry=self.registry)
        reducer = Reducer(self.table, self._follow, source)
        try:
            # The stub types the instance as JSON with float numbers; the validator takes any
            # number, a Decimal included, and the type checker above decides it exactly.
            errors: list[ValidationError] = list(
                validator.iter_errors(  # pyright: ignore[reportUnknownMemberType]
                    instance  # pyright: ignore[reportArgumentType]
                )
            )
        except RecursionError:
            return (reducer.diagnostic(self.table.fallback, "", TOO_DEEP),)
        return reducer.reduce(errors)


def _record_bases(node: JsonValue, base: str, bases: dict[int, str]) -> None:
    """Record the base URI of every schema object below ``node``, which is under ``base``."""
    if isinstance(node, dict):
        bases[id(node)] = base
        for value in node.values():
            _record_bases(value, base, bases)
    elif isinstance(node, list):
        for value in node:
            _record_bases(value, base, bases)


def validate_manifest(
    manifest: JsonValue, *, schemas: SchemaSet, source: str | None = None
) -> tuple[Diagnostic, ...]:
    """Return the schema-level diagnostics of ``manifest``, one per mistake; none if it is valid.

    ``schemas`` holds the specification's schemas; ``source`` names the manifest's file in the
    diagnostics.
    """
    return schemas.validate(manifest, schemas.schema_of(manifest), source=source)
