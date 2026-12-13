"""Inclusion of the languages of string schemas: pattern and lengths, both ways, and the limits."""

import time
from itertools import product
from typing import TYPE_CHECKING

import pytest

from processgrid.core.schema.assignability import assignable
from processgrid.core.schema.assignability.patterns import (
    MAX_AUTOMATON_STATES,
    MAX_REPETITION,
    MAX_SEARCHED,
    Language,
    RepetitionError,
    TooLargeError,
    _Automaton,  # pyright: ignore[reportPrivateUsage] - the guard of the closure
    check_repetitions,
    counterexample,
    representatives,
)
from processgrid.core.schema.regex import compile_portable, parse_portable
from processgrid.core.schema.regex_syntax import MAX_CODE_POINT
from processgrid.core.schema.types import Type
from processgrid.core.schema.verdict import Assignable, NotAssignable, OverLimit

if TYPE_CHECKING:
    from processgrid.core._json import JsonObject

type Side = tuple[str | None, int, int | None]


def side(pattern: str | None, least: int = 0, most: int | None = None) -> Side:
    return (pattern, least, most)


def language(written: Side) -> Language:
    pattern, least, most = written
    return Language(None if pattern is None else parse_portable(pattern), least, most)


def admits(written: Side, text: str) -> bool:
    """Whether the schema admits ``text``, by the matcher of the portable subset."""
    pattern, least, most = written
    if len(text) < least or (most is not None and len(text) > most):
        return False
    return pattern is None or compile_portable(pattern).search(text)


# Each pair: the two sides, whether the first is included in the second, and the other way round.
PAIRS: list[tuple[Side, Side, bool, bool]] = [
    (side("^a+$"), side("a"), True, False),
    (side("^[a-z]+(-[a-z]+)*$"), side("^[a-z-]+$"), True, False),
    (side("^\\d{4}$"), side("^[0-9]+$"), True, False),
    (side("^[A-Z]{3}$"), side("^[A-Z]+$"), True, False),
    (side("^(a|b)$"), side("^[ab]$"), True, True),
    (side("^a$"), side("^(a|b)$"), True, False),
    (side("^.*$"), side(None), True, False),
    (side(".*"), side(None), True, True),
    (side("^a"), side("a"), True, False),
    (side("a$"), side("a"), True, False),
    (side("^a{2,3}$"), side("^a+$"), True, False),
    (side("^a{2,3}$"), side("^a{1,4}$"), True, False),
    (side("^[^a]$"), side("^.$"), False, False),
    (side("^\\w+$"), side("^[A-Za-z0-9_]+$"), True, True),
    (side("^ab|cd$"), side("ab|cd"), True, False),
    (side("^(ab)*$"), side("^(a|b)*$"), True, False),
    (side("^(a*)*$"), side("^a*$"), True, True),
    (side("^$"), side("^a?$"), True, False),
    (side(""), side(None), True, True),
    (side("a^"), side("^b$"), True, False),
    (side("^(a|ab)(c|bcd)$"), side("^(ac|abc|abcd|abbcd)$"), True, True),
    (side("^\u00e9+$"), side("^(\u00e8|\u00e9)+$"), True, False),
    (side("^[a-c][x-z]$"), side("^[a-z]{2}$"), True, False),
    (side("^a{0}$"), side("^$"), True, True),
    (side("^(a|b){3}$"), side("^[ab][ab][ab]$"), True, True),
    (side("^x(a|b)*y$"), side("^x.*y$"), True, False),
    (side("^a*$", 2, 3), side("^a{2,3}$"), True, True),
    (side("^[a-z]*$", 0, 5), side("^[a-z]{0,5}$"), True, True),
    (side(None, 1), side("."), False, True),
    (side("a", 0, 1), side("^a$"), True, True),
    (side("^a+$"), side("^a+$", 0, 10), False, True),
    (side("a|b"), side("[ab]"), True, True),
    (side("^[0-9]{2}$"), side(None, 2, 2), True, False),
    (side("^a{3,}$"), side("^aa+$"), True, False),
    (side("^(\\$|\\^)$"), side("^[$^]$"), True, True),
    (side("$^"), side("^$"), True, True),
    (side("$^", 1), side("^b$"), True, False),
    (side("$^"), side("^b$"), False, False),
]


