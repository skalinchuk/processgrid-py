"""Timestamps, durations, the text of a double, the ASCII case functions and the patterns of CEL."""

import math
import time

import pytest

from processgrid.core.cel.functions import (
    MAX_DURATION,
    MAX_TIMESTAMP,
    MIN_TIMESTAMP,
    NANOS,
    Duration,
    Timestamp,
    duration_in_range,
    format_double,
    format_duration,
    format_timestamp,
    lower_ascii,
    parse_duration,
    parse_timestamp,
    pattern_problem,
    search,
    timestamp_in_range,
    upper_ascii,
)
from processgrid.core.schema.regex_syntax import NotPortableError

DAY = 86_400 * NANOS


def test_the_ranges() -> None:
    assert NANOS == 1_000_000_000
    assert format_timestamp(Timestamp(MIN_TIMESTAMP)) == "0001-01-01T00:00:00Z"
    assert format_timestamp(Timestamp(MAX_TIMESTAMP)) == "9999-12-31T23:59:59.999999999Z"
    assert MAX_DURATION == 315_576_000_000 * NANOS + 999_999_999
    assert timestamp_in_range(MIN_TIMESTAMP) == Timestamp(MIN_TIMESTAMP)
    assert timestamp_in_range(MIN_TIMESTAMP - 1) is None
    assert timestamp_in_range(MAX_TIMESTAMP) == Timestamp(MAX_TIMESTAMP)
    assert timestamp_in_range(MAX_TIMESTAMP + 1) is None
    assert duration_in_range(MAX_DURATION) == Duration(MAX_DURATION)
    assert duration_in_range(-MAX_DURATION) == Duration(-MAX_DURATION)
    assert duration_in_range(MAX_DURATION + 1) is None
    assert duration_in_range(-MAX_DURATION - 1) is None


@pytest.mark.parametrize(
    ("text", "nanos"),
    [
        ("1970-01-01T00:00:00Z", 0),
        ("1970-01-02T00:00:00Z", DAY),
        ("1969-12-31T23:59:59Z", -NANOS),
        ("1970-01-01T00:00:00.5Z", NANOS // 2),
        ("1970-01-01T00:00:00.000000001Z", 1),
        ("1970-01-01T01:02:03Z", (3600 + 120 + 3) * NANOS),
        ("1970-01-01T01:00:00+01:00", 0),
        ("1970-01-01T00:00:00-00:30", 1800 * NANOS),
        ("1970-01-01T00:00:00+23:59", -(23 * 3600 + 59 * 60) * NANOS),
        ("2024-02-29T23:59:59Z", (19782 * 86_400 + 86_399) * NANOS),
        ("0001-01-01T00:00:00Z", MIN_TIMESTAMP),
    ],
)
def test_parsing_a_timestamp(text: str, nanos: int) -> None:
    assert parse_timestamp(text) == Timestamp(nanos)


@pytest.mark.parametrize(
    "text",
    [
        "1970-01-01t00:00:00Z",
        "1970-01-01T00:00:00z",
        "1970-01-01 00:00:00Z",
        "1970-01-01T00:00:00",
        "1970-01-01T00:00:00.Z",
        "1970-01-01T00:00:00.0000000001Z",
        "1970-1-01T00:00:00Z",
        "2023-02-29T00:00:00Z",
        "2024-13-01T00:00:00Z",
        "2024-00-01T00:00:00Z",
        "0000-01-01T00:00:00Z",
        "1970-01-01T24:00:00Z",
        "1970-01-01T00:60:00Z",
        "1970-01-01T00:00:60Z",
        "1970-01-01T00:00:00+24:00",
        "1970-01-01T00:00:00+00:60",
        "1970-01-01T00:00:00+0100",
        "0001-01-01T00:00:00+00:01",
        "9999-12-31T23:59:59-00:01",
        " 1970-01-01T00:00:00Z",
    ],
)
def test_a_timestamp_that_does_not_parse(text: str) -> None:
    assert parse_timestamp(text) is None


@pytest.mark.parametrize(
    ("nanos", "text"),
    [
        (0, "1970-01-01T00:00:00Z"),
        (-1, "1969-12-31T23:59:59.999999999Z"),
        (NANOS // 2, "1970-01-01T00:00:00.500Z"),
        (1_000_000, "1970-01-01T00:00:00.001Z"),
        (1_000, "1970-01-01T00:00:00.000001Z"),
        (1_100_000, "1970-01-01T00:00:00.001100Z"),
        (1_000_001, "1970-01-01T00:00:00.001000001Z"),
        (100, "1970-01-01T00:00:00.000000100Z"),
        (123_400, "1970-01-01T00:00:00.000123400Z"),
        (120_000_000, "1970-01-01T00:00:00.120Z"),
        (123_000_000, "1970-01-01T00:00:00.123Z"),
        (123_400_000, "1970-01-01T00:00:00.123400Z"),
        (123_456_000, "1970-01-01T00:00:00.123456Z"),
        (123_456_700, "1970-01-01T00:00:00.123456700Z"),
        (DAY + 3_723 * NANOS, "1970-01-02T01:02:03Z"),
    ],
)
def test_writing_a_timestamp(nanos: int, text: str) -> None:
    assert format_timestamp(Timestamp(nanos)) == text


@pytest.mark.parametrize(
    ("text", "nanos"),
    [
        ("0s", 0),
        ("1h", 3600 * NANOS),
        ("1m", 60 * NANOS),
        ("1s", NANOS),
        ("1ms", 1_000_000),
        ("1us", 1_000),
        ("1ns", 1),
        ("1h30m", 5400 * NANOS),
        ("-1.5h", -5400 * NANOS),
        ("1.5s", 1_500_000_000),
        ("0.0000000015s", 1),
        ("1.9ns", 1),
        ("2m3s", 123 * NANOS),
        ("1s1s", 2 * NANOS),
        ("315576000000s", 315_576_000_000 * NANOS),
    ],
)
def test_parsing_a_duration(text: str, nanos: int) -> None:
    assert parse_duration(text) == Duration(nanos)


@pytest.mark.parametrize(
    "text",
    ["", "1", "h", "1H", "+1s", "--1s", "1.s", ".5s", "1d", "1 s", "1s ", "-", "315576000001s"],
)
def test_a_duration_that_does_not_parse(text: str) -> None:
    assert parse_duration(text) is None


@pytest.mark.parametrize(
    ("nanos", "text"),
    [
        (0, "0s"),
        (NANOS, "1s"),
        (-NANOS, "-1s"),
        (1_500_000_000, "1.5s"),
        (-1, "-0.000000001s"),
        (10 * NANOS + 10, "10.00000001s"),
    ],
)
def test_writing_a_duration(nanos: int, text: str) -> None:
    assert format_duration(Duration(nanos)) == text


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (0.0, "0"),
        (-0.0, "0"),
        (1.0, "1"),
        (-1.5, "-1.5"),
        (100.0, "100"),
        (0.1, "0.1"),
        (0.1 + 0.2, "0.30000000000000004"),
        (123.456, "123.456"),
        (1e21, "1e+21"),
        (1e20, "100000000000000000000"),
        (12.0, "12"),
        (1.5, "1.5"),
        (0.5, "0.5"),
        (1e-5, "0.00001"),
        (123456789012345680000.0, "123456789012345680000"),
        (1.5e21, "1.5e+21"),
        (1e-6, "0.000001"),
        (1.5e-6, "0.0000015"),
        (1e-7, "1e-7"),
        (-1.25e-7, "-1.25e-7"),
        (5e-324, "5e-324"),
        (1.7976931348623157e308, "1.7976931348623157e+308"),
        (math.inf, "Infinity"),
        (-math.inf, "-Infinity"),
        (math.nan, "NaN"),
    ],
)
def test_writing_a_double(value: float, text: str) -> None:
    assert format_double(value) == text


