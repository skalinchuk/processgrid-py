"""The types of the restricted CEL profile: from JSON Schema, back to it, and their common type."""

import json
from pathlib import Path

import pytest

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.cel.types import (
    BOOL,
    DOUBLE,
    DURATION,
    ERROR,
    INT,
    NULL,
    STRING,
    TIMESTAMP,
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
    common,
    describe,
    export,
    from_schema,
    is_list,
    is_string,
    nullable,
    same,
    to_schema,
)
from processgrid.core.schema.types import Type

EXPECTATIONS = Path(__file__).parent / "types-expectations.json"
"""Schemas, each with the type it maps to as diagnostics write it, and the schema of that type."""


def expectations() -> list[dict[str, JsonValue]]:
    loaded: JsonValue = json.loads(EXPECTATIONS.read_text(encoding="utf-8"))
    assert isinstance(loaded, list)
    entries: list[dict[str, JsonValue]] = []
    for entry in loaded:
        assert isinstance(entry, dict)
        entries.append(entry)
    return entries


@pytest.mark.parametrize("entry", expectations(), ids=lambda entry: json.dumps(entry["schema"]))
def test_a_schema_maps_to_its_type(entry: dict[str, JsonValue]) -> None:
    found = from_schema(Type(entry["schema"]))
    assert describe(found) == entry["type"]
    assert to_schema(found) == entry["back"]


def test_an_untyped_schema_keeps_its_position() -> None:
    position = Type({"type": "object", "properties": {"a": {}}}).child("properties", "a")
    found = from_schema(position)
    assert found == Untyped(position)
    assert to_schema(found) == {}


def test_a_cycle_has_no_type_where_it_closes() -> None:
    document: JsonValue = {
        "$defs": {"N": {"type": "object", "properties": {"next": {"$ref": "#/$defs/N"}}}},
        "$ref": "#/$defs/N",
    }
    found = from_schema(Type(document))
    assert isinstance(found, Object)
    inner = found.get("next")
    assert inner is not None
    assert isinstance(inner.type, Untyped)
    assert inner.type.position.pointer == "/$defs/N/properties/next"


A = Object((("k", Field(Enum(("a",)), required=True)), ("x", Field(INT, required=True))))
B = Object((("k", Field(Enum(("b",)), required=True)), ("y", Field(STRING, required=False))))
AB = Union("k", (("a", A), ("b", B)))


def test_the_parts_of_an_object_and_a_union() -> None:
    assert A.get("x") == Field(INT, required=True)
    assert A.get("z") is None
    assert B.names() == ["k", "y"]
    assert AB.live() == (("a", A), ("b", B))
    assert AB.tags() == ("a", "b")
    narrowed = AB.narrowed(frozenset({"b", "c"}))
    assert narrowed.live() == (("b", B),)
    assert narrowed.variants == AB.variants
    assert narrowed.narrowed(frozenset({"a"})).live() == ()


@pytest.mark.parametrize(
    ("found", "text"),
    [
        (BOOL, "bool"),
        (INT, "int"),
        (DOUBLE, "double"),
        (STRING, "string"),
        (NULL, "null"),
        (TIMESTAMP, "timestamp"),
        (DURATION, "duration"),
        (Enum(("a",)), "string"),
        (ListOf(INT), "list(int)"),
        (EmptyList(), "list()"),
        (MapOf(DOUBLE), "map(string, double)"),
        (A, "object"),
        (AB, "union(k)"),
        (Nullable(ListOf(STRING)), "list(string)?"),
        (ERROR, "error"),
    ],
)
def test_describing_a_type(found: PType, text: str) -> None:
    assert describe(found) == text


def test_kinds_of_types() -> None:
    assert is_string(STRING)
    assert is_string(Enum(("a",)))
    assert not is_string(INT)
    assert not is_string(Nullable(STRING))
    assert is_list(ListOf(INT))
    assert is_list(EmptyList())
    assert not is_list(MapOf(INT))
    assert nullable(INT) == Nullable(INT)
    assert nullable(Nullable(INT)) == Nullable(INT)
    assert nullable(NULL) == NULL


