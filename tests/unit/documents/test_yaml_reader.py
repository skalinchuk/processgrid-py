"""A YAML document is read as the specification's "Reading a manifest" requires.

Every test that takes ``pure`` runs with the parser of libyaml and with the pure parser.
"""

import codecs
import json
from decimal import Decimal
from pathlib import Path

import pytest

from processgrid.core.diagnostics import Fix
from processgrid.core.documents import (
    C_LOADER_AVAILABLE,
    DUPLICATE_KEY,
    MAX_DEPTH,
    NOT_JSON_DATA,
    NOT_ONE_DOCUMENT,
    JsonValue,
    Parsed,
    Unreadable,
    read_document,
    read_yaml,
)

both_parsers = pytest.mark.parametrize("pure", [False, True], ids=["c", "pure"])


def value_of(text: str | bytes, *, pure: bool) -> JsonValue:
    data = text.encode() if isinstance(text, str) else text
    reading = read_yaml(data, pure=pure)
    assert isinstance(reading, Parsed), reading
    return reading.value


def refusal(text: str | bytes, *, pure: bool) -> list[tuple[str, str]]:
    data = text.encode() if isinstance(text, str) else text
    reading = read_yaml(data, pure=pure)
    assert isinstance(reading, Unreadable), reading
    assert all(d.severity == "error" for d in reading.diagnostics)
    return [(d.code, d.pointer) for d in reading.diagnostics]


def test_the_codes_are_those_of_the_specification() -> None:
    assert (NOT_ONE_DOCUMENT, DUPLICATE_KEY, NOT_JSON_DATA) == ("PGV001", "PGV002", "PGV003")


# --- What the specification says a value is ------------------------------------------------------


@both_parsers
def test_the_examples_of_the_specification(pure: bool) -> None:
    value = value_of(
        "a: yes\nb: on\nc: 010\nd: 2026-03-01\ne: 0.1\nf: no\ng: off\nh: y\n", pure=pure
    )
    assert value == {
        "a": "yes",
        "b": "on",
        "c": 10,
        "d": "2026-03-01",
        "e": Decimal("0.1"),
        "f": "no",
        "g": "off",
        "h": "y",
    }
    assert isinstance(value, dict)
    assert type(value["c"]) is int
    assert type(value["e"]) is Decimal


@both_parsers
def test_a_manifest_reads_into_its_data(pure: bool) -> None:
    text = (
        "apiVersion: processgrid/v1alpha1\n"
        "kind: Skill\n"
        "metadata:\n"
        "  name: weigh-sample\n"
        "  version: 1.2.0\n"
        "  labels: {bench: b-12}\n"
        "spec:\n"
        "  # a comment is not data\n"
        "  required: [grams]\n"
        "  minimum: 0.50\n"
        "  output: ${ input.grams >= 2.5 }\n"
    )
    assert value_of(text, pure=pure) == {
        "apiVersion": "processgrid/v1alpha1",
        "kind": "Skill",
        "metadata": {"name": "weigh-sample", "version": "1.2.0", "labels": {"bench": "b-12"}},
        "spec": {
            "required": ["grams"],
            "minimum": Decimal("0.5"),
            "output": "${ input.grams >= 2.5 }",
        },
    }


@both_parsers
def test_json_is_read_as_yaml(pure: bool) -> None:
    text = '{"a": [1, 2.5, true, null, "x"], "b": {}, "c": []}'
    assert value_of(text, pure=pure) == {
        "a": [1, Decimal("2.5"), True, None, "x"],
        "b": {},
        "c": [],
    }


@both_parsers
def test_a_tab_separates_tokens_inside_a_flow_collection(pure: bool) -> None:
    assert value_of('{"a": 1,\t"b":\t2}', pure=pure) == {"a": 1, "b": 2}
    assert value_of("a:\t1\n", pure=pure) == {"a": 1}


@both_parsers
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("0\t0", "0\t0"),
        ("a: b\t c\n", {"a": "b\t c"}),
        ("a: b\n \tc\n", {"a": "b c"}),
        ("- x\t\n  \ty\n", ["x y"]),
        ("k: one\n  two\t\n\n  three\n", {"k": "one two\nthree"}),
        ("a: b \t# c\n", {"a": "b"}),
        ("a: b\t#c\n", {"a": "b"}),
    ],
)
def test_a_tab_is_white_space_inside_a_plain_scalar(
    text: str, expected: JsonValue, pure: bool
) -> None:
    assert value_of(text, pure=pure) == expected


@both_parsers
@pytest.mark.parametrize("text", ["a:\n\tb: 1\n", "a: b\n\tc\n", "\t- 1\n"])
def test_a_tab_is_never_indentation(text: str, pure: bool) -> None:
    assert refusal(text, pure=pure) == [(NOT_ONE_DOCUMENT, "")]


@both_parsers
@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("a: |\t\n  x\n", {"a": "x\n"}),
        ("a: |-\t\n  x\n", {"a": "x"}),
        ("a: |\t# note\n  x\n", {"a": "x\n"}),
        ("a: > # note\n  x\n", {"a": "x\n"}),
        ("a: |+2\n   x\n", {"a": " x\n"}),
        ("a: |2+\n   x\n", {"a": " x\n"}),
        ("a: '|#'\nb: |\n x\n", {"a": "|#", "b": "x\n"}),
        ("\U0001f600: |\n x\n", {"\U0001f600": "x\n"}),
    ],
)
def test_a_block_scalar_header_may_end_in_white_space_and_a_comment(
    text: str, value: JsonValue, pure: bool
) -> None:
    assert value_of(text, pure=pure) == value


@both_parsers
@pytest.mark.parametrize(
    "text",
    [
        "a: |#c\n  x\n",
        "a: |-#c\n  x\n",
        "a: |2#c\n  x\n",
        "a: |+1#\n  x\n",
        "a: >#\n  x\n",
        "- |#\n  x\n",
        "|#c\n x\n",
        "a: !!str |#c\n  x\n",
        "\ufeffa: |#c\n x\n",
        "\U0001f600: |#c\n x\n",
        "a: |x\n  x\n",
        "a: |++\n x\n",
        "a: |22\n x\n",
        "a: |0\n x\n",
        "a: |-0\n x\n",
        "a: | x\n x\n",
    ],
)
def test_a_block_scalar_header_with_a_comment_not_after_white_space_is_refused(
    text: str, pure: bool
) -> None:
    # YAML 1.2 separates a comment from the header by white space; libyaml alone accepts "|#".
    assert refusal(text, pure=pure) == [("PGV001", "")]


