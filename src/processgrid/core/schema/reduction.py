"""The reduction of the failures of schema validation to one diagnostic per mistake.

A JSON Schema validator reports a tree of failures; the specification reduces it to a set of
diagnostics, each a code of the area ``S`` and the JSON pointer of the value it is about, by the
rules of its ``docs/diagnostics.md`` ("Diagnostics of a schema violation"). The code of a keyword
is given by ``schemas/common/schema-diagnostics.json``, which ``DiagnosticTable`` reads.

- A failure reached through ``allOf``, ``$ref``, ``then``, ``properties``, ``items`` and the like is
  reported as it is: the code of its keyword at its instance location.
- A failing ``anyOf`` or ``oneOf`` is looked at branch by branch. A branch is ruled out by a
  ``type`` failure of the value itself, or by a discriminator of the union whose value in the
  object it does not allow. When exactly one branch remains, its failures are reduced in turn;
  otherwise the union is reported at the value, and an ``anyOf`` at an object whose branches have
  a discriminator names it in ``expected`` (``PGS019``, ``docs/diagnostics.md``).
- ``additionalProperties: false`` is reported at each member it forbids; a failure under
  ``propertyNames`` at the object; any other ``false`` schema, and a ``not`` of the empty schema
  object ``{}`` (``false`` written another way), with the fallback code at the value it forbids. A
  ``not`` of ``true`` keeps the code of ``not``, as the table of locations gives it.
- Equal pairs of code and pointer are reported once.

The message of a diagnostic is the title of its code and what the keyword found, with every value
written as JSON (``shown``), never as the validator writes it.
"""

import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import cast

from jsonschema.exceptions import ValidationError

from processgrid.core._json import JsonObject, JsonValue, json_equal
from processgrid.core.canonical import exact_number_text, string_text
from processgrid.core.diagnostics import ABSENT, Absent, Diagnostic, Fix, Replacement, join

FALSE_KEYWORD = "processgridFalse"
"""The keyword a ``false`` subschema is written as before validation, so that its failure is
reported at the value it forbids: the validator reports a ``false`` schema at the parent value."""

type Follow = Callable[[JsonObject], JsonValue | None]
"""The schema the ``$ref`` of a schema object names, or ``None`` when it has none or when it
cannot be resolved: a reference that cannot be resolved is no evidence of a discriminator."""

_NAME_MAPS = frozenset({"properties", "patternProperties", "$defs", "dependentSchemas"})
_SCHEMA_LISTS = frozenset({"allOf", "anyOf", "oneOf", "prefixItems"})


@dataclass(frozen=True, slots=True)
class DiagnosticTable:
    """The code of each JSON Schema keyword, the code of anything else, and the title of each."""

    keywords: Mapping[str, str]
    fallback: str
    titles: Mapping[str, str]

    @classmethod
    def of(cls, data: JsonValue) -> "DiagnosticTable":
        """Read the table from ``schema-diagnostics.json``; raise ``ValueError`` if malformed."""
        if not isinstance(data, dict):
            raise ValueError("the table of schema diagnostics is not an object")
        keywords, fallback, codes = data.get("keywords"), data.get("fallback"), data.get("codes")
        if not isinstance(keywords, dict) or not isinstance(codes, dict):
            raise ValueError("the table of schema diagnostics has no keywords or no codes")
        titles: dict[str, str] = {}
        for code, entry in codes.items():
            title = entry.get("title") if isinstance(entry, dict) else None
            if not isinstance(title, str):
                raise ValueError(f"the code {code} of the table has no title")
            titles[code] = title
        mapped = {keyword: code for keyword, code in keywords.items() if isinstance(code, str)}
        if len(mapped) != len(keywords) or not set(mapped.values()) <= set(titles):
            raise ValueError("a keyword of the table names a code that it does not define")
        if not isinstance(fallback, str) or fallback not in titles:
            raise ValueError("the fallback of the table is not a code that it defines")
        return cls(mapped, fallback, titles)

    def code_for(self, keyword: str) -> str:
        """Return the code of ``keyword``, the fallback for a keyword the table does not name."""
        return self.keywords.get(keyword, self.fallback)


SHOWN = 100
"""The most characters a value is written with in a message; a longer one is cut short."""


_UTF8 = "utf-8"  # pragma: no mutate - the name of a codec is read in any case: "UTF-8" is it


def _string(value: str) -> str:
    # A lone surrogate, which no UTF-8 text holds, is written as the escape JSON gives it.
    return string_text(value).encode(_UTF8, "backslashreplace").decode(_UTF8)


