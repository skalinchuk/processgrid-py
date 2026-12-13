"""Hypothesis strategies for profile types, their instances and expressions over them.

``profile_types`` draws documents of the type profile that admit at least one value: every
numeric schema is built around a value it admits, so that its bounds and its step never exclude
everything. A document may have definitions, which refer to each other and to themselves where
the recursion is guarded, and its schemas include tuples, maps, discriminated unions of records
and patterns of a small grammar. It states everything the profile requires, so that it passes
the profile's meta-schema as well as its rules of code. ``instances(schema)`` draws values valid
against a schema that ``profile_types`` drew, following its references. ``pairs()`` draws a source
and a target that are often related: equal, the source narrowed, widened or erased from the
target, or the references of one to a record with a discriminator narrowed or split in the other,
so that assignability is exercised on both answers and through the definitions.
``expressions(schema)`` draws expressions of the CEL profile over a variable ``input`` of an
object type, built by the type each part should have, so that most are well typed.

The scalar strategies of the first assignability properties (``numeric``, ``textual``,
``literals``, ``scalar_schemas``, ``schemas``) are here too, unchanged: they draw schemas that may
admit nothing, which those properties allow.
"""

import copy
import decimal
import functools
from decimal import Decimal

from hypothesis import strategies as st

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.schema.validation import SchemaSet

# --- the first scalar strategies -----------------------------------------------------------------

small: st.SearchStrategy[JsonValue] = st.integers(min_value=-6, max_value=6)
tenths: st.SearchStrategy[JsonValue] = st.integers(min_value=-60, max_value=60).map(
    lambda n: Decimal(n) / 10
)
numbers: st.SearchStrategy[JsonValue] = small | tenths
positive_steps: st.SearchStrategy[JsonValue] = st.sampled_from(
    [Decimal("0.5"), Decimal("0.1"), 1, 2, 3, Decimal("1.5")]
)


@st.composite
def numeric(draw: st.DrawFn) -> JsonObject:
    schema: JsonObject = {"type": draw(st.sampled_from(["integer", "number"]))}
    for keyword in ("minimum", "exclusiveMinimum", "maximum", "exclusiveMaximum"):
        if draw(st.booleans()):
            schema[keyword] = draw(numbers)
    if draw(st.booleans()):
        schema["multipleOf"] = draw(positive_steps)
    return schema


PATTERNS = ["a", "^a", "b$", "^[ab]*$", "^a+b?$", ".", "^(a|bc)+$", "a^", "^\\d{2}-", "[^a]"]


@st.composite
def textual(draw: st.DrawFn) -> JsonObject:
    schema: JsonObject = {"type": "string"}
    least = draw(st.none() | st.integers(min_value=0, max_value=3))
    most = draw(st.none() | st.integers(min_value=0, max_value=4))
    if least is not None:
        schema["minLength"] = least
    if most is not None and (least is None or most >= least):
        schema["maxLength"] = most
    # The empty string stands for a string schema of length 0, format or pattern or not (it is
    # the one law the algorithm breaks on purpose: such a source is treated as inhabited).
    if schema.get("maxLength") != 0:
        if draw(st.booleans()):
            schema["format"] = draw(st.sampled_from(["date", "uuid"]))
        if draw(st.booleans()):
            schema["pattern"] = draw(st.sampled_from(PATTERNS))
    return schema


literal: st.SearchStrategy[JsonValue] = (
    st.none() | st.booleans() | small | tenths | st.sampled_from(["", "a", "ab"])
)


def _const(value: JsonValue) -> JsonObject:
    return {"const": value}


def _enum(values: list[JsonValue]) -> JsonObject:
    return {"enum": values}


literals: st.SearchStrategy[JsonObject] = st.builds(_const, literal) | st.builds(
    _enum, st.lists(literal, min_size=1, max_size=4, unique_by=repr)
)
fixed: st.SearchStrategy[JsonObject] = st.sampled_from([{}, {"type": "null"}, {"type": "boolean"}])
scalar_schemas: st.SearchStrategy[JsonObject] = numeric() | textual() | literals | fixed


def nullable(schema: JsonObject) -> JsonObject:
    name = schema.get("type")
    if isinstance(name, str) and name != "null":
        return {**schema, "type": [name, "null"]}
    return schema


def composite(inner: st.SearchStrategy[JsonObject]) -> st.SearchStrategy[JsonObject]:
    @st.composite
    def build(draw: st.DrawFn) -> JsonObject:
        shape = draw(st.sampled_from(["array", "tuple", "record", "map", "nullable"]))
        if shape == "array":
            return {"type": "array", "items": draw(inner), "uniqueItems": draw(st.booleans())}
        if shape == "tuple":
            items: list[JsonValue] = list(draw(st.lists(inner, min_size=1, max_size=3)))
            return {"type": "array", "prefixItems": items, "items": False}
        if shape == "record":
            members: JsonObject = dict(
                draw(st.dictionaries(st.sampled_from(["a", "b", "c"]), inner, max_size=3))
            )
            return {
                "type": "object",
                "properties": members,
                "required": list(sorted(members)[:1]),
                "additionalProperties": not draw(st.booleans()),
            }
        if shape == "map":
            keys: JsonObject = {"maxLength": draw(st.integers(min_value=0, max_value=3))}
            return {"type": "object", "additionalProperties": draw(inner), "propertyNames": keys}
        return nullable(draw(inner))

    return build()


schemas = st.recursive(scalar_schemas, composite, max_leaves=8)

# --- inhabited profile types ---------------------------------------------------------------------

