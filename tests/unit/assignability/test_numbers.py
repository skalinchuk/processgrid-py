"""Exact numbers: equality as JSON data, bounds, steps and lattices."""

from decimal import Decimal
from fractions import Fraction

import pytest

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.schema.assignability.bounds import (
    MAX_ENUMERATION,
    Bound,
    Numbers,
    count,
    declared,
    first,
    integral,
    last,
    lcm,
    lower,
    numbers,
    step,
    unlisted,
    upper,
)
from processgrid.core.schema.assignability.values import (
    MAX_EXPONENT,
    TooLargeNumberError,
    exact,
    identity,
    is_number,
    json_equal,
    kind,
    significand,
    to_json_number,
)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, "null"),
        (True, "boolean"),
        (False, "boolean"),
        ("1", "string"),
        ([], "array"),
        ({}, "object"),
        (1, "integer"),
        (Decimal("1.0"), "integer"),
        (Decimal("1.5"), "number"),
        (Decimal("-0.1"), "number"),
    ],
)
def test_the_kind_of_a_value(value: JsonValue, expected: str) -> None:
    assert kind(value) == expected


def test_a_boolean_is_not_a_number() -> None:
    assert is_number(1)
    assert is_number(Decimal("0.5"))
    assert not is_number(True)
    assert not is_number("1")


@pytest.mark.parametrize(
    ("left", "right"),
    [
        (1, Decimal("1.0")),
        (Decimal("0.10"), Decimal("0.1")),
        ("a", "a"),
        (None, None),
        (True, True),
        ([1, "a"], [Decimal("1.0"), "a"]),
        ({"a": 1}, {"a": Decimal("1.00")}),
    ],
)
def test_values_equal_as_json_data(left: JsonValue, right: JsonValue) -> None:
    assert json_equal(left, right)
    assert json_equal(right, left)
    assert identity(left) == identity(right) or isinstance(left, list | dict)


@pytest.mark.parametrize(
    ("left", "right"),
    [
        (True, 1),
        (False, 0),
        (1, "1"),
        (None, False),
        ("a", "b"),
        (1, 2),
        ([1], [1, 1]),
        ([1, 2], [1, 3]),
        ([1], {"a": 1}),
        ({"a": 1}, {"b": 1}),
        ({"a": 1}, {"a": 2}),
        ([], {}),
        (1, True),
        (0, None),
    ],
)
def test_values_that_differ_as_json_data(left: JsonValue, right: JsonValue) -> None:
    assert not json_equal(left, right)
    assert not json_equal(right, left)
    assert identity(left) != identity(right) or isinstance(left, list | dict)


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (Fraction(3), "3"),
        (Fraction(-7), "-7"),
        (Fraction(1, 2), "0.5"),
        (Fraction(-1, 8), "-0.125"),
        (Fraction(3, 20), "0.15"),
        (Fraction(10**30 + 1, 10**20), "10000000000.00000000000000000001"),
    ],
)
def test_a_number_is_written_exactly(value: Fraction, text: str) -> None:
    number = to_json_number(value)
    assert str(number) == text
    assert Fraction(number) == value
    assert isinstance(number, int) == (value.denominator == 1)


@pytest.mark.parametrize(
    ("number", "value"),
    [
        (Decimal("1e1000"), Fraction(10**1000)),
        (Decimal("-9.5e1000"), Fraction(-95 * 10**999)),
        (Decimal("1e-1000"), Fraction(1, 10**1000)),
        (Decimal("-1.5e-999"), Fraction(-15, 10**1000)),
        (Decimal("0.1"), Fraction(1, 10)),
        (Decimal("0"), Fraction(0)),
        (10**1001 - 1, Fraction(10**1001 - 1)),
        (-(10**1001) + 1, Fraction(-(10**1001) + 1)),
        # Insignificant zeroes count for nothing: the limits are on the value.
        (Decimal("1." + "0" * 1001), Fraction(1)),
        (Decimal("-2." + "0" * 4300), Fraction(-2)),
        (Decimal("0." + "0" * 999 + "1" + "0" * 50), Fraction(1, 10**1000)),
        (Decimal("1" + "0" * 1000 + "." + "0" * 2000), Fraction(10**1000)),
        (Decimal("0E+5000"), Fraction(0)),
        (Decimal("-0E-5000"), Fraction(0)),
        (Decimal("1E+1001") / 10, Fraction(10**1000)),
    ],
)
def test_numbers_up_to_the_limit_are_exact(number: int | Decimal, value: Fraction) -> None:
    assert MAX_EXPONENT == 1000
    assert exact(number) == value