def _scalar(value: str | int | Decimal | None) -> str:
    if isinstance(value, str):
        return _string(value)
    if value is None or isinstance(value, bool):
        return {None: "null", True: "true", False: "false"}[value]
    # Written from the exact decimal: the interpreter refuses to write an int of too many digits.
    return str(Decimal(value))


def shown(value: JsonValue) -> str:
    """Return ``value`` as JSON text for a message, cut to ``SHOWN`` characters with an ellipsis.

    The text is built only as far as it is shown, so a value of any size or depth costs no more.
    """
    pieces: list[str] = []
    length = 0
    # Each item is a value to write, or text to write as it is.
    work: list[tuple[JsonValue, bool]] = [(value, False)]
    while work and length <= SHOWN:
        node, text = work.pop()
        parts: list[tuple[JsonValue, bool]] = []
        if text:
            piece = str(node)
        elif isinstance(node, list):
            piece = "["
            for index, item in enumerate(node):
                parts += [(", ", True)] * bool(index) + [(item, False)]
            parts.append(("]", True))
        elif isinstance(node, dict):
            piece = "{"
            for index, (name, item) in enumerate(node.items()):
                parts += [(", ", True)] * bool(index) + [
                    (_string(name) + ": ", True),
                    (item, False),
                ]
            parts.append(("}", True))
        else:
            piece = _scalar(node)
        work.extend(reversed(parts))
        pieces.append(piece)
        length += len(piece)
    written = "".join(pieces)
    return written if len(written) <= SHOWN else written[: SHOWN - 1] + "\u2026"


def _missing(instance: JsonValue, names: JsonValue) -> str:
    present = as_object(instance)
    return shown([name for name in as_array(names) if name not in present])


_DETAILS: Mapping[str, str] = {
    "type": "{value} is not of type {limit}",
    "enum": "{value} is not one of {limit}",
    "const": "{value} is not {limit}",
    "minimum": "{value} is less than the minimum {limit}",
    "maximum": "{value} is greater than the maximum {limit}",
    "exclusiveMinimum": "{value} is not greater than {limit}",
    "exclusiveMaximum": "{value} is not less than {limit}",
    "multipleOf": "{value} is not a multiple of {limit}",
    "minLength": "{value} has fewer than {limit} characters",
    "maxLength": "{value} has more than {limit} characters",
    "minItems": "{value} has fewer than {limit} items",
    "maxItems": "{value} has more than {limit} items",
    "minProperties": "{value} has fewer than {limit} members",
    "maxProperties": "{value} has more than {limit} members",
    "uniqueItems": "{value} has items that are equal",
    "pattern": "{value} does not match the pattern {limit}",
    "format": "{value} is not of the format {limit}",
    "not": "{value} is valid under a schema that it must not be",
    "anyOf": "{value} is valid under none of the alternatives",
    "contains": "{value} has too few or too many items that match",
    "dependentRequired": "{value} lacks a member that another of its members requires",
    FALSE_KEYWORD: "no value is allowed here",
}
"""What each keyword found, written with ``value``, the value it is about, and ``limit``, its
own value. A keyword the table does not name is told by its name."""


def detail(error: ValidationError) -> str:
    """Return what the keyword of ``error`` found, with each value written as JSON."""
    keyword = str(error.validator)
    instance, limit = data(error.instance), data(error.validator_value)
    if keyword == "required":
        return f"the required members {_missing(instance, limit)} are missing"
    if keyword == "oneOf":
        found = "none" if error.context else "more than one"
        return f"{shown(instance)} is valid under {found} of the alternatives"
    template = _DETAILS.get(keyword, "{value} does not satisfy {keyword}")
    return template.format(value=shown(instance), limit=shown(limit), keyword=keyword)


def data(value: object) -> JsonValue:
    """Return a value the validator hands back as the JSON data it is.

    The validator hands back the instance it validated, the schemas it validated against and their
    keywords' values, all of them JSON data given to it; its stubs type them loosely, as ``Any``.
    """
    # Safe by the above: nothing but JSON data was given to the validator.
    return cast("JsonValue", value)  # pragma: no mutate - cast does nothing at run time


def as_object(value: JsonValue) -> JsonObject:
    """Return ``value``, an object; raise ``TypeError`` if it is not one (a defect)."""
    if isinstance(value, dict):
        return value
    raise TypeError("the validator reported an object where it had none")


def as_array(value: JsonValue) -> list[JsonValue]:
    """Return ``value``, an array; raise ``TypeError`` if it is not one (a defect)."""
    if isinstance(value, list):
        return value
    raise TypeError("the validator reported an array where it had none")