STEPS: dict[str, list[int | Decimal]] = {
    "integer": [1, 2, 3, 5],
    "number": [Decimal("0.1"), Decimal("0.25"), Decimal("0.5"), 1, 3],
}
"""The steps a numeric type may have; a ``number`` without ``multipleOf`` is drawn in tenths."""

REACH = 40
"""How many steps an unbounded side of a numeric type reaches from its witness, for instances."""

TEXT = st.characters(codec="utf-8", exclude_categories=["Cs"])
"""Code points of a string: any but a surrogate, astral planes included."""

PATTERN_LANGUAGES = ["^[a-c]+$", "^[0-9]{2}-[a-z]$", "^(ab|cd)*$", "^x?[0-9]$"]
"""Patterns whose strings ``st.from_regex`` draws with the profile's meaning (fully matched)."""


def _step(schema: JsonObject) -> int | Decimal:
    step = schema.get("multipleOf")
    if isinstance(step, int | Decimal) and not isinstance(step, bool):
        return step
    return 1 if schema.get("type") == "integer" else Decimal("0.1")


@st.composite
def numeric_types(draw: st.DrawFn, names: tuple[str, ...] = ("integer", "number")) -> JsonObject:
    """Draw an ``integer`` or ``number`` schema built around a value it admits."""
    name = draw(st.sampled_from(names))
    schema: JsonObject = {"type": name}
    if draw(st.booleans()):
        schema["multipleOf"] = draw(st.sampled_from(STEPS[name]))
    step = _step(schema)
    witness = step * draw(st.integers(min_value=-20, max_value=20))
    below = step * draw(st.integers(min_value=0, max_value=10))
    above = step * draw(st.integers(min_value=0, max_value=10))
    match draw(st.sampled_from(["none", "closed", "open"])):
        case "closed":
            schema["minimum"] = witness - below
        case "open":
            schema["exclusiveMinimum"] = witness - below - step
        case _:
            pass
    match draw(st.sampled_from(["none", "closed", "open"])):
        case "closed":
            schema["maximum"] = witness + above
        case "open":
            schema["exclusiveMaximum"] = witness + above + step
        case _:
            pass
    return schema


def _pattern_parts(inner: st.SearchStrategy[str]) -> st.SearchStrategy[str]:
    """Patterns made of smaller ones: a sequence, a group of options, a repeated group."""
    quantifiers = st.sampled_from(["*", "+", "?", "{2}", "{0,2}", "{1,}"])
    return (
        st.lists(inner, min_size=2, max_size=3).map("".join)
        | st.lists(inner, min_size=2, max_size=3).map(lambda options: f"({'|'.join(options)})")
        | st.tuples(inner, quantifiers).map(lambda pair: f"({pair[0]}){pair[1]}")
    )


_PATTERN_ATOMS = ["a", "b", "c", "0", "9", "-", ".", "\\.", "\\d", "[a-c]", "[0-9]", "[^a-c]"]

_bodies: st.SearchStrategy[str] = st.recursive(
    st.sampled_from(_PATTERN_ATOMS), _pattern_parts, max_leaves=5
)

pattern_languages: st.SearchStrategy[str] = st.sampled_from(PATTERN_LANGUAGES) | st.tuples(
    st.booleans(), _bodies, st.booleans()
).map(lambda parts: ("^" if parts[0] else "") + parts[1] + ("$" if parts[2] else ""))
"""Portable patterns: the fixed ones and those of a small grammar, anchored at either end or not.

Every atom means the same in Python as in the profile over the characters ``PATTERN_TEXT`` draws
from, so ``st.from_regex`` draws strings of the pattern's language.
"""

PATTERN_TEXT = st.characters(codec="ascii", exclude_characters="\r\n")
"""The characters of a string drawn for a pattern: ``.`` matches each of them in both meanings."""


@st.composite
def string_types(draw: st.DrawFn) -> JsonObject:
    """Draw a string schema: lengths, a pattern, a format, or literals."""
    match draw(st.sampled_from(["lengths", "pattern", "format", "enum", "const"])):
        case "pattern":
            return {"type": "string", "pattern": draw(pattern_languages)}
        case "format":
            return {"type": "string", "format": draw(st.sampled_from(["date", "uuid"]))}
        case "enum":
            values = draw(st.lists(st.text(TEXT, max_size=3), min_size=1, max_size=4, unique=True))
            listed: list[JsonValue] = list(values)
            return {"type": "string", "enum": listed}
        case "const":
            return {"type": "string", "const": draw(st.text(TEXT, max_size=3))}
        case _:
            schema: JsonObject = {"type": "string"}
            least = draw(st.integers(min_value=0, max_value=3))
            if draw(st.booleans()):
                schema["minLength"] = least
            if draw(st.booleans()):
                schema["maxLength"] = least + draw(st.integers(min_value=0, max_value=3))
            return schema


_FIXED_SCALARS: list[JsonObject] = [
    {"type": "boolean"},
    {"type": "null"},
    {"type": "boolean", "const": True},
]
scalar_types: st.SearchStrategy[JsonObject] = (
    numeric_types() | string_types() | st.sampled_from(_FIXED_SCALARS)
)


def _nullable(schema: JsonObject) -> JsonObject:
    name = schema.get("type")
    if isinstance(name, str) and name != "null" and "const" not in schema and "enum" not in schema:
        return {**schema, "type": [name, "null"]}
    return schema


def reference(name: str) -> JsonObject:
    """Return a reference to the definition ``name`` of the same document."""
    return {"$ref": f"#/$defs/{name}"}


DISCRIMINATOR = "kind"
"""The property that tells the branches of a drawn object union apart."""


