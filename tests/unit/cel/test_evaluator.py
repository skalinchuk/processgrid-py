"""The evaluator of the restricted CEL profile.

Every expression case of the pinned specification (``cases/``, copied unchanged from the release)
that expects a value, an absent value or an evaluation error is run here.
"""

import decimal
import itertools
import json
import time
from collections.abc import Mapping
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.cel import Checked, Failed, Rejected, check, evaluate
from processgrid.core.cel.ast import Call, Literal
from processgrid.core.cel.evaluator import MAX_ELEMENTS, CelValue, MismatchError, convert, equal
from processgrid.core.cel.templates import Form, Whole
from processgrid.core.cel.types import (
    BOOL,
    DOUBLE,
    INT,
    NULL,
    STRING,
    EmptyList,
    Enum,
    Field,
    ListOf,
    MapOf,
    Nullable,
    Object,
    PType,
    Union,
    Untyped,
)
from processgrid.core.cel.validity import Declared
from processgrid.core.diagnostics import ABSENT, Absent, Span
from processgrid.core.documents import Parsed, read_document
from processgrid.core.schema.regex import MAX_PROGRAM, PatternTooLargeError
from processgrid.core.schema.types import Type


def plain(value: object) -> str | None:
    """Return the test id of a string in printable ASCII without backslashes.

    Pytest escapes other characters in an id, and an escaped id does not select its test again.
    """
    if not isinstance(value, str):
        return None
    return "".join(
        char if " " <= char <= "~" and char != "\\" else f"<{ord(char):x}>" for char in value
    )


CASES = Path(__file__).parent / "cases"


def load(path: Path) -> dict[str, JsonValue]:
    reading = read_document(path.read_bytes())
    assert isinstance(reading, Parsed)
    assert isinstance(reading.value, dict)
    return reading.value


def as_form(value: JsonValue) -> Form:
    forms: tuple[Form, ...] = ("expression", "manifest-string", "member")
    for form in forms:
        if value == form:
            return form
    raise AssertionError(f"not a form: {value!r}")


def run(case: Mapping[str, JsonValue]) -> JsonValue | Absent | Failed | str:
    """Run a case: its value, ``ABSENT``, ``Failed``, or ``"rejected"`` when the checker refuses."""
    given = case["given"]
    assert isinstance(given, dict)
    expression = given["expression"]
    assert isinstance(expression, str)
    variables = given.get("variables") or {}
    assert isinstance(variables, dict)
    types: dict[str, Type] = {}
    values: dict[str, JsonValue] = {}
    for name, variable in variables.items():
        assert isinstance(variable, dict)
        types[name] = Type(variable["type"])
        values[name] = variable.get("value")
    checked = check(expression, types, form=as_form(given.get("form", "expression")))
    if not isinstance(checked, Checked):
        return "rejected"
    return evaluate(checked, values)


def cases() -> list[Path]:
    found: list[Path] = []
    for path in sorted(CASES.glob("*.yaml")):
        expect = load(path)["expect"]
        assert isinstance(expect, dict)
        if expect["outcome"] in ("value", "absent", "evaluation-error"):
            found.append(path)
    return found


def params() -> list[object]:
    return [pytest.param(path, id=path.stem) for path in cases()]


def test_the_cases_are_found() -> None:
    assert len(cases()) == 233


@pytest.mark.parametrize("path", params(), ids=plain)
def test_a_case_gives_its_value_or_its_error(path: Path) -> None:
    case = load(path)
    expect = case["expect"]
    assert isinstance(expect, dict)
    result = run(case)
    match expect["outcome"]:
        case "value":
            assert result == expect["value"]
            assert type(result) is type(expect["value"])
        case "absent":
            assert result is ABSENT
        case _:
            assert isinstance(result, Failed)
            assert expect["code"] in [diagnostic.code for diagnostic in result.diagnostics]


# --- The semantics, one by one -------------------------------------------------------------------

EXPECTATIONS = Path(__file__).parent / "evaluator-expectations.json"
"""Expressions over the variables of the checker's tests, each with its value or its diagnostics.

A ``double`` is written ``{"decimal": "<text>"}``: the value is that ``Decimal``.
"""

SCHEMAS = Path(__file__).parent / "variables.json"


def load_json(path: Path) -> JsonValue:
    loaded: JsonValue = json.loads(path.read_text(encoding="utf-8"), parse_float=Decimal)
    return loaded


def variables() -> dict[str, Type]:
    loaded = load_json(SCHEMAS)
    assert isinstance(loaded, dict)
    return {name: Type(schema) for name, schema in loaded.items()}


VARIABLES = variables()
VALUES: dict[str, JsonValue] = {
    "input": {
        "id": "A-1",
        "note": "hi",
        "status": "open",
        "count": 3,
        "price": Decimal("2.5"),
        "vip": True,
        "tags": ["b", "a", "b"],
        "items": [{"sku": "x", "qty": 2}, {"sku": "y", "qty": 1}],
        "rates": {"eur": Decimal("1.5"), "usd": 1},
        "closedAt": None,
        "coupon": {"code": "C"},
        "payment": {"method": "bank", "iban": "DE1", "holder": "H"},
        "anything": {"q": 1},
        "maybe": None,
        "lot-number": "L7",
        "flag": False,
        "level": 4,
        "empty": [],
        "list": [1, 2],
        "remark": "r",
        "bag": [1, "x", {"y": None}],
        "loose": {"a": [Decimal("1.5")], "b": None},
    },
    "steps": {"checkStock": {"output": {"available": True}}},
}