@pytest.mark.parametrize(
    "number",
    [
        Decimal("1e1001"),
        Decimal("-1e1001"),
        Decimal("9.99e1001"),
        Decimal("1e-1001"),
        Decimal("1.5e-1000"),
        Decimal("1e50000000"),
        Decimal("-1e-50000000"),
        10**1001,
        -(10**1001),
        # Significant digits past the limit, behind zeroes or before them.
        Decimal("0." + "0" * 1000 + "1" + "0" * 50),
        Decimal("1." + "0" * 1000 + "1" + "0" * 2000),
        Decimal("1" + "0" * 1001 + "." + "0" * 2000),
    ],
)
def test_numbers_beyond_the_limit_are_not_computed(number: int | Decimal) -> None:
    with pytest.raises(TooLargeNumberError):
        exact(number)


@pytest.mark.parametrize(
    ("number", "parts"),
    [
        (Decimal("1.000"), (1, 1, 0)),
        (Decimal("-0.0100"), (-1, 1, -2)),
        (Decimal("1200"), (12, 2, 2)),
        (Decimal("1.2E+5"), (12, 2, 4)),
        (Decimal("102.30"), (1023, 4, -1)),
        (Decimal("0.00"), (0, 0, 0)),
        (Decimal("-0E+7"), (0, 0, 0)),
        (Decimal("7"), (7, 1, 0)),
    ],
)
def test_a_number_is_split_without_its_insignificant_zeroes(
    number: Decimal, parts: tuple[int, int, int]
) -> None:
    assert significand(number) == parts


def test_a_long_coefficient_is_built_beyond_the_limit_of_int_text() -> None:
    digits = "9" * 5000
    coefficient, length, exponent = significand(Decimal(digits + "." + "0" * 10))
    assert (coefficient + 1) == 10**5000
    assert (length, exponent) == (5000, 0)


@pytest.mark.parametrize("number", [Decimal("NaN"), Decimal("Infinity"), Decimal("-Infinity")])
def test_a_number_that_is_not_finite_has_no_significand(number: Decimal) -> None:
    with pytest.raises(ValueError, match=r"is not a finite number$"):
        significand(number)


def test_a_number_that_is_not_listed_is_found_within_the_source() -> None:
    lattice = Numbers(
        Bound(Fraction(0), open=False), Bound(Fraction(2), open=False), Fraction(1), None
    )
    assert unlisted(lattice, {Fraction(0), Fraction(1)}) == 2
    # Every point is listed: the numbers past the upper end are not the source's.
    assert unlisted(lattice, {Fraction(0), Fraction(1), Fraction(2)}) is None
    upward = Numbers(Bound(Fraction(0), open=False), None, Fraction(1), None)
    assert unlisted(upward, {Fraction(0), Fraction(1), Fraction(2)}) == 3


def test_counts_and_keywords() -> None:
    assert count({"minLength": 3}, "minLength") == 3
    assert count({"minLength": Decimal("3.0")}, "minLength") == 3
    assert count({}, "minLength") is None
    assert count({"minLength": True}, "minLength") is None


@pytest.mark.parametrize(
    ("schema", "expected"),
    [
        ({}, None),
        ({"minimum": 1}, Bound(Fraction(1), open=False)),
        ({"exclusiveMinimum": 1}, Bound(Fraction(1), open=True)),
        ({"minimum": 1, "exclusiveMinimum": 1}, Bound(Fraction(1), open=True)),
        ({"minimum": 2, "exclusiveMinimum": 1}, Bound(Fraction(2), open=False)),
        ({"minimum": 1, "exclusiveMinimum": 2}, Bound(Fraction(2), open=True)),
        ({"minimum": Decimal("0.1")}, Bound(Fraction(1, 10), open=False)),
    ],
)
def test_the_lower_bound_is_the_greater(schema: JsonObject, expected: Bound | None) -> None:
    assert lower(schema) == expected


@pytest.mark.parametrize(
    ("schema", "expected"),
    [
        ({}, None),
        ({"maximum": 1}, Bound(Fraction(1), open=False)),
        ({"exclusiveMaximum": 1}, Bound(Fraction(1), open=True)),
        ({"maximum": 1, "exclusiveMaximum": 1}, Bound(Fraction(1), open=True)),
        ({"maximum": 1, "exclusiveMaximum": 2}, Bound(Fraction(1), open=False)),
        ({"maximum": 2, "exclusiveMaximum": 1}, Bound(Fraction(1), open=True)),
    ],
)
def test_the_upper_bound_is_the_lesser(schema: JsonObject, expected: Bound | None) -> None:
    assert upper(schema) == expected


def test_the_least_common_multiple_of_rationals() -> None:
    assert lcm(Fraction(1, 10), Fraction(1)) == 1
    assert lcm(Fraction(3, 10), Fraction(1, 4)) == Fraction(3, 2)
    assert lcm(Fraction(2), Fraction(3)) == 6


