"""The expressions of a manifest checked in their variables, and the type of a value.

``Variables`` are what ``scope`` gives at a place: the type of every variable, and which of them
have no type that may be used, because the type that would give it one was rejected or a
reference that would name it does not resolve ("How the rules are applied"). An expression that
reads such a variable is not checked at all: it reports nothing, and has no type.

``check_string`` checks one string of a manifest, once for every rule that asks, by its pointer.
``value_type`` gives the type of a value as "The type of a value" defines it, from the types of
its expressions; ``None`` when one of them is not well typed or not checked.
"""

from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.cel import Checked, Rejected, check
from processgrid.core.cel.ast import Expr, Ident, Index, Literal, Select, parts
from processgrid.core.cel.templates import Form, Template, Whole, read
from processgrid.core.diagnostics import child
from processgrid.core.schema.types import Type
from processgrid.core.validator.composition import Composer, compose
from processgrid.core.validator.context import Context
from processgrid.core.validator.resolve import Manifest

STEPS = "steps"
"""The variable that holds the steps certain to have ended."""

ANYTHING = Type({})
"""The unconstrained type, which a variable without a usable type is given."""


@dataclass(frozen=True, slots=True)
class Variables:
    """The variables at a place: their types, and those whose type may not be used.

    ``unknown`` names a variable, or ``steps.<id>`` for one step, whose type is not known; such a
    variable still exists, with the unconstrained type. ``steps`` are the identifiers of the steps
    of the process, or of the elements of the composite skill, and ``handlers`` say where the
    failure of each step that has an ``onError`` is read: for the rules of the scope ``steps``.
    """

    types: Mapping[str, Type]
    unknown: frozenset[str] = frozenset()
    steps: frozenset[str] = frozenset()
    handlers: Mapping[str, str] = field(default_factory=dict[str, str])

    def schemas(self) -> dict[str, JsonValue]:
        """Return the schema of every variable, each a document of its own."""
        return {name: found.schema for name, found in self.types.items()}


# Only the forms member and expression read differently from a manifest string.
PLAIN: Form = "manifest-string"  # pragma: no mutate
"""The form of a string that is not the value of a member of an object."""


def record(properties: Mapping[str, JsonValue], required: list[str] | None = None) -> JsonObject:
    """Return the closed record of ``properties``; every one is required unless ``required``."""
    names: list[JsonValue] = list(properties if required is None else required)
    return {
        "type": "object",
        "properties": dict(properties),
        "required": names,
        "additionalProperties": False,
    }


def _reads(expr: Expr) -> Iterator[str]:
    """Yield the variables ``expr`` reads, and ``steps.<id>`` for every step it selects."""
    pending = [expr]
    while pending:
        node = pending.pop()
        if isinstance(node, Ident):
            yield node.name
        if isinstance(node, Select | Index) and node.operand == Ident(STEPS):
            name = node.name if isinstance(node, Select) else literal(node.index)
            yield f"{STEPS}.{name}"
        pending += parts(node)


def literal(index: Expr) -> str:
    """Return the value of ``index`` as text when it is a literal; the empty string otherwise."""
    # No step identifier is "XXXX" or any other upper-case text, the mutant's empty string.
    return str(index.value) if isinstance(index, Literal) else ""  # pragma: no mutate


def expressions(text: str, form: Form) -> tuple[Expr, ...]:
    """Return the expressions that ``text`` of ``form`` holds, as far as they parse."""
    shape = read(text, form).shape  # pragma: no mutate - only the form expression reads apart
    if isinstance(shape, Whole):
        return (shape.expr,)
    if isinstance(shape, Template):
        return tuple(part for part in shape.parts if not isinstance(part, str))
    return ()


def check_string(  # noqa: PLR0913, PLR0917 - the parts of the string at hand
    context: Context,
    manifest: Manifest,
    pointer: str,
    text: str,
    form: Form,
    variables: Variables,
) -> Checked | Rejected | None:
    """Check the string ``text`` at ``pointer`` of ``manifest`` in ``variables``, once.

    ``None`` when it reads a variable whose type is not known: it is not checked.
    """

    def compute() -> Checked | Rejected | None:
        # Only the forms member and expression read differently from a manifest string.
        parsed = expressions(text, form)  # pragma: no mutate
        read_names = {name for expr in parsed for name in _reads(expr)}
        if read_names & variables.unknown:
            return None
        return check(text, variables.types, form=form, pointer=pointer)

    return context.memo((check_string, manifest.source, pointer), compute)


def strings(
    value: JsonValue,
    pointer: str,
    # Only the forms member and expression read differently from a manifest string.
    form: Form = "manifest-string",  # pragma: no mutate
) -> Iterator[tuple[str, str, Form]]:
    """Yield the pointer, text and form of every string of the value ``value`` at ``pointer``.

    A string that is the value of a member of an object has the form ``member``: a plain path
    there may read a field that may be absent. Every other string is a manifest string.
    """
    if isinstance(value, str):
        yield pointer, value, form
    elif isinstance(value, dict):
        for name, member in value.items():
            yield from strings(member, child(pointer, name), "member")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from strings(item, child(pointer, index))


class _Untyped(Exception):  # noqa: N818 - a signal inside this module, not an error
    """A string of the value is not well typed, or is not checked."""


def value_type(
    context: Context,
    manifest: Manifest,
    pointer: str,
    variables: Variables,
    # Only the forms member and expression read differently from a manifest string.
    form: Form = PLAIN,  # pragma: no mutate
) -> Type | None:
    """Return the type of the value at ``pointer`` of ``manifest``, in ``variables``.

    ``form`` is the form of the value when it is a string: ``member`` where it may be absent.
    ``None`` when an expression of it is not well typed, or is not checked.
    """
    value = Type(manifest.value, pointer).schema

    def walk(composer: Composer, item: JsonValue, at: str, form: Form) -> tuple[JsonValue, bool]:
        if isinstance(item, dict):
            members = {
                name: walk(composer, member, child(at, name), "member")
                for name, member in item.items()
            }
            required = [name for name, (_, absent) in members.items() if not absent]
            return record({name: schema for name, (schema, _) in members.items()}, required), False
        if isinstance(item, list):
            if not item:
                return {"type": "array", "maxItems": 0}, False
            items = [
                # Only the forms member and expression read differently from a manifest string.
                walk(composer, element, child(at, index), PLAIN)[0]  # pragma: no mutate
                for index, element in enumerate(item)
            ]
            return {
                "type": "array",
                "prefixItems": items,
                "items": False,
                "minItems": len(items),
            }, False
        if isinstance(item, str):
            return string(composer, item, at, form)
        return {"const": item}, False

    def string(composer: Composer, text: str, at: str, form: Form) -> tuple[JsonValue, bool]:
        checked = check_string(context, manifest, at, text, form, variables)
        if not isinstance(checked, Checked):
            raise _Untyped
        if isinstance(checked.shape, Whole):
            absent = checked.lenient and checked.result.optional
            return composer.embed(Type(checked.schema())), absent
        if isinstance(checked.shape, Template):
            return {"type": "string"}, False
        return {"const": checked.shape.value}, False

    try:
        return compose(lambda c: walk(c, value, pointer, form)[0])
    except _Untyped:
        return None