def decoded(value: JsonValue) -> JsonValue:
    """Turn ``{"decimal": "<text>"}`` into the ``Decimal`` it writes."""
    if isinstance(value, list):
        return [decoded(item) for item in value]
    if isinstance(value, dict):
        if set(value) == {"decimal"} and isinstance(value["decimal"], str):
            return Decimal(value["decimal"])
        return {key: decoded(item) for key, item in value.items()}
    return value


def same_json(first: JsonValue, second: JsonValue) -> bool:
    """Equality of JSON values that also tells a ``Decimal`` from an ``int`` and a bool."""
    if type(first) is not type(second):
        return False
    if isinstance(first, list) and isinstance(second, list):
        return len(first) == len(second) and all(
            same_json(a, b) for a, b in zip(first, second, strict=True)
        )
    if isinstance(first, dict) and isinstance(second, dict):
        return list(first) == list(second) and all(same_json(first[k], second[k]) for k in first)
    return first == second


def evaluated(text: str, values: Mapping[str, JsonValue] = VALUES) -> JsonValue | Absent | Failed:
    checked = check(text, VARIABLES, pointer="/when", source="p.yaml")
    assert isinstance(checked, Checked), checked
    return evaluate(checked, values)


def failure(text: str, values: Mapping[str, JsonValue] = VALUES) -> JsonObject:
    result = evaluated(text, values)
    assert isinstance(result, Failed), result
    (diagnostic,) = result.diagnostics
    data = diagnostic.to_json()
    assert (data.pop("severity"), data.pop("pointer"), data.pop("source")) == (
        "error",
        "/when",
        "p.yaml",
    )
    return data


def expectations() -> list[dict[str, JsonValue]]:
    loaded = load_json(EXPECTATIONS)
    assert isinstance(loaded, list)
    entries: list[dict[str, JsonValue]] = []
    for entry in loaded:
        assert isinstance(entry, dict)
        entries.append(entry)
    return entries


@pytest.mark.parametrize("entry", expectations(), ids=lambda entry: plain(str(entry["expression"])))
def test_an_expression_gets_its_value_or_its_error(entry: dict[str, JsonValue]) -> None:
    text = entry["expression"]
    assert isinstance(text, str)
    if "diagnostics" in entry:
        assert [failure(text)] == entry["diagnostics"]
    else:
        result = evaluated(text)
        assert not isinstance(result, Failed | Absent)
        assert same_json(result, decoded(entry["value"])), result


# --- Values of the variables ---------------------------------------------------------------------

ITEM = Object((("sku", Field(STRING, required=True)), ("qty", Field(INT, required=False))))
OPEN = Object((("sku", Field(STRING, required=True)),), open=True)
TAGGED = Union(
    "k",
    (
        ("a", Object((("k", Field(Enum(("a",)), required=True)),))),
        (
            "b",
            Object((("k", Field(Enum(("b",)), required=True)), ("n", Field(INT, required=True)))),
        ),
    ),
)


@pytest.mark.parametrize(
    ("value", "found", "expected"),
    [
        (None, NULL, None),
        (True, BOOL, True),
        (3, INT, 3),
        (Decimal("3.0"), INT, 3),
        (Decimal("-9223372036854775808"), INT, -(2**63)),
        (9223372036854775807, INT, 2**63 - 1),
        (3, DOUBLE, 3.0),
        (Decimal("2.5"), DOUBLE, 2.5),
        ("x", STRING, "x"),
        ("a", Enum(("a", "b")), "a"),
        (None, Nullable(INT), None),
        (4, Nullable(INT), 4),
        ([1, 2], ListOf(INT), [1, 2]),
        ([], EmptyList(), []),
        ({"a": 1}, MapOf(INT), {"a": 1}),
        ({"sku": "x"}, ITEM, {"sku": "x"}),
        ({"sku": "x", "qty": 2}, ITEM, {"sku": "x", "qty": 2}),
        (
            {"sku": "x", "more": [Decimal("1.5"), {"n": 1}]},
            OPEN,
            {"sku": "x", "more": [1.5, {"n": 1}]},
        ),
        ({"k": "b", "n": 1}, TAGGED, {"k": "b", "n": 1}),
        ({"k": "a"}, TAGGED, {"k": "a"}),
    ],
    ids=plain,
)
def test_a_value_converts_by_its_type(value: JsonValue, found: PType, expected: CelValue) -> None:
    converted = convert(value, found)
    assert converted == expected
    assert type(converted) is type(expected)


@pytest.mark.parametrize(
    ("value", "found"),
    [
        (1, NULL),
        (1, BOOL),
        ("1", INT),
        (True, INT),
        (Decimal("1.5"), INT),
        (2**63, INT),
        (Decimal("-9223372036854775809"), INT),
        ("1", DOUBLE),
        (False, DOUBLE),
        (Decimal("1e400"), DOUBLE),
        (10**400, DOUBLE),
        (Decimal("Infinity"), DOUBLE),
        (1, STRING),
        ("c", Enum(("a", "b"))),
        (1, Enum(("a",))),
        ("x", Nullable(INT)),
        ({"a": 1}, ListOf(INT)),
        (["x"], ListOf(INT)),
        ([1], EmptyList()),
        ([1], MapOf(INT)),
        ({"a": "x"}, MapOf(INT)),
        ([], ITEM),
        ({"qty": 1}, ITEM),
        ({"sku": "x", "other": 1}, ITEM),
        ({"sku": 1}, ITEM),
        ({"more": Decimal("9007199254740993.5")}, OPEN),
        ([], TAGGED),
        ({"k": "c"}, TAGGED),
        ({"k": 1}, TAGGED),
        ({}, TAGGED),
        ({"k": "b"}, TAGGED),
    ],
    ids=plain,
)
def test_a_value_that_does_not_match_its_type(value: JsonValue, found: PType) -> None:
    with pytest.raises(MismatchError):
        convert(value, found)


