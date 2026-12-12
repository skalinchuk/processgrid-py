"""The rules of the type profile that its meta-schema cannot express (``PGV004`` to ``PGV011``).

A schema written in a manifest is a profile schema when it is valid under the profile's
meta-schema, which schema validation checks (``processgrid.core.schema.validation``, with the
codes of the area ``S``), and satisfies the rules of the specification's
``profiles/json-schema-profile.md`` that no JSON Schema can express, which ``check_profile`` checks
here: every pattern is portable, every union is disjoint and discriminated, every reference
resolves, every recursion is guarded, every required name is declared, every literal has the
declared type, the bounds admit a value, and ``items: false`` stands only beside ``prefixItems``.

The schema is a ``Type``: its document is the root of the schema, the value of the type position,
against which ``#/$defs/<name>`` resolves. A reference to a schema file of the package needs the
package and is left to the caller. A value that the meta-schema rejects (a ``type`` that is not a
type name, a ``minLength`` that is not a count) is skipped here: schema validation reports it.
"""

import re
from collections.abc import Iterator
from decimal import Decimal
from fractions import Fraction

from processgrid.core._json import JsonValue, json_equal
from processgrid.core.diagnostics import Diagnostic, Fix, Span, child, split
from processgrid.core.schema.regex import parse_portable
from processgrid.core.schema.regex_syntax import NotPortableError
from processgrid.core.schema.types import NoSchemaError, Type

PATTERN_NOT_PORTABLE = "PGV004"
"""A pattern is not in the portable subset. At the pattern, with a span at the construct."""

UNION_NOT_DISCRIMINATED = "PGV005"
"""A union's branches are not disjoint, or its object branches are not discriminated."""

REFERENCE_UNRESOLVED = "PGV006"
"""A reference names no schema. At the ``$ref``."""

RECURSION_NOT_GUARDED = "PGV007"
"""A cycle of references passes through no constructor. At the ``$ref`` that closes it."""

REQUIRED_NOT_DECLARED = "PGV008"
"""A name in ``required`` is not declared in ``properties``. At the item of ``required``."""

LITERAL_OF_ANOTHER_TYPE = "PGV009"
"""A ``const`` or ``enum`` value is not of the declared type, or ``const`` is not in ``enum``."""

BOUNDS_ADMIT_NOTHING = "PGV010"
"""The bounds of a schema admit no value. At the schema."""

ITEMS_FALSE_WITHOUT_PREFIX = "PGV011"
"""``items: false`` without ``prefixItems``. At the ``items``."""

EVERY_TYPE = frozenset({"null", "boolean", "string", "number", "integer", "array", "object"})
"""The type set of ``{}``; ``number`` stands for the numbers that are not integers."""

_DEFINITION = re.compile(r"#/\$defs/([^/]+)")

# The largest power of ten a bound or a step may have for the search of a multiple between the
# bounds; beyond it the integers of the exact arithmetic would grow without use.
_MAX_EXPONENT = 1000  # pragma: no mutate - a nearby limit refuses no profile schema of use

type _Schema = dict[str, JsonValue]


