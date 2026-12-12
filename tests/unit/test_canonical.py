"""Canonical JSON by RFC 8785, with the specification's rule for numbers that do not survive it."""

import decimal
import struct
from decimal import Decimal

import pytest

from processgrid.core.canonical import (
    NUMBER_NOT_EXACT,
    Canonical,
    NotCanonical,
    canonical,
    exact_number_text,
    number_text,
    string_text,
)
from processgrid.core.documents import JsonValue, Parsed, read_json

# RFC 8785, Appendix B: the IEEE 754 double as hexadecimal, and its serialisation.
APPENDIX_B = [
    ("0000000000000000", "0"),
    ("8000000000000000", "0"),
    ("0000000000000001", "5e-324"),
    ("8000000000000001", "-5e-324"),
    ("7fefffffffffffff", "1.7976931348623157e+308"),
    ("ffefffffffffffff", "-1.7976931348623157e+308"),
    ("4340000000000000", "9007199254740992"),
    ("c340000000000000", "-9007199254740992"),
    ("4430000000000000", "295147905179352830000"),
    ("44b52d02c7e14af5", "9.999999999999997e+22"),
    ("44b52d02c7e14af6", "1e+23"),
    ("44b52d02c7e14af7", "1.0000000000000001e+23"),
    ("444b1ae4d6e2ef4e", "999999999999999700000"),
    ("444b1ae4d6e2ef4f", "999999999999999900000"),
    ("444b1ae4d6e2ef50", "1e+21"),
    ("3eb0c6f7a0b5ed8c", "9.999999999999997e-7"),
    ("3eb0c6f7a0b5ed8d", "0.000001"),
    ("41b3de4355555553", "333333333.3333332"),
    ("41b3de4355555554", "333333333.33333325"),
    ("41b3de4355555555", "333333333.3333333"),
    ("41b3de4355555556", "333333333.3333334"),
    ("41b3de4355555557", "333333333.33333343"),
    ("becbf647612f3696", "-0.0000033333333333333333"),
    ("43143ff3c1cb0959", "1424953923781206.2"),
]

# Appendix B also lists NaN and Infinity, which have no serialisation.
NON_FINITE = ["7fffffffffffffff", "7ff0000000000000"]


def double(hexadecimal: str) -> float:
    value: float = struct.unpack(">d", bytes.fromhex(hexadecimal))[0]
    return value


def text_of(value: JsonValue) -> str:
    form = canonical(value)
    assert isinstance(form, Canonical), form
    return form.data.decode("utf-8")


@pytest.mark.parametrize(("hexadecimal", "expected"), APPENDIX_B)
def test_every_number_of_appendix_b_serialises_as_given(hexadecimal: str, expected: str) -> None:
    value = double(hexadecimal)
    assert number_text(value) == expected
    # Read exactly from the shortest text of the double, the number survives the round trip.
    assert text_of(Decimal(repr(value))) == expected
    assert text_of([Decimal(repr(value))]) == f"[{expected}]"


@pytest.mark.parametrize("hexadecimal", NON_FINITE)
def test_nan_and_infinity_have_no_text(hexadecimal: str) -> None:
    with pytest.raises(ValueError, match="no text"):
        number_text(double(hexadecimal))


NUMBERS: list[tuple[int | Decimal, str]] = [
    (1, "1"),
    (-1, "-1"),
    (0, "0"),
    (Decimal("1.0"), "1"),
    (Decimal("0.50"), "0.5"),
    (Decimal("5e-1"), "0.5"),
    (Decimal("1e2"), "100"),
    (Decimal("1e-7"), "1e-7"),
    (Decimal("1e-6"), "0.000001"),
    (Decimal("1.5e-6"), "0.0000015"),
    (Decimal("1e20"), "100000000000000000000"),
    (Decimal("1e21"), "1e+21"),
    (Decimal("1.5e21"), "1.5e+21"),
    (Decimal("123.456"), "123.456"),
    (Decimal("-0.0"), "0"),
    (Decimal("-0"), "0"),
    (Decimal("0.1"), "0.1"),
    (Decimal("2.5"), "2.5"),
    (9007199254740992, "9007199254740992"),
    (2**53 + 2, "9007199254740994"),
    (1152921504606847000, "1152921504606847000"),
    (10**21, "1e+21"),
    (Decimal("1E30"), "1e+30"),
    (Decimal("4.50"), "4.5"),
    (Decimal("2e-3"), "0.002"),
    (Decimal("1e-27"), "1e-27"),
    (Decimal("12.5e1"), "125"),
]


