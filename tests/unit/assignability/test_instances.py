"""Validity of scalars against profile schemas, and the positions the comparison walks."""

from decimal import Decimal

import pytest

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.schema.assignability.instances import literal_values, valid
from processgrid.core.schema.assignability.positions import Node, UndecidedError, follow


def node(schema: JsonObject, *, document: JsonValue = None) -> Node:
    root = schema if document is None else document
    return Node(root, "", schema, in_source=False)


def is_valid(value: JsonValue, schema: JsonObject) -> bool:
    return valid(value, node(schema))


@pytest.mark.parametrize(
    ("schema", "values"),
    [
        ({}, None),
        ({"enum": ["a", "b"]}, ["a", "b"]),
        ({"const": "a"}, ["a"]),
        ({"const": 1, "enum": [Decimal("1.0"), 2]}, [1]),
        ({"const": "c", "enum": ["a", "b"]}, []),
        ({"enum": "a"}, None),
    ],
)
def test_the_values_a_schema_lists(schema: JsonObject, values: list[JsonValue] | None) -> None:
    assert literal_values(schema) == values


@pytest.mark.parametrize(
    ("value", "schema"),
    [
        (None, {}),
        (None, {"type": "null"}),
        (True, {"type": "boolean"}),
        (1, {"type": "integer"}),
        (Decimal("1.0"), {"type": "integer"}),
        (1, {"type": "number"}),
        (Decimal("0.5"), {"type": ["number", "null"]}),
        (None, {"type": ["number", "null"]}),
        ("ab", {"type": "string", "minLength": 2, "maxLength": 2}),
        ("é", {"type": "string", "maxLength": 1}),
        ("2024-02-29", {"type": "string", "format": "date"}),
        (Decimal("0.3"), {"type": "number", "multipleOf": Decimal("0.1")}),
        (1, {"type": "number", "minimum": 1, "maximum": 1}),
        (2, {"type": "number", "exclusiveMinimum": 1, "exclusiveMaximum": 3}),
        ("a", {"enum": ["a", 1]}),
        (Decimal("1.0"), {"const": 1}),
        (1, {"anyOf": [{"type": "string"}, {"type": "integer"}]}),
        (1, {"oneOf": [{"type": "string"}, {"type": "integer"}]}),
        (1, {"oneOf": [{"type": "string"}, {"type": "integer"}, {"type": "null"}]}),
        (1, {"anyOf": [{"type": "number"}, {"type": "integer"}]}),
    ],
)
def test_a_valid_value(value: JsonValue, schema: JsonObject) -> None:
    assert is_valid(value, schema)


@pytest.mark.parametrize(
    ("value", "schema"),
    [
        (1, {"type": "null"}),
        (1, {"type": "boolean"}),
        (True, {"type": "integer"}),
        (Decimal("1.5"), {"type": "integer"}),
        ("1", {"type": "number"}),
        ("a", {"type": ["number", "null"]}),
        ("a", {"type": "string", "minLength": 2}),
        ("abc", {"type": "string", "maxLength": 2}),
        ("2023-02-29", {"type": "string", "format": "date"}),
        (Decimal("0.35"), {"type": "number", "multipleOf": Decimal("0.1")}),
        (0, {"type": "number", "minimum": 1}),
        (1, {"type": "number", "exclusiveMinimum": 1}),
        (2, {"type": "number", "maximum": 1}),
        (1, {"type": "number", "exclusiveMaximum": 1}),
        ("b", {"enum": ["a", 1]}),
        (True, {"const": 1}),
        (True, {"anyOf": [{"type": "string"}, {"type": "integer"}]}),
        (1, {"oneOf": [{"type": "number"}, {"type": "integer"}]}),
        (Decimal("1.5"), {"oneOf": [{"type": "string"}, {"type": "integer"}]}),
        ("x", {"type": "string", "enum": ["a"]}),
    ],
)
def test_an_invalid_value(value: JsonValue, schema: JsonObject) -> None:
    assert not is_valid(value, schema)


def test_a_reference_is_followed() -> None:
    document: JsonObject = {"$ref": "#/$defs/A", "$defs": {"A": {"type": "string"}}}
    assert valid("a", node(document))
    assert not valid(1, node(document))


def test_a_reference_that_names_nothing_stops_the_comparison() -> None:
    with pytest.raises(UndecidedError, match="does not name a schema") as stopped:
        valid("a", node({"$ref": "#/$defs/A"}))
    assert stopped.value.pointer == ""
    assert not stopped.value.in_source


def test_a_pattern_is_matched_by_the_portable_subset() -> None:
    schema: JsonObject = {"type": "string", "pattern": "^a$"}
    assert is_valid("a", schema)
    assert not is_valid("ab", schema)
    assert is_valid("xay", {"type": "string", "pattern": "a"})
    assert not is_valid("a\n", schema)
    assert is_valid("a", {"type": "string", "pattern": "^\\w$"})
    assert not is_valid("\u00e9", {"type": "string", "pattern": "^\\w$"})
    assert is_valid("a", {"type": "string", "minLength": 1})
    assert not is_valid(1, schema)
    assert not is_valid("ab", {**schema, "maxLength": 1})
    assert not is_valid("a", {**schema, "format": "date"})