def test_a_variable_without_a_value() -> None:
    assert failure("steps.checkStock.output.available", {"input": VALUES["input"]}) == {
        "code": "PGX306",
        "span": {"start": 0, "end": 5},
        "message": "The variable 'steps' has no value.",
    }


def test_a_converted_variable_is_converted_once() -> None:
    checked = check("input.count + 1", VARIABLES, pointer="/when", source="p.yaml")
    assert isinstance(checked, Checked)
    converted: dict[str, CelValue] = {}
    assert evaluate(checked, VALUES, converted) == 4
    assert converted.keys() == {"input"}
    # What is known is read as it is, whatever the JSON values say.
    assert evaluate(checked, {}, {"input": {"count": 8}}) == 9


def with_variable(name: str, value: JsonValue) -> dict[str, JsonValue]:
    """Return ``VALUES`` with the variable ``name`` set to ``value``."""
    values = dict(VALUES)
    values[name] = value
    return values


def with_input(name: str, value: JsonValue | None = None, *, absent: bool = False) -> JsonValue:
    """Return the value of ``input`` with its field ``name`` set to ``value``, or ``absent``."""
    found = VALUES["input"]
    assert isinstance(found, dict)
    changed = dict(found)
    if absent:
        del changed[name]
    else:
        changed[name] = value
    return changed


def test_a_variable_whose_value_does_not_match_its_schema() -> None:
    values = with_variable("steps", {"checkStock": {}})
    assert failure("steps.checkStock.output.available", values) == {
        "code": "PGX306",
        "span": {"start": 0, "end": 5},
        "message": "The value of 'steps' does not match its schema.",
    }


def test_a_variable_is_converted_when_it_is_read() -> None:
    values = with_variable("steps", {"checkStock": {}})
    assert evaluated("true || steps.checkStock.output.available", values) is True
    assert evaluated("input.count + input.count", values) == 6


# --- Shapes of a string --------------------------------------------------------------------------


def run_text(text: str, form: Form, values: Mapping[str, JsonValue] = VALUES) -> object:
    checked = check(text, VARIABLES, form=form)
    assert isinstance(checked, Checked), checked
    return evaluate(checked, values)


def test_a_template_writes_its_values_as_text() -> None:
    text = "x ${ input.count } ${ input.price } ${ input.vip } ${ !input.vip } ${ input.status }!"
    assert run_text(text, "manifest-string") == "x 3 2.5 true false open!"
    assert run_text("${ 1e21 }/${ 0.1 + 0.2 }", "manifest-string") == "1e+21/0.30000000000000004"
    assert run_text("plain $${ text }", "manifest-string") == "plain ${ text }"


def test_a_template_with_an_error_fails() -> None:
    result = run_text("x ${ 1 / 0 }", "manifest-string")
    assert isinstance(result, Failed)
    assert [d.code for d in result.diagnostics] == ["PGX301"]


def test_a_member_whose_path_reads_an_absent_field_is_absent() -> None:
    assert run_text("${ input.coupon.expires }", "member") is ABSENT
    assert run_text("${ input['coupon']['expires'] }", "member") is ABSENT
    assert run_text("${ input.coupon.code }", "member") == "C"
    without = with_variable("input", with_input("coupon", absent=True))
    assert run_text("${ input.coupon.code }", "member", without) is ABSENT


def test_a_member_whose_path_reads_an_absent_map_key_fails() -> None:
    result = run_text("${ input.rates.gbp }", "member")
    assert isinstance(result, Failed)
    assert [d.code for d in result.diagnostics] == ["PGX304"]


def test_an_absent_field_outside_a_member_is_a_type_error() -> None:
    assert isinstance(
        check("${ input.coupon.expires }", VARIABLES, form="manifest-string"), Rejected
    )


# --- Limits and helpers --------------------------------------------------------------------------


