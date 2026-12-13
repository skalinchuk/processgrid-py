"""Laws of assignability: every schema is assignable to itself, and "assignable" is sound.

Soundness is checked twice. Against the validator of scalars: when a numeric or string schema is
assignable to another, every sampled value valid against the source is valid against the target.
And against the engine's schema validation, for profile types of every shape: when a source is
assignable to a target, every instance drawn from the source validates against the target. A
seeded unsound rule shows that the second property catches an algorithm that is wrong.
"""

import copy
from collections.abc import Callable
from decimal import Decimal

from hypothesis import event, find, given, settings
from hypothesis import strategies as st
from tests.property.strategies import (
    instances,
    literal,
    numbers,
    numeric,
    pairs,
    profile_types,
    scalar_schemas,
    schemas,
    validator,
)

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.schema.assignability import assignable
from processgrid.core.schema.assignability.instances import valid
from processgrid.core.schema.assignability.patterns import Language, counterexample
from processgrid.core.schema.assignability.positions import Node
from processgrid.core.schema.profile import check_profile
from processgrid.core.schema.regex import compile_portable, parse_portable
from processgrid.core.schema.types import Type
from processgrid.core.schema.verdict import Assignable, NotAssignable, Verdict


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


# --- soundness against schema validation ---------------------------------------------------------

type Decide = Callable[[Type, Type], Verdict]


def unsound(source: JsonObject, target: JsonObject, value: JsonValue, decide: Decide) -> bool:
    """Tell whether ``decide`` calls ``source`` assignable to ``target`` and ``value`` refutes it.

    ``value`` is an instance of the source; it refutes the answer when the target rejects it.
    """
    if not isinstance(decide(Type(source), Type(target)), Assignable):
        return False
    schemas_, (at_source, at_target) = validator(source, target)
    assert schemas_.validate(value, at_source) == (), (value, source)
    return schemas_.validate(value, at_target) != ()


@st.composite
def pairs_with_an_instance(draw: st.DrawFn) -> tuple[JsonObject, JsonObject, JsonValue]:
    source, target = draw(pairs())
    return source, target, draw(instances(source))


@given(pairs_with_an_instance())
def test_every_instance_of_an_assignable_source_validates_against_the_target(
    pair: tuple[JsonObject, JsonObject, JsonValue],
) -> None:
    source, target, value = pair
    event("assignable" if isinstance(assignable(Type(source), Type(target)), Assignable) else "not")
    assert not unsound(source, target, value, assignable), pair


@given(profile_types, st.data())
def test_a_drawn_type_is_a_profile_schema_and_its_instances_are_valid(
    schema: JsonObject, data: st.DataObject
) -> None:
    assert check_profile(Type(schema)) == ()
    schemas_, (path,) = validator(schema)
    value = data.draw(instances(schema))
    assert schemas_.validate(value, path) == (), (value, schema)


_BOUNDS = ("maximum", "exclusiveMaximum", "maxLength", "maxItems")


def narrower_bound_is_assignable(source: Type, target: Type) -> Verdict:
    """An unsound rule: a target whose upper bound is narrower than the source's is assignable."""
    for keyword in _BOUNDS:
        bound, limit = (_bound(s.schema, keyword) for s in (source, target))
        if bound is not None and limit is not None and limit < bound:
            return Assignable()
    return assignable(source, target)


def _bound(schema: JsonValue, keyword: str) -> int | Decimal | None:
    found = schema.get(keyword) if isinstance(schema, dict) else None
    return found if isinstance(found, int | Decimal) and not isinstance(found, bool) else None


def test_the_soundness_property_catches_a_rule_that_admits_a_narrower_bound() -> None:
    def refutes(pair: tuple[JsonObject, JsonObject, JsonValue]) -> bool:
        return unsound(*pair, narrower_bound_is_assignable)

    source, target, value = find(
        pairs_with_an_instance(), refutes, settings=settings(max_examples=2000, database=None)
    )
    assert isinstance(assignable(Type(source), Type(target)), NotAssignable)
    schemas_, (_, at_target) = validator(source, target)
    assert schemas_.validate(value, at_target) != ()