@st.composite
def _members(draw: st.DrawFn, inner: st.SearchStrategy[JsonObject]) -> tuple[JsonObject, list[str]]:
    """Draw the members of a record and the names of those it requires."""
    names = draw(st.lists(st.sampled_from("abcd"), max_size=3, unique=True))
    members: JsonObject = {name: draw(inner) for name in names}
    return members, [name for name in names if draw(st.booleans())]


def _record(members: JsonObject, required: list[str], closed: bool) -> JsonObject:
    names: list[JsonValue] = list(required)
    return {
        "type": "object",
        "properties": members,
        "required": names,
        "additionalProperties": not closed,
    }


@st.composite
def tagged_records(draw: st.DrawFn, inner: st.SearchStrategy[JsonObject]) -> JsonObject:
    """Draw a record that requires the discriminator, a string of two or three values."""
    members, required = draw(_members(inner))
    values: list[JsonValue] = ["a", "b", "c"]
    del values[draw(st.integers(min_value=2, max_value=3)) :]
    tag: JsonObject = {"type": "string", "enum": values}
    return _record({DISCRIMINATOR: tag, **members}, [DISCRIMINATOR, *required], draw(st.booleans()))


@st.composite
def _arrays(draw: st.DrawFn, inner: st.SearchStrategy[JsonObject]) -> JsonObject:
    """Draw an array, sometimes without ``items`` (any item), with or without a count."""
    schema: JsonObject = {"type": "array"}
    if draw(st.integers(min_value=0, max_value=3)):
        schema["items"] = draw(inner)
    least = draw(st.integers(min_value=0, max_value=2))
    if draw(st.booleans()):
        schema["minItems"] = least
    if draw(st.booleans()):
        schema["maxItems"] = least + draw(st.integers(min_value=0, max_value=2))
    return schema


@st.composite
def _tuples(draw: st.DrawFn, inner: st.SearchStrategy[JsonObject]) -> JsonObject:
    """Draw a tuple: ``prefixItems``, then ``items`` false or a schema of the rest."""
    prefix: list[JsonValue] = list(draw(st.lists(inner, min_size=1, max_size=3)))
    rest: JsonValue = draw(st.just(False) | inner)
    schema: JsonObject = {"type": "array", "prefixItems": prefix, "items": rest}
    if draw(st.booleans()):
        schema["minItems"] = draw(st.integers(min_value=0, max_value=len(prefix)))
    return schema


@st.composite
def _records(draw: st.DrawFn, inner: st.SearchStrategy[JsonObject]) -> JsonObject:
    members, required = draw(_members(inner))
    return _record(members, required, draw(st.booleans()))


@st.composite
def _maps(draw: st.DrawFn, inner: st.SearchStrategy[JsonObject]) -> JsonObject:
    """Draw a map, its keys constrained by a length or a pattern or not at all."""
    schema: JsonObject = {"type": "object", "additionalProperties": draw(inner)}
    match draw(st.sampled_from(["any", "length", "pattern"])):
        case "length":
            longest = draw(st.integers(min_value=1, max_value=3))
            schema["propertyNames"] = {"type": "string", "maxLength": longest}
        case "pattern":
            schema["propertyNames"] = {"type": "string", "pattern": "^[a-z]$"}
        case _:
            pass
    return schema


@st.composite
def _scalar_unions(draw: st.DrawFn) -> JsonObject:
    """Draw a union of scalar types, disjoint as the profile requires."""
    kinds = draw(
        st.lists(
            st.sampled_from(["string", "integer", "boolean", "null"]),
            min_size=2,
            max_size=3,
            unique=True,
        )
    )
    branches: list[JsonValue] = [{"type": kind} for kind in kinds]
    return {"anyOf": branches}


@st.composite
def _tagged_unions(draw: st.DrawFn, inner: st.SearchStrategy[JsonObject]) -> JsonObject:
    """Draw a discriminated union of records, sometimes with a branch of a scalar type."""
    branches: list[JsonValue] = []
    for index in range(draw(st.integers(min_value=2, max_value=3))):
        members, required = draw(_members(inner))
        tag: JsonObject = {"type": "string", "const": f"k{index}"}
        closed = draw(st.booleans())
        branches.append(
            _record({DISCRIMINATOR: tag, **members}, [DISCRIMINATOR, *required], closed)
        )
    if draw(st.booleans()):
        branches.append({"type": draw(st.sampled_from(["string", "integer"]))})
    return {"anyOf": branches}


@st.composite
def _recursions(
    draw: st.DrawFn, inner: st.SearchStrategy[JsonObject], recursion: JsonObject
) -> JsonObject:
    """Draw a guarded use of ``recursion``, which a value can leave out."""
    match draw(st.sampled_from(["items", "member", "map"])):
        case "items":
            return {"type": "array", "items": recursion}
        case "member":
            needed = ["value"] if draw(st.booleans()) else []
            return _record({"next": recursion, "value": draw(inner)}, needed, True)
        case _:
            return {"type": "object", "additionalProperties": recursion}


def composite_types(
    inner: st.SearchStrategy[JsonObject],
    recursion: JsonObject | None = None,
    references: st.SearchStrategy[JsonObject] | None = None,
) -> st.SearchStrategy[JsonObject]:
    """Return a strategy of the composite schemas of the profile, their parts drawn from ``inner``.

    Arrays (with or without ``items``), tuples, records, maps, nullable types, unions of scalar
    types and discriminated unions of records. ``recursion``, a reference to the definition being
    drawn, adds the guarded forms of recursion: through ``items``, an optional member and the values
    of a map, each of which admits a value without recursing. ``references``, references to other
    definitions, are drawn as the items of an array as often as any other schema.
    """
    shapes = [
        _arrays(inner if references is None else st.one_of(inner, references)),
        _tuples(inner),
        _records(inner),
        _maps(inner),
        inner.map(_nullable),
        _scalar_unions(),
        _tagged_unions(inner),
    ]
    if recursion is not None:
        # Twice: the recursion is the part of a definition most likely to be decided wrongly.
        shapes += [_recursions(inner, recursion)] * 2
    return st.one_of(shapes)