@pytest.mark.parametrize(
    ("found", "schema"),
    [
        (TIMESTAMP, {"type": "string", "format": "date-time"}),
        (DURATION, {"type": "string"}),
        (ERROR, {}),
        (Nullable(Enum(("a", "b"))), {"type": ["string", "null"], "enum": ["a", "b", None]}),
        (Nullable(ListOf(INT)), {"type": ["array", "null"], "items": {"type": "integer"}}),
        (
            Object((("a", Field(INT, required=False)),), open=False),
            {
                "type": "object",
                "properties": {"a": {"type": "integer"}},
                "additionalProperties": False,
            },
        ),
        (
            AB.narrowed(frozenset({"a"})),
            {
                "type": "object",
                "properties": {"k": {"type": "string", "const": "a"}, "x": {"type": "integer"}},
                "required": ["k", "x"],
                "additionalProperties": False,
            },
        ),
        (
            Nullable(AB.narrowed(frozenset({"a"}))),
            {
                "type": ["object", "null"],
                "properties": {"k": {"type": "string", "const": "a"}, "x": {"type": "integer"}},
                "required": ["k", "x"],
                "additionalProperties": False,
            },
        ),
        (
            Nullable(AB),
            {
                "oneOf": [
                    {
                        "type": "object",
                        "properties": {
                            "k": {"type": "string", "const": "a"},
                            "x": {"type": "integer"},
                        },
                        "required": ["k", "x"],
                        "additionalProperties": False,
                    },
                    {
                        "type": "object",
                        "properties": {
                            "k": {"type": "string", "const": "b"},
                            "y": {"type": "string"},
                        },
                        "required": ["k"],
                        "additionalProperties": False,
                    },
                    {"type": "null"},
                ]
            },
        ),
    ],
)
def test_the_schema_of_a_type(found: PType, schema: JsonValue) -> None:
    assert to_schema(found) == schema


PAIR: JsonObject = {"type": "array", "prefixItems": [{"$ref": "#/$defs/Item"}], "items": False}
"""A list without a type of the profile, which refers to a definition of its document."""
PAIRS = Untyped(Type({**PAIR, "$defs": {"Item": {"type": "integer"}}}))
HELD: JsonObject = {**PAIR, "prefixItems": [{"$ref": "#/$defs/t0.Item"}]}


def _variant(tag: str) -> Object:
    pair = Field(PAIRS, required=True)
    return Object((("k", Field(Enum((tag,)), required=True)), ("pair", pair)))


def _held(tag: str) -> JsonObject:
    return {
        "type": "object",
        "properties": {"k": {"type": "string", "const": tag}, "pair": HELD},
        "required": ["k", "pair"],
        "additionalProperties": False,
    }


@pytest.mark.parametrize(
    ("found", "schema"),
    [
        (MapOf(PAIRS), {"type": "object", "additionalProperties": HELD}),
        (Nullable(ListOf(PAIRS)), {"type": ["array", "null"], "items": HELD}),
        (
            Union("k", (("a", _variant("a")), ("b", _variant("b")))),
            {"oneOf": [_held("a"), _held("b")]},
        ),
    ],
)
def test_a_schema_holds_the_definitions_of_its_parts(found: PType, schema: JsonObject) -> None:
    """A part without a type of the profile keeps its references, wherever it lies."""
    assert to_schema(found) == {**schema, "$defs": {"t0.Item": {"type": "integer"}}}


def test_a_part_that_refers_to_nothing_brings_no_definitions() -> None:
    plain: JsonObject = {"type": "array", "prefixItems": [{"type": "string"}], "items": False}
    document: JsonObject = {
        "type": "object",
        "properties": {"plain": plain},
        "$defs": {"Item": {"type": "integer"}},
    }
    part = Untyped(Type(document).child("properties", "plain"))
    assert to_schema(ListOf(part)) == {"type": "array", "items": plain}


