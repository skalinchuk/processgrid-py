"""Schema validation: a manifest, or any document of the specification, against its schema.

The schemas are the specification's own, handed in as data (``SchemaSet``): the core reads no file.
A value is validated with ``jsonschema`` as JSON Schema 2020-12 reads it, with three meanings that
the specification fixes where the library's own differ:

- numbers are exact: an ``int`` or a ``decimal.Decimal`` is never converted to a float, a number
  without a fractional part is an integer however it is written, and ``multipleOf`` is decided in
  exact arithmetic;
- ``pattern`` has the meaning the type profile gives it (``processgrid.core.schema.regex``);
- ``format`` is asserted: a string that does not have a recognised format is invalid
  (``processgrid.core.schema.assignability.formats``);
- nothing is fetched: a reference resolves among the schemas of the set, by their ``$id``; a
  reference that the validation reaches and that cannot be resolved, or whose references lead on
  for ever without reaching a schema, leaves the document undecided: it has the one diagnostic of
  ``$ref`` at the root and no other.

The failures are reduced to one diagnostic per mistake (``processgrid.core.schema.reduction``).
A manifest is validated against the schema its ``kind`` selects, and a document that names no kind
of manifest against the envelope, which reports what is wrong with it.

A manifest that is valid under its schema is then checked at every type position, the members
whose schema refers to ``type-reference.schema.json``, by the rules of the type profile that its
meta-schema cannot express (``processgrid.core.schema.profile``).
"""

import re
from collections.abc import Iterator, Mapping
from decimal import Decimal
from functools import lru_cache
from typing import NoReturn, TypeGuard

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError

# The stub leaves one parameter of create untyped (version), which this module does not pass.
from jsonschema.validators import create  # pyright: ignore[reportUnknownVariableType]
from referencing import Registry, Resource
from referencing.exceptions import Unresolvable
from referencing.jsonschema import DRAFT202012, Schema

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.diagnostics import Diagnostic, child
from processgrid.core.schema.assignability.formats import FORMATS
from processgrid.core.schema.assignability.values import significand
from processgrid.core.schema.profile import check_profile
from processgrid.core.schema.reduction import FALSE_KEYWORD, DiagnosticTable, Reducer, data
from processgrid.core.schema.regex import PatternTooLargeError, PortablePattern, compile_portable
from processgrid.core.schema.types import Type

TABLE = "schemas/common/schema-diagnostics.json"
"""The path of the table of the codes of schema violations."""

INDEX = "schemas/index.json"
"""The path of the index of the schemas, by name."""

ENVELOPE = "schemas/common/envelope.schema.json"
"""The path of the schema of the envelope every manifest has."""

TYPE_REFERENCE = "schemas/common/type-reference.schema.json"
"""The path of the schema every type position of a manifest refers to."""

SCHEMA_SUFFIX = ".schema.json"

TOO_DEEP = "the document is nested too deeply to be validated"

UNRESOLVED = "a reference of the schema cannot be resolved or never reaches a schema"

ENDLESS_KEYWORD = "processgridEndless"
"""The keyword that replaces the ``$ref`` of a schema whose references lead on for ever: the
validator would recurse until it ran out of stack, and reports it as a reference not resolved."""

_SINGLE = frozenset(
    {"additionalProperties", "unevaluatedProperties", "items", "unevaluatedItems", "contains"}
    | {"propertyNames", "not", "if", "then", "else", "contentSchema"}
)
_LISTS = frozenset({"allOf", "anyOf", "oneOf", "prefixItems"})
_MAPS = frozenset({"properties", "patternProperties", "$defs", "dependentSchemas"})
# Where the validator itself reports a ``false`` schema at the object or array that holds it.
_CLOSING = frozenset({"additionalProperties", "unevaluatedProperties", "items", "unevaluatedItems"})


def is_integral(number: int | Decimal) -> bool:
    """Whether ``number`` has no fractional part, however it is written: ``1.0`` is integral."""
    # Rounding to an integer is exact whatever the precision of the decimal context.
    return isinstance(number, int) or number == number.to_integral_value()