@functools.cache
def _types(names: tuple[str, ...], recursive: str | None = None) -> st.SearchStrategy[JsonObject]:
    """Return a strategy of schemas that may refer to the definitions ``names``.

    ``recursive`` names the definition being drawn, which may refer to itself where it is guarded.
    """
    leaves: st.SearchStrategy[JsonObject] = scalar_types
    references = None
    if names:
        references = st.sampled_from([reference(name) for name in names])
        # Twice, so that a reference is about as likely as a scalar type of any one kind.
        leaves = leaves | references | references
    recursion = reference(recursive) if recursive else None
    extend = functools.partial(composite_types, recursion=recursion, references=references)
    return st.recursive(leaves, extend, max_leaves=5)


@st.composite
def profile_documents(draw: st.DrawFn) -> JsonObject:
    """Draw an inhabited schema of the profile, the root of its own document.

    Up to three definitions are drawn, each of which may refer to those before it and to itself
    where the recursion is guarded; some are records with a discriminator, which a target may
    split or narrow (``refined``). The root may refer to any of them, and is sometimes a record
    whose members refer to them, so that one definition is reached from more than one place.
    """
    definitions: JsonObject = {}
    for index in range(draw(st.integers(min_value=0, max_value=3))):
        name = f"D{index}"
        earlier = tuple(definitions)
        tagged = tagged_records(_types(earlier))
        definitions[name] = draw(st.one_of(_types(earlier, name), tagged, tagged))
    names = tuple(definitions)
    root = _types(names)
    if names:
        # One definition, a record with a discriminator where there is one, shared by members:
        # a target may narrow or split each reference to it in its own way.
        named = [name for name in names if _tagged(definitions[name])] or list(names)
        one = reference(draw(st.sampled_from(named)))
        members = st.dictionaries(
            st.sampled_from("uvw"),
            st.one_of(st.just(one), st.just(one), _types(names)),
            min_size=2,
            max_size=3,
        )
        # Every member required half the time, so that a value reaches each of them.
        required = st.just(["u", "v", "w"]) | st.lists(st.sampled_from("uvw"), unique=True)
        shared = st.builds(_record, members, required, st.booleans()).map(_required_members)
        root = st.one_of(root, shared)
    body = draw(root)
    return {**body, "$defs": definitions} if definitions else body


def _required_members(record: JsonObject) -> JsonObject:
    """Keep only the names of ``required`` that the record declares."""
    members = record["properties"]
    required = record["required"]
    assert isinstance(members, dict)
    assert isinstance(required, list)
    return {**record, "required": [name for name in required if name in members]}


profile_types: st.SearchStrategy[JsonObject] = profile_documents()
"""Inhabited schemas of the type profile, each the root of its own document."""

# --- instances -----------------------------------------------------------------------------------

any_json: st.SearchStrategy[JsonValue] = st.recursive(
    st.none() | st.booleans() | small | tenths | st.text(TEXT, max_size=3),
    lambda inner: (
        st.lists(inner, max_size=3)
        | st.dictionaries(st.text("abxy", max_size=2), inner, max_size=3)
    ),
    max_leaves=6,
)
"""Any JSON data, with exact numbers."""

DEPTH = 3
"""How many references an instance follows before it takes the smallest value of each type.

The smallest value never recurses: drawn recursion passes only through ``items`` without
``minItems``, an optional member or the values of a map, where the smallest value has none."""


def _number(schema: JsonObject) -> st.SearchStrategy[JsonValue]:
    step = _step(schema)
    lows = [schema.get("minimum"), schema.get("exclusiveMinimum")]
    highs = [schema.get("maximum"), schema.get("exclusiveMaximum")]
    known = [b for b in (*lows, *highs) if isinstance(b, int | Decimal)]
    centre = int(known[0] / step) if known else 0
    least, most = centre - REACH, centre + REACH
    for bound, exclusive in zip(lows, (False, True), strict=True):
        if isinstance(bound, int | Decimal):
            quotient = Decimal(bound) / Decimal(step)
            first = int(quotient.to_integral_value(rounding="ROUND_CEILING"))
            least = first + 1 if exclusive and first == quotient else first
    for bound, exclusive in zip(highs, (False, True), strict=True):
        if isinstance(bound, int | Decimal):
            quotient = Decimal(bound) / Decimal(step)
            last = int(quotient.to_integral_value(rounding="ROUND_FLOOR"))
            most = last - 1 if exclusive and last == quotient else last
    return st.integers(min_value=least, max_value=most).map(lambda k: step * k)


def _string(schema: JsonObject) -> st.SearchStrategy[JsonValue]:
    pattern = schema.get("pattern")
    if isinstance(pattern, str):
        return st.from_regex(pattern, fullmatch=True, alphabet=PATTERN_TEXT)
    match schema.get("format"):
        case "date":
            return st.dates().map(lambda day: day.isoformat())
        case "uuid":
            return st.uuids().map(str)
        case _:
            least = schema.get("minLength", 0)
            most = schema.get("maxLength", 6)
            assert isinstance(least, int)
            assert isinstance(most, int)
            return st.text(TEXT, min_size=least, max_size=most)