@both_parsers
@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("a: |\n \tx\n", {"a": "\tx\n"}),
        ("a: |\n  \tx\n", {"a": "\tx\n"}),
        ("a: >\n \tx\n y\n", {"a": "\tx\ny\n"}),
        ("a: |\n\n \tx\n", {"a": "\n\tx\n"}),
        ("- |\n  \tx\n- b\n", ["\tx\n", "b"]),
    ],
)
def test_a_tab_after_the_detected_indentation_of_a_block_scalar_is_content(
    text: str, value: JsonValue, pure: bool
) -> None:
    # YAML 1.2.2, example 8.2: the indentation is the spaces before the first non-empty line.
    assert value_of(text, pure=pure) == value


@both_parsers
@pytest.mark.parametrize("text", ["a: |\n\t x\n", "a: |\n  x\n \t\n"])
def test_a_tab_as_the_indentation_of_a_block_scalar_is_refused(text: str, pure: bool) -> None:
    assert refusal(text, pure=pure) == [("PGV001", "")]


@both_parsers
@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("{a?: 1}", {"a?": 1}),
        ("[a?b]", ["a?b"]),
        ("{a ?: 1}", {"a ?": 1}),
        ("[a ?b]", ["a ?b"]),
        ("[a?, b]", ["a?", "b"]),
        ("{...?: x}", {"...?": "x"}),
        ("[?a]", [{"a": None}]),
        ("a: b?c", {"a": "b?c"}),
        ("[a: b]", [{"a": "b"}]),
        ("[a:b]", ["a:b"]),
        ("{a: [b]}", {"a": ["b"]}),
        ("[a #c\n]", ["a"]),
    ],
)
def test_a_question_mark_inside_a_plain_scalar_of_a_flow_collection_is_part_of_it(
    text: str, value: JsonValue, pure: bool
) -> None:
    assert value_of(text, pure=pure) == value


@both_parsers
def test_a_refused_tag_on_a_key_with_a_question_mark_is_refused_alike(pure: bool) -> None:
    assert refusal("{!t ...? }", pure=pure) == [("PGV003", ""), ("PGV003", "")]


@both_parsers
def test_a_document_marker_ends_a_plain_scalar(pure: bool) -> None:
    assert value_of("a\n...\n", pure=pure) == "a"
    assert value_of("a\n\n...\n", pure=pure) == "a"
    assert refusal("a\n---\n", pure=pure) == [(NOT_ONE_DOCUMENT, "")]
    assert refusal("a\n\n---\nb\n", pure=pure) == [(NOT_ONE_DOCUMENT, "")]


@both_parsers
def test_an_alias_is_the_value_its_anchor_names(pure: bool) -> None:
    value = value_of("a: &x {b: [1, 2]}\nc: *x\nd: &y text\ne: *y\n", pure=pure)
    assert value == {"a": {"b": [1, 2]}, "c": {"b": [1, 2]}, "d": "text", "e": "text"}


@both_parsers
def test_an_anchor_can_be_named_again(pure: bool) -> None:
    assert value_of("a: &x 1\nb: *x\nc: &x 2\nd: *x\n", pure=pure) == {
        "a": 1,
        "b": 1,
        "c": 2,
        "d": 2,
    }


@both_parsers
@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("a: &k [ &k inner ]\nb: *k\n", {"a": ["inner"], "b": "inner"}),
        ("a: &k {x: &k inner}\nb: *k\n", {"a": {"x": "inner"}, "b": "inner"}),
        ("a: &k [&k [&k deep]]\nb: *k\n", {"a": [["deep"]], "b": "deep"}),
        ("a: &k [&k [1], 2]\nb: *k\n", {"a": [[1], 2], "b": [1]}),
        ("a: &k {&k key: 1}\nb: *k\n", {"a": {"key": 1}, "b": "key"}),
        ("a: &k [&k inner, *k]\nb: *k\n", {"a": ["inner", "inner"], "b": "inner"}),
        ("a: &j [&k inner]\nb: *j\nc: *k\n", {"a": ["inner"], "b": ["inner"], "c": "inner"}),
        ("a: &k [1, [&x 2]]\nb: *k\n", {"a": [1, [2]], "b": [1, [2]]}),
    ],
    ids=[
        "sequence",
        "mapping",
        "deeper",
        "inner-collection",
        "key",
        "alias-inside",
        "other-name",
        "ordinary",
    ],
)
def test_an_alias_names_the_node_its_anchor_was_last_given_to(
    text: str, value: JsonValue, pure: bool
) -> None:
    # YAML 1.2.2, 3.2.2.2: an alias refers to the most recent node with its anchor, even when
    # that node is inside the collection that was given the anchor first.
    assert value_of(text, pure=pure) == value


@both_parsers
def test_an_alias_to_the_inner_node_of_a_rebound_anchor_is_recursive(pure: bool) -> None:
    assert refusal("a: &k [&k [*k]]\n", pure=pure) == [(NOT_JSON_DATA, "/a/0/0")]


@both_parsers
def test_an_alias_as_a_key(pure: bool) -> None:
    assert value_of("- &k name\n- {*k : v}\n", pure=pure) == ["name", {"name": "v"}]


@both_parsers
def test_a_merge_key_is_an_ordinary_key(pure: bool) -> None:
    assert value_of("a: &x {b: 1}\nc:\n  <<: *x\n", pure=pure) == {
        "a": {"b": 1},
        "c": {"<<": {"b": 1}},
    }


