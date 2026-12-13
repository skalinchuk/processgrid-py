"""Hypothesis strategies for profile types, their instances and expressions over them.

``profile_types()`` draws schemas of the type profile that admit at least one value: every
numeric schema is built around a value it admits, so that its bounds and its step never exclude
everything. ``instances(schema)`` draws values valid against a schema that ``profile_types()``
drew. ``pairs()`` draws a source and a target that are often related: equal, the source narrowed
from the target, or the source widened from it, so that assignability is exercised on both
answers. ``expressions(schema)`` draws expressions of the CEL profile over a variable ``input`` of
an object type, built by the type each part should have, so that most are well typed.

The scalar strategies of the first assignability properties (``numeric``, ``textual``,
``literals``, ``scalar_schemas``, ``schemas``) are here too, unchanged: they draw schemas that may
admit nothing, which those properties allow.
"""

import copy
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


@st.composite
def string_types(draw: st.DrawFn) -> JsonObject:
    """Draw a string schema: lengths, a pattern, a format, or literals."""
    match draw(st.sampled_from(["lengths", "pattern", "format", "enum", "const"])):
        case "pattern":
            return {"type": "string", "pattern": draw(st.sampled_from(PATTERN_LANGUAGES))}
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


def composite_types(inner: st.SearchStrategy[JsonObject]) -> st.SearchStrategy[JsonObject]:
    """Return a strategy of arrays, records, maps, nullable types and scalar unions of ``inner``."""

    @st.composite
    def build(draw: st.DrawFn) -> JsonObject:
        match draw(st.sampled_from(["array", "record", "map", "nullable", "union"])):
            case "array":
                schema: JsonObject = {"type": "array", "items": draw(inner)}
                least = draw(st.integers(min_value=0, max_value=2))
                if draw(st.booleans()):
                    schema["minItems"] = least
                if draw(st.booleans()):
                    schema["maxItems"] = least + draw(st.integers(min_value=0, max_value=2))
                return schema
            case "record":
                names = draw(st.lists(st.sampled_from("abcd"), max_size=3, unique=True))
                members: JsonObject = {name: draw(inner) for name in names}
                required: list[JsonValue] = [n for n in names if draw(st.booleans())]
                record: JsonObject = {"type": "object", "properties": members}
                record["required"] = required
                if draw(st.booleans()):
                    record["additionalProperties"] = False
                return record
            case "map":
                return {"type": "object", "additionalProperties": draw(inner)}
            case "nullable":
                return _nullable(draw(inner))
            case _:
                kinds = draw(
                    st.lists(
                        st.sampled_from(["string", "integer", "boolean"]),
                        min_size=2,
                        max_size=3,
                        unique=True,
                    )
                )
                branches: list[JsonValue] = [{"type": kind} for kind in kinds]
                return {"anyOf": branches}

    return build()


profile_types: st.SearchStrategy[JsonObject] = st.recursive(
    scalar_types, composite_types, max_leaves=6
)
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
        return st.from_regex(pattern, fullmatch=True, alphabet=st.characters(codec="ascii"))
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


def instances(schema: JsonValue) -> st.SearchStrategy[JsonValue]:  # noqa: PLR0911 - one return for each kind of schema
    """Return a strategy of values valid against ``schema``, a schema ``profile_types`` drew."""
    assert isinstance(schema, dict)
    if "const" in schema:
        return st.just(schema["const"])
    listed = schema.get("enum")
    if isinstance(listed, list):
        return st.sampled_from(listed)
    branches = schema.get("anyOf")
    if isinstance(branches, list):
        return st.one_of([instances(branch) for branch in branches])
    kind = schema.get("type")
    if isinstance(kind, list):
        others = [k for k in kind if k != "null"]
        return st.none() | instances({**schema, "type": others[0]})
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
            least = schema.get("minItems", 0)
            most = schema.get("maxItems", 3)
            assert isinstance(least, int)
            assert isinstance(most, int)
            return st.lists(instances(schema["items"]), min_size=least, max_size=most).map(
                _as_value
            )
        case "object":
            return _object(schema)
        case _:
            return any_json


def _as_value(items: list[JsonValue]) -> JsonValue:
    return items


@st.composite
def _record(draw: st.DrawFn, schema: JsonObject) -> JsonValue:
    properties = schema.get("properties", {})
    required = schema.get("required", [])
    assert isinstance(properties, dict)
    assert isinstance(required, list)
    value: JsonObject = {}
    for name, member in properties.items():
        if name in required or draw(st.booleans()):
            value[name] = draw(instances(member))
    others = schema.get("additionalProperties", True)
    if others is not False:
        extra = draw(st.dictionaries(st.sampled_from(["x", "y"]), st.just(0), max_size=2))
        for name in extra:
            value[name] = draw(any_json if others is True else instances(others))
    return value


def _object(schema: JsonObject) -> st.SearchStrategy[JsonValue]:
    return _record(schema)


# --- pairs ---------------------------------------------------------------------------------------

_BOUNDS = ("minimum", "exclusiveMinimum", "maximum", "exclusiveMaximum")
_LIMITS = ("minLength", "maxLength", "minItems", "maxItems")


@st.composite
def narrowed(draw: st.DrawFn, schema: JsonObject) -> JsonObject:
    """Draw a schema whose instances are among those of ``schema``, or close to that."""
    match draw(st.sampled_from(["literal", "members", "bounds"])):
        case "literal" if schema.get("type") != "object" and "anyOf" not in schema:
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


@st.composite
def pairs(draw: st.DrawFn) -> tuple[JsonObject, JsonObject]:
    """Draw a source and a target type: equal, narrowed, widened or unrelated."""
    target = draw(profile_types)
    match draw(st.sampled_from(["equal", "narrowed", "widened", "other"])):
        case "equal":
            return copy.deepcopy(target), target
        case "narrowed":
            return draw(narrowed(target)), target
        case "widened":
            return draw(widened(target)), target
        case _:
            return draw(profile_types), target


# --- validation by the engine --------------------------------------------------------------------

_SPEC_FILES: dict[str, JsonValue] = {}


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


_LITERALS: dict[str, st.SearchStrategy[str]] = {
    "int": st.sampled_from(["0", "1", "-1", "7", "9223372036854775807", "-9223372036854775807"]),
    "double": st.sampled_from(["0.0", "1.5", "-2.25", "1e300", "0.1"]),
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