def test_the_macros_visit_a_bounded_number_of_elements() -> None:
    assert MAX_ELEMENTS == 100_000
    many = with_variable("input", with_input("tags", list[JsonValue](["a"] * MAX_ELEMENTS)))
    assert evaluated("input.tags.all(t, t == 'a')", many) is True
    more = with_variable("input", with_input("tags", list[JsonValue](["a"] * (MAX_ELEMENTS + 1))))
    assert failure("input.tags.all(t, t == 'a')", more) == {
        "code": "PGX309",
        "span": {"start": 0, "end": 27},
        "message": "The macros of the expression visited more than 100000 elements.",
        "expected": 100000,
    }
    half = with_variable(
        "input", with_input("tags", list[JsonValue](["a"] * (MAX_ELEMENTS // 2 + 1)))
    )
    assert (
        failure("input.tags.map(t, t).size() + input.tags.map(t, t).size() > 0", half)["code"]
        == "PGX309"
    )


@pytest.mark.parametrize(
    ("first", "second", "expected"),
    [
        (1, 1.0, True),
        (1, 2, False),
        (True, 1, False),
        (1, True, False),
        (True, True, True),
        (False, True, False),
        ("a", "a", True),
        ("a", 1, False),
        (None, None, True),
        (None, 0, False),
        ([1, 2.0], [1.0, 2], True),
        ([1], [1, 2], False),
        ([1, 2], [1, 3], False),
        ({"a": 1}, {"a": 1.0}, True),
        ({"a": 1}, {"b": 1}, False),
        ({"a": 1}, {"a": 2}, False),
        ([1], {"a": 1}, False),
        ([], 1, False),
        (1, "1", False),
    ],
    ids=plain,
)
def test_equality(first: CelValue, second: CelValue, expected: bool) -> None:
    assert equal(first, second) is expected
    assert equal(second, first) is expected


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("9223372036854775806 + 1", 9223372036854775807),
        ("-9223372036854775807 - 1", -9223372036854775808),
        ("1 / 2", 0),
        ("-8 / 2", -4),
        ("-7 / 2", -3),
        ("7 / -2", -3),
        ("-7 / -2", 3),
        ("-7 % 2", -1),
        ("7 % -2", 1),
        ("5 % -1", 0),
        ("1.0 / 0.0 > 0.0", True),
        ("-1.0 / 0.0 < 0.0", True),
        ("1.0 / -0.0 < 0.0", True),
        ("-1.0 / -0.0 > 0.0", True),
        ("int(-1000.5)", -1000),
        ("int(-9223372036854774784.0)", -9223372036854774784),
        ("int(9223372036854774784.0)", 9223372036854774784),
        ("int('-9223372036854775808')", -9223372036854775808),
        ("int('9223372036854775807')", 9223372036854775807),
        ("'a' < 'a'", False),
        ("'a' < 'b'", True),
        ("timestamp('2024-01-01T00:00:00Z') < timestamp('2024-01-01T00:00:00Z')", False),
        ("duration('1s') < duration('1s')", False),
        ("duration('1s') < duration('2s')", True),
    ],
    ids=plain,
)
def test_the_edges_of_arithmetic_and_order(text: str, value: JsonValue) -> None:
    assert evaluated(text) == value


CONTEXT_FREE: list[tuple[str, JsonValue]] = [
    ("string(duration('1.23456789s'))", "1.23456789s"),
    ("string(duration('1.000000001h'))", "3600.0000036s"),
    ("string(duration('2562047.788015215999h'))", "9223372036.854777596s"),
    ("string(duration('0.123456789123456789123456789123456789123456789m'))", "7.407407347s"),
    ("string(1.23456789)", "1.23456789"),
    ("string(123456789012345.67)", "123456789012345.67"),
    ("string(1.2345678901234566e-7)", "1.2345678901234566e-7"),
    ("string(1.0e21)", "1e+21"),
    ("string(100.0)", "100"),
    ("1.23456789 * 3.0", Decimal("3.7037036699999994")),
    ("input.price * 1.000000001", Decimal("2.5000000025")),
    ("double('1.2345678901234567')", Decimal("1.2345678901234567")),
    ("int('9223372036854775807')", 9223372036854775807),
    ("'${input.price}'", "${input.price}"),
]
"""Results whose digits a decimal context of the caller would change if the evaluator used it."""

CONTEXTS = [
    decimal.Context(prec=prec, rounding=rounding, traps=traps)
    for prec, rounding, traps in itertools.product(
        (3, 28, 100),
        (decimal.ROUND_DOWN, decimal.ROUND_HALF_EVEN, decimal.ROUND_UP, decimal.ROUND_CEILING),
        ([], [decimal.Inexact, decimal.Rounded]),
    )
]


@pytest.mark.parametrize(("text", "value"), CONTEXT_FREE, ids=plain)
def test_a_result_does_not_depend_on_the_decimal_context(text: str, value: JsonValue) -> None:
    for context in CONTEXTS:
        with decimal.localcontext(context):
            result = evaluated(text)
            assert not isinstance(result, Absent | Failed), (text, context)
            assert same_json(result, value), (text, context)


NAN = "(0.0 / 0.0)"


@pytest.mark.parametrize(
    ("text", "value"),
    [
        *((f"{NAN} {op} 1.0", op == "!=") for op in ("<", "<=", ">", ">=", "==", "!=")),
        *((f"1.0 {op} {NAN}", op == "!=") for op in ("<", "<=", ">", ">=", "==", "!=")),
        *((f"{NAN} {op} {NAN}", op == "!=") for op in ("<", "<=", ">", ">=", "==", "!=")),
        *((f"{NAN} {op} 1", op == "!=") for op in ("<", "<=", ">", ">=", "==", "!=")),
        *((f"1 {op} {NAN}", op == "!=") for op in ("<", "<=", ">", ">=", "==", "!=")),
    ],
    ids=plain,
)
def test_nan_is_in_no_order_and_equal_to_nothing(text: str, value: bool) -> None:
    assert evaluated(text) is value


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("1 <= 1", True),
        ("1 <= 2", True),
        ("2 <= 1", False),
        ("1 >= 1", True),
        ("2 >= 1", True),
        ("1 >= 2", False),
        ("1.5 <= 1.5", True),
        ("2.5 <= 1.5", False),
        ("1.5 >= 2.5", False),
        ("'a' <= 'a'", True),
        ("'b' <= 'a'", False),
        ("'a' >= 'b'", False),
        ("'b' >= 'a'", True),
        ("duration('1s') <= duration('1s')", True),
        ("duration('2s') <= duration('1s')", False),
        ("duration('1s') >= duration('2s')", False),
        ("timestamp('2024-01-01T00:00:00Z') >= timestamp('2024-01-01T00:00:00Z')", True),
        ("timestamp('2024-01-02T00:00:00Z') <= timestamp('2024-01-01T00:00:00Z')", False),
    ],
    ids=plain,
)
def test_the_inclusive_orders(text: str, value: bool) -> None:
    assert evaluated(text) is value