@both_parsers
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ('!!int "12"', 12),
        ("!!int 0x1F", 31),
        ("!!int 0o17", 15),
        ("!!int '-3'", -3),
        ('!!float "1.5"', Decimal("1.5")),
        ("!!float 2", Decimal(2)),
        ("!!bool 'true'", True),
        ("!!bool FALSE", False),
        ("!!null ''", None),
        ("!!null '~'", None),
        ("!!str 12", "12"),
        ("!!str true", "true"),
        ("!!str", ""),
        ("! 12", "12"),
        ("! true", "true"),
        ("!<tag:yaml.org,2002:int> '7'", 7),
        ("!!seq [1]", [1]),
        ("!!map {a: 1}", {"a": 1}),
        ("! [1]", [1]),
        ("! {a: 1}", {"a": 1}),
    ],
)
def test_a_scalar_with_a_core_tag_has_the_value_of_its_type(
    text: str, expected: JsonValue, pure: bool
) -> None:
    value = value_of(f"v: {text}\n", pure=pure)
    assert value == {"v": expected}
    assert isinstance(value, dict)
    assert type(value["v"]) is type(expected)


@both_parsers
def test_a_tag_handle_is_expanded(pure: bool) -> None:
    text = "%TAG !c! tag:yaml.org,2002:\n---\nv: !c!int '5'\n"
    assert value_of(text, pure=pure) == {"v": 5}


@both_parsers
def test_a_document_may_have_directives_and_markers(pure: bool) -> None:
    assert value_of("%YAML 1.2\n---\na: 1\n...\n", pure=pure) == {"a": 1}


@both_parsers
def test_a_scalar_document(pure: bool) -> None:
    assert value_of("42\n", pure=pure) == 42
    assert value_of("--- \n", pure=pure) is None


def nested_flow(depth: int) -> str:
    return "[" * depth + "]" * depth


def nested_block(depth: int) -> str:
    return (
        "".join("  " * level + "a:\n" for level in range(depth - 1)) + "  " * (depth - 1) + "a: 1\n"
    )


def nested_both(block: int, flow: int) -> str:
    return nested_block(block).removesuffix("1\n") + nested_flow(flow) + "\n"