def test_exporting_a_schema_carries_its_definitions_where_it_refers_to_them() -> None:
    document: JsonValue = {
        "type": "object",
        "properties": {
            "item": {"$ref": "#/$defs/Item"},
            "items": {"type": "array", "items": {"$ref": "#/$defs/Item"}},
            "plain": {"type": "string"},
            "listed": {"type": "array", "items": [{"$ref": "#/$defs/Item"}]},
        },
        "$defs": {"Item": {"type": "string", "maxLength": 3}},
    }
    root = Type(document)
    assert export(root.child("properties", "item")) == {"type": "string", "maxLength": 3}
    assert export(root.child("properties", "items")) == {
        "type": "array",
        "items": {"$ref": "#/$defs/Item"},
        "$defs": {"Item": {"type": "string", "maxLength": 3}},
    }
    assert export(root.child("properties", "listed")) == {
        "type": "array",
        "items": [{"$ref": "#/$defs/Item"}],
        "$defs": {"Item": {"type": "string", "maxLength": 3}},
    }
    assert export(root.child("properties", "plain")) == {"type": "string"}
    assert export(root) == document
    assert export(Type({"$ref": "#/nowhere"})) == {"$ref": "#/nowhere"}
    no_definitions = Type({"type": "object", "properties": {"a": {"$ref": "#"}}})
    assert export(no_definitions.child("properties", "a")) == no_definitions.schema


@pytest.mark.parametrize(
    ("first", "second", "joined"),
    [
        (INT, INT, INT),
        (INT, DOUBLE, None),
        (ERROR, INT, ERROR),
        (INT, ERROR, ERROR),
        (NULL, INT, Nullable(INT)),
        (INT, NULL, Nullable(INT)),
        (NULL, NULL, NULL),
        (Nullable(INT), INT, Nullable(INT)),
        (STRING, Nullable(STRING), Nullable(STRING)),
        (Nullable(INT), Nullable(STRING), None),
        (Enum(("a",)), Enum(("b", "a")), Enum(("a", "b"))),
        (Enum(("a",)), STRING, STRING),
        (STRING, Enum(("a",)), STRING),
        (EmptyList(), ListOf(INT), ListOf(INT)),
        (ListOf(INT), EmptyList(), ListOf(INT)),
        (EmptyList(), EmptyList(), EmptyList()),
        (ListOf(Enum(("a",))), ListOf(STRING), ListOf(STRING)),
        (ListOf(INT), ListOf(STRING), None),
        (MapOf(INT), MapOf(INT), MapOf(INT)),
        (MapOf(INT), MapOf(DOUBLE), None),
        (A, B, None),
        (AB, AB, AB),
        (
            AB.narrowed(frozenset({"a"})),
            AB.narrowed(frozenset({"b"})),
            AB.narrowed(frozenset({"a", "b"})),
        ),
        (AB, AB.narrowed(frozenset({"b"})), AB),
        (AB.narrowed(frozenset({"b"})), AB, AB),
        (AB, Union("j", AB.variants), None),
    ],
)
def test_the_common_type(first: PType, second: PType, joined: PType | None) -> None:
    assert common(first, second) == joined


def test_sameness_ignores_the_order_of_fields() -> None:
    first = Object((("a", Field(INT, required=True)), ("b", Field(STRING, required=False))))
    second = Object((("b", Field(STRING, required=False)), ("a", Field(INT, required=True))))
    assert same(first, second)
    assert same(ListOf(first), ListOf(second))
    assert same(MapOf(first), MapOf(second))
    assert same(Nullable(first), Nullable(second))
    assert not same(first, Object(first.fields, open=True))
    assert not same(first, Object((("a", Field(INT, required=True)),)))
    assert not same(first, Object((("a", Field(INT, required=False)), ("b", first.fields[1][1]))))
    assert not same(first, Object((("a", Field(DOUBLE, required=True)), ("b", first.fields[1][1]))))
    assert not same(ListOf(INT), MapOf(INT))
    assert same(AB, Union("k", (("a", A), ("b", B))))
    assert not same(AB, Union("k", (("a", A),)))
    assert not same(AB, Union("k", (("a", A), ("b", A))))
    assert not same(AB, Union("k", (("a", A), ("c", B))))
    assert not same(AB, AB.narrowed(frozenset({"a"})))