@pytest.mark.parametrize(("first", "second", "forward", "backward"), PAIRS)
def test_inclusion_is_decided_both_ways(
    first: Side, second: Side, forward: bool, backward: bool
) -> None:
    for source, target, holds in ((first, second, forward), (second, first, backward)):
        found = counterexample(language(source), language(target))
        if holds:
            assert found is None, (source, target, found)
        else:
            assert found is not None, (source, target)
            assert admits(source, found), (source, found)
            assert not admits(target, found), (target, found)


def test_there_are_enough_pairs() -> None:
    assert len(PAIRS) >= 30


def shorter_counterexamples(source: Side, target: Side, length: int) -> list[str]:
    """Every string of a small alphabet, shorter than ``length``, in one side and not the other."""
    alphabet = "aAb0 -\n"
    return [
        text
        for size in range(length)
        for text in map("".join, product(alphabet, repeat=size))
        if admits(source, text) and not admits(target, text)
    ]


@pytest.mark.parametrize(
    ("source", "target", "expected"),
    [
        (side(None), side("a"), ""),
        (side("a"), side("^a+$"), "Aa"),
        (side("^[a-z-]+$"), side("^[a-z]+(-[a-z]+)*$"), "-"),
        (side(None), side("^.*$"), "\n"),
        (side("^a+$"), side("^a+$", 0, 2), "aaa"),
        (side("^a*$", 2), side("^a{2,3}$"), "aaaa"),
        (side("b"), side("^[^b]"), "b"),
        (side("^\u00e9$"), side("^[a-z]$"), "\u00e9"),
        (side("^[\u00e8\u00e9]$"), side("^\u00e9$"), "\u00e8"),
        (side("^[A-Z]$"), side("^B$"), "A"),
        (side("^[0-9]$"), side("^[1-9]$"), "0"),
        (side("^[ -/]$"), side("^[!-/]$"), " "),
        (side("^[!-/]$"), side('^["-/]$'), "!"),
    ],
)
def test_the_counterexample_is_a_shortest_readable_one(
    source: Side, target: Side, expected: str
) -> None:
    assert counterexample(language(source), language(target)) == expected
    assert shorter_counterexamples(source, target, min(len(expected), 4)) == []


def test_the_length_is_counted_beyond_every_bound() -> None:
    # Strings longer than every bound are alike: the search stops there, and decides.
    assert counterexample(language(side("^a*$", 3)), language(side("^a*$", 2))) is None
    assert counterexample(language(side("^a*$", 2)), language(side("^a*$", 3))) == "aa"
    assert counterexample(language(side(None, 0, 3)), language(side(None, 0, 3))) is None
    assert counterexample(language(side(None, 4)), language(side(None, 0, 3))) == "aaaa"
    assert counterexample(language(side(None, 0, 0)), language(side("^$"))) is None


def test_a_language_admits_its_lengths() -> None:
    bounded = Language(None, 2, 3)
    assert [bounded.admits_length(n) for n in range(5)] == [False, False, True, True, False]
    assert Language(None).admits_length(10**9)


def test_representatives_are_readable_where_they_can_be() -> None:
    assert representatives(set()) == [ord("a")]
    assert representatives({0x62}) == [ord("a"), 0x62]
    assert representatives({ord("a"), ord("b")}) == [ord("A"), ord("a"), ord("b")]
    assert representatives({ord("A"), ord("B")}) == [ord("0"), ord("A"), ord("a")]
    assert representatives({ord("0"), ord("1")}) == [ord(" "), ord("0"), ord("a")]
    assert representatives({ord(" "), ord("!"), ord("0")}) == [0, ord(" "), ord("!"), ord("a")]
    assert representatives({ord("!"), ord('"')}) == [ord(" "), ord("!"), ord("a")]
    assert representatives({MAX_CODE_POINT + 1, 5}) == [0, ord("a")]
    assert representatives({MAX_CODE_POINT}) == [ord("a"), MAX_CODE_POINT]