@both_parsers
@pytest.mark.parametrize(
    "text",
    [
        nested_flow(MAX_DEPTH),
        nested_block(MAX_DEPTH - 1),
        nested_both(MAX_DEPTH // 2, MAX_DEPTH // 2),
        nested_both(MAX_DEPTH - 1, 1),
        "- " * (MAX_DEPTH - 1) + "1\n",
        "a:\n" + "- " * (MAX_DEPTH - 1) + "1\n",
    ],
    ids=["flow", "block", "half-and-half", "block-then-flow", "sequences", "indentless-sequence"],
)
def test_a_document_nested_as_deep_as_libyaml_reads_is_read(text: str, pure: bool) -> None:
    value = value_of(text, pure=pure)
    levels = 0
    while isinstance(value, list | dict) and value:
        value = value[0] if isinstance(value, list) else value["a"]
        levels += 1
    assert levels >= MAX_DEPTH - 1


@both_parsers
@pytest.mark.parametrize(
    "text",
    [
        nested_flow(MAX_DEPTH + 1),
        nested_block(MAX_DEPTH),
        nested_both(MAX_DEPTH // 2, MAX_DEPTH // 2 + 1),
        nested_both(MAX_DEPTH - 1, 2),
        "- " * MAX_DEPTH + "1\n",
        "a:\n" + "- " * MAX_DEPTH + "1\n",
    ],
    ids=["flow", "block", "half-and-half", "block-then-flow", "sequences", "indentless-sequence"],
)
def test_a_document_nested_deeper_is_refused(text: str, pure: bool) -> None:
    assert refusal(text, pure=pure) == [(NOT_ONE_DOCUMENT, "")]


@both_parsers
def test_the_text_may_begin_with_a_byte_order_mark(pure: bool) -> None:
    assert value_of(codecs.BOM_UTF8 + b"a: 1\n", pure=pure) == {"a": 1}
    assert value_of(codecs.BOM_UTF16_LE + "a: é\n".encode("utf-16-le"), pure=pure) == {"a": "é"}
    assert value_of(codecs.BOM_UTF32_BE + "a: 2\n".encode("utf-32-be"), pure=pure) == {"a": 2}


@both_parsers
def test_a_second_byte_order_mark_at_the_start_is_skipped(pure: bool) -> None:
    assert value_of(codecs.BOM_UTF8 * 2 + b"a: 1\n", pure=pure) == {"a": 1}


@both_parsers
def test_a_flow_collection_may_span_lines(pure: bool) -> None:
    assert value_of("[1,\n2]\n", pure=pure) == [1, 2]
    assert value_of("{a: 1,\n  # note\n  b: 2}\n", pure=pure) == {"a": 1, "b": 2}


@both_parsers
def test_the_line_breaks_of_yaml_1_1_are_ordinary_characters(pure: bool) -> None:
    # YAML 1.2 reads them as content; both parsers alone would read them as line breaks.
    assert value_of("k: a\u2028  b\n", pure=pure) == {"k": "a\u2028  b"}
    assert value_of("k: a\u2029\n  b\n", pure=pure) == {"k": "a\u2029 b"}
    assert value_of("k: a\x85  b\n", pure=pure) == {"k": "a\x85  b"}
    assert value_of('"\x85"', pure=pure) == "\x85"
    assert value_of("'\u2028'", pure=pure) == "\u2028"
    assert value_of("\u2029: |\n  a\x85\u2028\n", pure=pure) == {"\u2029": "a\x85\u2028\n"}
    assert value_of("[\ue000\x85\ue001\u2028]", pure=pure) == ["\ue000\x85\ue001\u2028"]
    assert value_of("k: \x85\x85\n", pure=pure) == {"k": "\x85\x85"}


# Escapes of the first private-use characters, which the reader would otherwise take as stand-ins
# for the line breaks of YAML 1.1, each spelt in a form a double-quoted scalar accepts.
PRIVATE_ESCAPES = "\\ue000\\uE001\\U0000e002"
PRIVATE_DECODED = "\ue000\ue001\ue002"
BREAKS = "\x85\u2028\u2029"


@both_parsers
@pytest.mark.parametrize(
    ("text", "value"),
    [
        (
            f'["{BREAKS}", "{PRIVATE_ESCAPES}"]',
            [BREAKS, PRIVATE_DECODED],
        ),
        (
            f'"{PRIVATE_ESCAPES}{BREAKS}": "{BREAKS}{PRIVATE_ESCAPES}"',
            {PRIVATE_DECODED + BREAKS: BREAKS + PRIVATE_DECODED},
        ),
        (
            f"'{PRIVATE_ESCAPES}{BREAKS}': '{BREAKS}{PRIVATE_ESCAPES}'",
            {PRIVATE_ESCAPES + BREAKS: BREAKS + PRIVATE_ESCAPES},
        ),
        (
            f"{PRIVATE_ESCAPES}{BREAKS}: {BREAKS}{PRIVATE_ESCAPES}\n",
            {PRIVATE_ESCAPES + BREAKS: BREAKS + PRIVATE_ESCAPES},
        ),
        (
            f'k: |\n  {PRIVATE_ESCAPES}{BREAKS}\nl: >-\n  {BREAKS}\nm: "{PRIVATE_ESCAPES}"\n',
            {"k": PRIVATE_ESCAPES + BREAKS + "\n", "l": BREAKS, "m": PRIVATE_DECODED},
        ),
        (
            f'? |\n  {BREAKS}\n: "{PRIVATE_ESCAPES}"\n',
            {BREAKS + "\n": PRIVATE_DECODED},
        ),
    ],
    ids=["flow-sequence", "double-quoted", "single-quoted", "plain", "block", "block-key"],
)
def test_an_escaped_private_use_character_is_not_taken_for_a_line_break(
    text: str, value: JsonValue, pure: bool
) -> None:
    assert value_of(text, pure=pure) == value


@both_parsers
def test_a_literal_private_use_character_beside_a_line_break_stays_itself(pure: bool) -> None:
    text = f'"\ue000{BREAKS}\\ue001": "\\U0000E002{BREAKS}\ue003"'
    assert value_of(text, pure=pure) == {"\ue000" + BREAKS + "\ue001": "\ue002" + BREAKS + "\ue003"}


@both_parsers
def test_strings_beyond_ascii(pure: bool) -> None:
    assert value_of('a: "\\u00e9\\U0001F600"\nb: ünï 😀\n', pure=pure) == {
        "a": "é😀",
        "b": "ünï 😀",
    }


# --- Rejections ----------------------------------------------------------------------------------


@both_parsers
@pytest.mark.parametrize(
    "text",
    [
        "a: 1\n---\nb: 2\n",
        "---\na: 1\n---\n",
        "",
        "# only a comment\n",
        "a: [1\n",
        "a: 1\n b: 2\n  c\n",
        "{a: 1}}",
        "a: *undefined\n",
        "a: 'unterminated\n",
        "k: \x07\n",
        'a: "\\ud800"\n',
        "a: '\udfff'\n".encode("utf-8", "surrogatepass"),
        b"a: \xff\xfe\xfd\n",
        b"\xfe\xff\x00a\xd8\x00",
    ],
)
def test_a_file_that_is_not_one_yaml_document_is_refused_at_its_root(
    text: str | bytes, pure: bool
) -> None:
    assert refusal(text, pure=pure) == [(NOT_ONE_DOCUMENT, "")]


@both_parsers
def test_the_message_says_why(pure: bool) -> None:
    reading = read_yaml(b"a\n---\nb\n", pure=pure)
    assert isinstance(reading, Unreadable)
    assert reading.diagnostics[0].message == (
        "The file is not one YAML document: it holds 2 documents."
    )
    reading = read_yaml(b"a: [1\n", pure=pure)
    assert isinstance(reading, Unreadable)
    assert "not well-formed YAML" in reading.diagnostics[0].message
    assert "line 2" in reading.diagnostics[0].message


@both_parsers
@pytest.mark.parametrize(
    ("text", "pointer"),
    [
        ("a: 1\na: 2\n", ""),
        ("metadata:\n  name: cold-room\n  name: warm-room\n", "/metadata"),
        ("- {x: 1, x: 1}\n", "/0"),
        ('{"a": 1, a: 2}', ""),
        ("a: 1\n'a': 2\n", ""),
        ("? a\n: 1\na: 2\n", ""),
    ],
)
def test_a_duplicate_key_is_refused_at_its_mapping(text: str, pointer: str, pure: bool) -> None:
    assert refusal(text, pure=pure) == [(DUPLICATE_KEY, pointer)]


@both_parsers
def test_the_message_of_a_duplicate_key_names_it(pure: bool) -> None:
    reading = read_yaml(b"name: a\nname: b\n", pure=pure)
    assert isinstance(reading, Unreadable)
    assert reading.diagnostics[0].message == "The key 'name' appears more than once."


@both_parsers
@pytest.mark.parametrize(
    ("text", "pointer"),
    [
        ("1: a\n", ""),
        ("a:\n  true: b\n", "/a"),
        ("a:\n  null: b\n", "/a"),
        ("a:\n  ~: b\n", "/a"),
        ("a:\n  ? \n  : b\n", "/a"),
        ("a:\n  1.5: b\n", "/a"),
        ("a:\n  - {0x10: b}\n", "/a/0"),
        ("? [1, 2]\n: a\n", ""),
        ("? {k: v}\n: a\n", ""),
        ("!!int '3': a\n", ""),
    ],
)
def test_a_key_that_is_not_a_string_is_refused_at_its_mapping(
    text: str, pointer: str, pure: bool
) -> None:
    assert refusal(text, pure=pure) == [(NOT_JSON_DATA, pointer)]


@both_parsers
@pytest.mark.parametrize(
    ("text", "pointer"),
    [
        (
            "metadata:\n  labels:\n    calibrated: !lab/date 2026-03-01\n",
            "/metadata/labels/calibrated",
        ),
        ("a: !!binary aGVsbG8=\n", "/a"),
        ("a: !!timestamp 2026-03-01\n", "/a"),
        ("a: !!set {x: null}\n", "/a"),
        ("a: !!omap [x: 1]\n", "/a"),
        ("a: [1, !local 2]\n", "/a/1"),
        ("a: !local {b: 1}\n", "/a"),
        ("a: !local [1]\n", "/a"),
        ("a: !<tag:example.com,2026:x> 1\n", "/a"),
        ("%TAG !e! tag:example.com,2026:\n---\na: !e!x 1\n", "/a"),
    ],
)
def test_a_tag_outside_the_core_schema_is_refused_at_its_value(
    text: str, pointer: str, pure: bool
) -> None:
    assert refusal(text, pure=pure) == [(NOT_JSON_DATA, pointer)]


@both_parsers
@pytest.mark.parametrize(
    "text",
    [
        '!!int "twelve"',
        "!!int 1.5",
        "!!int ''",
        "!!int 0b1",
        "!!float 0x1F",
        "!!float abc",
        "!!float .inf",
        "!!float -.Inf",
        "!!float .nan",
        "!!bool yes",
        "!!bool 1",
        "!!null 0",
        "!!null none",
        "!!map scalar",
        "!!seq scalar",
        "!!str [1]",
        "!!int {a: 1}",
        "!!seq {a: 1}",
        "!!map [1]",
    ],
)
def test_a_value_without_the_form_of_its_core_tag_is_refused(text: str, pure: bool) -> None:
    assert refusal(f"v: {text}\n", pure=pure) == [(NOT_JSON_DATA, "/v")]


@both_parsers
def test_the_message_of_a_tag_names_it(pure: bool) -> None:
    reading = read_yaml(b'v: !!int "twelve"\n', pure=pure)
    assert isinstance(reading, Unreadable)
    assert reading.diagnostics[0].message == (
        "The value is not JSON data: 'twelve' does not have the form of the tag "
        "'tag:yaml.org,2002:int'."
    )


@both_parsers
@pytest.mark.parametrize(
    ("text", "pointer"),
    [
        ("&a [*a]\n", "/0"),
        ("&a {b: *a}\n", "/b"),
        ("x: &a\n  y:\n    - *a\n", "/x/y/0"),
        ("&a [1, {b: [*a]}]\n", "/1/b/0"),
    ],
)
def test_a_recursive_alias_is_refused_at_the_alias(text: str, pointer: str, pure: bool) -> None:
    assert refusal(text, pure=pure) == [(NOT_JSON_DATA, pointer)]


@both_parsers
def test_a_recursive_alias_as_a_key_is_refused_at_its_mapping(pure: bool) -> None:
    assert refusal("&a {*a : 1}\n", pure=pure) == [(NOT_JSON_DATA, ""), (NOT_JSON_DATA, "")]


@both_parsers
def test_every_mistake_is_reported_in_the_order_of_the_document(pure: bool) -> None:
    text = "a: .nan\nb:\n  c: 1\n  c: 2\n  d: !x y\n1: z\ne: [.inf]\n"
    assert refusal(text, pure=pure) == [
        (NOT_JSON_DATA, "/a"),
        (DUPLICATE_KEY, "/b"),
        (NOT_JSON_DATA, "/b/d"),
        (NOT_JSON_DATA, ""),
        (NOT_JSON_DATA, "/e/0"),
    ]


@both_parsers
def test_a_mistake_inside_a_refused_member_is_still_found(pure: bool) -> None:
    assert refusal("a: 1\na: [.nan]\n", pure=pure) == [(DUPLICATE_KEY, ""), (NOT_JSON_DATA, "")]


@both_parsers
def test_a_pointer_escapes_slash_and_tilde(pure: bool) -> None:
    assert refusal('"a/b":\n  "c~d": .nan\n', pure=pure) == [(NOT_JSON_DATA, "/a~1b/c~0d")]


@both_parsers
def test_a_mistake_in_an_anchored_value_is_reported_once(pure: bool) -> None:
    assert refusal("a: &x [.nan]\nb: *x\nc: *x\n", pure=pure) == [(NOT_JSON_DATA, "/a/0")]


@both_parsers
def test_the_source_is_named_in_every_diagnostic(pure: bool) -> None:
    reading = read_yaml(b"a: .nan\nb: 1\nb: 2\n", source="skills/x.yaml", pure=pure)
    assert isinstance(reading, Unreadable)
    assert [d.source for d in reading.diagnostics] == ["skills/x.yaml", "skills/x.yaml"]
    reading = read_yaml(b"", source="skills/y.yaml", pure=pure)
    assert isinstance(reading, Unreadable)
    assert reading.diagnostics[0].source == "skills/y.yaml"


# --- The cases of the specification's conformance suite about reading --------------------------


@both_parsers
@pytest.mark.parametrize(
    ("text", "code", "pointer"),
    [
        (
            "apiVersion: processgrid/v1alpha1\nkind: Environment\nmetadata:\n  name: cold-room\n"
            "spec: {}\n---\napiVersion: processgrid/v1alpha1\nkind: Environment\nmetadata:\n"
            "  name: warm-room\nspec: {}\n",
            NOT_ONE_DOCUMENT,
            "",
        ),
        (
            "apiVersion: processgrid/v1alpha1\nkind: Environment\nmetadata:\n  name: cold-room\n"
            "  name: warm-room\nspec: {}\n",
            DUPLICATE_KEY,
            "/metadata",
        ),
        (
            "apiVersion: processgrid/v1alpha1\nkind: Environment\nmetadata:\n  name: cold-room\n"
            "  labels:\n    calibrated: !lab/date 2026-03-01\nspec: {}\n",
            NOT_JSON_DATA,
            "/metadata/labels/calibrated",
        ),
        (
            "apiVersion: processgrid/v1alpha1\nkind: Skill\nmetadata:\n  name: measure-ph\n"
            "spec:\n  implementation:\n    kind: prompt\n    model:\n      connection: analyser\n"
            "      parameters:\n        temperature: .nan\n",
            NOT_JSON_DATA,
            "/spec/implementation/model/parameters/temperature",
        ),
    ],
    ids=["two-documents", "duplicate-key", "custom-tag", "not-a-number"],
)
def test_the_reading_cases_of_the_conformance_suite(
    text: str, code: str, pointer: str, pure: bool
) -> None:
    reading = read_yaml(text.encode(), source="environments/cold-room.yaml", pure=pure)
    assert isinstance(reading, Unreadable)
    assert [(d.code, d.severity, d.pointer, d.source) for d in reading.diagnostics] == [
        (code, "error", pointer, "environments/cold-room.yaml")
    ]


# --- read_document ------------------------------------------------------------------------------


def test_read_document_reads_yaml_by_default() -> None:
    assert read_document(b"a: yes\n") == Parsed({"a": "yes"})
    assert read_document(b"a: yes\n", "yaml") == Parsed({"a": "yes"})
    reading = read_document(b"[\n", source="x.yaml")
    assert isinstance(reading, Unreadable)
    assert [(d.code, d.source) for d in reading.diagnostics] == [(NOT_ONE_DOCUMENT, "x.yaml")]


def test_read_document_reads_json_when_asked() -> None:
    assert read_document(b'{"a": 1}', "json") == Parsed({"a": 1})
    reading = read_document(b"a: 1\n", "json", source="x.json")
    assert isinstance(reading, Unreadable)
    assert [(d.code, d.source) for d in reading.diagnostics] == [(NOT_ONE_DOCUMENT, "x.json")]


def test_an_unreadable_document_has_a_diagnostic() -> None:
    with pytest.raises(ValueError, match=r"^an unreadable document has at least one diagnostic$"):
        Unreadable(())


# --- The scanning of the pure parser ------------------------------------------------------------


def message(text: str | bytes, *, pure: bool) -> str:
    data = text.encode() if isinstance(text, str) else text
    reading = read_yaml(data, pure=pure)
    assert isinstance(reading, Unreadable), reading
    assert len(reading.diagnostics) == 1
    return reading.diagnostics[0].message


NOT_WELL_FORMED = "The file is not one YAML document: it is not well-formed YAML: "


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("a: b\n\tc\n", "found a tab character that violates indentation (line 2, column 1)"),
        (
            "a: b\n \t c\n\tc\n",
            "found a tab character that violates indentation (line 3, column 1)",
        ),
        (
            "a: |x\n",
            "expected chomping or indentation indicators, but found 'x' (line 1, column 5)",
        ),
        (
            "a: |+X\n",
            "expected chomping or indentation indicators, but found 'X' (line 1, column 6)",
        ),
        ("a: | x\n", "expected a comment or a line break, but found 'x' (line 1, column 6)"),
        ("a: | X\n", "expected a comment or a line break, but found 'X' (line 1, column 6)"),
        (
            "a: |#c\n x\n",
            "expected chomping or indentation indicators, but found '#' (line 1, column 5)",
        ),
        ("- " * MAX_DEPTH + "a\n", "exceeded maximum nesting depth (line 1, column 1999)"),
        (nested_flow(MAX_DEPTH + 1), "exceeded maximum nesting depth (line 1, column 1001)"),
        ("a: b\n  #c\n  d\n", "expected <block end>, but found '<scalar>' (line 3, column 3)"),
        ("{a [b]: c}", "expected ',' or '}', but got '[' (line 1, column 4)"),
        ("{a\n b [c]: d}", "expected ',' or '}', but got '[' (line 2, column 4)"),
    ],
)
def test_the_pure_parser_says_what_and_where_the_text_is_not_well_formed(
    text: str, problem: str
) -> None:
    assert message(text, pure=True) == NOT_WELL_FORMED + problem + "."