def test_the_ascii_case_functions() -> None:
    assert lower_ascii("AZaz@[`{ÀÉ") == "azaz@[`{ÀÉ"
    assert upper_ascii("AZaz@[`{àé") == "AZAZ@[`{àé"


def test_a_portable_pattern_has_no_problem() -> None:
    assert pattern_problem("^[A-Z]{2}-[0-9]+$") is None
    assert pattern_problem("") is None


@pytest.mark.parametrize(
    ("pattern", "offset"),
    [(r"(a)\1", 3), ("(?i)a", 0), ("a(?=b)", 1), ("[", 0)],
)
def test_a_pattern_outside_the_subset_is_named_with_its_offset(pattern: str, offset: int) -> None:
    problem = pattern_problem(pattern)
    assert problem is not None
    assert problem.endswith(f"(at offset {offset})")


def test_a_search_is_unanchored_with_the_profile_meaning() -> None:
    assert search("b", "abc")
    assert not search("^b", "abc")
    assert search("c$", "abc")
    assert not search("a$", "a\n")  # "$" is the end of the input, not of a line
    assert not search("a.b", "a\rb")  # "." excludes the line terminators
    assert search(r"\s", "\v")
    assert not search(r"\d", "\u0663")  # "\d" is ASCII


def test_a_search_with_a_pattern_outside_the_subset_raises() -> None:
    with pytest.raises(NotPortableError):
        search(r"(a)\1", "aa")


@pytest.mark.parametrize(
    ("text", "nanos"),
    [
        (f"{MAX_DURATION}ns", MAX_DURATION),
        (f"{MAX_DURATION}.999ns", MAX_DURATION),
        (f"-{MAX_DURATION}ns", -MAX_DURATION),
        ("0" * 100_000 + "1s", NANOS),
    ],
)
def test_a_duration_at_the_edge_of_the_range(text: str, nanos: int) -> None:
    assert parse_duration(text) == Duration(nanos)


@pytest.mark.parametrize(
    "text",
    [
        f"{MAX_DURATION + 1}ns",
        f"{MAX_DURATION + 1}h",
        "9" * 100 + "ns",
        "9" * 1_000_000 + "s",
        "1" + "0" * 1_000_000 + ".5ms",
        "1ns" + "9" * 1_000_000 + "h",
    ],
)
def test_a_duration_of_any_magnitude_is_refused_promptly(text: str) -> None:
    started = time.perf_counter()
    assert parse_duration(text) is None
    assert time.perf_counter() - started < 1