def test_the_step_of_numbers_and_of_integers() -> None:
    assert step({}, integer=False) is None
    assert step({}, integer=True) == 1
    assert step({"multipleOf": Decimal("0.5")}, integer=False) == Fraction(1, 2)
    assert step({"multipleOf": Decimal("0.5")}, integer=True) == 1
    assert step({"multipleOf": Decimal("1.5")}, integer=True) == 3
    assert step({"multipleOf": 4}, integer=True) == 4


@pytest.mark.parametrize(
    ("schema", "expected"),
    [
        ({"type": "integer"}, True),
        ({"type": ["integer", "null"]}, True),
        ({"type": ["null", "integer"]}, True),
        ({"type": "number", "multipleOf": 2}, True),
        ({"type": "number", "multipleOf": Decimal("2.0")}, True),
        ({"type": "number", "multipleOf": Decimal("0.5")}, False),
        ({"type": "number"}, False),
    ],
)
def test_integral_sources(schema: JsonObject, expected: bool) -> None:
    assert integral(schema) == expected


def test_the_declared_types() -> None:
    assert declared({"type": "string"}) == ("string",)
    assert declared({"type": ["string", "null"]}) == ("string", "null")
    assert declared({"type": ["string", 1]}) == ("string",)
    assert declared({}) == ()
    assert declared({"type": 1}) == ()


@pytest.mark.parametrize(
    ("bound", "size", "low", "high"),
    [
        (None, Fraction(1), None, None),
        (Bound(Fraction(1), open=False), Fraction(1), 1, 1),
        (Bound(Fraction(1), open=True), Fraction(1), 2, 0),
        (Bound(Fraction(3, 2), open=False), Fraction(1), 2, 1),
        (Bound(Fraction(3, 2), open=True), Fraction(1), 2, 1),
        (Bound(Fraction(-3, 2), open=False), Fraction(1), -1, -2),
        (Bound(Fraction(1), open=False), Fraction(3, 10), Fraction(6, 5), Fraction(9, 10)),
        (Bound(Fraction(1), open=True), Fraction(3, 10), Fraction(6, 5), Fraction(9, 10)),
        (Bound(Fraction(6, 5), open=True), Fraction(3, 10), Fraction(3, 2), Fraction(9, 10)),
    ],
)
def test_the_first_and_last_points(
    bound: Bound | None, size: Fraction, low: Fraction | None, high: Fraction | None
) -> None:
    assert first(bound, size) == low
    assert last(bound, size) == high


def test_a_small_lattice_is_listed() -> None:
    found = numbers({"minimum": 0, "exclusiveMaximum": 3}, integer=True)
    assert found.points == tuple(map(Fraction, (0, 1, 2)))
    assert found.low == Bound(Fraction(0), open=False)
    assert found.high == Bound(Fraction(2), open=False)
    assert found.step == 1


def test_a_lattice_of_exactly_the_limit_is_listed_and_one_more_is_not() -> None:
    listed = numbers({"minimum": 1, "maximum": MAX_ENUMERATION}, integer=True)
    assert listed.points is not None
    assert len(listed.points) == MAX_ENUMERATION
    assert listed.points[-1] == MAX_ENUMERATION
    more = numbers({"minimum": 0, "maximum": MAX_ENUMERATION}, integer=True)
    assert more.points is None
    assert more.low == Bound(Fraction(0), open=False)
    assert more.high == Bound(Fraction(MAX_ENUMERATION), open=False)


def test_a_lattice_with_no_point_is_empty() -> None:
    empty = numbers({"minimum": Decimal("0.1"), "maximum": Decimal("0.9")}, integer=True)
    assert empty == Numbers(
        Bound(Fraction(1), open=False), Bound(Fraction(0), open=False), Fraction(1), ()
    )
    assert numbers({"minimum": 1, "maximum": 1}, integer=True).points == (Fraction(1),)


def test_a_lattice_bounded_on_one_side() -> None:
    found = numbers({"exclusiveMinimum": 0}, integer=True)
    assert found.points is None
    assert found.low == Bound(Fraction(1), open=False)
    assert found.high is None
    above = numbers({"exclusiveMaximum": 0, "multipleOf": Decimal("0.5")}, integer=False)
    assert above.low is None
    assert above.high == Bound(Fraction(-1, 2), open=False)


@pytest.mark.parametrize(
    ("schema", "points"),
    [
        ({"minimum": 1, "maximum": 1}, (Fraction(1),)),
        ({"minimum": 2, "maximum": 1}, ()),
        ({"minimum": 1, "exclusiveMaximum": 1}, ()),
        ({"exclusiveMinimum": 1, "maximum": 1}, ()),
        ({"minimum": 1, "maximum": 2}, None),
        ({"minimum": 1}, None),
        ({"maximum": 1}, None),
    ],
)
def test_an_interval_without_a_step(
    schema: JsonObject, points: tuple[Fraction, ...] | None
) -> None:
    found = numbers(schema, integer=False)
    assert found.points == points
    assert found.step is None
    assert found.low == lower(schema)
    assert found.high == upper(schema)
