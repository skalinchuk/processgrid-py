"""Exact scores: their one text, reading it back, and cutting to six places."""

import sys
from decimal import Decimal, DecimalException, Inexact, Rounded, localcontext
from fractions import Fraction
from typing import TYPE_CHECKING

import pytest

from processgrid.core.evaluation.exact import (
    _multiplicity,  # pyright: ignore[reportPrivateUsage] - checked alone: a wrong one never ends
    count,
    cut,
    exact,
    is_number,
    json_key,
    read_score,
    score_text,
)

if TYPE_CHECKING:
    from processgrid.core._json import JsonValue


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (Fraction(0), "0"),
        (Fraction(1), "1"),
        (Fraction(1, 2), "0.5"),
        (Fraction(1, 3), "1/3"),
        (Fraction(2, 3), "2/3"),
        (Fraction(1, 8), "0.125"),
        (Fraction(1, 20), "0.05"),
        (Fraction(3, 40), "0.075"),
        (Fraction(1, 10**12), "0.000000000001"),
        (Fraction(1, 6), "1/6"),
        (Fraction(7, 10), "0.7"),
        (Fraction(9, 16), "0.5625"),
        (Fraction(4, 625), "0.0064"),
        (Fraction(83, 415), "0.2"),
    ],
)
def test_a_score_has_one_text(value: Fraction, text: str) -> None:
    assert score_text(value) == text
    assert read_score(text) == value


@pytest.mark.parametrize("value", [Fraction(-1, 10), Fraction(11, 10), Fraction(2)])
def test_a_value_outside_zero_to_one_is_no_score(value: Fraction) -> None:
    with pytest.raises(ValueError, match="not a score"):
        score_text(value)


@pytest.mark.parametrize(
    "text",
    [
        "0.50",
        "2/6",
        "1.0",
        "0.",
        ".5",
        "00",
        "01",
        "2/1",
        "1/1",
        "3/2",
        "0/1",
        "1/0",
        "-0",
        " 1",
        "",
    ],
)
def test_a_text_not_in_its_one_form_is_refused(text: str) -> None:
    with pytest.raises(ValueError, match="exact score"):
        read_score(text)


def test_exact_takes_integers_and_decimals_and_nothing_else() -> None:
    assert exact(3) == 3
    assert exact(Decimal("0.1")) == Fraction(1, 10)
    not_numbers: list[JsonValue] = [True, "1", None, [1], {"a": 1}]
    for value in not_numbers:
        with pytest.raises(TypeError, match="not a number"):
            exact(value)
    for infinite in (Decimal("NaN"), Decimal("Infinity")):
        with pytest.raises(TypeError, match="not a finite number"):
            exact(infinite)


def test_is_number() -> None:
    assert is_number(0)
    assert is_number(Decimal("1.5"))
    assert not is_number(True)
    assert not is_number(False)
    assert not is_number("0.5")
    assert not is_number(None)
    assert not is_number(Decimal("NaN"))


def test_a_count_is_a_whole_number_not_below_zero() -> None:
    assert count(0) == 0
    assert count(750) == 750
    assert count(Decimal("750.0")) == 750
    assert count(Decimal("7.5E+2")) == 750
    assert count(Decimal("-0.0")) == 0
    not_counts: list[JsonValue] = [
        -1,
        Decimal("-1.0"),
        Decimal("750.5"),
        Decimal("0.1"),
        Decimal("NaN"),
        True,
        False,
        "750",
        None,
        [1],
    ]
    for value in not_counts:
        assert count(value) is None, value


@pytest.mark.parametrize(
    ("value", "written"),
    [
        (Fraction(1), 1),
        (Fraction(0), 0),
        (Fraction(1999, 3000), Decimal("0.666333")),
        (Fraction(2, 3), Decimal("0.666666")),
        (Fraction(1, 2), Decimal("0.5")),
        (Fraction(1, 10**7), 0),
        (Fraction(1, 10**6), Decimal("0.000001")),
        (Fraction(999_999_9, 10**7), Decimal("0.999999")),
    ],
)
def test_cut_to_six_places_toward_zero(value: Fraction, written: int | Decimal) -> None:
    found = cut(value)
    assert found == written
    assert type(found) is type(written)
    assert str(found) == str(written)


def test_json_key_is_equality_as_json_data() -> None:
    assert json_key(1) == json_key(Decimal("1.0"))
    assert json_key({"a": [1, "x"]}) == json_key({"a": [Decimal("1.00"), "x"]})
    assert json_key(True) != json_key(1)
    assert json_key(None) != json_key(False)
    assert json_key("1") != json_key(1)
    assert json_key([1, 2]) != json_key([2, 1])
    assert json_key({"a": 1}) != json_key({"b": 1})
    assert json_key({"a": 1}) != json_key({"a": 2})
    assert json_key([]) != json_key({})


LONG = 5000
"""More digits than Python converts between an integer and its text by default."""


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (Fraction(1, 10**2000), "0." + "0" * 1999 + "1"),
        (Fraction(1, 10**LONG), "0." + "0" * (LONG - 1) + "1"),
        (Fraction(1, 2**LONG), None),
        (Fraction(1, 5**LONG), None),
        (Fraction(3, 2**LONG * 5**7), None),
        (Fraction(10**LONG - 1, 10**LONG), "0." + "9" * LONG),
        (Fraction(1, 3 * 10**LONG), "1/3" + "0" * LONG),
        (Fraction(10**LONG, 3 * 10**LONG + 1), None),
    ],
)
def test_a_score_of_any_length_has_its_one_text(value: Fraction, text: str | None) -> None:
    written = score_text(value)
    if text is not None:
        assert written == text
    assert read_score(written) == value


@pytest.mark.parametrize(
    ("twos", "fives", "places"),
    [(LONG, 0, LONG), (0, LONG, LONG), (3, LONG, LONG), (LONG, 1, LONG), (7, 3, 7), (1, 1, 1)],
)
def test_a_terminating_score_has_as_many_places_as_its_denominator_needs(
    twos: int, fives: int, places: int
) -> None:
    written = score_text(Fraction(1, 2**twos * 5**fives))
    assert written.startswith("0.")
    assert len(written) - 2 == places


def test_the_limit_of_integer_text_is_left_unchanged() -> None:
    limit = sys.get_int_max_str_digits()
    score_text(Fraction(1, 3 * 10**LONG))
    read_score("0." + "0" * LONG + "1")
    assert sys.get_int_max_str_digits() == limit


@pytest.mark.parametrize("traps", [[], [Inexact, Rounded]])
def test_cut_does_not_depend_on_the_decimal_context(traps: list[type[DecimalException]]) -> None:
    with localcontext() as context:
        context.prec = 2
        for trap in traps:
            context.traps[trap] = True
        found = cut(Fraction(2, 3))
        assert cut(Fraction(1, 2)) == Decimal("0.5")
        assert str(cut(Fraction(1999, 3000))) == "0.666333"
        assert str(cut(Fraction(3, 1000))) == "0.003"
        assert str(cut(Fraction(1, 10**6))) == "0.000001"
    assert str(found) == "0.666666"
    assert found == Decimal("0.666666")


@pytest.mark.parametrize(
    ("number", "prime", "found"),
    [(5, 2, (0, 5)), (2, 2, (1, 1)), (12, 2, (2, 3)), (8, 2, (3, 1)), (250, 5, (3, 2))],
)
def test_the_multiplicity_of_a_prime(number: int, prime: int, found: tuple[int, int]) -> None:
    assert _multiplicity(number, prime) == found