@pytest.mark.parametrize(("value", "expected"), NUMBERS)
def test_a_number_is_written_as_rfc_8785_writes_its_double(
    value: int | Decimal, expected: str
) -> None:
    assert exact_number_text(value) == expected
    assert text_of(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        9007199254740993,
        -9007199254740993,
        Decimal("0.10000000000000000001"),
        Decimal("1e400"),
        Decimal("-1e400"),
        Decimal("1e-400"),
        10**400,
        Decimal("NaN"),
        Decimal("Infinity"),
        Decimal("-Infinity"),
        Decimal("sNaN"),
        Decimal("333333333.33333329"),
        # A double, but ECMAScript writes it 1152921504606847000, which is another number.
        2**60,
    ],
)
def test_a_number_that_does_not_survive_the_round_trip_has_no_text(value: int | Decimal) -> None:
    assert exact_number_text(value) is None


def test_a_value_with_such_a_number_has_no_canonical_form() -> None:
    value: JsonValue = {
        "spec": {"maximum": 9007199254740993, "ok": Decimal("2.5"), "list": [1, Decimal("1e400")]},
    }
    form = canonical(value, source="skills/measure-ph.yaml")
    assert isinstance(form, NotCanonical)
    assert [(d.code, d.severity, d.pointer, d.source) for d in form.diagnostics] == [
        (NUMBER_NOT_EXACT, "error", "/spec/list/1", "skills/measure-ph.yaml"),
        (NUMBER_NOT_EXACT, "error", "/spec/maximum", "skills/measure-ph.yaml"),
    ]
    assert form.diagnostics[1].message == (
        "The number 9007199254740993 cannot be written exactly in canonical JSON."
    )
    assert form.diagnostics[1].fix is not None
    assert NUMBER_NOT_EXACT == "PGV058"


def test_the_conformance_case_of_a_number_not_exact_in_canonical_json() -> None:
    value: JsonValue = {"spec": {"input": {"properties": {"count": {"maximum": 9007199254740993}}}}}
    form = canonical(value)
    assert isinstance(form, NotCanonical)
    assert [(d.code, d.pointer, d.source) for d in form.diagnostics] == [
        ("PGV058", "/spec/input/properties/count/maximum", None)
    ]


def test_the_example_of_rfc_8785_section_3_2_4() -> None:
    # The example's numbers, written so that each survives the round trip.
    source = (
        '{"numbers": [333333333.3333333, 1E30, 4.50, 2e-3, 0.000000000000000000000000001],'
        ' "string": "\\u20ac$\\u000F\\u000aA\'\\u0042\\u0022\\u005c\\\\\\"\\/",'
        ' "literals": [null, true, false]}'
    )
    reading = read_json(source.encode())
    assert isinstance(reading, Parsed)
    form = canonical(reading.value)
    assert isinstance(form, Canonical)
    assert (
        form.data
        == (
            '{"literals":[null,true,false],"numbers":[333333333.3333333,1e+30,4.5,0.002,1e-27],'
            '"string":"€$\\u000f\\nA\'B\\"\\\\\\\\\\"/"}'
        ).encode()
    )


