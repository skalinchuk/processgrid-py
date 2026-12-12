"""The values that schema validation, assignability and the expression checker share."""

import pytest

from processgrid.core._json import JsonValue
from processgrid.core.diagnostics.diagnostic import ABSENT
from processgrid.core.schema.regex_syntax import (
    MAX_CODE_POINT,
    CharSet,
    End,
    NotPortableError,
    Repeat,
    Seq,
    Start,
    complement,
    normalise,
)
from processgrid.core.schema.types import NoSchemaError, Type
from processgrid.core.schema.verdict import Assignable, NotAssignable, OverLimit

DOCUMENT: JsonValue = {
    "type": "object",
    "properties": {
        "a": {"$ref": "#/$defs/A"},
        "b": {"$ref": "#/$defs/B"},
        "c~/d": {"type": "string"},
    },
    "prefixItems": [{"type": "integer"}, {"type": "number"}],
    "$defs": {
        "A": {"$ref": "#/$defs/Leaf"},
        "Leaf": {"type": "string", "maxLength": 3},
        "B": {"$ref": "#/$defs/C"},
        "C": {"$ref": "#/$defs/B"},
        "Loose": {"$ref": "other.json"},
        "Odd": {"$ref": 7},
        "Missing": {"$ref": "#/$defs/Nowhere"},
    },
}


def test_the_root_is_the_whole_document() -> None:
    assert Type(DOCUMENT).schema is DOCUMENT
    assert Type(DOCUMENT).pointer == ""


def test_a_child_is_named_by_escaped_tokens() -> None:
    leaf = Type(DOCUMENT).child("properties", "c~/d")
    assert leaf.pointer == "/properties/c~0~1d"
    assert leaf.schema == {"type": "string"}


def test_a_child_of_an_array_is_named_by_its_index() -> None:
    second = Type(DOCUMENT).child("prefixItems", 1)
    assert second.pointer == "/prefixItems/1"
    assert second.schema == {"type": "number"}
    assert Type(DOCUMENT).child("prefixItems").child(0).schema == {"type": "integer"}


@pytest.mark.parametrize(
    "pointer",
    [
        "/nothing",
        "/prefixItems/2",
        "/prefixItems/01",
        "/prefixItems/-1",
        "/prefixItems/x",
        "/type/0",
        "bad",
    ],
)
def test_a_pointer_that_names_nothing_is_refused(pointer: str) -> None:
    with pytest.raises((NoSchemaError, ValueError)):
        Type(DOCUMENT, pointer)


def test_a_missing_value_is_a_lookup_error() -> None:
    with pytest.raises(NoSchemaError, match="no value at '/nothing'"):
        Type(DOCUMENT, "/nothing")
    assert issubclass(NoSchemaError, LookupError)


def test_a_chain_of_references_is_followed_to_its_end() -> None:
    end = Type(DOCUMENT).child("properties", "a").follow()
    assert end == Type(DOCUMENT, "/$defs/Leaf")
    assert end.schema == {"type": "string", "maxLength": 3}


def test_a_position_without_a_reference_follows_to_itself() -> None:
    root = Type(DOCUMENT)
    assert root.follow() == root
    listing: JsonValue = [{"$ref": "#/0"}]
    assert Type(listing).follow().pointer == ""


def test_a_cycle_of_references_is_refused() -> None:
    with pytest.raises(NoSchemaError, match="a cycle of references through '/\\$defs/B'"):
        Type(DOCUMENT).child("properties", "b").follow()


def test_a_self_reference_is_a_cycle() -> None:
    document: JsonValue = {"$ref": "#"}
    with pytest.raises(NoSchemaError, match="cycle"):
        Type(document).follow()


@pytest.mark.parametrize(("name", "message"), [("Loose", "other.json"), ("Odd", "7")])
def test_a_reference_outside_the_document_is_refused(name: str, message: str) -> None:
    with pytest.raises(NoSchemaError, match=f"not a reference within the document: .*{message}"):
        Type(DOCUMENT).child("$defs", name).follow()


def test_a_reference_to_nothing_is_refused() -> None:
    with pytest.raises(NoSchemaError, match="no value at '/\\$defs/Nowhere'"):
        Type(DOCUMENT).child("$defs", "Missing").follow()


def test_positions_are_equal_by_document_identity_and_pointer() -> None:
    same: JsonValue = {"type": "string"}
    twin: JsonValue = {"type": "string"}
    assert Type(same) == Type(same)
    assert Type(same) != Type(twin)
    assert Type(DOCUMENT, "/type") != Type(DOCUMENT, "/properties")
    assert Type(same) != "not a type"
    assert len({Type(same), Type(same), Type(twin)}) == 2
    assert hash(Type(DOCUMENT, "/type")) == hash(Type(DOCUMENT, "/type"))
    assert hash(Type(DOCUMENT, "/type")) != hash(Type(DOCUMENT, "/properties"))
    assert hash(Type(same)) != hash(Type(twin))


def test_verdicts_carry_their_reasons() -> None:
    assert Assignable() == Assignable()
    no = NotAssignable("/a", "/b", "the source admits 0")
    assert (no.source_pointer, no.target_pointer, no.reason, no.counterexample) == (
        "/a",
        "/b",
        "the source admits 0",
        ABSENT,
    )
    assert NotAssignable("", "", "x", None).counterexample is None
    assert OverLimit("too many states").reason == "too many states"


def test_normalise_sorts_and_merges_overlapping_and_adjacent_intervals() -> None:
    assert normalise([]) == ()
    assert normalise([(5, 7), (1, 2)]) == ((1, 2), (5, 7))
    assert normalise([(1, 2), (3, 4)]) == ((1, 4),)
    assert normalise([(1, 2), (4, 5)]) == ((1, 2), (4, 5))
    assert normalise([(1, 9), (2, 3)]) == ((1, 9),)
    assert normalise([(1, 5), (5, 6)]) == ((1, 6),)


def test_complement_is_the_rest_of_the_code_points() -> None:
    assert complement(()) == ((0, MAX_CODE_POINT),)
    assert complement(((0, MAX_CODE_POINT),)) == ()
    assert complement(((0, 9),)) == ((10, MAX_CODE_POINT),)
    assert complement(((48, 57), (65, 90))) == ((0, 47), (58, 64), (91, MAX_CODE_POINT))
    assert complement(((5, MAX_CODE_POINT - 1),)) == ((0, 4), (MAX_CODE_POINT, MAX_CODE_POINT))
    assert MAX_CODE_POINT == 0x10FFFF


def test_the_tree_is_plain_data() -> None:
    tree = Seq((Start(), Repeat(CharSet(((48, 57),)), 1, None), End()))
    assert tree == Seq((Start(), Repeat(CharSet(((48, 57),)), 1, None), End()))
    assert tree.items[1] != Repeat(CharSet(((48, 57),)), 1, 2)


def test_a_pattern_outside_the_subset_says_where() -> None:
    error = NotPortableError("a lookahead is not portable", 3)
    assert (error.reason, error.position) == ("a lookahead is not portable", 3)
    assert str(error) == "a lookahead is not portable (at offset 3)"
    assert isinstance(error, ValueError)