@pytest.mark.parametrize(
    "text",
    [
        "int(-9223372036854775808.0)",
        "int(9223372036854775807.0)",
        "int('9223372036854775808')",
        "int('-9223372036854775809')",
    ],
)
def test_an_int_out_of_range(text: str) -> None:
    assert failure(text)["code"] == "PGX305"


def test_a_function_that_the_checker_did_not_accept_is_an_internal_error() -> None:
    checked = check("1", {})
    assert isinstance(checked, Checked)
    unknown = replace(checked, shape=Whole(Call("nope", (Literal("int", 1),), None)))
    with pytest.raises(AssertionError, match="no overload of nope for the checked arguments"):
        evaluate(unknown, {})


def test_a_value_of_no_known_type_is_kept_as_it_is() -> None:
    inner: JsonValue = {"n": Decimal("9007199254740993.5"), "m": [10**30]}
    value: JsonValue = [Decimal("1.5"), inner]
    converted = convert(value, Untyped(Type({})))
    assert converted == value
    assert isinstance(converted, list)
    first, second = converted
    assert type(first) is Decimal
    assert isinstance(second, dict)
    assert type(second["n"]) is Decimal
    assert second["m"] == [10**30]
    # A copy: the result of an evaluation never shares a list or an object with its input.
    assert converted is not value
    assert second is not inner


EXTRA: JsonValue = {
    "sku": "x",
    "big": Decimal("9007199254740993.5"),
    "tiny": Decimal("1e-400"),
    "huge": Decimal("1e400"),
    "whole": 123456789012345678901234567890,
    "nested": {"deeper": [Decimal("0.1000000000000000000001"), {"n": Decimal("-2.5e-30")}]},
}
"""An open object with undeclared members that a binary64 number would not keep exactly."""


@pytest.mark.parametrize("text", ["input", "true ? input : input", "[input][0]", "{'o': input}"])
def test_the_undeclared_members_of_an_open_object_are_kept_exactly(text: str) -> None:
    schema: JsonObject = {
        "type": "object",
        "properties": {"sku": {"type": "string"}},
        "required": ["sku"],
        "additionalProperties": True,
    }
    checked = check(text, {"input": Type(schema)})
    assert isinstance(checked, Checked)
    result = evaluate(checked, {"input": EXTRA})
    found = result["o"] if isinstance(result, dict) and "o" in result else result
    assert not isinstance(found, Absent | Failed)
    assert same_json(found, EXTRA), found
    assert found == EXTRA


def test_undeclared_members_compare_on_one_number_line() -> None:
    schema: JsonObject = {"type": "object", "properties": {}, "additionalProperties": True}
    variables = {"a": Type(schema), "b": Type(schema)}
    checked = check("a == b", variables)
    assert isinstance(checked, Checked)
    assert evaluate(checked, {"a": {"x": 1}, "b": {"x": Decimal("1.0")}}) is True
    assert evaluate(checked, {"a": {"x": [Decimal("2.5")]}, "b": {"x": [Decimal("2.50")]}}) is True
    assert (
        evaluate(
            checked,
            {"a": {"x": Decimal("9007199254740993")}, "b": {"x": Decimal("9007199254740992")}},
        )
        is False
    )


def test_a_member_reading_an_optional_field_of_a_union_is_absent() -> None:
    loaded = load_json(Path(__file__).parent / "rich-variables.json")
    assert isinstance(loaded, dict)
    rich = {name: Type(schema) for name, schema in loaded.items()}
    checked = check("${ r.pay.opt }", rich, form="member")
    assert isinstance(checked, Checked)
    value: dict[str, JsonValue] = {
        "scores": {},
        "limits": {},
        "codes": [],
        "pay": {"kind": "b", "x": "x"},
        "box": None,
        "lot": "",
        "lot-number": "",
        "nest": [],
        "nums": [],
    }
    assert evaluate(checked, {"r": value}) is ABSENT
    value["pay"] = {"kind": "a", "x": "x", "opt": "o"}
    assert evaluate(checked, {"r": value}) == "o"


# --- Numbers of any magnitude are refused or converted promptly -------------------------------


@pytest.mark.parametrize(
    "written",
    ["1E+50000000", "-1E+50000000", "1.5E+50000000", "9223372036854775808", "-9223372036854775809"],
)
def test_an_integer_out_of_range_is_refused_before_it_is_converted(written: str) -> None:
    started = time.process_time()
    with pytest.raises(MismatchError):
        convert(Decimal(written), INT)
    assert (
        failure("input.count", with_variable("input", with_input("count", Decimal(written))))[
            "code"
        ]
        == "PGX306"
    )
    assert time.process_time() - started < 1