def instances(  # noqa: PLR0911 - one return for each kind of schema
    schema: JsonValue, root: JsonValue = None, depth: int = DEPTH
) -> st.SearchStrategy[JsonValue]:
    """Return a strategy of values valid against ``schema``, a schema ``profile_types`` drew.

    ``root`` is the document that holds ``schema``, where its references resolve: by default
    ``schema`` itself. ``depth`` is how many more references are followed before the smallest
    value of each type is taken (``DEPTH``).
    """
    assert isinstance(schema, dict)
    document = schema if root is None else root
    target = schema.get("$ref")
    if isinstance(target, str):
        assert isinstance(document, dict)
        definitions = document["$defs"]
        assert isinstance(definitions, dict)
        return instances(definitions[target.removeprefix("#/$defs/")], document, depth - 1)
    if "const" in schema:
        return st.just(schema["const"])
    listed = schema.get("enum")
    if isinstance(listed, list):
        return st.sampled_from(listed)
    branches = schema.get("anyOf")
    if isinstance(branches, list):
        return st.one_of([instances(branch, document, depth) for branch in branches])
    kind = schema.get("type")
    if isinstance(kind, list):
        others = [k for k in kind if k != "null"]
        return st.none() | instances({**schema, "type": others[0]}, document, depth)
    match kind:
        case "null":
            return st.none()
        case "boolean":
            return st.booleans()
        case "integer" | "number":
            return _number(schema)
        case "string":
            return _string(schema)
        case "array":
            return _array(schema, document, depth)
        case "object":
            return _object(schema, document, depth)
        case _:
            return any_json


def _as_value(items: list[JsonValue]) -> JsonValue:
    return items


def _array(schema: JsonObject, root: JsonValue, depth: int) -> st.SearchStrategy[JsonValue]:
    if isinstance(schema.get("prefixItems"), list):
        return _tuple(schema, root, depth)
    least = schema.get("minItems", 0)
    most = least if depth <= 0 else schema.get("maxItems", 3)
    assert isinstance(least, int)
    assert isinstance(most, int)
    if most == 0:
        return st.just(_as_value([]))
    items = schema.get("items")
    item = instances(items, root, depth) if isinstance(items, dict) else any_json
    return st.lists(item, min_size=least, max_size=most).map(_as_value)


@st.composite
def _tuple(draw: st.DrawFn, schema: JsonObject, root: JsonValue, depth: int) -> JsonValue:
    prefix = schema["prefixItems"]
    least = schema.get("minItems", 0)
    assert isinstance(prefix, list)
    assert isinstance(least, int)
    count = least if depth <= 0 else draw(st.integers(min_value=least, max_value=len(prefix)))
    value: list[JsonValue] = [draw(instances(item, root, depth)) for item in prefix[:count]]
    rest = schema.get("items", True)
    if count == len(prefix) and rest is not False and depth > 0:
        more = any_json if rest is True else instances(rest, root, depth)
        value.extend(draw(st.lists(more, max_size=2)))
    return value


@st.composite
def _object(draw: st.DrawFn, schema: JsonObject, root: JsonValue, depth: int) -> JsonValue:
    properties = schema.get("properties", {})
    required = schema.get("required", [])
    assert isinstance(properties, dict)
    assert isinstance(required, list)
    value: JsonObject = {}
    for name, member in properties.items():
        if name in required or (depth > 0 and draw(st.booleans())):
            value[name] = draw(instances(member, root, depth))
    others = schema.get("additionalProperties", True)
    if others is not False and depth > 0:
        # Every key a drawn map allows (``propertyNames``) and no member a drawn record declares.
        extra = draw(st.dictionaries(st.sampled_from(["x", "y"]), st.just(0), max_size=2))
        for name in extra:
            value[name] = draw(any_json if others is True else instances(others, root, depth))
    return value


# --- pairs ---------------------------------------------------------------------------------------

_BOUNDS = ("minimum", "exclusiveMinimum", "maximum", "exclusiveMaximum")
_LIMITS = ("minLength", "maxLength", "minItems", "maxItems")
_SCALARS = frozenset({"null", "boolean", "integer", "number", "string"})


def _scalar(schema: JsonObject) -> bool:
    kinds = schema.get("type")
    return all(kind in _SCALARS for kind in (kinds if isinstance(kinds, list) else [kinds]))


@st.composite
def narrowed(draw: st.DrawFn, schema: JsonObject) -> JsonObject:
    """Draw a schema whose instances are among those of ``schema``, or close to that."""
    match draw(st.sampled_from(["literal", "members", "bounds"])):
        case "literal" if _scalar(schema):
            values = draw(st.lists(instances(schema), min_size=1, max_size=3, unique_by=repr))
            if len(values) == 1:
                return {"const": values[0]}
            listed: list[JsonValue] = list(values)
            return {"enum": listed}
        case "members" if isinstance(schema.get("properties"), dict):
            properties = schema["properties"]
            assert isinstance(properties, dict)
            members: JsonObject = {
                name: draw(narrowed(member)) if isinstance(member, dict) else member
                for name, member in properties.items()
            }
            names: list[JsonValue] = list(properties)
            return {**schema, "properties": members, "required": names}
        case _:
            kinds = schema.get("type")
            if isinstance(kinds, list):
                return {**schema, "type": next(k for k in kinds if k != "null")}
            return schema