@pytest.mark.skipif(not C_LOADER_AVAILABLE, reason="libyaml is not available")
@pytest.mark.parametrize(
    ("text", "column"),
    [
        ("a: |#c\n x\n", 4),
        ("a: !!str >-#\n x\n", 10),
        ("a: |2#c\n  x\n", 4),
    ],
)
def test_libyaml_is_told_where_a_header_comment_lacks_white_space(text: str, column: int) -> None:
    expected = "expected chomping or indentation indicators, but found '#'"
    assert message(text, pure=False) == f"{NOT_WELL_FORMED}{expected} (line 1, column {column})."


@both_parsers
def test_a_second_byte_order_mark_does_not_hide_a_header_comment(pure: bool) -> None:
    bom = codecs.BOM_UTF8
    assert refusal(bom + bom + b"a: |#c\n x\n", pure=pure) == [(NOT_ONE_DOCUMENT, "")]
    assert value_of(bom + bom + b"a: |\n x\n", pure=pure) == {"a": "x\n"}


@both_parsers
def test_the_alias_that_makes_data_recursive_is_named(pure: bool) -> None:
    assert message("&a [*a]", pure=pure) == (
        "The value is not JSON data: the alias '*a' makes the data recursive."
    )


@both_parsers
@pytest.mark.parametrize(
    ("text", "value"),
    [
        # Characters that delimit nothing, around the ones that delimit.
        ("#aXb\na: 1\n", {"a": 1}),
        ("a: bX c\n", {"a": "bX c"}),
        ("a: b X\n", {"a": "b X"}),
        ("a X: b\n", {"a X": "b"}),
        ("a: b #X\n", {"a": "b"}),
        ("a: b\n  #X\n", {"a": "b"}),
        ("a:X\n", "a:X"),
        ("a:[b]\n", "a:[b]"),
        ("a:{b}\n", "a:{b}"),
        ("a: b:c\n", {"a": "b:c"}),
        ("[a:X]", ["a:X"]),
        ("[aXb, X]", ["aXb", "X"]),
        ("{X: a}", {"X": "a"}),
        ("[a X]", ["a X"]),
        ("[a\n X]", ["a X"]),
        ("---X\n", "---X"),
        ("X---\n", "X---"),
        ("a: |  #X\n x\n", {"a": "x\n"}),
        ("a: |\t#X\n x\n", {"a": "x\n"}),
        ("a: |+\n x\n\n", {"a": "x\n\n"}),
        ("a: |-\n x\n", {"a": "x"}),
        ("a: |2\n   x\n", {"a": " x\n"}),
        ("a: >1-\n  x\n", {"a": " x"}),
        ("a: >2", {"a": ""}),
        ("a: |9\n", {"a": ""}),
        # Continuation lines of a plain scalar.
        ("a: b\n c\n", {"a": "b c"}),
        ("a: b\n \tc\n", {"a": "b c"}),
        ("a: b\n  \t c\n", {"a": "b c"}),
        ("a: b\n\n\n  c\n", {"a": "b\n\nc"}),
        ("a: b\r\n c\r\n", {"a": "b c"}),
        ("a: b\n \n c\n", {"a": "b\nc"}),
        ("- b\n  c\n", ["b c"]),
        ("a:\n  b\n  c\n", {"a": "b c"}),
        ("a: b\nc: d\n", {"a": "b", "c": "d"}),
        ("a b\n...\n", "a b"),
        ("[a\n\n b]", ["a\nb"]),
        ("- a\t#c\n", ["a"]),
        ("a:\t1\n", {"a": 1}),
        ("? a\n: b\n", {"a": "b"}),
        ("a: [b,\tc]\n", {"a": ["b", "c"]}),
    ],
)
def test_both_parsers_read_alike_around_delimiters(text: str, value: JsonValue, pure: bool) -> None:
    assert value_of(text, pure=pure) == value