@pytest.mark.parametrize(
    ("pattern", "count"),
    [
        ("a{201}", 201),
        ("a{0,201}", 201),
        ("a{201,}", 201),
        ("(b|(a{1,300}))", 300),
        ("(a{201})*", 201),
        ("a{2,201}", 201),
    ],
)
def test_a_repetition_above_the_limit_is_not_decided(pattern: str, count: int) -> None:
    with pytest.raises(RepetitionError) as refused:
        check_repetitions(parse_portable(pattern))
    assert refused.value.count == count
    assert str(refused.value) == f"a repetition of the pattern counts {count}, more than 200"


def test_a_repetition_at_the_limit_is_decided() -> None:
    check_repetitions(parse_portable(f"^(a{{{MAX_REPETITION}}}|b{{0,{MAX_REPETITION}}})+$"))
    check_repetitions(parse_portable(f"x(y|a{{{MAX_REPETITION},}})"))
    source = language(side(f"^a{{{MAX_REPETITION}}}$"))
    assert counterexample(source, language(side("^a+$"))) is None
    assert counterexample(language(side("^a+$")), source) == "a"


def test_the_repetition_limit_is_part_of_the_answer() -> None:
    verdict = assignable(
        Type({"type": "string", "pattern": "^a{500}$"}), Type({"type": "string", "pattern": "^a+$"})
    )
    assert verdict == NotAssignable(
        "", "", "not decided: a repetition of the pattern counts 500, more than 200"
    )
    verdict = assignable(
        Type({"type": "string"}),
        Type({"properties": {"a": {"pattern": "b{300}"}}, "type": "string"}),
    )
    assert isinstance(verdict, Assignable)
    verdict = assignable(Type({"type": "string"}), Type({"type": "string", "pattern": "b{300}"}))
    assert verdict == NotAssignable(
        "", "", "not decided: a repetition of the pattern counts 300, more than 200"
    )


@pytest.mark.parametrize("pattern", ["^a{201}$", "a{0,201}", "(b|a{201,})", "^a{201}$|x"])
def test_a_repetition_beyond_the_bound_is_not_decided_even_against_itself(pattern: str) -> None:
    # The profile fixes this limit: its answer is "not assignable", reason "not decided", and
    # never the engine's own over-limit answer, which only an exhausted budget of states gives.
    schema: JsonObject = {"type": "string", "pattern": pattern}
    verdict = assignable(Type(schema), Type({**schema}))
    assert verdict == NotAssignable(
        "", "", "not decided: a repetition of the pattern counts 201, more than 200"
    )
    at_the_bound: JsonObject = {"type": "string", "pattern": pattern.replace("201", "200")}
    assert assignable(Type(at_the_bound), Type({**at_the_bound})) == Assignable()


def test_an_automaton_too_large_is_over_the_limit() -> None:
    nested = language(side(f"^((a{{{MAX_REPETITION}}}){{{MAX_REPETITION}}})$"))
    assert MAX_REPETITION**2 > MAX_AUTOMATON_STATES
    with pytest.raises(TooLargeError):
        counterexample(nested, language(side(None)))
    with pytest.raises(TooLargeError):
        counterexample(language(side(None)), nested)


def test_a_pair_over_the_limit_answers_over_limit_in_time() -> None:
    # The automaton of the source would need 200 * 200 states.
    source: JsonObject = {"type": "string", "pattern": "^((a{200}){200})$"}
    started = time.perf_counter()
    verdict = assignable(Type(source), Type({"type": "string", "pattern": "^a+$"}))
    elapsed = time.perf_counter() - started
    assert verdict == OverLimit(
        "the comparison of the patterns at '' and '' needs more states than the engine allows"
    )
    assert elapsed < 2