@st.composite
def widened(draw: st.DrawFn, schema: JsonObject) -> JsonObject:
    """Draw a schema with one bound or limit of ``schema`` moved outwards, or left out."""
    changed = dict(schema)
    present = [k for k in (*_BOUNDS, *_LIMITS) if isinstance(changed.get(k), int | Decimal)]
    if not present:
        return changed
    keyword = draw(st.sampled_from(present))
    bound = changed[keyword]
    assert isinstance(bound, int | Decimal)
    outwards = -1 if keyword.startswith(("min", "exclusiveMin")) else 1
    moved = bound + outwards * draw(st.integers(min_value=1, max_value=3))
    if keyword in _LIMITS and moved < 0:
        del changed[keyword]
    else:
        changed[keyword] = moved
    return changed


def _schemas_of(document: JsonObject) -> list[JsonObject]:
    """Return every schema object of a drawn document, its definitions included, root first."""
    found: list[JsonObject] = []
    pending: list[JsonValue] = [document]
    definitions = document.get("$defs")
    if isinstance(definitions, dict):
        pending.extend(definitions.values())
    while pending:
        schema = pending.pop(0)
        if not isinstance(schema, dict):
            continue
        found.append(schema)
        for keyword in ("anyOf", "prefixItems"):
            listed = schema.get(keyword)
            pending.extend(listed if isinstance(listed, list) else [])
        members = schema.get("properties")
        pending.extend(members.values() if isinstance(members, dict) else [])
        pending.extend(schema.get(keyword) for keyword in ("items", "additionalProperties"))
    return found


@st.composite
def erased(draw: st.DrawFn, document: JsonObject) -> JsonObject:
    """Draw ``document`` with one part made wider: an array's ``items`` left out, or a member's
    schema or a map's values made ``{}``. A discriminator is never erased."""
    changed = copy.deepcopy(document)
    # Each place: the object that holds the part, its key, and whether it is left out.
    places: list[tuple[JsonObject, str, bool]] = []
    for schema in _schemas_of(changed):
        if schema.get("type") == "array" and "items" in schema:
            places.append((schema, "items", True))
        if isinstance(schema.get("additionalProperties"), dict):
            places.append((schema, "additionalProperties", False))
        members = schema.get("properties")
        if isinstance(members, dict):
            places.extend((members, name, False) for name in members if name != DISCRIMINATOR)
    # Half the time an array's items, where there is one: the part most often reached by a value.
    arrays = [place for place in places if place[2]]
    to_arrays, to_references = draw(st.booleans()), draw(st.booleans())
    if arrays and to_arrays:
        places = arrays
        # And half of those times one whose items are a reference, where there is one.
        referring = [place for place in arrays if "$ref" in _as_object(place[0]["items"])]
        if referring and to_references:
            places = referring
    if not places:
        return changed
    holder, key, left_out = places[draw(st.integers(min_value=0, max_value=len(places) - 1))]
    if left_out:
        del holder[key]
    else:
        holder[key] = {}
    return changed


def _as_object(value: JsonValue) -> JsonObject:
    return value if isinstance(value, dict) else {}


def _tagged(definition: JsonValue) -> list[JsonValue]:
    """Return the values of the discriminator of a record that ``tagged_records`` drew, or none."""
    if not isinstance(definition, dict):
        return []
    members = definition.get("properties")
    tag = members.get(DISCRIMINATOR) if isinstance(members, dict) else None
    values = tag.get("enum") if isinstance(tag, dict) else None
    return values if isinstance(values, list) else []


@st.composite
def refined(draw: st.DrawFn, document: JsonObject) -> JsonObject:
    """Draw ``document`` with each reference to a record with a discriminator changed or kept.

    A reference is kept, narrowed to a copy of the record with one value of the discriminator, or
    split into the discriminated union of all those copies. The copies fix the discriminator by
    ``const``, directly or through a reference to a definition of the value.
    """
    changed = copy.deepcopy(document)
    definitions = changed.get("$defs")
    if not isinstance(definitions, dict):
        return changed
    tagged = {name: _tagged(definitions[name]) for name in list(definitions)}
    through_reference = draw(st.booleans())
    added: JsonObject = {}

    def copy_of(name: str, value: JsonValue) -> JsonObject:
        variant = f"{name}_{value}"
        if variant not in added:
            record = copy.deepcopy(definitions[name])
            assert isinstance(record, dict)
            members = record["properties"]
            assert isinstance(members, dict)
            tag: JsonObject = {"type": "string", "const": value}
            if through_reference:
                added[f"K_{value}"] = tag
                tag = reference(f"K_{value}")
            members[DISCRIMINATOR] = tag
            added[variant] = record
        return reference(variant)

    for schema in _schemas_of(changed):
        target = schema.get("$ref")
        name = target.removeprefix("#/$defs/") if isinstance(target, str) else ""
        values = tagged.get(name, [])
        if not values:
            continue
        match draw(st.sampled_from(["keep", "narrow", "split"])):
            case "narrow":
                schema["$ref"] = copy_of(name, draw(st.sampled_from(values)))["$ref"]
            case "split":
                del schema["$ref"]
                schema["anyOf"] = [copy_of(name, value) for value in values]
            case _:
                pass
    definitions.update(added)
    return changed