@both_parsers
@pytest.mark.parametrize(
    "text",
    [
        "a: b\n...X\n",
        "a: b\n---\n",
        "a: b\n\tc\n",
        "a: | X\n",
        "a: |X\n",
        "a: |++\n",
        "[a [b]: c]",
        "a: b\n  #c\n  d\n",
        "- a\nb",
    ],
)
def test_both_parsers_refuse_alike(text: str, pure: bool) -> None:
    assert refusal(text, pure=pure) == [(NOT_ONE_DOCUMENT, "")]


@both_parsers
@pytest.mark.parametrize(
    ("text", "diagnostics"),
    [
        (
            "a: 1\n!t b: 2\n",
            [
                (NOT_JSON_DATA, "", "the tag '!t' is not a tag of the YAML 1.2 core schema"),
                (NOT_JSON_DATA, "", "a key of the mapping is not a string"),
            ],
        ),
        (
            "x:\n  ? {a: {b: {c: 1, c: 2}}}\n  : y\n",
            [
                (DUPLICATE_KEY, "/x", None),
                (NOT_JSON_DATA, "/x", "a key of the mapping is not a string"),
            ],
        ),
        (
            "!!str [a]",
            [
                (
                    NOT_JSON_DATA,
                    "",
                    "a collection has the tag 'tag:yaml.org,2002:str' of another kind of node",
                )
            ],
        ),
    ],
)
def test_where_and_why_a_value_is_refused(
    text: str, diagnostics: list[tuple[str, str, str | None]], pure: bool
) -> None:
    reading = read_yaml(text.encode(), pure=pure)
    assert isinstance(reading, Unreadable)
    found = [(d.code, d.pointer, d.message) for d in reading.diagnostics]
    assert [(code, pointer) for code, pointer, _ in found] == [
        (code, pointer) for code, pointer, _ in diagnostics
    ]
    for (_, _, message), (_, _, reason) in zip(found, diagnostics, strict=True):
        if reason is not None:
            assert message == f"The value is not JSON data: {reason}."