@pytest.mark.parametrize(
    ("written", "value"),
    [
        ("9223372036854775807", 2**63 - 1),
        ("-9223372036854775808", -(2**63)),
        ("9.223372036854775807E+18", 2**63 - 1),
        ("1E+18", 10**18),
        ("1E-0", 1),
    ],
)
def test_an_integer_at_the_edges_of_the_range_is_converted(written: str, value: int) -> None:
    assert convert(Decimal(written), INT) == value


def test_a_fraction_beyond_the_range_is_refused() -> None:
    with pytest.raises(MismatchError):
        convert(Decimal("9223372036854775807.5"), INT)
    with pytest.raises(MismatchError):
        convert(Decimal("0.5"), INT)


@pytest.mark.parametrize("digits", ["9" * 5000, "-" + "9" * 400_000, "1" + "0" * 19])
def test_a_string_of_many_digits_is_out_of_range_for_int(digits: str) -> None:
    values = with_variable("input", with_input("id", digits))
    started = time.process_time()
    assert failure("int(input.id)", values)["code"] == "PGX305"
    assert time.process_time() - started < 1


@pytest.mark.parametrize(
    ("digits", "value"),
    [
        ("-" + "0" * 5000 + "1", -1),
        ("0" * 5000, 0),
        ("9223372036854775807", 2**63 - 1),
        ("-9223372036854775808", -(2**63)),
    ],
)
def test_a_string_of_many_digits_in_range_is_an_int(digits: str, value: int) -> None:
    assert evaluated("int(input.id)", with_variable("input", with_input("id", digits))) == value


def test_an_object_with_a_tuple_it_does_not_read_is_passed_on_whole() -> None:
    record: JsonObject = {
        "type": "object",
        "properties": {
            "t": {
                "type": "array",
                "prefixItems": [{"type": "string"}],
                "items": {"type": "integer"},
            },
            "n": {"type": "integer"},
        },
        "required": ["t", "n"],
        "additionalProperties": False,
    }
    value: JsonValue = {"t": ["a", 3], "n": 1}
    for text in ("input", "input.n + 1"):
        checked = check(text, {"input": Type(record)})
        assert isinstance(checked, Checked), text
    whole = check("input", {"input": Type(record)})
    assert isinstance(whole, Checked)
    assert evaluate(whole, {"input": value}) == value


def outcome(text: str, schema: JsonValue, value: JsonValue, form: Form = "expression") -> object:
    """Return the value of ``text`` over ``input`` of ``schema``, or the code of its error."""
    checked = check(text, {"input": Type(schema)}, form=form)
    assert isinstance(checked, Checked), checked
    result = evaluate(checked, {"input": value})
    if isinstance(result, Failed):
        (diagnostic,) = result.diagnostics
        return diagnostic.code
    return result


RECORD: JsonObject = {
    "type": "object",
    "properties": {
        "n": {"type": "integer", "minimum": 10, "maximum": 20, "multipleOf": 2},
        "x": {"type": "number", "exclusiveMinimum": 0},
        "s": {"type": "string", "const": "a", "enum": ["a", "b"]},
        "e": {"type": "string", "enum": ["p", "q"], "maxLength": 0},
        "d": {"type": "string", "format": "date"},
        "p": {"type": "string", "pattern": "^[a-z]+$"},
        "l": {"type": "array", "items": {"$ref": "#/$defs/small"}, "maxItems": 2},
        "m": {"type": "object", "additionalProperties": {"type": "integer"}, "maxProperties": 1},
    },
    "required": ["n"],
    "additionalProperties": False,
    "$defs": {"small": {"type": "integer", "maximum": 3}},
}


@pytest.mark.parametrize(
    ("value", "valid"),
    [
        ({"n": 12}, True),
        ({"n": 20, "x": Decimal("0.5"), "s": "a", "d": "2024-02-29", "p": "abc"}, True),
        ({"n": 12, "l": [1, 3], "m": {"k": 1}}, True),
        ({"n": 5}, False),
        ({"n": 22}, False),
        ({"n": 13}, False),
        ({"n": Decimal("12.0")}, True),
        ({"n": 12, "x": 0}, False),
        ({"n": 12, "s": "b"}, False),
        ({"n": 12, "e": "p"}, False),
        ({"n": 12, "d": "2023-02-29"}, False),
        ({"n": 12, "p": "ab1"}, False),
        ({"n": 12, "l": [1, 4]}, False),
        ({"n": 12, "l": [1, 2, 3]}, False),
        ({"n": 12, "m": {"k": 1, "j": 2}}, False),
    ],
    ids=str,
)
def test_a_scope_value_must_be_valid_against_its_declared_schema(
    value: JsonValue, valid: bool
) -> None:
    for text in ("input.n", "input.n + 1", "has(input.x)"):
        result = outcome(text, RECORD, value)
        assert (result != "PGX306") is valid, (text, result)
    assert outcome("${ input.n }", RECORD, value, "member") == outcome("input.n", RECORD, value)


def test_a_value_out_of_its_bounds_is_pgx306() -> None:
    assert outcome("input", {"type": "integer", "minimum": 10}, 5) == "PGX306"
    assert outcome("input", {"type": "integer", "minimum": 10}, 10) == 10
    assert outcome("input", {"type": "string", "const": "a", "enum": ["a", "b"]}, "b") == "PGX306"
    assert outcome("input", {"type": "string", "const": "a", "enum": ["a", "b"]}, "a") == "a"
    assert outcome("input", {"type": "string", "enum": ["a", "b"]}, "c") == "PGX306"


