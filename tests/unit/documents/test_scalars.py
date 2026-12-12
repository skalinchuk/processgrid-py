"""Plain scalars resolve by the table of the YAML 1.2 core schema (YAML 1.2.2, section 10.3.2).

Every form is read twice, with the parser of libyaml and with the pure parser.
"""

from decimal import Decimal

import pytest

from processgrid.core.documents import (
    C_LOADER_AVAILABLE,
    JsonValue,
    Parsed,
    Unreadable,
    read_yaml,
    scalars,
)

# Each test that takes "pure" runs with the parser of libyaml and with the pure parser.
both_parsers = pytest.mark.parametrize("pure", [False, True], ids=["c", "pure"])


def value_of(text: str, *, pure: bool) -> JsonValue:
    reading = read_yaml(text.encode(), pure=pure)
    assert isinstance(reading, Parsed), reading
    return reading.value


def refusal(text: str, *, pure: bool) -> list[tuple[str, str]]:
    reading = read_yaml(text.encode(), pure=pure)
    assert isinstance(reading, Unreadable), reading
    return [(d.code, d.pointer) for d in reading.diagnostics]


def same_number(left: JsonValue, right: JsonValue) -> bool:
    if isinstance(left, int | Decimal) and isinstance(right, int | Decimal):
        return Decimal(left) == Decimal(right)
    return left == right


def test_the_parser_of_libyaml_is_available() -> None:
    assert C_LOADER_AVAILABLE


# (form as written, value the core schema gives it)
TABLE: list[tuple[str, JsonValue]] = [
    # null: the four spellings and the empty scalar
    ("null", None),
    ("Null", None),
    ("NULL", None),
    ("~", None),
    ("", None),
    # booleans: the six spellings of true and false
    ("true", True),
    ("True", True),
    ("TRUE", True),
    ("false", False),
    ("False", False),
    ("FALSE", False),
    # int, base 10: [-+]? [0-9]+ (a leading zero is decimal)
    ("0", 0),
    ("-19", -19),
    ("+12", 12),
    ("010", 10),
    ("007", 7),
    ("-0", 0),
    ("123456789012345678901234567890", 123456789012345678901234567890),
    # int, base 8: 0o [0-7]+
    ("0o7", 7),
    ("0o14", 12),
    ("0o0", 0),
    # int, base 16: 0x [0-9a-fA-F]+
    ("0x3A", 58),
    ("0xC", 12),
    ("0xff", 255),
    ("0x0", 0),
    # float: [-+]? ( \. [0-9]+ | [0-9]+ ( \. [0-9]* )? ) ( [eE] [-+]? [0-9]+ )?
    ("0.", Decimal(0)),
    ("-0.0", Decimal("-0.0")),
    (".5", Decimal("0.5")),
    ("+.5", Decimal("0.5")),
    ("+12e03", Decimal(12000)),
    ("-2E+05", Decimal(-200000)),
    ("1e3", Decimal(1000)),
    ("2.5", Decimal("2.5")),
    ("0.1", Decimal("0.1")),
    ("1.5e-3", Decimal("0.0015")),
    ("12.", Decimal(12)),
    # anything else is a string
    ("yes", "yes"),
    ("no", "no"),
    ("on", "on"),
    ("off", "off"),
    ("y", "y"),
    ("n", "n"),
    ("2026-03-01", "2026-03-01"),
    ("12:30", "12:30"),
    ("0b101", "0b101"),
    ("0o8", "0o8"),
    ("0x", "0x"),
    ("0xG", "0xG"),
    ("1_000", "1_000"),
    ("1e", "1e"),
    ("e3", "e3"),
    (".", "."),
    ("+", "+"),
    ("nULL", "nULL"),
    ("tRUE", "tRUE"),
    ("Infinity", "Infinity"),
    ("NaN", "NaN"),
    (".Nan", ".Nan"),
    ("inf", "inf"),
    ("0X1F", "0X1F"),
    ("0O17", "0O17"),
    ("1.2.3", "1.2.3"),
    ("--1", "--1"),
    ("hello world", "hello world"),
]


def test_the_table_has_at_least_thirty_forms() -> None:
    assert len(TABLE) >= 30


@both_parsers
@pytest.mark.parametrize(("form", "expected"), TABLE, ids=[repr(f) for f, _ in TABLE])
def test_a_plain_scalar_reads_by_the_core_schema(
    form: str, expected: JsonValue, pure: bool
) -> None:
    value = value_of(f"v: {form}\n", pure=pure)
    assert isinstance(value, dict)
    assert same_number(value["v"], expected)
    assert type(value["v"]) is type(expected)