def is_multiple(number: int | Decimal, step: int | Decimal) -> bool:
    """Whether ``number`` is an integer multiple of ``step`` (not zero), decided exactly."""
    # Without their insignificant zeroes, so that the work is that of the values, however they
    # are written: the value is its coefficient times 10**exponent, the step likewise.
    value, _, exponent = significand(Decimal(number))
    divisor, _, step_exponent = significand(Decimal(step))
    if value == 0:
        return True
    shift = exponent - step_exponent
    if shift < 0:
        # A multiple of divisor * 10**-shift is a multiple of 10, and a coefficient without
        # insignificant zeroes is not one.
        return False
    # value * 10**shift, without writing out a power of any size.
    power: int = pow(10, shift, divisor)  # pragma: no mutate - the modulus bounds the size only
    return value * power % divisor == 0


def _is_number(value: object) -> TypeGuard[int | Decimal]:
    return isinstance(value, int | Decimal) and not isinstance(value, bool)


def _decimal(value: JsonValue) -> JsonValue:
    """Return ``value`` with every integer an exact ``Decimal`` of the same value.

    The validator writes the value it rejects into its message as Python does, and the interpreter
    refuses to write an int of more digits than its limit; it writes a ``Decimal`` of any size. The
    value is the same, and an integral ``Decimal`` is an ``integer`` here.
    """
    if isinstance(value, list):
        return [_decimal(item) for item in value]
    if isinstance(value, dict):
        return {name: _decimal(item) for name, item in value.items()}
    if isinstance(value, int) and not isinstance(value, bool):
        return Decimal(value)
    return value


# The messages of the keywords below are never read: the reduction writes what a keyword found
# (``reduction.detail``), so they are left unmutated as "unread".


def _integer_type(_checker: object, instance: object) -> bool:
    return _is_number(instance) and is_integral(instance)


def _multiple_of(
    _validator: object, step: object, instance: object, _schema: object
) -> Iterator[ValidationError]:
    if _is_number(instance) and _is_number(step) and step > 0 and not is_multiple(instance, step):
        yield ValidationError(f"{instance} is not a multiple")  # pragma: no mutate - unread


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
        yield ValidationError(f"'{instance}' does not match")  # pragma: no mutate - unread


def _format(
    _validator: object, name: object, instance: object, _schema: object
) -> Iterator[ValidationError]:
    # A format that is not recognised is the meta-schema's to reject; here it asserts nothing.
    asserted = FORMATS.get(name) if isinstance(name, str) else None
    if isinstance(instance, str) and asserted is not None and not asserted(instance):
        yield ValidationError(f"'{instance}' is not a {name}")  # pragma: no mutate - unread


class _EndlessReferenceError(Exception):
    """The validation reached a schema whose references lead on for ever without reaching one."""


def _endless(_validator: object, _value: object, _instance: object, _schema: object) -> NoReturn:
    raise _EndlessReferenceError


def _false(
    _validator: object, _value: object, _instance: object, _schema: object
) -> Iterator[ValidationError]:
    yield ValidationError("no value is allowed here")  # pragma: no mutate - unread