def test_a_value_is_validated_where_the_variable_is_first_read_only() -> None:
    variables = {
        "input": Type({"type": "integer", "minimum": 10}),
        "other": Type({"type": "integer"}),
    }
    checked = check("other + 1", variables)
    assert isinstance(checked, Checked)
    assert evaluate(checked, {"input": 5, "other": 1}) == 2
    short = check("false && input > 0", variables)
    assert isinstance(short, Checked)
    assert evaluate(short, {"input": 5, "other": 1}) is False


def test_a_schema_that_holds_no_document_of_its_own() -> None:
    document: JsonValue = [{"type": "integer", "maximum": 3}]
    checked = check("input", {"input": Type(document, "/0")})
    assert isinstance(checked, Checked)
    assert evaluate(checked, {"input": 3}) == 3
    failed = evaluate(checked, {"input": 4})
    assert isinstance(failed, Failed)
    assert failed.diagnostics[0].code == "PGX306"


def test_a_schema_at_a_pointer_that_must_be_escaped() -> None:
    document: JsonValue = {
        "type": "object",
        "properties": {"a/b %c~": {"type": "integer", "maximum": 3}},
        "required": ["a/b %c~"],
        "additionalProperties": False,
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": "https://example.test/x",
    }
    position = Type(document, "/properties/a~1b %c~0")
    assert outcome("input", position.schema, 3) == 3
    checked = check("input", {"input": position})
    assert isinstance(checked, Checked)
    assert evaluate(checked, {"input": 3}) == 3
    failed = evaluate(checked, {"input": 4})
    assert isinstance(failed, Failed)
    assert failed.diagnostics[0].code == "PGX306"


def test_a_root_with_its_own_identifier_resolves_its_references_within_it() -> None:
    document: JsonObject = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": "https://example.test/root",
        "type": "array",
        "items": {"$ref": "#/$defs/small"},
        "$defs": {"small": {"type": "integer", "maximum": 3, "multipleOf": 3}},
    }
    assert outcome("input", document, [0, 3]) == [0, 3]
    assert outcome("input", document, [1]) == "PGX306"
    assert outcome("input", document, [6]) == "PGX306"


def test_only_a_schema_that_stands_alone_keeps_its_root_identifier() -> None:
    document: JsonObject = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": "https://example.test/root",
        "$defs": {"small": {"type": "integer"}},
        "$ref": "https://example.test/root#/$defs/small",
    }
    # At a type position the root's $id is dropped: nothing then answers to it.
    assert Declared(Type(document)).admits(1) is False
    standalone = Declared(Type(document), standalone=True)
    assert standalone.admits(1) is True
    assert standalone.admits("1") is False


def test_a_schema_whose_references_do_not_resolve_admits_nothing() -> None:
    record: JsonObject = {
        "type": "object",
        "properties": {"n": {"type": "integer"}, "t": {"$ref": "#/$defs/missing"}},
        "required": ["n"],
        "additionalProperties": False,
    }
    assert outcome("input.n", record, {"n": 1}) == 1
    assert outcome("input.n", record, {"n": 1, "t": 2}) == "PGX306"
    endless: JsonObject = {
        "type": "object",
        "properties": {"n": {"type": "integer"}, "t": {"$ref": "#/$defs/a"}},
        "required": ["n"],
        "additionalProperties": False,
        "$defs": {"a": {"$ref": "#/$defs/b"}, "b": {"$ref": "#/$defs/a"}},
    }
    assert outcome("input.n", endless, {"n": 1, "t": 2}) == "PGX306"


@pytest.mark.parametrize(
    ("schema", "value", "expected"),
    [
        ({"type": "number", "const": 9007199254740993}, 9007199254740993, "PGX306"),
        ({"type": "number", "enum": [9007199254740993, 1]}, 9007199254740993, "PGX306"),
        (
            {"type": "number", "enum": [9007199254740993, 9007199254740992]},
            9007199254740993,
            Decimal("9007199254740992.0"),
        ),
        ({"type": "number", "maximum": Decimal("0.1")}, Decimal("0.1"), Decimal("0.1")),
        (
            {"type": "number", "exclusiveMinimum": Decimal("0.1")},
            Decimal("0.10000000000000000001"),
            "PGX306",
        ),
        ({"type": "number", "multipleOf": Decimal("0.3")}, Decimal("0.3"), Decimal("0.3")),
        (
            {"type": "array", "items": {"type": "number", "const": 9007199254740993}},
            [9007199254740993],
            "PGX306",
        ),
        ({"type": "integer", "const": 9007199254740993}, 9007199254740993, 9007199254740993),
    ],
    ids=str,
)
def test_a_number_its_schema_no_longer_admits_once_converted_to_double_is_pgx306(
    schema: JsonObject, value: JsonValue, expected: object
) -> None:
    assert outcome("input", schema, value) == expected


