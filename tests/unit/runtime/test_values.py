"""Values and instants that cross the border of the engine."""

import math
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from enum import StrEnum

import pytest

from processgrid.core.documents import Parsed, read_json
from processgrid.runtime.instants import after, read, write
from processgrid.runtime.jsondata import DEPTH, NotJsonError, json_data, write_json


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