_Validator = create(
    meta_schema=Draft202012Validator.META_SCHEMA,
    validators={
        **Draft202012Validator.VALIDATORS,
        "multipleOf": _multiple_of,
        "pattern": _pattern,
        "format": _format,
        FALSE_KEYWORD: _false,
        ENDLESS_KEYWORD: _endless,
    },
    type_checker=Draft202012Validator.TYPE_CHECKER.redefine("integer", _integer_type),
)
"""JSON Schema 2020-12 with exact numbers, portable patterns and asserted formats.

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
        for required in (TABLE, INDEX, ENVELOPE, TYPE_REFERENCE):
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
        # The base URI of every schema object and its pointer there, so that a reference in it can
        # be followed and the object itself named by a URI.
        self._bases: dict[int, str] = {}
        self._pointers: dict[int, str] = {}
        for schema in self.schemas.values():
            _record_bases(schema, str(schema["$id"]), self._bases, self._pointers)
        nodes = [node for schema in self.schemas.values() for node in _schema_objects(schema)]
        for node in [node for node in nodes if self._leads_on_for_ever(node)]:
            del node["$ref"]
            node[ENDLESS_KEYWORD] = True  # pragma: no mutate - the value of the marker is not read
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

    def _evidence(self, schema: JsonObject) -> JsonValue | None:
        """Return the schema the ``$ref`` of ``schema`` names, ``None`` if it cannot be resolved.

        The reduction reads the schemas of a union's branches for their discriminators, also where
        the validation did not reach them; a reference that cannot be resolved there is no evidence
        of a discriminator, and the failures the validation found are reduced as they are.
        """
        try:
            return self._follow(schema)
        except Unresolvable:
            return None

    def _leads_on_for_ever(self, schema: JsonObject) -> bool:
        """Whether following the ``$ref`` of ``schema``, and of each schema it names, comes back.

        A chain longer than the number of objects of the set comes back to one of them. A
        reference that cannot be resolved ends the chain: it is reported where it is reached.
        """
        current: JsonValue | None = schema
        for _ in self._bases:
            if not isinstance(current, dict):
                return False
            try:
                current = self._follow(current)
            except Unresolvable:
                # Either answer gives the one diagnostic of an unresolved reference where the
                # chain is reached: marked as endless, or left to fail when it is resolved.
                return False  # pragma: no mutate - equivalent, as the comment above says
        return True

    def validate(
        self, instance: JsonValue, path: str, *, source: str | None = None
    ) -> tuple[Diagnostic, ...]:
        """Return the diagnostics of ``instance`` against the schema at ``path``: none if valid."""
        schema = self.schemas[path]
        validator = _Validator(schema, registry=self.registry)
        reducer = Reducer(self.table, self._evidence, source)
        try:
            # The stub types the instance as JSON with float numbers; the validator takes any
            # number, a Decimal included, and the type checker above decides it exactly.
            errors: list[ValidationError] = list(
                validator.iter_errors(  # pyright: ignore[reportUnknownMemberType]
                    _decimal(instance)  # pyright: ignore[reportArgumentType]
                )
            )
        except RecursionError:
            return (reducer.diagnostic(self.table.fallback, "", TOO_DEEP),)
        except (Unresolvable, _EndlessReferenceError):
            return (reducer.diagnostic(self.table.code_for("$ref"), "", UNRESOLVED),)
        return reducer.reduce(errors)

    def validate_value(
        self, instance: JsonValue, documents: Mapping[str, JsonValue], uri: str
    ) -> tuple[Diagnostic, ...] | None:
        """Return the diagnostics of ``instance`` against a type of a manifest: none if valid.

        The type is not one of the set: it is the document ``documents[uri]``, and every other
        document of ``documents`` is a schema its references may reach, each by its absolute URI,
        so that a relative reference resolves against the URI of the document that holds it. The
        diagnostics are reduced as those of a manifest are, with pointers into ``instance``.
        ``None`` when the validation cannot be decided: a reference that does not resolve,
        references that lead on for ever, or a ``pattern`` to match whose program is beyond the
        bound of this engine (``processgrid.core.schema.regex.MAX_PROGRAM``).
        """
        prepared: dict[str, JsonObject | bool] = {}
        for name, document in documents.items():
            schema = _prepare(document)
            if isinstance(schema, bool):
                prepared[name] = schema
            elif isinstance(schema, dict):
                # A document is given its URI, the base of the references it holds.
                prepared[name] = {**schema, "$id": name}
            else:
                return None
        registry = Registry[Schema]().with_resources(
            (name, DRAFT202012.create_resource(schema)) for name, schema in prepared.items()
        )
        bases: dict[int, str] = {}
        for name, schema in prepared.items():
            _record_bases(schema, name, bases, {})

        def follow(schema: JsonObject) -> JsonValue | None:
            reference = schema.get("$ref")
            if not isinstance(reference, str):
                return None
            try:
                found = registry.resolver(bases[id(schema)]).lookup(reference)
            except Unresolvable:
                return None
            return data(found.contents)

        validator = _Validator(prepared[uri], registry=registry)
        try:
            # As in ``validate``: the stub types the instance as JSON with float numbers.
            errors: list[ValidationError] = list(
                validator.iter_errors(  # pyright: ignore[reportUnknownMemberType]
                    _decimal(instance)  # pyright: ignore[reportArgumentType]
                )
            )
        except (RecursionError, Unresolvable, PatternTooLargeError):
            return None
        return Reducer(self.table, follow, None).reduce(errors)

    def _uri(self, schema: JsonObject) -> str:
        """Return the URI that names the schema object ``schema`` of the set."""
        return f"{self._bases[id(schema)]}#{self._pointers[id(schema)]}"

    def type_positions(self, instance: JsonValue, path: str) -> tuple[str, ...]:
        """Return the pointer of every type position of ``instance``, in the order of the document.

        A type position is a value whose schema, by the schema at ``path``, refers to
        ``type-reference.schema.json``. The instance must be valid under that schema; a branch of
        a union counts where the value is valid under it.
        """
        found: list[str] = []
        self._positions(self.schemas[path], instance, "", found)
        return tuple(found)

    def _positions(self, schema: JsonValue, value: JsonValue, at: str, found: list[str]) -> None:
        if not isinstance(schema, dict):
            return
        # A reference the validation of the valid instance did not need (the schema of a member
        # that ``patternProperties`` admits as well) may not resolve: then nothing is below it.
        target = self._evidence(schema)
        if target is self.schemas[TYPE_REFERENCE]:
            found.append(at)
            return
        self._positions(target, value, at, found)
        branches = schema.get("anyOf")
        for branch in branches if isinstance(branches, list) else []:
            if isinstance(branch, dict) and self._valid(value, branch):
                self._positions(branch, value, at, found)
        if isinstance(value, dict):
            properties = schema.get("properties")
            declared = properties if isinstance(properties, dict) else {}
            others = schema.get("additionalProperties")
            for name, member in value.items():
                below = declared.get(name, others)
                self._positions(below, member, child(at, name), found)
        items = schema.get("items")
        if isinstance(value, list):
            for index, item in enumerate(value):
                self._positions(items, item, child(at, index), found)

    def _valid(self, value: JsonValue, schema: JsonObject) -> bool:
        """Whether ``value`` is valid under ``schema``, an object of the set."""
        validator = _Validator({"$ref": self._uri(schema)}, registry=self.registry)
        # The stub leaves the instance's type partly unknown and types it as JSON with float
        # numbers; the validator takes any JSON data, a Decimal included (see ``validate``).
        try:
            valid: bool = validator.is_valid(  # pyright: ignore[reportUnknownMemberType]
                value  # pyright: ignore[reportArgumentType]
            )
        except (Unresolvable, _EndlessReferenceError):
            # The validation of the whole instance stopped at an earlier branch of the union and
            # never reached this reference: a branch it leaves undecided holds no type position.
            return False
        return valid


def _record_bases(
    node: JsonValue, base: str, bases: dict[int, str], pointers: dict[int, str], at: str = ""
) -> None:
    """Record the base URI of every schema object below ``node``, which is at ``at`` in ``base``."""
    if isinstance(node, dict):
        bases[id(node)] = base
        pointers[id(node)] = at
        for name, value in node.items():
            _record_bases(value, base, bases, pointers, child(at, name))
    elif isinstance(node, list):
        for index, value in enumerate(node):
            _record_bases(value, base, bases, pointers, child(at, index))


def _schema_objects(schema: JsonValue) -> Iterator[JsonObject]:
    """Yield ``schema`` and every schema object inside it, never the data a keyword holds."""
    if not isinstance(schema, dict):
        return
    yield schema
    for name, value in schema.items():
        if name in _SINGLE:
            yield from _schema_objects(value)
        elif name in _LISTS and isinstance(value, list):
            for item in value:
                yield from _schema_objects(item)
        elif name in _MAPS and isinstance(value, dict):
            for item in value.values():
                yield from _schema_objects(item)


def validate_manifest(
    manifest: JsonValue, *, schemas: SchemaSet, source: str | None = None
) -> tuple[Diagnostic, ...]:
    """Return the schema-level diagnostics of ``manifest``, one per mistake; none if it is valid.

    ``schemas`` holds the specification's schemas; ``source`` names the manifest's file in the
    diagnostics.
    """
    return schemas.validate(manifest, schemas.schema_of(manifest), source=source)


def check_types(
    manifest: JsonValue, *, schemas: SchemaSet, source: str | None = None
) -> tuple[Diagnostic, ...]:
    """Return the violations of the type profile at every type position of ``manifest``.

    ``manifest`` must be valid under its schema (``validate_manifest`` reports nothing). The value
    of each type position is the root of its schema; a diagnostic is at its pointer in the manifest.
    """
    return tuple(
        diagnostic
        for at in schemas.type_positions(manifest, schemas.schema_of(manifest))
        for diagnostic in check_profile(Type(Type(manifest, at).schema), at=at, source=source)
    )