def _keyword(error: ValidationError) -> str:
    """Return the keyword a failure is attributed to: ``propertyNames`` for any failure under it.

    The schema path alternates keywords with the names and indices they hold, so a step is a
    keyword only where the step before it is not a map of names or a list of schemas.
    """
    steps = iter(error.absolute_schema_path)
    for step in steps:
        if step == "propertyNames":
            return "propertyNames"
        if step in _NAME_MAPS or step in _SCHEMA_LISTS:
            next(steps, None)  # pragma: no mutate - such a step is never the last one
    return str(error.validator)


def _included(
    schema: JsonValue, follow: Follow, within: frozenset[int] = frozenset()
) -> Iterator[JsonObject]:
    """Yield ``schema`` and every schema it applies unconditionally: ``$ref`` and ``allOf``.

    ``within`` holds the schemas that include this one, so that a cycle of inclusions ends.
    """
    if not isinstance(schema, dict) or id(schema) in within:
        return
    yield schema
    inner = within | {id(schema)}
    yield from _included(follow(schema), follow, inner)
    members = schema.get("allOf")
    if isinstance(members, list):
        for member in members:
            yield from _included(member, follow, inner)


def _narrowed(earlier: list[JsonValue] | None, allowed: list[JsonValue]) -> list[JsonValue]:
    if earlier is None:
        return allowed
    return [value for value in earlier if any(json_equal(value, other) for other in allowed)]


def _fixed_values(schema: JsonValue, follow: Follow) -> list[JsonValue] | None:
    """Return the values ``const`` and ``enum`` leave to a property; ``None``: any value."""
    values: list[JsonValue] | None = None
    for part in _included(schema, follow):
        if "const" in part:
            values = _narrowed(values, [part["const"]])
        listed = part.get("enum")
        if isinstance(listed, list):
            values = _narrowed(values, listed)
    return values


def _fixed_properties(branch: JsonValue, follow: Follow) -> dict[str, list[JsonValue]]:
    """Return the properties a branch requires and fixes, each with the values it allows."""
    required: set[str] = set()
    fixed: dict[str, list[JsonValue]] = {}
    for part in _included(branch, follow):
        names = part.get("required")
        if isinstance(names, list):
            required.update(name for name in names if isinstance(name, str))
        properties = part.get("properties")
        if isinstance(properties, dict):
            for name, schema in properties.items():
                values = _fixed_values(schema, follow)
                if values is not None:
                    fixed[name] = _narrowed(fixed.get(name), values)
    return {name: values for name, values in fixed.items() if name in required}


def _discriminators(branches: Sequence[dict[str, list[JsonValue]]]) -> list[str]:
    """Return, in code point order, the properties every branch fixes to values of its own."""
    common = set(branches[0]).intersection(*branches[1:])
    return sorted(
        name
        for name in common
        if not any(
            json_equal(value, other)
            for index, branch in enumerate(branches)
            for later in branches[index + 1 :]
            for value in branch[name]
            for other in later[name]
        )
    )


def _written(value: JsonValue) -> str:
    """Return a value as ``expected`` writes it: a string as it is, any other as its JSON text."""
    if isinstance(value, str):
        return value
    if value is None or isinstance(value, bool):
        return {None: "null", True: "true", False: "false"}[value]
    if isinstance(value, int | Decimal):
        return exact_number_text(value) or str(value)
    return str(value)


@dataclass(frozen=True, slots=True)
class _Union:
    """A failing ``anyOf`` or ``oneOf``: the fixed properties of each of its branches."""

    branches: list[dict[str, list[JsonValue]]]

    def excluded(self, instance: JsonValue) -> set[int]:
        """Return the branches a discriminator of the object ``instance`` does not allow."""
        if not isinstance(instance, dict):
            return set()
        excluded: set[int] = set()
        for name in _discriminators(self.branches):
            if name in instance:
                excluded.update(
                    index
                    for index, branch in enumerate(self.branches)
                    if not any(json_equal(instance[name], value) for value in branch[name])
                )
        return excluded