@st.composite
def pairs(draw: st.DrawFn) -> tuple[JsonObject, JsonObject]:  # noqa: PLR0911 - one return for each kind of pair
    """Draw a source and a target type: equal, narrowed, widened, erased, refined or unrelated.

    Half the pairs are of types without definitions, equal, narrowed, widened or unrelated, which
    reach the bounds, lengths and literals of the root; the other half are of documents with
    definitions as well. An erased source is wider than its target in one part; a refined target
    has the references of its source to a record with a discriminator narrowed or split, and a
    coarsened source those of its target.
    """
    flat = draw(st.booleans())
    target = draw(_types(()) if flat else profile_types)
    modes = ["equal", "narrowed", "widened", "other"]
    if not flat:
        modes += ["erased", "erased", "refined", "refined", "coarsened"]
    match draw(st.sampled_from(modes)):
        case "equal":
            return copy.deepcopy(target), target
        case "narrowed":
            return draw(narrowed(target)), target
        case "widened":
            return draw(widened(target)), target
        case "erased":
            return draw(erased(target)), target
        case "refined":
            return target, draw(refined(target))
        case "coarsened":
            return draw(refined(target)), target
        case _:
            return draw(_types(()) if flat else profile_types), target


# --- validation by the engine --------------------------------------------------------------------

_SPEC_FILES: dict[str, JsonValue] = {}


_UNORDERED = frozenset({"enum", "required", "anyOf", "oneOf", "type"})
"""The keywords whose lists mean the same in any order."""


@st.composite
def permuted(draw: st.DrawFn, value: JsonValue) -> JsonValue:
    """Draw ``value`` with the lists and objects whose order means nothing in another order.

    The members of every object, and the lists of ``enum``, ``required``, ``anyOf``, ``oneOf``
    and ``type``, are drawn in any order; the items of ``prefixItems`` and other data keep theirs.
    """
    if isinstance(value, list):
        return [draw(permuted(item)) for item in value]
    if not isinstance(value, dict):
        return value
    names = draw(st.permutations(list(value)))
    result: JsonObject = {}
    for name in names:
        member = draw(permuted(value[name])) if name not in ("const", "enum") else value[name]
        if name in _UNORDERED and isinstance(member, list):
            member = draw(st.permutations(member))
        result[name] = member
    return result


decimal_contexts: st.SearchStrategy[decimal.Context] = st.builds(
    decimal.Context,
    prec=st.integers(min_value=1, max_value=100),
    rounding=st.sampled_from(
        [
            decimal.ROUND_CEILING,
            decimal.ROUND_DOWN,
            decimal.ROUND_FLOOR,
            decimal.ROUND_HALF_DOWN,
            decimal.ROUND_HALF_EVEN,
            decimal.ROUND_HALF_UP,
            decimal.ROUND_UP,
            decimal.ROUND_05UP,
        ]
    ),
    traps=st.just([decimal.Inexact, decimal.Rounded]) | st.just([]),
)
"""Decimal contexts a caller may have set, which no result of the core may depend on."""


def validator(*schemas: JsonValue) -> tuple[SchemaSet, list[str]]:
    """Return the specification's schemas with ``schemas`` beside them, and the path of each."""
    if not _SPEC_FILES:
        from processgrid import _spec  # noqa: PLC0415 - read once, on first use

        _SPEC_FILES.update({path: _spec.read(path) for path in _spec.files()})
    paths = [f"property/{index}.schema.json" for index in range(len(schemas))]
    files = dict(_SPEC_FILES)
    for path, schema in zip(paths, schemas, strict=True):
        root: JsonObject = schema if isinstance(schema, dict) else {"allOf": [schema]}
        files[path] = {**root, "$id": f"https://example.test/{path}"}
    return SchemaSet(files), paths


# --- expressions ---------------------------------------------------------------------------------

KINDS = ("int", "double", "string", "bool", "list_int", "list_string")
"""The types of CEL an expression is drawn for."""

_FIELD_TYPES: dict[str, st.SearchStrategy[JsonObject]] = {
    "int": numeric_types(("integer",)),
    "double": st.just({"type": "number"}),
    "string": string_types(),
    "bool": st.just({"type": "boolean"}),
    "list_int": st.just({"type": "array", "items": {"type": "integer"}}),
    "list_string": st.just({"type": "array", "items": {"type": "string"}, "maxItems": 3}),
}
_DEFAULTS = {
    "int": "0",
    "double": "0.0",
    "string": "''",
    "bool": "false",
    "list_int": "[0]",
    "list_string": "['']",
}


@st.composite
def input_types(draw: st.DrawFn) -> tuple[JsonObject, dict[str, list[str]]]:
    """Draw the closed object type of ``input`` and, by kind, the expressions that read it.

    An optional field is read under ``has()``, as the profile requires.
    """
    kinds = draw(st.lists(st.sampled_from(KINDS), min_size=1, max_size=6))
    properties: JsonObject = {}
    required: list[JsonValue] = []
    paths: dict[str, list[str]] = {kind: [] for kind in KINDS}
    for index, kind in enumerate(kinds):
        name = f"f{index}"
        properties[name] = draw(_FIELD_TYPES[kind])
        if draw(st.booleans()):
            required.append(name)
            paths[kind].append(f"input.{name}")
        else:
            paths[kind].append(f"(has(input.{name}) ? input.{name} : {_DEFAULTS[kind]})")
    schema: JsonObject = {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }
    return schema, paths


_DURATIONS = ["1.23456789s", "0.1234567891234567891234m", "2562047.788015215999h", "-1.5h3us"]
"""Durations whose nanoseconds a product rounded to a decimal context would change."""

_LITERALS: dict[str, st.SearchStrategy[str]] = {
    "int": st.sampled_from(["0", "1", "-1", "7", "9223372036854775807", "-9223372036854775807"]),
    "double": st.sampled_from(["0.0", "1.5", "-2.25", "1e300", "0.1", "1.23456789012345"]),
    "string": st.sampled_from(["''", "'a'", "'ab-Z'", "'é'", "'12'", "'x y'"]),
    "bool": st.sampled_from(["true", "false"]),
    "list_int": st.sampled_from(["[]", "[1, 2, 3]", "[0]"]),
    "list_string": st.sampled_from(["['a', 'b']", "['']"]),
}