def test_the_members_are_sorted_by_utf_16_code_units() -> None:
    # The sorting example of RFC 8785, section 3.2.3: U+1F600 is written with surrogates that
    # sort before U+FB33, though its code point is greater.
    value: dict[str, JsonValue] = {
        "€": "Euro Sign",
        "\r": "Carriage Return",
        "דּ": "Hebrew Letter Dalet With Dagesh",
        "1": "One",
        "\U0001f600": "Emoji: Grinning Face",
        "\u0080": "Control",
        "ö": "Latin Small Letter O With Diaeresis",
    }
    form = canonical(value)
    assert isinstance(form, Canonical)
    names = list(value)
    order = sorted(names, key=lambda name: form.data.index(string_text(name).encode()))
    assert order == ["\r", "1", "\u0080", "ö", "€", "\U0001f600", "דּ"]


def test_upper_case_before_lower_case_and_dollar_first() -> None:
    assert text_of({"b": 1, "a": 2, "B": 3, "$ref": 4, "additionalProperties": 5}) == (
        '{"$ref":4,"B":3,"a":2,"additionalProperties":5,"b":1}'
    )


def test_nesting_and_empty_collections() -> None:
    assert text_of({"z": [], "y": {}, "x": [[], {}, [1, [2, {"k": None}]]]}) == (
        '{"x":[[],{},[1,[2,{"k":null}]]],"y":{},"z":[]}'
    )
    assert text_of([]) == "[]"
    assert text_of({}) == "{}"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, "null"),
        (True, "true"),
        (False, "false"),
        ("", '""'),
        ("plain", '"plain"'),
        ('quote " and \\ backslash', '"quote \\" and \\\\ backslash"'),
        ("\b\t\n\f\r", '"\\b\\t\\n\\f\\r"'),
        ("\x00\x01\x0b\x1f", '"\\u0000\\u0001\\u000b\\u001f"'),
        ("\x7f/€\x85😀", '"\x7f/€\x85😀"'),
    ],
)
def test_literals_and_strings(value: JsonValue, expected: str) -> None:
    assert text_of(value) == expected


def test_booleans_are_not_numbers() -> None:
    assert text_of([True, 1, False, 0]) == "[true,1,false,0]"


def test_the_bytes_are_utf_8_without_a_mark_or_final_newline() -> None:
    form = canonical({"a": "é"})
    assert isinstance(form, Canonical)
    assert form.data == b'{"a":"\xc3\xa9"}'


def test_a_deeply_nested_value() -> None:
    value: JsonValue = []
    for _ in range(5000):
        value = [value]
    assert text_of(value) == "[" * 5001 + "]" * 5001


@pytest.mark.parametrize("value", [1.5, (1, 2), {1: "a"}, {"a": {1.5}}])
def test_a_value_that_is_not_json_data_is_a_defect(value: object) -> None:
    with pytest.raises(TypeError, match="not JSON data"):
        canonical(value)  # type: ignore[arg-type]  # refusing it is the point


def test_a_lone_surrogate_is_a_defect() -> None:
    with pytest.raises(ValueError, match="surrogate"):
        canonical("\ud800")


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (0.5, "0.5"),
        (1.5, "1.5"),
        (123.0, "123"),
        (120.0, "120"),
        (1e20, "100000000000000000000"),
        (1e21, "1e+21"),
        (1.5e21, "1.5e+21"),
        (1e-6, "0.000001"),
        (1.5e-6, "0.0000015"),
        (1e-7, "1e-7"),
        (1.25e-7, "1.25e-7"),
        (-0.5, "-0.5"),
        (-1e-7, "-1e-7"),
    ],
)
def test_the_form_of_a_number_changes_at_the_limits_of_ecmascript(value: float, text: str) -> None:
    assert number_text(value) == text


@pytest.mark.parametrize("value", [{"\ud800": 1, "a": 2}, ["\udc00"], "\ud800"])
def test_a_lone_surrogate_is_a_defect_of_the_caller(value: JsonValue) -> None:
    with pytest.raises(ValueError, match="surrogate"):
        canonical(value)


