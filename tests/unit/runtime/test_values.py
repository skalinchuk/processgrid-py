"""Values and instants that cross the border of the engine."""

import math
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from enum import StrEnum
from typing import TYPE_CHECKING

import pytest

from processgrid.core.documents import Parsed, read_json
from processgrid.runtime.instants import after, read, write
from processgrid.runtime.jsondata import (
    DEPTH,
    VALUES,
    NotJsonError,
    copied,
    json_data,
    write_json,
)

if TYPE_CHECKING:
    from processgrid.core._json import JsonValue


class Unit(StrEnum):
    GRAM = "g"


def test_what_is_json_data() -> None:
    given = {"a": (1, 2.5, True, None), "b": Decimal("1.10"), "c": Unit.GRAM}
    found = json_data(given)
    assert found == {"a": [1, Decimal("2.5"), True, None], "b": Decimal("1.10"), "c": "g"}
    assert isinstance(found, dict)
    assert type(found["c"]) is str
    text = write_json(found)
    assert text == '{"a":[1,2.5,true,null],"b":1.10,"c":"g"}'
    assert read_json(text.encode()) == Parsed(found)


@pytest.mark.parametrize(
    "value",
    [math.nan, math.inf, Decimal("NaN"), {1, 2}, b"a", {1: 2}, "\ud800", {"\ud800": 1}, 1 << 5000],
)
def test_what_is_not(value: object) -> None:
    with pytest.raises(NotJsonError):
        json_data([value])


def test_the_nesting_is_bounded() -> None:
    value: object = 1
    for _ in range(DEPTH):
        value = [value]
    json_data(value)
    with pytest.raises(NotJsonError):
        json_data([value])


class Endless(Mapping[str, object]):
    """A mapping whose members never end, or cannot be read."""

    def __init__(self, problem: Exception | None = None) -> None:
        self._problem = problem

    def __getitem__(self, name: str) -> object:
        if self._problem is not None:
            raise self._problem
        return name

    def __iter__(self) -> Iterator[str]:
        number = 0
        while True:
            number += 1
            yield str(number)

    def __len__(self) -> int:
        return 1


class Forever(list[int]):
    def __iter__(self) -> Iterator[int]:
        while True:
            yield 1


class Cents(Decimal):
    def __str__(self) -> str:
        raise ValueError("no text")


@pytest.mark.parametrize(
    ("value", "what"),
    [
        (Decimal("sNaN"), "a number that is not finite"),
        (Decimal("-Infinity"), "a number that is not finite"),
        (Decimal("1E+400"), "a number beyond the range of a double"),
        (
            Endless(RuntimeError("the password is x")),
            r"a value that cannot be read \(RuntimeError\)",
        ),
        (Endless(), "more than 50000 values"),
        (Forever(), "more than 50000 values"),
    ],
)
def test_what_cannot_be_taken_is_named_and_not_quoted(value: object, what: str) -> None:
    with pytest.raises(NotJsonError, match=f"^{what}$"):
        json_data(value)


def test_a_value_of_a_subclass_becomes_a_plain_one() -> None:
    found = json_data([Cents("1.5"), True])
    assert found == [Decimal("1.5"), True]
    assert isinstance(found, list)
    assert type(found[0]) is Decimal


def test_the_values_are_counted_wherever_they_appear() -> None:
    """One more than the bound is refused, also when a part is shared."""
    half = [1] * (VALUES // 2 - 1)
    with pytest.raises(NotJsonError, match="more than"):
        json_data([half, half])
    half.pop()
    json_data([half, half, 1])
    with pytest.raises(NotJsonError, match="more than"):
        json_data([half, half, 1, 1])
    shared: object = "x"
    for _ in range(60):
        shared = [shared, shared]
    with pytest.raises(NotJsonError, match="more than"):
        json_data(shared)


def test_a_copy_of_data_of_the_core_has_no_bound() -> None:
    """What was put together from several results may be larger than one, and deeper."""
    many: list[JsonValue] = [1] * (VALUES + 1)
    deep: JsonValue = many
    for _ in range(DEPTH + 1):
        deep = {"a": deep}
    assert copied(deep) == deep
    assert copied(deep) is not deep


@pytest.mark.parametrize(
    ("text", "written"),
    [
        ("2026-03-02T09:15:00Z", "2026-03-02T09:15:00Z"),
        ("2026-03-02T10:15:00.250+01:00", "2026-03-02T09:15:00.25Z"),
        # A finer fraction is rounded up: a timer is never early.
        ("2026-03-02T09:15:00.0000001Z", "2026-03-02T09:15:00.000001Z"),
        ("9999-12-31T23:59:59.9999999Z", "9999-12-31T23:59:59.999999Z"),
    ],
)
def test_an_instant_is_read_and_written(text: str, written: str) -> None:
    assert write(read(text)) == written


def test_an_instant_after_another() -> None:
    now = datetime(2026, 1, 1, 1, tzinfo=timezone(timedelta(hours=1)))
    assert after(now, 1500) == datetime(2026, 1, 1, 0, 0, 1, 500000, tzinfo=UTC)
    assert after(now, 10**18).year == 9999