def test_a_pattern_outside_the_subset_stops_the_comparison() -> None:
    with pytest.raises(UndecidedError, match="not portable") as stopped:
        valid("a", node({"type": "string", "pattern": "(?=a)"}))
    assert stopped.value.reason.startswith("the pattern is not portable: ")
    with pytest.raises(UndecidedError, match=r"^the pattern is not a string$"):
        valid("a", node({"type": "string", "pattern": ["a"]}))


def test_an_unknown_format_stops_the_comparison() -> None:
    with pytest.raises(UndecidedError, match="'colour' is not a recognised format"):
        valid("red", node({"type": "string", "format": "colour"}))


@pytest.mark.parametrize("value", [[], {}, [1]])
def test_a_value_that_is_not_a_scalar_stops_the_comparison(value: JsonValue) -> None:
    with pytest.raises(UndecidedError, match="not a scalar"):
        valid(value, node({}))


def test_the_positions_of_children() -> None:
    document: JsonObject = {
        "type": "object",
        "properties": {"a/b": {"type": "string"}},
        "prefixItems": [{"type": "integer"}],
        "items": False,
    }
    root = Node(document, "", document, in_source=True)
    assert root.child("properties", "a/b").pointer == "/properties/a~1b"
    assert root.child("properties", "a/b").schema == {"type": "string"}
    assert root.child("prefixItems", 0).schema == {"type": "integer"}
    missing_children: list[tuple[str | int, ...]] = [
        ("properties", "x"),
        ("prefixItems", 1),
        ("prefixItems", "0"),
        ("items",),
    ]
    for missing in missing_children:
        with pytest.raises(UndecidedError, match="names no schema") as stopped:
            root.child(*missing)
        assert stopped.value.in_source
    with pytest.raises(UndecidedError):
        root.child("type", 0)


def test_a_narrowed_position() -> None:
    document: JsonObject = {"properties": {"k": {"enum": ["a", "b"]}, "v": {}}}
    root = Node(document, "/x", document, in_source=True)
    narrowed = root.narrow("k", "a")
    assert narrowed.property("k").schema == {"const": "a"}
    assert narrowed.property("k").pointer == "/x/properties/k"
    assert narrowed.property("v").schema == {}
    assert root.property("k").schema == {"enum": ["a", "b"]}
    assert narrowed.key != root.key
    assert narrowed.key == root.narrow("k", "a").key
    assert root.narrow("k", True).key != root.narrow("k", 1).key
    assert root.narrow("k", 1).key == root.narrow("k", Decimal("1.0")).key
    assert root.anything().schema == {}
    assert root.anything().pointer == "/x"
    for derived in [root.anything(), narrowed, narrowed.property("k")]:
        assert derived.document is document
        assert derived.in_source is True
    target_side = Node(document, "", document, in_source=False).narrow("k", "a").property("k")
    assert target_side.in_source is False


def test_a_made_position_has_a_key_of_its_own() -> None:
    document: JsonObject = {"type": "array", "properties": {"k": {"enum": ["a", "b"]}}}
    root = Node(document, "", document, in_source=True)
    assert root.anything().key != root.key
    assert root.anything().key == root.anything().key
    assert root.anything().key == root.narrow("k", "a").anything().key
    member = root.child("properties", "k")
    fixed = root.narrow("k", "a").property("k")
    assert fixed.pointer == member.pointer
    assert fixed.key != member.key
    assert fixed.key != root.narrow("k", "b").property("k").key
    assert fixed.key == root.narrow("k", "a").property("k").key
    assert fixed.key != root.anything().key


def test_the_key_names_the_document_object() -> None:
    first: JsonObject = {"type": "string"}
    second: JsonObject = {"type": "string"}
    assert (
        Node(first, "", first, in_source=True).key != Node(second, "", second, in_source=True).key
    )


def test_a_chain_of_references_is_followed_to_its_end() -> None:
    document: JsonObject = {
        "$ref": "#/$defs/A",
        "$defs": {
            "A": {"$ref": "#/$defs/B"},
            "B": {"type": "string"},
            "C": {"$ref": "#/$defs/B/type"},
        },
    }
    reached, followed = follow(Node(document, "", document, in_source=True))
    assert followed
    assert reached.pointer == "/$defs/B"
    assert reached.schema == {"type": "string"}
    same, not_followed = follow(reached)
    assert same is reached
    assert not not_followed
    looped = Node(document, "/$defs/C", {"$ref": "#/$defs/B/type"}, in_source=False)
    with pytest.raises(UndecidedError, match="names no schema"):
        follow(looped)