class Reducer:
    """Reduces the failures of one validation, its schemas' references followed by ``follow``."""

    def __init__(self, table: DiagnosticTable, follow: Follow, source: str | None) -> None:
        """Keep the table of codes, the way to follow a reference and the name of the document."""
        self.table = table
        self.follow = follow
        self.source = source

    def diagnostic(
        self,
        code: str,
        pointer: str,
        detail: str,
        *,
        expected: str | Absent = ABSENT,
        fix: Fix | None = None,
    ) -> Diagnostic:
        """Return an error diagnostic, its message the title of its code and ``detail``."""
        return Diagnostic(
            code=code,
            severity="error",
            pointer=pointer,
            message=f"{self.table.titles[code]}: {detail}",
            source=self.source,
            expected=expected,
            fix=fix,
        )

    def reduce(self, errors: Sequence[ValidationError]) -> tuple[Diagnostic, ...]:
        """Return the diagnostics of ``errors``, one per code and pointer, ordered by both."""
        found: dict[tuple[str, str], Diagnostic] = {}
        for error in errors:
            for diagnostic in self._reduce(error):
                found.setdefault((diagnostic.pointer, diagnostic.code), diagnostic)
        return tuple(found[key] for key in sorted(found))

    def _reduce(self, error: ValidationError) -> list[Diagnostic]:
        # Only anyOf and oneOf give the failures of their branches as the context.
        if error.context:
            branches: dict[int, list[ValidationError]] = {}
            for failure in error.context:
                branch = failure.relative_schema_path[0]
                branches.setdefault(int(branch), []).append(failure)
            union = self._union(error)
            excluded = union.excluded(data(error.instance))
            typed_out = {
                branch
                for branch, failures in branches.items()
                if any(f.validator == "type" and not f.relative_path for f in failures)
            }
            remaining = [
                failures
                for branch, failures in branches.items()
                if branch not in excluded and branch not in typed_out
            ]
            if len(remaining) == 1:
                return [found for failure in remaining[0] for found in self._reduce(failure)]
            unmatched = self._unmatched(error, union, typed_out)
            if unmatched is not None:
                return [unmatched]
        pointer = join(error.absolute_path)
        keyword = _keyword(error)
        if keyword == "additionalProperties" and error.validator_value is False:
            code = self.table.code_for(keyword)
            return [
                self.diagnostic(code, join([*error.absolute_path, name]), _string(name))
                for name in _undeclared(data(error.instance), data(error.schema))
            ]
        if keyword == FALSE_KEYWORD or (keyword == "not" and _empty(data(error.validator_value))):
            return [self.diagnostic(self.table.fallback, pointer, detail(error))]
        return [self.diagnostic(self.table.code_for(keyword), pointer, detail(error))]

    def _union(self, error: ValidationError) -> _Union:
        branches = as_array(data(error.validator_value))
        return _Union([_fixed_properties(branch, self.follow) for branch in branches])

    def _unmatched(
        self, error: ValidationError, union: _Union, typed_out: set[int]
    ) -> Diagnostic | None:
        """Return ``PGS019`` naming the discriminator, for an ``anyOf`` at an object with one."""
        instance = data(error.instance)
        if error.validator != "anyOf" or not isinstance(instance, dict):
            return None
        admitting = [b for i, b in enumerate(union.branches) if i not in typed_out]
        names = _discriminators(admitting) if len(admitting) > 1 else []
        if not names:
            return None
        name = names[0]
        allowed = [value for branch in admitting for value in branch[name]]
        values = ", ".join(sorted({_written(value) for value in allowed}))
        if name in instance:
            detail = f"'{name}' is '{_written(instance[name])}', but must be one of {values}"
        else:
            detail = f"the discriminator '{name}' is missing; it must be one of {values}"
        pointer = join(error.absolute_path)
        aliases = sorted(
            member
            for member, value in instance.items()
            if member != name
            and not isinstance(value, dict | list)
            and any(json_equal(value, other) for other in allowed)
        )
        fix = None
        if aliases:
            alias = aliases[0]
            detail += f"; '{alias}' is not the discriminator, '{name}' is"
            replacement = None
            if name not in instance:
                renamed: JsonObject = {
                    (name if member == alias else member): value
                    for member, value in instance.items()
                }
                replacement = Replacement(pointer, renamed)
            fix = Fix(
                f"Write '{alias}' as '{name}': the union is told apart by '{name}'.", replacement
            )
        expected = f"{name}: one of {values}"
        return self.diagnostic(
            self.table.code_for("anyOf"), pointer, detail, expected=expected, fix=fix
        )


def _empty(schema: JsonValue) -> bool:
    """Whether ``schema`` is the empty schema object ``{}``; ``true`` is not, by the table."""
    return isinstance(schema, dict) and not schema


def _undeclared(instance: JsonValue, schema: JsonValue) -> list[str]:
    """Return the members of an object neither ``properties`` nor ``patternProperties`` admits."""
    declared = as_object(as_object(schema).get("properties", {}))
    patterns = as_object(as_object(schema).get("patternProperties", {}))
    return sorted(
        name
        for name in as_object(instance)
        if name not in declared
        # As the validator decides it, so that the members are those it found.
        and not any(re.search(pattern, name) for pattern in patterns)
    )
