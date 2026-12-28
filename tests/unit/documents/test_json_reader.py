"""A JSON document is read into the same data, and refused for the same reasons, as in YAML."""

import codecs
from collections.abc import Callable
from decimal import Decimal

import pytest

from processgrid.core.documents import (
    DUPLICATE_KEY,
    MAX_DEPTH,
    NOT_JSON_DATA,
    NOT_ONE_DOCUMENT,
    JsonValue,
    Parsed,
    Unreadable,
    read_json,
    read_yaml,
)


def value_of(text: str | bytes) -> JsonValue:
    reading = read_json(text.encode() if isinstance(text, str) else text)
    assert isinstance(reading, Parsed), reading
    return reading.value


def refusal(text: str | bytes) -> list[tuple[str, str]]:
    reading = read_json(text.encode() if isinstance(text, str) else text)
    assert isinstance(reading, Unreadable), reading
    return [(d.code, d.pointer) for d in reading.diagnostics]


def test_values_of_every_type() -> None:
    value = value_of('{"a": [1, -2, 2.5, 1e2, 0.50, true, false, null, "x"], "b": {}, "c": []}')
    assert value == {
        "a": [1, -2, Decimal("2.5"), Decimal(100), Decimal("0.5"), True, False, None, "x"],
        "b": {},
        "c": [],
    }
    assert isinstance(value, dict)
    items = value["a"]
    assert isinstance(items, list)
    assert [type(item) for item in items[:5]] == [int, int, Decimal, Decimal, Decimal]


def test_numbers_are_exact() -> None:
    assert value_of("[0.1, 0.10000000000000000001, 9007199254740993, 1E400]") == [
        Decimal("0.1"),
        Decimal("0.10000000000000000001"),
        9007199254740993,
        Decimal("1E400"),
    ]


def test_an_integer_has_no_limit_on_its_digits() -> None:
    assert value_of("9" * 5000) == 10**5000 - 1


@pytest.mark.parametrize(
    "text",
    [
        '{"a": 1, "b": [true, {"c": "d"}]}',
        '"text with \\u00e9 and \\u20ac"',
        "[]",
        "-0",
        "12",
        "null",
    ],
)
def test_json_reads_to_the_same_data_as_yaml(text: str) -> None:
    assert read_json(text.encode()) == read_yaml(text.encode())


def test_an_escaped_surrogate_pair_is_one_character() -> None:
    # The YAML reader, on both parsers, reads the pair as the same character.
    assert value_of('"\\ud83d\\ude00"') == "😀"
    assert read_yaml(b'"\\ud83d\\ude00"') == Parsed("😀")
    assert read_yaml(b'"\\ud83d\\ude00"', pure=True) == Parsed("😀")


def test_a_scalar_document() -> None:
    assert value_of(" 42 ") == 42
    assert value_of('"x"') == "x"


def test_a_byte_order_mark_is_allowed() -> None:
    assert value_of(codecs.BOM_UTF8 + b'{"a": 1}') == {"a": 1}
    assert value_of(codecs.BOM_UTF16_BE + '{"a": "é"}'.encode("utf-16-be")) == {"a": "é"}


@pytest.mark.parametrize(
    ("text", "pointer"),
    [
        ('{"a": 1, "a": 2}', ""),
        ('{"m": {"x": 1, "y": 2, "x": 3}}', "/m"),
        ('[{"k": 1, "k": 1}]', "/0"),
    ],
)
def test_a_duplicate_key_is_refused_at_its_object(text: str, pointer: str) -> None:
    assert refusal(text) == [(DUPLICATE_KEY, pointer)]


def test_the_first_of_two_duplicate_members_is_not_lost_from_the_message() -> None:
    reading = read_json(b'{"name": 1, "name": 2}', source="x.json")
    assert isinstance(reading, Unreadable)
    assert reading.diagnostics[0].message == "The key 'name' appears more than once."
    assert reading.diagnostics[0].source == "x.json"


@pytest.mark.parametrize(
    ("text", "pointer"),
    [
        ("NaN", ""),
        ('{"t": Infinity}', "/t"),
        ('{"a": [1, -Infinity]}', "/a/1"),
        ('{"a/b": {"c~d": NaN}}', "/a~1b/c~0d"),
    ],
)
def test_a_constant_that_is_not_a_json_number_is_refused_at_its_value(
    text: str, pointer: str
) -> None:
    assert refusal(text) == [(NOT_JSON_DATA, pointer)]