def test_the_counterexample_of_a_double_that_leaves_its_const() -> None:
    schema: JsonObject = {"type": "number", "const": 9007199254740993}
    checked = check("input", {"input": Type(schema)})
    assert isinstance(checked, Checked)
    failed = evaluate(checked, {"input": 9007199254740993})
    assert isinstance(failed, Failed)
    (diagnostic,) = failed.diagnostics
    assert (diagnostic.code, diagnostic.span) == ("PGX306", Span(0, 5))
    assert diagnostic.message == (
        "The value of 'input' does not match its schema once its numbers are converted to double."
    )
    assert outcome("input", {"type": "number", "const": 9007199254740992}, 9007199254740992) == (
        Decimal("9007199254740992.0")
    )


def test_a_number_that_changes_but_stays_admitted_is_converted() -> None:
    exact = Decimal("0.30000000000000000001")
    assert outcome("input", {"type": "number"}, exact) == Decimal("0.3")
    assert outcome("input", {"type": "number", "minimum": Decimal("0.3")}, exact) == Decimal("0.3")
    assert (
        outcome("input", {"type": "number", "exclusiveMinimum": Decimal("0.3")}, exact) == "PGX306"
    )


@pytest.mark.parametrize(
    ("schema", "value"),
    [
        ({"type": "integer"}, True),
        ({"type": "integer"}, "1"),
        ({"type": "integer", "multipleOf": 2}, "2"),
        ({"type": "number"}, False),
        ({"type": "integer"}, Decimal("1.5")),
    ],
    ids=[
        "true-for-integer",
        "string-for-integer",
        "string-with-a-step",
        "false-for-number",
        "fraction-for-integer",
    ],
)
def test_a_value_of_another_kind_than_its_schema_is_pgx306(
    schema: JsonObject, value: JsonValue
) -> None:
    assert outcome("input", schema, value) == "PGX306"


def test_a_format_that_is_not_a_name_asserts_nothing() -> None:
    assert outcome("input", {"type": "string", "format": ["date"]}, "x") == "x"
    assert outcome("input", {"type": "string", "format": "nonsense"}, "x") == "x"


UNIQUE: list[tuple[list[JsonValue], bool]] = [
    ([1, Decimal("1.0")], False),
    ([1, True], True),
    ([0, False, None, ""], True),
    ([True, True], False),
    ([[1, True], [Decimal("1.0"), True]], False),
    ([[1, True], [1, 1]], True),
    ([[1, 2], [2, 1], [1], []], True),
    ([{"a": 1, "b": [2]}, {"b": [Decimal("2.0")], "a": 1}], False),
    ([{"a": 1}, {"a": 1, "b": None}, {"b": 1}, {}], True),
    ([{"a": {}}, {"a": []}], True),
    (["array", ["array", []], ["boolean", True], True], True),
]


@pytest.mark.parametrize(("items", "unique"), UNIQUE)
def test_unique_items_are_compared_as_json_data(items: list[JsonValue], unique: bool) -> None:
    assert Declared(Type({"type": "array", "uniqueItems": True})).admits(items) is unique
    assert Declared(Type({"type": "array", "uniqueItems": False})).admits(items)
    assert Declared(Type({"uniqueItems": True})).admits("aa")


def test_many_objects_are_compared_in_little_time() -> None:
    """Comparing every two of them would take minutes."""
    items: list[JsonValue] = [{"id": number} for number in range(50_000)]
    started = time.perf_counter()
    assert Declared(Type({"uniqueItems": True})).admits(items)
    assert time.perf_counter() - started < 10


# --- A pattern beyond the bound of the engine ----------------------------------------------------

BEYOND = f"^(?:ab){{{MAX_PROGRAM // 2 + 1}}}$"
"""A portable pattern whose program has more instructions than the engine compiles."""


def test_matches_with_a_pattern_beyond_the_bound_is_a_cost_limit() -> None:
    text = f"input.matches('{BEYOND}')"
    # The checker accepts the pattern: it is portable.
    checked = check(text, {"input": Type({"type": "string"})})
    assert isinstance(checked, Checked), checked
    result = evaluate(checked, {"input": "ab"})
    assert isinstance(result, Failed)
    (diagnostic,) = result.diagnostics
    data = diagnostic.to_json()
    assert data["code"] == "PGX309"
    assert data["span"] == {"start": 0, "end": len(text)}
    assert data["expected"] == MAX_PROGRAM
    assert data["message"] == (
        f"The pattern needs more than {MAX_PROGRAM} instructions to be matched, the most this"
        " engine compiles."
    )
    # At the bound, the same expression is evaluated.
    within = f"input.matches('(?:ab){{{MAX_PROGRAM // 2}}}')"
    assert outcome(within, {"type": "string"}, "ab") is False
    assert outcome(f"matches(input, '{BEYOND}')", {"type": "string"}, "ab") == "PGX309"


def test_a_scope_whose_pattern_is_beyond_the_bound_is_a_cost_limit() -> None:
    schema: JsonValue = {"type": "string", "pattern": BEYOND}
    assert outcome("input", schema, "ab") == "PGX309"
    checked = check("size(input)", {"input": Type(schema)})
    assert isinstance(checked, Checked), checked
    result = evaluate(checked, {"input": "ab"})
    assert isinstance(result, Failed)
    assert result.diagnostics[0].to_json()["span"] == {"start": 5, "end": 10}
    # Not a value that does not match: the value is not checked at all.
    assert outcome("input", {"type": "string", "pattern": "^a$"}, "ab") == "PGX306"
    with pytest.raises(PatternTooLargeError):
        Declared(Type(schema)).admits("ab")
    assert Declared(Type(schema)).admits(3) is False