def test_what_is_not_json_data_is_named_with_its_place() -> None:
    with pytest.raises(TypeError, match=r"^not JSON data: a member name is a int$"):
        canonical({1: "a", 2: "b"})  # type: ignore[dict-item]  # the defect under test
    with pytest.raises(TypeError, match=r"^not JSON data: float at '/a/0'$"):
        canonical({"a": [1.5]})  # type: ignore[list-item]  # the defect under test


def test_the_fix_of_a_number_that_does_not_survive() -> None:
    result = canonical(9007199254740993)
    assert isinstance(result, NotCanonical)
    fix = result.diagnostics[0].fix
    assert fix is not None
    assert fix.description == (
        "Write the number so that it is an IEEE 754 double exactly, "
        "or as an integer of minor units."
    )


# Decimal contexts unlike the default: canonical JSON is the same under each.
CONTEXTS = [
    decimal.Context(prec=1),
    decimal.Context(prec=3, rounding=decimal.ROUND_DOWN),
    decimal.Context(prec=5, rounding=decimal.ROUND_CEILING, Emin=-9, Emax=9),
    decimal.Context(
        traps=[
            decimal.Inexact,
            decimal.Rounded,
            decimal.Subnormal,
            decimal.Clamped,
            decimal.Overflow,
            decimal.Underflow,
        ]
    ),
]


@pytest.mark.parametrize("context", CONTEXTS, ids=["prec-1", "prec-3-down", "narrow", "traps"])
def test_canonical_json_does_not_depend_on_the_decimal_context(context: decimal.Context) -> None:
    with decimal.localcontext(context):
        assert canonical(Decimal("12.34")) == Canonical(b"12.34")
        for value, expected in NUMBERS:
            assert exact_number_text(value) == expected
            assert text_of([value]) == f"[{expected}]"
        for hexadecimal, expected in APPENDIX_B:
            assert number_text(double(hexadecimal)) == expected
            assert text_of(Decimal(repr(double(hexadecimal)))) == expected
        form = canonical({"a": 9007199254740993, "b": Decimal("1e400")})
        assert isinstance(form, NotCanonical)
        assert [d.pointer for d in form.diagnostics] == ["/a", "/b"]


def not_exact_message(data: bytes) -> str:
    reading = read_json(data)
    assert isinstance(reading, Parsed), reading
    form = canonical(reading.value)
    assert isinstance(form, NotCanonical), form
    [diagnostic] = form.diagnostics
    assert (diagnostic.code, diagnostic.pointer) == (NUMBER_NOT_EXACT, "")
    return diagnostic.message


# The interpreter writes an int of at most 4300 digits by default and raises beyond.
@pytest.mark.parametrize(
    ("data", "number"),
    [
        (b"1" + b"0" * 4299, "1" + "0" * 4299),
        (b"-1" + b"0" * 4299, "-1" + "0" * 4299),
        (b"1" + b"0" * 4300, "1.0000000000000000…e+4300"),
        (b"-1" + b"0" * 4300, "-1.0000000000000000…e+4300"),
        (b"123456789012345678" + b"9" * 5000, "1.2345678901234567…e+5017"),
        (b"0." + b"0" * 10 + b"1" * 4301, "1.1111111111111111…e-11"),
        (b"1" * 4299 + b".5", "1" * 4299 + ".5"),
        (b"1" * 4300 + b".5", "1.1111111111111111\u2026e+4299"),
    ],
    ids=[
        "4300-digits",
        "4300-digits-negative",
        "4301-digits",
        "4301-digits-negative",
        "5018-digits",
        "long-fraction",
        "4300-digit-decimal",
        "4301-digit-decimal",
    ],
)
def test_a_number_of_any_length_is_described(data: bytes, number: str) -> None:
    assert not_exact_message(data) == (
        f"The number {number} cannot be written exactly in canonical JSON."
    )