def test_sameness_ignores_the_order_of_enumerations_and_variants() -> None:
    xy, yx = Enum(("x", "y")), Enum(("y", "x"))
    ba = Union("k", (("b", B), ("a", A)))
    pairs: list[tuple[PType, PType]] = [(xy, yx), (AB, ba)]
    for first, second in pairs:
        assert same(first, second)
        assert same(second, first)
        assert same(ListOf(first), ListOf(second))
        assert same(MapOf(first), MapOf(second))
        assert same(Nullable(first), Nullable(second))
        assert same(
            Object((("f", Field(first, required=True)),)),
            Object((("f", Field(second, required=True)),)),
        )
        assert common(first, second) == first
        assert common(MapOf(first), MapOf(second)) == MapOf(first)
    assert same(Enum(("x", "y", "x")), xy)
    assert not same(xy, Enum(("x",)))
    assert not same(Enum(("x",)), xy)
    assert not same(xy, Enum(("x", "z")))
    assert not same(ba, Union("j", ba.variants))
    assert not same(ba, Union("k", (("b", A), ("a", B))))
    assert not same(ba, Union("k", (("b", B),)))
    assert not same(Union("k", (("b", B),)), ba)
    assert same(ba.narrowed(frozenset({"a"})), AB.narrowed(frozenset({"a"})))
    assert not same(ba.narrowed(frozenset({"a"})), AB.narrowed(frozenset({"b"})))


def test_types_of_different_kinds_are_not_the_same_and_have_no_common_type() -> None:
    item = Object((("a", Field(INT, required=True)),))
    tagged = Union("k", (("x", Object((("k", Field(Enum(("x",)), required=True)),))),))
    pairs: list[tuple[PType, PType]] = [(item, STRING), (tagged, STRING), (ListOf(INT), STRING)]
    for first, second in pairs:
        assert not same(first, second)
        assert not same(second, first)
        assert common(first, second) is None
        assert common(second, first) is None


def test_the_tag_of_a_union_is_the_first_field_of_its_first_variant_that_tells_them_apart() -> None:
    schema: JsonValue = {
        "oneOf": [
            {
                "type": "object",
                "properties": {"a": {"const": "x"}, "b": {"const": "p"}},
                "required": ["a", "b"],
            },
            {
                "type": "object",
                "properties": {"b": {"const": "q"}, "a": {"const": "y"}},
                "required": ["a", "b"],
            },
        ]
    }
    found = from_schema(Type(schema))
    assert isinstance(found, Union)
    assert found.tag == "a"
    assert found.tags() == ("x", "y")


@pytest.mark.parametrize(
    ("schema", "found"),
    [
        ({"type": ["string", "null"], "enum": ["a", "b"]}, Enum(("a", "b"))),
        ({"type": ["string", "null"], "enum": ["a", None]}, nullable(Enum(("a",)))),
        ({"type": ["string", "null"], "const": "a"}, Enum(("a",))),
        ({"type": ["string", "null"], "enum": [None]}, NULL),
        ({"type": ["array", "null"], "items": {"type": "integer"}, "enum": [[1]]}, ListOf(INT)),
        (
            {"type": ["array", "null"], "items": {"type": "integer"}, "enum": [[1], None]},
            nullable(ListOf(INT)),
        ),
        (
            {"type": "object", "properties": {"a": {"type": "integer"}}},
            Object((("a", Field(INT, required=False)),), open=True),
        ),
    ],
    ids=str,
)
def test_a_list_of_types_with_listed_values(schema: JsonValue, found: PType) -> None:
    assert from_schema(Type(schema)) == found


def test_exporting_a_whole_document_keeps_it() -> None:
    document: JsonValue = {
        "type": "object",
        "properties": {"a": {"$ref": "#/$defs/A"}},
        "$defs": {"A": {"type": "integer"}},
    }
    assert export(Type(document)) == document


@pytest.mark.parametrize(
    "schema",
    [
        {"type": "array", "prefixItems": [{"type": "string"}], "items": {"type": "integer"}},
        {"type": "array", "prefixItems": [{"type": "integer"}], "items": {"type": "integer"}},
        {"type": "array", "prefixItems": [{"type": "integer"}], "items": False},
        {"type": "array", "prefixItems": [], "items": {"type": "integer"}},
    ],
)
def test_a_tuple_has_no_type(schema: JsonObject) -> None:
    position = Type(schema)
    assert from_schema(position) == Untyped(position)
    nullable_tuple = Type({**schema, "type": ["array", "null"]})
    assert from_schema(nullable_tuple) == Untyped(nullable_tuple)


@pytest.mark.parametrize(
    "schema",
    [
        {"type": ["array", "null"]},
        {"type": ["null", "array"], "enum": [[1], None]},
        {"type": ["array", "null"], "enum": [[1]]},
    ],
)
def test_a_schema_without_a_type_has_none_with_null_beside_it(schema: JsonValue) -> None:
    position = Type(schema)
    assert from_schema(position) == Untyped(position)
