"""The instant of a wait as a command writes it."""

import pytest
from tests.unit.interpreter.runs import check

from processgrid.core.interpreter.instants import in_utc

WRITTEN = [
    ("2026-03-02T08:00:00Z", "2026-03-02T08:00:00Z"),
    ("2026-03-02T08:00:00+01:00", "2026-03-02T07:00:00Z"),
    ("2026-03-02T08:00:00-05:30", "2026-03-02T13:30:00Z"),
    ("2026-03-02T08:00:00-00:00", "2026-03-02T08:00:00Z"),
    # The format date-time admits small letters.
    ("2026-03-02t08:01:02z", "2026-03-02T08:01:02Z"),
    # The day, the month and the year follow the offset, over a leap day too.
    ("2028-03-01T00:30:00+01:00", "2028-02-29T23:30:00Z"),
    ("2026-03-01T00:30:00+01:00", "2026-02-28T23:30:00Z"),
    ("2026-12-31T23:30:00-01:00", "2027-01-01T00:30:00Z"),
    # The fraction has the digits that are needed, nine at most, and is never rounded.
    ("2026-03-02T08:00:00.000Z", "2026-03-02T08:00:00Z"),
    ("2026-03-02T08:00:00.1200000009Z", "2026-03-02T08:00:00.12Z"),
    ("2026-03-02T08:00:00.0000000009Z", "2026-03-02T08:00:00Z"),
    ("2026-03-02T08:00:00.1234567899+02:00", "2026-03-02T06:00:00.123456789Z"),
    ("2026-03-02T08:00:00.100200Z", "2026-03-02T08:00:00.1002Z"),
    # A leap second.
    ("2016-12-31T23:59:60Z", "2016-12-31T23:59:60Z"),
    ("2017-01-01T08:59:60.50+09:00", "2016-12-31T23:59:60.5Z"),
    ("2016-12-31T23:59:60+01:00", "2016-12-31T23:00:00Z"),
    ("2016-12-31T23:59:60-00:01", "2017-01-01T00:01:00Z"),
    ("2017-01-01T00:58:60+01:00", "2016-12-31T23:59:00Z"),
    # The first and the last years.
    ("0001-01-01T00:00:00Z", "0001-01-01T00:00:00Z"),
    ("0000-12-31T23:59:00-00:01", "0001-01-01T00:00:00Z"),
    ("0004-02-29T00:00:00-23:59", "0004-02-29T23:59:00Z"),
    ("0399-12-31T23:00:00-02:00", "0400-01-01T01:00:00Z"),
    ("9999-12-31T23:59:59.999999999Z", "9999-12-31T23:59:59.999999999Z"),
    ("9998-12-31T23:59:60Z", "9998-12-31T23:59:60Z"),
    ("9999-11-30T23:59:60Z", "9999-11-30T23:59:60Z"),
    ("9999-12-30T23:59:60Z", "9999-12-30T23:59:60Z"),
    ("9999-12-31T22:59:60Z", "9999-12-31T23:00:00Z"),
]


@pytest.mark.parametrize(("written", "utc"), WRITTEN)
def test_an_instant_is_written_in_utc_i_wait_2(written: str, utc: str) -> None:
    assert in_utc(written) == utc
    check({"type": "start-timer", "cause": 1, "timer": "hold#1/wait", "at": utc}, "command")


@pytest.mark.parametrize(
    "written",
    [
        "0000-01-01T00:00:00+00:01",
        "0000-12-31T23:59:59.999Z",
        "0001-01-01T00:30:00+01:00",
        "9999-12-31T23:59:59-00:01",
        "9999-12-31T23:59:60Z",
    ],
)
def test_an_instant_outside_the_range_of_a_timestamp_is_none(written: str) -> None:
    assert in_utc(written) is None
