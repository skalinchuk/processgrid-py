"""Laws of assignability: every schema is assignable to itself, and "assignable" is sound.

Soundness is checked against the validator of scalars: when a numeric or string schema is
assignable to another, every sampled value valid against the source is valid against the target.
"""

import copy
from decimal import Decimal

from hypothesis import given
from hypothesis import strategies as st

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.schema.assignability import assignable
from processgrid.core.schema.assignability.instances import valid
from processgrid.core.schema.assignability.patterns import Language, counterexample
from processgrid.core.schema.assignability.positions import Node
from processgrid.core.schema.regex import compile_portable, parse_portable
from processgrid.core.schema.types import Type
from processgrid.core.schema.verdict import Assignable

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


@given(schemas)
def test_every_schema_is_assignable_to_itself(schema: JsonObject) -> None:
    assert assignable(Type(schema), Type(copy.deepcopy(schema))) == Assignable()


def _valid(value: JsonValue, schema: JsonObject) -> bool:
    return valid(value, Node(schema, "", schema, in_source=False))


@given(numeric(), numeric(), st.lists(numbers, min_size=1, max_size=20))
def test_assignable_numbers_are_sound(
    source: JsonObject, target: JsonObject, samples: list[JsonValue]
) -> None:
    if assignable(Type(source), Type(target)) == Assignable():
        for value in samples:
            assert not _valid(value, source) or _valid(value, target), (value, source, target)


strings = st.sampled_from(["", "a", "ab", "abc", "abcd", "2024-01-01", "2023-02-29"]) | st.text(
    max_size=5
)


@given(scalar_schemas, scalar_schemas, st.lists(strings | literal, min_size=1, max_size=20))
def test_assignable_scalars_are_sound(
    source: JsonObject, target: JsonObject, samples: list[JsonValue]
) -> None:
    if assignable(Type(source), Type(target)) == Assignable():
        for value in samples:
            assert not _valid(value, source) or _valid(value, target), (value, source, target)


def _regular(inner: st.SearchStrategy[str]) -> st.SearchStrategy[str]:
    """Patterns made of smaller ones: sequences, options and repetitions."""
    quantifiers = st.sampled_from(["*", "+", "?", "{2}", "{0,2}", "{1,}"])
    return (
        st.lists(inner, min_size=2, max_size=3).map("".join)
        | st.lists(inner, min_size=2, max_size=3).map(lambda options: f"({'|'.join(options)})")
        | st.tuples(inner, quantifiers).map(lambda pair: f"({pair[0]}){pair[1]}")
    )


atoms = st.sampled_from(["a", "b", ".", "[ab]", "[^a]", "\\n", "^", "$"])
patterns = st.recursive(atoms, _regular, max_leaves=6)
bounds = st.tuples(st.integers(min_value=0, max_value=3), st.none() | st.integers(0, 5))


def _admits(pattern: str, least: int, most: int | None, text: str) -> bool:
    within = least <= len(text) and (most is None or len(text) <= most)
    return within and compile_portable(pattern).search(text)


@given(patterns, bounds, patterns, bounds, st.lists(st.text("ab\nc", max_size=6), max_size=30))
def test_pattern_inclusion_agrees_with_the_matcher(
    source: str,
    source_bounds: tuple[int, int | None],
    target: str,
    target_bounds: tuple[int, int | None],
    samples: list[str],
) -> None:
    found = counterexample(
        Language(parse_portable(source), *source_bounds),
        Language(parse_portable(target), *target_bounds),
    )
    if found is None:
        for text in samples:
            if _admits(source, *source_bounds, text):
                assert _admits(target, *target_bounds, text), (text, source, target)
    else:
        assert _admits(source, *source_bounds, found), (found, source, target)
        assert not _admits(target, *target_bounds, found), (found, source, target)
