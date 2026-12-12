"""Laws of canonical JSON: a fixed point of reading, ordered and written as RFC 8785 says."""

import decimal
import json
from decimal import Decimal

from hypothesis import given
from hypothesis import strategies as st

from processgrid.core.canonical import Canonical, NotCanonical, canonical, number_text
from processgrid.core.documents import JsonValue, Parsed, read_json, read_yaml

texts = st.text(st.characters(exclude_categories=["Cs"]))
# Numbers that survive canonical JSON: the exact value of a double's shortest text, and integers
# that are doubles exactly; and, besides them, any number, which may not survive.
surviving = st.floats(allow_nan=False, allow_infinity=False).map(lambda f: Decimal(repr(f))) | (
    st.integers(min_value=-(2**53), max_value=2**53)
)
any_number = st.integers() | st.decimals(allow_nan=False, allow_infinity=False)


def values(numbers: st.SearchStrategy[int | Decimal]) -> st.SearchStrategy[JsonValue]:
    scalars = st.none() | st.booleans() | numbers | texts
    return st.recursive(
        scalars,
        lambda inner: st.lists(inner, max_size=5) | st.dictionaries(texts, inner, max_size=5),
        max_leaves=30,
    )


def form_of(value: JsonValue) -> bytes:
    form = canonical(value)
    assert isinstance(form, Canonical), form
    return form.data


def read_back(data: bytes) -> JsonValue:
    reading = read_json(data)
    assert isinstance(reading, Parsed), reading
    return reading.value


@given(values(surviving))
def test_canonical_json_is_a_fixed_point_of_reading(value: JsonValue) -> None:
    data = form_of(value)
    assert form_of(read_back(data)) == data


@given(values(any_number))
def test_canonical_json_read_back_is_canonical_whenever_there_is_one(value: JsonValue) -> None:
    form = canonical(value)
    if isinstance(form, Canonical):
        assert form_of(read_back(form.data)) == form.data
    else:
        assert isinstance(form, NotCanonical)
        assert form.diagnostics
        assert all(d.code == "PGV058" for d in form.diagnostics)


@given(values(surviving))
def test_canonical_json_is_json_and_yaml(value: JsonValue) -> None:
    data = form_of(value)
    parsed = json.loads(data, parse_float=Decimal)
    assert form_of(parsed) == data
    reading = read_yaml(data)
    if isinstance(reading, Parsed):  # YAML refuses raw control characters in a string
        assert form_of(reading.value) == data


@given(st.floats(allow_nan=False, allow_infinity=False))
def test_the_text_of_a_double_reads_back_as_that_double(value: float) -> None:
    text = number_text(value)
    assert float(text) == value


contexts = st.builds(
    decimal.Context,
    prec=st.integers(min_value=1, max_value=40),
    rounding=st.sampled_from(
        [
            decimal.ROUND_CEILING,
            decimal.ROUND_DOWN,
            decimal.ROUND_FLOOR,
            decimal.ROUND_HALF_DOWN,
            decimal.ROUND_HALF_EVEN,
            decimal.ROUND_HALF_UP,
            decimal.ROUND_UP,
            decimal.ROUND_05UP,
        ]
    ),
    traps=st.just([decimal.Inexact, decimal.Rounded]) | st.just([]),
)


@given(values(any_number), contexts)
def test_canonical_json_does_not_depend_on_the_decimal_context(
    value: JsonValue, context: decimal.Context
) -> None:
    expected = canonical(value)
    with decimal.localcontext(context):
        assert canonical(value) == expected


@given(st.dictionaries(texts, st.none(), min_size=1, max_size=8))
def test_members_are_ordered_by_utf_16_code_units(members: dict[str, JsonValue]) -> None:
    data = form_of(members).decode("utf-8")
    names = list(json.loads(data))
    assert names == sorted(names, key=lambda name: name.encode("utf-16-be", "surrogatepass"))


@given(texts)
def test_a_string_reads_back_as_itself(text: str) -> None:
    assert json.loads(form_of(text)) == text