def expressions(paths: dict[str, list[str]], kind: str, depth: int = 3) -> st.SearchStrategy[str]:
    """Return a strategy of expressions meant to have the type ``kind``, nested ``depth`` deep.

    Most are well typed; some are not, by design (``int`` and ``double`` are not mixed, but a
    conversion may be applied to a value it cannot convert, and an index may be out of range).
    """
    frozen = tuple(sorted((name, tuple(found)) for name, found in paths.items()))
    return _expressions(frozen, kind, depth)


@functools.cache
def _expressions(
    frozen: tuple[tuple[str, tuple[str, ...]], ...], kind: str, depth: int
) -> st.SearchStrategy[str]:
    paths = {name: list(found) for name, found in frozen}
    leaves = _LITERALS[kind]
    if paths[kind]:
        leaves = leaves | st.sampled_from(paths[kind])
    if depth == 0:
        return leaves

    def sub(of: str) -> st.SearchStrategy[str]:
        return _expressions(frozen, of, depth - 1)

    def binary(of: str, operators: list[str]) -> st.SearchStrategy[str]:
        return st.tuples(sub(of), st.sampled_from(operators), sub(of)).map(
            lambda t: f"({t[0]} {t[1]} {t[2]})"
        )

    conditional = st.tuples(sub("bool"), sub(kind), sub(kind)).map(
        lambda t: f"({t[0]} ? {t[1]} : {t[2]})"
    )
    match kind:
        case "int":
            built = (
                binary("int", ["+", "-", "*", "/", "%"])
                | sub("string").map(lambda e: f"size({e})")
                | sub("list_int").map(lambda e: f"size({e})")
                | sub("double").map(lambda e: f"int({e})")
                | sub("string").map(lambda e: f"int({e})")
                | sub("int").map(lambda e: f"-{e}")
                | st.tuples(sub("list_int"), sub("int")).map(lambda t: f"{t[0]}[{t[1]}]")
                | sub("list_int").map(lambda e: f"math.greatest({e})")
            )
        case "double":
            built = (
                binary("double", ["+", "-", "*", "/"])
                | sub("int").map(lambda e: f"double({e})")
                | sub("string").map(lambda e: f"double({e})")
            )
        case "string":
            built = (
                binary("string", ["+"])
                | sub("int").map(lambda e: f"string({e})")
                | sub("double").map(lambda e: f"string({e})")
                | sub("string").map(lambda e: f"{e}.lowerAscii()")
                | st.sampled_from(_DURATIONS).map(lambda e: f"string(duration('{e}'))")
                | st.tuples(sub("list_string"), sub("int")).map(lambda t: f"{t[0]}[{t[1]}]")
            )
        case "bool":
            built = (
                binary("int", ["==", "!=", "<", "<=", ">", ">="])
                | binary("double", ["==", "<", ">="])
                | binary("string", ["==", "<"])
                | binary("bool", ["&&", "||", "=="])
                | sub("bool").map(lambda e: f"!{e}")
                | st.tuples(sub("int"), sub("list_int")).map(lambda t: f"({t[0]} in {t[1]})")
                | st.tuples(sub("string"), sub("string")).map(lambda t: f"{t[0]}.contains({t[1]})")
                | sub("string").map(lambda e: f"{e}.matches('^[a-z]+$')")
                | sub("list_int").map(lambda e: f"{e}.all(v, v > 0)")
                | sub("list_int").map(lambda e: f"{e}.exists(v, v % 2 == 0)")
            )
        case "list_int":
            built = (
                binary("list_int", ["+"])
                | st.lists(sub("int"), min_size=1, max_size=3).map(lambda e: f"[{', '.join(e)}]")
                | sub("list_int").map(lambda e: f"{e}.filter(v, v > 1)")
                | sub("list_int").map(lambda e: f"{e}.map(v, v * 2)")
                | st.tuples(sub("list_int"), sub("int"), sub("int")).map(
                    lambda t: f"{t[0]}.slice({t[1]}, {t[2]})"
                )
            )
        case _:
            built = binary("list_string", ["+"]) | sub("list_string").map(
                lambda e: f"{e}.map(v, v + 'x')"
            )
    return leaves | built | conditional


@st.composite
def checked_inputs(draw: st.DrawFn) -> tuple[JsonObject, str, JsonValue]:
    """Draw the type of ``input``, an expression over it, and a value of ``input``."""
    schema, paths = draw(input_types())
    kind = draw(st.sampled_from(KINDS))
    expression = draw(expressions(paths, kind))
    value = draw(instances(schema))
    return schema, expression, value


CEL_TOKENS = [
    "input", ".", "f0", "f1", "(", ")", "[", "]", "{", "}", ",", ":", "?", "!", "-", "+", "*",
    "/", "%", "==", "<", ">=", "&&", "||", "in", "has", "size", "1", "2.5", "'a'", '"b"', "true",
    "null", "${", "}", " ", "\\", "all", "map", "v", "e", "0x1F", "1u", "b'x'", "r'\\d'",
]  # fmt: skip
"""Pieces of text an expression is made of, valid or not, for the checker's robustness."""

arbitrary_expressions: st.SearchStrategy[str] = st.lists(
    st.sampled_from(CEL_TOKENS) | st.text(TEXT, max_size=2), max_size=20
).map("".join)
"""Text of any shape, mostly not an expression."""