@both_parsers
def test_a_number_keeps_its_exact_value(pure: bool) -> None:
    value = value_of("a: 0.1\nb: 0.10000000000000000001\nc: 9007199254740993\n", pure=pure)
    assert value == {
        "a": Decimal("0.1"),
        "b": Decimal("0.10000000000000000001"),
        "c": 9007199254740993,
    }
    assert isinstance(value, dict)
    assert value["a"] != 0.1  # not rounded to the binary double nearest to it


@both_parsers
def test_an_integer_has_no_limit_on_its_digits(pure: bool) -> None:
    digits = "9" * 5000
    assert value_of(f"v: {digits}\n", pure=pure) == {"v": 10**5000 - 1}


@both_parsers
@pytest.mark.parametrize("form", [".inf", ".Inf", ".INF", "-.inf", "+.Inf", "-.INF"])
def test_infinity_is_refused(form: str, pure: bool) -> None:
    assert refusal(f"v: {form}\n", pure=pure) == [("PGV003", "/v")]


@both_parsers
@pytest.mark.parametrize("form", [".nan", ".NaN", ".NAN"])
def test_not_a_number_is_refused(form: str, pure: bool) -> None:
    assert refusal(f"v: {form}\n", pure=pure) == [("PGV003", "/v")]


@pytest.mark.parametrize(
    "form", ["'true'", '"null"', "'010'", '"0.1"', "''", "|\n  12\n", ">\n  true\n"]
)
@both_parsers
def test_a_quoted_or_block_scalar_is_a_string(form: str, pure: bool) -> None:
    value = value_of(f"v: {form}\n", pure=pure)
    assert isinstance(value, dict)
    assert isinstance(value["v"], str)


INT_TAG = "tag:yaml.org,2002:int"
FLOAT_TAG = "tag:yaml.org,2002:float"
MAP_TAG = "tag:yaml.org,2002:map"
SEQ_TAG = "tag:yaml.org,2002:seq"
STR_TAG = "tag:yaml.org,2002:str"


@pytest.mark.parametrize(
    ("text", "tag", "reason"),
    [
        (".inf", None, "'.inf' is an infinite number, which JSON cannot hold"),
        ("-.Inf", None, "'-.Inf' is an infinite number, which JSON cannot hold"),
        (".NaN", None, "'.NaN' is not a number, which JSON cannot hold"),
        (".inf", FLOAT_TAG, "'.inf' is an infinite number, which JSON cannot hold"),
        (".nan", FLOAT_TAG, "'.nan' is not a number, which JSON cannot hold"),
        ("x", FLOAT_TAG, f"'x' does not have the form of the tag '{FLOAT_TAG}'"),
        (".inf", INT_TAG, f"'.inf' does not have the form of the tag '{INT_TAG}'"),
        ("x", MAP_TAG, f"a scalar has the tag '{MAP_TAG}' of a collection"),
        ("x", SEQ_TAG, f"a scalar has the tag '{SEQ_TAG}' of a collection"),
        ("x", "!t", "the tag '!t' is not a tag of the YAML 1.2 core schema"),
    ],
)
def test_the_reason_a_scalar_is_refused(text: str, tag: str | None, reason: str) -> None:
    refused = scalars.resolve_plain(text) if tag is None else scalars.resolve_tagged(text, tag)
    assert refused == scalars.Refused(reason)


@pytest.mark.parametrize(
    ("tag", "own", "reason"),
    [
        (STR_TAG, MAP_TAG, f"a collection has the tag '{STR_TAG}' of another kind of node"),
        (SEQ_TAG, MAP_TAG, f"a collection has the tag '{SEQ_TAG}' of another kind of node"),
        (MAP_TAG, SEQ_TAG, f"a collection has the tag '{MAP_TAG}' of another kind of node"),
        ("!t", MAP_TAG, "the tag '!t' is not a tag of the YAML 1.2 core schema"),
        (None, MAP_TAG, None),
        (MAP_TAG, MAP_TAG, None),
        ("!", SEQ_TAG, None),
    ],
)
def test_the_reason_a_collection_is_refused(tag: str | None, own: str, reason: str | None) -> None:
    expected = None if reason is None else scalars.Refused(reason)
    assert scalars.collection_tag_refused(tag, own) == expected