def test_every_mistake_is_reported_in_the_order_of_the_document() -> None:
    text = '{"a": NaN, "b": {"c": 1, "c": 2, "d": [Infinity]}, "e": -Infinity}'
    assert refusal(text) == [
        (NOT_JSON_DATA, "/a"),
        (DUPLICATE_KEY, "/b"),
        (NOT_JSON_DATA, "/b/d/0"),
        (NOT_JSON_DATA, "/e"),
    ]


@pytest.mark.parametrize(
    "text",
    [
        b"",
        b"   ",
        b'{"a": 1',
        b'{"a": 1} {"b": 2}',
        b"a: 1",
        b"{'a': 1}",
        b'{"a": 01}',
        b"[1,]",
        b'"\x01"',
        b'"\\ud800"',
        b'{"\\udc00": 1}',
        b"\xff",
        b"[" * 20000 + b"]" * 20000,
    ],
)
def test_a_file_that_is_not_one_json_document_is_refused_at_its_root(text: bytes) -> None:
    assert refusal(text) == [(NOT_ONE_DOCUMENT, "")]


def test_the_message_says_where_the_json_is_broken() -> None:
    # A missing colon: every supported Python reports it at the same place, unlike a trailing
    # comma, which 3.13 reports at the comma and 3.12 at the brace after it.
    reading = read_json(b'{\n  "a" 1\n}')
    assert isinstance(reading, Unreadable)
    assert reading.diagnostics[0].message.startswith(
        "The file is not one YAML document: it is not well-formed JSON: "
    )
    assert "line 2, column 7" in reading.diagnostics[0].message


def test_a_document_nested_as_deep_as_libyaml_reads_is_read() -> None:
    text = "[" * MAX_DEPTH + "]" * MAX_DEPTH
    assert read_json(text.encode()) == read_yaml(text.encode())
    assert isinstance(read_json(text.encode()), Parsed)


def test_a_document_nested_deeper_is_refused_as_in_yaml() -> None:
    text = '{"a":' * MAX_DEPTH + "[]" + "}" * MAX_DEPTH
    assert refusal(text) == [(NOT_ONE_DOCUMENT, "")]
    assert isinstance(read_yaml(text.encode()), Unreadable)
    reading = read_json(text.encode())
    assert isinstance(reading, Unreadable)
    assert reading.diagnostics[0].message == (
        f"The file is not one YAML document: it is nested more than {MAX_DEPTH} levels deep."
    )


def nested_objects(depth: int) -> str:
    return '{"a":' * (depth - 1) + "{}" + "}" * (depth - 1)


def nested_lists(depth: int) -> str:
    return "[" * depth + "]" * depth


@pytest.mark.parametrize("nested", [nested_objects, nested_lists])
def test_the_deepest_nesting_read_is_the_same_for_objects_and_arrays(
    nested: Callable[[int], str],
) -> None:
    assert isinstance(read_json(nested(MAX_DEPTH).encode()), Parsed)
    assert refusal(nested(MAX_DEPTH + 1)) == [(NOT_ONE_DOCUMENT, "")]


DEEPER_THAN_PYTHON_READS = "[" * 100_000 + "]" * 100_000


@pytest.mark.parametrize(
    ("data", "reason"),
    [
        (b"\xff", "the bytes are not text: invalid start byte"),
        (DEEPER_THAN_PYTHON_READS.encode(), f"it is nested more than {MAX_DEPTH} levels deep"),
        (nested_lists(MAX_DEPTH + 1).encode(), f"it is nested more than {MAX_DEPTH} levels deep"),
        (b'["\\ud800"]', "a string holds a lone surrogate"),
        (b'{"\\udc00": 1}', "a string holds a lone surrogate"),
        (b'[[{"a": ["\\ud800"]}]]', "a string holds a lone surrogate"),
    ],
)
def test_the_message_and_source_of_a_refused_document(data: bytes, reason: str) -> None:
    reading = read_json(data, source="x.json")
    assert isinstance(reading, Unreadable)
    assert [(d.code, d.pointer, d.message, d.source) for d in reading.diagnostics] == [
        (NOT_ONE_DOCUMENT, "", f"The file is not one YAML document: {reason}.", "x.json")
    ]
    unnamed = read_json(data)
    assert isinstance(unnamed, Unreadable)
    assert unnamed.diagnostics[0].source is None