def _value_kind(value: JsonValue) -> str:
    """Return the member of a type set that ``value`` belongs to."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, str):
        return "string"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, Decimal):
        return "integer" if value == value.to_integral_value() else "number"
    return "array" if isinstance(value, list) else "object"


def _declared(schema: _Schema) -> frozenset[str] | None:
    """Return the type set ``type`` declares, ``number`` with the integers; ``None``: none."""
    value = schema.get("type")
    names = [value] if isinstance(value, str) else value
    if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
        return None
    declared = {str(name) for name in names}
    if "number" in declared:
        declared.add("integer")
    return frozenset(declared)


def _literals(schema: _Schema) -> list[JsonValue] | None:
    """Return the values ``const`` and ``enum`` allow; ``None`` when the schema has neither."""
    if "const" in schema:
        return [schema["const"]]
    listed = schema.get("enum")
    return listed if isinstance(listed, list) else None


def _type_set(position: Type, seen: frozenset[str] = frozenset()) -> frozenset[str] | None:
    """Return the type set of the schema at ``position``; ``None``: a reference is unresolved."""
    try:
        target = position.follow()
    except NoSchemaError:
        return None
    schema = target.schema
    if not isinstance(schema, dict) or target.pointer in seen:
        return None
    for keyword in ("anyOf", "oneOf"):
        branches = schema.get(keyword)
        if isinstance(branches, list):
            sets = [
                _type_set(target.child(keyword, index), seen | {target.pointer})
                for index in range(len(branches))
            ]
            if any(found is None for found in sets):
                return None
            return frozenset[str]().union(*(found for found in sets if found is not None))
    declared = _declared(schema)
    literals = _literals(schema)
    kinds = None if literals is None else frozenset(_value_kind(value) for value in literals)
    if declared is None:
        return EVERY_TYPE if kinds is None else kinds
    return declared if kinds is None else kinds & declared


def _members(value: JsonValue) -> _Schema:
    """Return an object as it is, any other value as the empty object."""
    return value if isinstance(value, dict) else {}


def _fixed_value(branch: Type, name: str) -> tuple[JsonValue] | None:
    """Return the ``const`` a branch fixes its required, declared property ``name`` to."""
    schema = _members(branch.schema)
    required = schema.get("required")
    properties = schema.get("properties")
    if not (isinstance(required, list) and name in required and isinstance(properties, dict)):
        return None
    if name not in properties:
        return None
    try:
        declared = branch.child("properties", name).follow().schema
    except NoSchemaError:
        return None
    return (declared["const"],) if isinstance(declared, dict) and "const" in declared else None


def _discriminated(branches: list[Type]) -> bool:
    """Whether a property is required by every branch and fixed by distinct ``const`` values."""
    names: set[str] = set()
    for branch in branches:
        required = _as_list(_members(branch.schema).get("required"))
        names.update(name for name in required if isinstance(name, str))
    for name in sorted(names):
        values = [_fixed_value(branch, name) for branch in branches]
        fixed = [value[0] for value in values if value is not None]
        if len(fixed) == len(branches) and not any(
            json_equal(fixed[i], fixed[j]) for i in range(len(fixed)) for j in range(i)
        ):
            return True
    return False


def union_problem(union: Type) -> str | None:
    """Why the union at ``union`` (an ``anyOf`` or ``oneOf`` list) is not allowed, or ``None``."""
    branches = [union.child(index) for index in range(len(_as_list(union.schema)))]
    sets = [_type_set(branch) for branch in branches]
    known = [found for found in sets if found is not None]
    if len(known) != len(sets):
        return None
    for i, first in enumerate(known):
        for second in known[:i]:
            common = (first & second) - {"object"}
            if common:
                return f"two branches admit the same type ({', '.join(sorted(common))})"
    objects = [index for index, found in enumerate(known) if "object" in found]
    if len(objects) < 2:
        return None
    if any(known[index] != frozenset({"object"}) for index in objects):
        return "a branch that admits objects admits other values too"
    followed = [branches[index].follow() for index in objects]
    if not _discriminated(followed):
        return (
            "no property is required by every object branch and fixed by const to distinct values"
        )
    return None


def _shown(value: JsonValue) -> str:
    """Return a scalar as a message shows it: a string in quotes, any other as JSON text."""
    if isinstance(value, str):
        return f"'{value}'"
    if value is None or isinstance(value, bool):
        return {None: "null", True: "true", False: "false"}[value]
    return str(value)


def _as_list(value: JsonValue) -> list[JsonValue]:
    return value if isinstance(value, list) else []


def _count(value: JsonValue) -> int | Decimal | None:
    """Return a count such as ``minLength``, a non-negative integer; ``None`` if it is none."""
    number = _number(value)
    if number is None or number < 0 or _value_kind(number) != "integer":
        return None
    return number


def _number(value: JsonValue) -> int | Decimal | None:
    if isinstance(value, bool) or not isinstance(value, int | Decimal):
        return None
    return value


def _exact(value: int | Decimal) -> Fraction | None:
    """Return the value as a fraction; ``None`` when its exponent is too large to search with."""
    if isinstance(value, Decimal) and abs(value.adjusted()) > _MAX_EXPONENT:
        return None
    return Fraction(value)


def _step(schema: _Schema) -> Fraction | None:
    """Return the step of every value: ``multipleOf``, 1 for integers; ``None``: no step."""
    written = schema.get("type")
    integer = written == "integer" or "integer" in _as_list(written)
    given = _number(schema.get("multipleOf"))
    step = _exact(given) if given is not None and given > 0 else None
    if step is None:
        return Fraction(1) if integer else None
    # The integers that are multiples of p/q (in lowest terms) are the multiples of p.
    return Fraction(step.numerator) if integer else step


def _numbers_admit_nothing(schema: _Schema) -> bool:
    """Whether the bounds of a number schema, with its step, admit no value."""
    lows = [(v, k == "exclusiveMinimum") for k in ("minimum", "exclusiveMinimum")
            if (v := _number(schema.get(k))) is not None]  # fmt: skip
    highs = [(v, k == "exclusiveMaximum") for k in ("maximum", "exclusiveMaximum")
             if (v := _number(schema.get(k))) is not None]  # fmt: skip
    if not lows or not highs:
        return False
    low = max(value for value, _ in lows)
    high = min(value for value, _ in highs)
    above = any(exclusive and value == low for value, exclusive in lows)
    below = any(exclusive and value == high for value, exclusive in highs)
    if low > high or (low == high and (above or below)):
        return True
    step = _step(schema)
    low_exact, high_exact = _exact(low), _exact(high)
    if step is None or low_exact is None or high_exact is None:
        return False
    first = -((-low_exact) // step) * step
    if above and first == low_exact:
        first += step
    return first > high_exact or (below and first == high_exact)


def _bound_problem(schema: _Schema) -> str | None:
    """Why the bounds of ``schema`` admit no value, or ``None``."""
    declared = _declared(schema) or frozenset()
    # ``_declared`` puts the integers in every type set that has the numbers.
    if "integer" in declared and _numbers_admit_nothing(schema):
        return "no number lies between the bounds"
    for low, high in (("minLength", "maxLength"), ("minItems", "maxItems")):
        least, most = _count(schema.get(low)), _count(schema.get(high))
        if least is not None and most is not None and least > most:
            return f"{low} is greater than {high}"
    prefix = schema.get("prefixItems")
    least = _count(schema.get("minItems"))
    if (
        schema.get("items") is False
        and isinstance(prefix, list)
        and least is not None
        and least > len(prefix)
    ):
        return f"minItems asks for more than the {len(prefix)} items the tuple has"
    return None


class _Checker:
    """One walk over a schema document, collecting its violations in document order."""

    def __init__(self, root: Type, at: str, source: str | None) -> None:
        self.root = root
        self.at = at
        self.source = source
        self.found: dict[tuple[str, str], Diagnostic] = {}

    def add(
        self,
        code: str,
        pointer: str,
        message: str,
        fix: str,
        span: Span | None = None,
    ) -> None:
        where = self.at + pointer
        self.found.setdefault(
            (code, where),
            Diagnostic(
                code=code,
                severity="error",
                pointer=where,
                message=message,
                source=self.source,
                span=span,
                fix=Fix(fix),
            ),
        )

    def schemas(self, position: Type) -> Iterator[Type]:
        """Yield ``position`` and every schema below it, in document order."""
        yield position
        schema = position.schema
        if not isinstance(schema, dict):
            return
        for keyword, value in schema.items():
            if keyword in ("properties", "$defs") and isinstance(value, dict):
                for name in value:
                    yield from self.schemas(position.child(keyword, name))
            elif keyword in ("anyOf", "oneOf", "prefixItems") and isinstance(value, list):
                for index in range(len(value)):
                    yield from self.schemas(position.child(keyword, index))
            elif keyword in ("items", "additionalProperties", "propertyNames") and isinstance(
                value, dict
            ):
                yield from self.schemas(position.child(keyword))

    def check(self) -> tuple[Diagnostic, ...]:
        for position in self.schemas(self.root):
            schema = position.schema
            if isinstance(schema, dict):
                self.check_schema(position, schema)
        self.recursion()
        return tuple(self.found.values())

    def check_schema(self, position: Type, schema: _Schema) -> None:
        pointer = position.pointer
        pattern = schema.get("pattern")
        if isinstance(pattern, str):
            self.pattern(pattern, child(pointer, "pattern"))
        for keyword in ("anyOf", "oneOf"):
            if isinstance(schema.get(keyword), list):
                reason = union_problem(position.child(keyword))
                if reason is not None:
                    self.add(
                        UNION_NOT_DISCRIMINATED,
                        child(pointer, keyword),
                        f"The union is not discriminated: {reason}.",
                        "Give every object branch a required property such as 'kind' fixed to "
                        "a distinct constant.",
                    )
        reference = schema.get("$ref")
        if isinstance(reference, str):
            self.reference(position, reference)
        self.required(schema, pointer)
        self.literals(schema, pointer)
        problem = _bound_problem(schema)
        if problem is not None:
            self.add(
                BOUNDS_ADMIT_NOTHING,
                pointer,
                f"The bounds admit no value: {problem}.",
                "Widen the bounds so that at least one value satisfies them.",
            )
        if schema.get("items") is False and "prefixItems" not in schema:
            self.add(
                ITEMS_FALSE_WITHOUT_PREFIX,
                child(pointer, "items"),
                "'items: false' without 'prefixItems' admits only the empty array.",
                "Write 'maxItems: 0', or add 'prefixItems'.",
            )

    def pattern(self, pattern: str, pointer: str) -> None:
        try:
            parse_portable(pattern)
        except NotPortableError as error:
            start = error.position
            end = min(start + 1, len(pattern))
            construct = pattern[start:end]
            self.add(
                PATTERN_NOT_PORTABLE,
                pointer,
                "The pattern is not in the portable subset of regular expressions: "
                f"{error.reason}.",
                f"Rewrite '{construct}' with the constructs of the portable subset.",
                Span(start, end),
            )

    def reference(self, position: Type, reference: str) -> None:
        if not reference.startswith("#"):
            return
        if not self.resolves(reference[1:]):
            candidates = ", ".join(sorted(self.definitions())) or "none"
            self.add(
                REFERENCE_UNRESOLVED,
                child(position.pointer, "$ref"),
                f"The reference '{reference}' does not resolve: no schema is there.",
                f"Name a definition that exists: {candidates}.",
            )

    def resolves(self, pointer: str) -> bool:
        """Whether the in-document ``pointer`` leads to a schema object."""
        try:
            return isinstance(Type(self.root.document, pointer).schema, dict)
        except (NoSchemaError, ValueError):
            return False

    def required(self, schema: _Schema, pointer: str) -> None:
        names = schema.get("required")
        declared = schema.get("properties", {})
        if not isinstance(names, list) or not isinstance(declared, dict):
            return
        if isinstance(schema.get("additionalProperties"), dict):
            return
        for index, name in enumerate(names):
            if isinstance(name, str) and name not in declared:
                self.add(
                    REQUIRED_NOT_DECLARED,
                    child(child(pointer, "required"), index),
                    f"'{name}' is required but not declared in properties.",
                    f"Declare '{name}' in properties, or remove it from required.",
                )

    def literals(self, schema: _Schema, pointer: str) -> None:
        declared = _declared(schema)
        written = schema.get("type")
        type_text = " or ".join(map(str, written)) if isinstance(written, list) else str(written)
        places: list[tuple[str, JsonValue]] = []
        if "const" in schema:
            places.append((child(pointer, "const"), schema["const"]))
        listed = schema.get("enum")
        if isinstance(listed, list):
            enum = child(pointer, "enum")
            places.extend((child(enum, index), value) for index, value in enumerate(listed))
        for where, value in places:
            if declared is not None and _value_kind(value) not in declared:
                self.add(
                    LITERAL_OF_ANOTHER_TYPE,
                    where,
                    f"The value {_shown(value)} is not of the declared type {type_text}.",
                    f"Write a value of type {type_text}, or change the type.",
                )
        if (
            "const" in schema
            and isinstance(listed, list)
            and not any(json_equal(schema["const"], value) for value in listed)
        ):
            self.add(
                LITERAL_OF_ANOTHER_TYPE,
                child(pointer, "const"),
                "The value of const is not one of the values of enum, so no value is admitted.",
                "Write a const that is one of the values of enum, or leave one of them out.",
            )

    def definitions(self) -> list[str]:
        document = self.root.document
        names = document.get("$defs") if isinstance(document, dict) else None
        return list(names) if isinstance(names, dict) else []

    def unguarded(self, position: Type) -> Iterator[tuple[str, str]]:
        """Yield the ``$ref`` pointers reached without a constructor, with the definition named."""
        schema = position.schema
        if not isinstance(schema, dict):
            return
        reference = schema.get("$ref")
        if isinstance(reference, str):
            match = _DEFINITION.fullmatch(reference)
            if match is not None:
                name = split("/" + match.group(1))[0]
                yield child(position.pointer, "$ref"), name
        for keyword in ("anyOf", "oneOf"):
            for index in range(len(_as_list(schema.get(keyword)))):
                yield from self.unguarded(position.child(keyword, index))

    def recursion(self) -> None:
        """Report every reference that closes a cycle through definitions, in document order."""
        names = self.definitions()
        seen: set[str] = set()
        open_: set[str] = set()

        def visit(name: str) -> None:
            seen.add(name)
            open_.add(name)
            for pointer, target in self.unguarded(Type(self.root.document).child("$defs", name)):
                if target not in names:
                    continue
                if target in open_:
                    self.add(
                        RECURSION_NOT_GUARDED,
                        pointer,
                        f"The reference '#/$defs/{target}' makes a recursion that is not guarded.",
                        "Make the recursive definition an object or an array that holds the "
                        "reference.",
                    )
                elif target not in seen:
                    visit(target)
            open_.discard(name)

        for name in names:
            if name not in seen:
                visit(name)


def check_profile(
    schema: Type, *, at: str = "", source: str | None = None
) -> tuple[Diagnostic, ...]:
    """Return the violations of the profile's code rules by the schema ``schema``.

    ``schema.document`` is the root of the schema, against which ``#/$defs/<name>`` resolves;
    ``at`` is its pointer in the manifest that holds it, put before the pointer of every
    diagnostic, and ``source`` names that manifest.
    """
    return _Checker(schema, at, source).check()