@both_parsers
@pytest.mark.parametrize(
    ("data", "reason"),
    [
        (b"\xff", "the bytes are not text: invalid start byte"),
        (b"[*x]", "the alias '*x' names no anchor before it"),
    ],
)
def test_the_reason_a_text_is_not_one_document(data: bytes, reason: str, pure: bool) -> None:
    reading = read_yaml(data, source="x.yaml", pure=pure)
    assert isinstance(reading, Unreadable)
    assert [(d.message, d.source) for d in reading.diagnostics] == [
        (f"The file is not one YAML document: {reason}.", "x.yaml")
    ]


LONE_SURROGATE = "The file is not one YAML document: a string holds a lone surrogate."


@both_parsers
def test_a_lone_surrogate_is_refused_alike(pure: bool) -> None:
    # libyaml refuses the escape itself; the pure parser reads it and the reader refuses it.
    assert message('["\\ud800"]', pure=pure) == LONE_SURROGATE


def test_the_bytes_of_a_standard_json_writer_are_read_by_default() -> None:
    data = json.dumps({"label": "\U0001f600"}).encode()
    assert b"\\ud83d\\ude00" in data
    assert read_document(data) == Parsed({"label": "\U0001f600"})


@both_parsers
@pytest.mark.parametrize(
    ("text", "value"),
    [
        ('{"label": "\\ud83d\\ude00"}', {"label": "\U0001f600"}),
        ('{"\\uD83D\\uDE00": "x"}', {"\U0001f600": "x"}),
        ('"a\\udbff\\udfffb\\ud800\\udc00"', "a\U0010ffffb\U00010000"),
        (
            '["\\ud83d\\ude00\\ud83d\\ude01", "\\ud83d\\ude02"]',
            ["\U0001f600\U0001f601", "\U0001f602"],
        ),
    ],
    ids=["value", "key", "limits", "several"],
)
def test_a_pair_of_surrogate_escapes_is_one_character(
    text: str, value: JsonValue, pure: bool
) -> None:
    assert value_of(text, pure=pure) == value


@both_parsers
@pytest.mark.parametrize(
    "text",
    [
        '{"label": "\\ud83d"}',
        '{"label": "\\ude00"}',
        '{"label": "\\ude00\\ud83d"}',
        '{"label": "\\ud83d \\ude00"}',
        '{"label": "\\ud83d\\ud83d\\ude00"}',
        '{"\\ud83d": "x"}',
    ],
    ids=["high", "low", "reversed", "apart", "high-then-pair", "key"],
)
def test_a_surrogate_outside_a_pair_is_refused(text: str, pure: bool) -> None:
    assert message(text, pure=pure) == LONE_SURROGATE