def test_a_product_over_the_limit_answers_over_limit() -> None:
    # The subset construction of this pattern has 2 ** 21 states.
    schema: JsonObject = {"type": "string", "pattern": "a[ab]{20}$"}
    verdict = assignable(Type(schema), Type({**schema}))
    assert isinstance(verdict, OverLimit)


def test_the_automaton_has_a_budget_of_states() -> None:
    # Two states loop before and after; the sequence of three items, the repetition and its
    # items take the rest: 6 + n states for ``^a{n}$``.
    largest = Language(parse_portable(f"^a{{{MAX_AUTOMATON_STATES - 6}}}$"))
    assert counterexample(largest, largest) is None
    with pytest.raises(TooLargeError):
        counterexample(Language(parse_portable(f"^a{{{MAX_AUTOMATON_STATES - 5}}}$")), largest)


def test_the_search_has_a_budget_of_states() -> None:
    # Every string reads the same states of the automata: the product has one state for each
    # length, up to one above the largest bound.
    assert (
        counterexample(Language(None, MAX_SEARCHED - 2), Language(None, MAX_SEARCHED - 2)) is None
    )
    with pytest.raises(TooLargeError):
        counterexample(Language(None, MAX_SEARCHED - 1), Language(None, MAX_SEARCHED - 1))
    bounded = Language(None, 0, MAX_SEARCHED - 1)
    assert counterexample(bounded, Language(None)) is None
    with pytest.raises(TooLargeError):
        counterexample(Language(None, 0, MAX_SEARCHED), Language(None))


def test_a_search_just_within_the_budget_is_decided() -> None:
    # The subset construction of this pattern has 2 ** 13 states: the product stays within.
    same = language(side("a[ab]{12}$"))
    assert counterexample(same, same) is None


def grouped(depth: int) -> str:
    return "(" * depth + "a" + ")" * depth


def chosen(depth: int) -> str:
    """``(a|(b|(c|…)))``, ``depth`` choices deep, the letters taken in turn."""
    letters = [chr(0x61 + index % 26) for index in range(depth + 1)]
    return "(" + "|(".join(letters[:-1]) + "|" + letters[-1] + ")" * depth


@pytest.mark.parametrize("depth", [101, 1000, 10_000])
def test_groups_nested_to_any_depth_are_compared(depth: int) -> None:
    deep: JsonObject = {"type": "string", "pattern": "^" + grouped(depth) + "$"}
    assert assignable(Type(deep), Type({"type": "string", "pattern": "^a$"})) == Assignable()
    assert assignable(Type({"type": "string", "const": "a"}), Type(deep)) == Assignable()
    verdict = assignable(Type(deep), Type({"type": "string", "pattern": "^b$"}))
    assert verdict == NotAssignable("", "", "the source admits 'a'; the target does not", "a")
    assert compile_portable(grouped(depth)).search("xax")


def test_a_deep_choice_is_compared() -> None:
    deep: JsonObject = {"type": "string", "pattern": "^" + chosen(1000) + "$"}
    letters: JsonObject = {"type": "string", "pattern": "^[a-z]$"}
    assert assignable(Type(deep), Type(letters)) == Assignable()
    assert assignable(Type(letters), Type(deep)) == Assignable()
    verdict = assignable(Type(deep), Type({"type": "string", "pattern": "^[a-y]$"}))
    assert verdict == NotAssignable("", "", "the source admits 'z'; the target does not", "z")
    assert compile_portable(chosen(1000)).search("z")


def test_a_closure_that_takes_a_state_twice_is_stopped() -> None:
    automaton = _Automaton(None)
    assert automaton.closure(1 << automaton.begin) == 1 << automaton.begin | 1 << automaton.final
    # Fewer states than the closure finds stand for one that takes a state again: a defect.
    automaton.moves = automaton.moves[:1]
    with pytest.raises(RuntimeError, match=r"^the closure takes a state twice$"):
        automaton.closure(1 << automaton.begin, first=True)
