"""A YAML document is read as the specification's "Reading a manifest" requires.

Every test that takes ``pure`` runs with the parser of libyaml and with the pure parser.
"""

import codecs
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
def test_the_line_breaks_of_yaml_1_1_fold_a_plain_scalar_on_both_parsers(pure: bool) -> None:
    # Both parsers follow YAML 1.1 here, where YAML 1.2 would keep the characters as content.
    assert value_of("k: a\u2028  b\n", pure=pure) == {"k": "a\u2028b"}
    assert value_of("k: a\u2029\n  b\n", pure=pure) == {"k": "a\u2029\nb"}
    assert value_of("k: a\x85  b\n", pure=pure) == {"k": "a b"}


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


def test_read_document_reads_json_when_asked() -> None:
    assert read_document(b'{"a": 1}', "json") == Parsed({"a": 1})
    reading = read_document(b"a: 1\n", "json", source="x.json")
    assert isinstance(reading, Unreadable)
    assert [(d.code, d.source) for d in reading.diagnostics] == [(NOT_ONE_DOCUMENT, "x.json")]


def test_an_unreadable_document_has_a_diagnostic() -> None:
    with pytest.raises(ValueError, match="at least one diagnostic"):
        Unreadable(())