def test_a_surrogate_pair_in_the_default_entry_point_and_a_lone_one() -> None:
    assert read_document(b'"\\ud83d\\ude00"') == Parsed("\U0001f600")
    reading = read_document(b'"\\ud83d"', source="x.yaml")
    assert isinstance(reading, Unreadable)
    assert [(d.code, d.pointer, d.message) for d in reading.diagnostics] == [
        (NOT_ONE_DOCUMENT, "", LONE_SURROGATE)
    ]


@both_parsers
def test_an_escape_beyond_the_last_code_point_is_refused_alike(pure: bool) -> None:
    assert message('a: "\\U00110000"\n', pure=pure) == (
        NOT_WELL_FORMED + "found invalid Unicode character escape code (line 1, column 7)."
    )


@both_parsers
def test_a_character_yaml_does_not_allow_is_named(pure: bool) -> None:
    assert message(b"a: \x01", pure=pure).startswith(
        NOT_WELL_FORMED + "unacceptable character #x0001: "
    )


@both_parsers
def test_an_error_without_a_line_names_its_source_and_gets_no_fix(pure: bool) -> None:
    reading = read_yaml(b"a: ${ \x01 }", source="x.yaml", pure=pure)
    assert isinstance(reading, Unreadable)
    assert [(d.code, d.source, d.fix) for d in reading.diagnostics] == [
        (NOT_ONE_DOCUMENT, "x.yaml", None)
    ]


# --- The fix of an unquoted expression ----------------------------------------------------------

RELEASED = Path(__file__).parent.parent / "released"


def released(case: str, path: str) -> bytes:
    """Return the bytes of a file given by a released case of the specification's suite."""
    return (RELEASED / case / path).read_bytes()


QUOTING_FIX = (
    "Quote the string that holds the expression on line {line}: write it between double quotes."
)


def quoting_fix(line: int) -> Fix:
    return Fix(QUOTING_FIX.format(line=line))


@both_parsers
@pytest.mark.parametrize(
    ("case", "line", "column"),
    [
        ("validation-reading-unquoted-conditional", 28, 44),
        ("validation-reading-unquoted-object-literal", 27, 29),
        ("validation-reading-unquoted-expression-in-flow-mapping", 27, 27),
    ],
)
def test_an_unquoted_expression_gets_a_fix_that_names_its_line(
    case: str, line: int, column: int, pure: bool
) -> None:
    source = "processes/prioritise-vial.yaml"
    reading = read_yaml(released(case, source), source=source, pure=pure)
    assert isinstance(reading, Unreadable)
    [diagnostic] = reading.diagnostics
    assert (diagnostic.code, diagnostic.pointer, diagnostic.source) == (
        NOT_ONE_DOCUMENT,
        "",
        source,
    )
    assert diagnostic.message.endswith(f" (line {line}, column {column}).")
    assert diagnostic.fix == quoting_fix(line)
    # A description, and no replacement: the document has no data a pointer could address.
    assert diagnostic.to_json()["fix"] == {"description": QUOTING_FIX.format(line=line)}


@both_parsers
def test_an_error_on_a_line_without_an_expression_gets_no_fix(pure: bool) -> None:
    source = "processes/prioritise-vial.yaml"
    data = released("validation-reading-colon-outside-expression", source)
    reading = read_yaml(data, source=source, pure=pure)
    assert isinstance(reading, Unreadable)
    [diagnostic] = reading.diagnostics
    assert (diagnostic.code, diagnostic.pointer, diagnostic.source) == (
        NOT_ONE_DOCUMENT,
        "",
        source,
    )
    assert diagnostic.message.endswith(" (line 6, column 33).")
    # The file holds an expression, on another line than the error.
    assert b"${" in data
    assert diagnostic.fix is None


@both_parsers
def test_an_unquoted_expression_cut_by_a_comment_is_read(pure: bool) -> None:
    source = "processes/label-vial.yaml"
    data = released("validation-reading-unquoted-comment-in-expression", source)
    value = value_of(data, pure=pure)
    assert isinstance(value, dict)
    spec = value["spec"]
    assert isinstance(spec, dict)
    assert spec["steps"] == {"done": {"kind": "end", "output": {"label": "${ 'vial"}}}


@pytest.mark.skipif(not C_LOADER_AVAILABLE, reason="libyaml is not available")
@pytest.mark.parametrize(
    "case",
    ["validation-reading-unquoted-conditional", "validation-reading-unquoted-object-literal"],
)
def test_both_parsers_give_the_same_diagnostic_of_an_unquoted_expression(case: str) -> None:
    source = "processes/prioritise-vial.yaml"
    data = released(case, source)
    assert read_yaml(data, source=source) == read_yaml(data, source=source, pure=True)


@both_parsers
@pytest.mark.parametrize(
    ("text", "line"),
    [
        ("a: ${ x ? 1 : 2 }\n", 1),
        ("a: 1\nb: [${ x }]\n", 2),
        ("a: 1\r\nb: 2\r\nc: ${ x ? 1 : 2 }\r\n", 3),
        ("a: 1\rb: 2\rc: ${ x ? 1 : 2 }\r", 3),
        ("a: 1\u2028\nb: ${ x ? 1 : 2 }\n", 2),
        ("a: '${ x }'\nb: c: d\n", None),
        ("a: [\n${ x }\n", 2),
        ("a: ${ x }\n- b\n", None),
        ("- ${ x }\nb", None),
        ("a: 1\n  b: ${ x }\nc: $ {x ? 1 : 2}\n", 2),
    ],
)
def test_the_fix_is_given_by_the_line_of_the_error(text: str, line: int | None, pure: bool) -> None:
    reading = read_yaml(text.encode(), pure=pure)
    assert isinstance(reading, Unreadable)
    [diagnostic] = reading.diagnostics
    assert diagnostic.fix == (None if line is None else quoting_fix(line))


@both_parsers
def test_a_refusal_after_parsing_gets_no_fix(pure: bool) -> None:
    reading = read_yaml(b"a: ${ x }\n---\nb: ${ y }\n", pure=pure)
    assert isinstance(reading, Unreadable)
    assert [d.fix for d in reading.diagnostics] == [None]
