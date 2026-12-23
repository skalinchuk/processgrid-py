"""The steps of the assignability algorithm, its conservative cases and its limits."""

import sys
import time
from decimal import Decimal

import pytest

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.diagnostics.diagnostic import ABSENT, Absent
from processgrid.core.schema.assignability import assignable
from processgrid.core.schema.assignability.check import MAX_DEPTH, type_set
from processgrid.core.schema.assignability.instances import valid
from processgrid.core.schema.assignability.positions import Node
from processgrid.core.schema.assignability.values import json_equal
from processgrid.core.schema.regex import MAX_PROGRAM
from processgrid.core.schema.types import Type
from processgrid.core.schema.verdict import Assignable, NotAssignable, OverLimit, Verdict

STRING: JsonObject = {"type": "string"}
INTEGER: JsonObject = {"type": "integer"}
NUMBER: JsonObject = {"type": "number"}
NULL: JsonObject = {"type": "null"}


def answer(source: JsonValue, target: JsonValue) -> Verdict:
    return assignable(Type(source), Type(target))


def yes(source: JsonValue, target: JsonValue) -> None:
    assert answer(source, target) == Assignable()


def no(source: JsonValue, target: JsonValue) -> NotAssignable:
    verdict = answer(source, target)
    assert isinstance(verdict, NotAssignable), verdict
    return verdict


def decided_no(source: JsonValue, target: JsonValue) -> NotAssignable:
    verdict = no(source, target)
    assert not verdict.reason.startswith("not decided"), verdict
    return verdict


def undecided(source: JsonValue, target: JsonValue) -> NotAssignable:
    verdict = no(source, target)
    assert verdict.reason.startswith("not decided: "), verdict
    return verdict


def record(properties: JsonObject, *required: str, closed: bool = True) -> JsonObject:
    return {
        "type": "object",
        "properties": properties,
        "required": list(required),
        "additionalProperties": not closed,
    }


def a_map(values: JsonObject, keys: JsonObject | None = None) -> JsonObject:
    schema: JsonObject = {"type": "object", "additionalProperties": values}
    if keys is not None:
        schema["propertyNames"] = keys
    return schema


# Step 1: references.


def test_references_are_followed_on_both_sides() -> None:
    source: JsonObject = {"$ref": "#/$defs/A", "$defs": {"A": {"$ref": "#/$defs/B"}, "B": INTEGER}}
    target: JsonObject = {"$ref": "#/$defs/N", "$defs": {"N": NUMBER}}
    yes(source, target)
    verdict = decided_no(target, source)
    assert (verdict.source_pointer, verdict.target_pointer) == ("/$defs/N", "/$defs/B")


def test_a_reference_of_the_target_that_names_nothing_is_not_decided() -> None:
    verdict = undecided(STRING, {"$ref": "#/$defs/missing"})
    assert (verdict.source_pointer, verdict.target_pointer) == ("", "")
    assert "does not name a schema" in verdict.reason
    assert verdict.counterexample is ABSENT


def test_a_reference_of_the_source_that_names_nothing_is_not_decided() -> None:
    source: JsonObject = {"properties": {"a": {"$ref": "#/$defs/missing"}}, **record({})}
    source["properties"] = {"a": {"$ref": "#/$defs/missing"}}
    target = record({"a": STRING}, closed=False)
    verdict = undecided(source, target)
    assert (verdict.source_pointer, verdict.target_pointer) == ("/properties/a", "")


def test_the_target_is_followed_first() -> None:
    verdict = undecided({"$ref": "#/a"}, {"$ref": "#/b", "b": {"$ref": "#/b"}})
    assert verdict.source_pointer == ""
    assert "cycle" in verdict.reason


def test_a_reference_to_a_value_that_is_not_a_schema_is_not_decided() -> None:
    verdict = undecided({"$ref": "#/$defs/A/type", "$defs": {"A": STRING}}, STRING)
    assert verdict.source_pointer == "/$defs/A/type"
    assert "names no schema" in verdict.reason


def test_a_root_that_is_not_a_schema_is_not_decided() -> None:
    assert undecided([STRING], STRING).source_pointer == ""
    assert undecided(STRING, True).target_pointer == ""


def list_of(item: JsonObject, *, nullable_next: bool = True) -> JsonObject:
    following: JsonObject = (
        {"anyOf": [{"$ref": "#/$defs/List"}, NULL]} if nullable_next else {"$ref": "#/$defs/List"}
    )
    return {
        "$ref": "#/$defs/List",
        "$defs": {"List": record({"value": item, "next": following}, "value")},
    }


def test_recursive_types_are_compared_by_assumption() -> None:
    yes(list_of(INTEGER), list_of(NUMBER))
    yes(list_of(INTEGER), list_of(INTEGER, nullable_next=True))
    verdict = decided_no(list_of(NUMBER), list_of(INTEGER))
    assert verdict.source_pointer == "/$defs/List/properties/value"


def test_a_recursive_target_union_is_assumed_in_typed() -> None:
    target: JsonObject = {
        "$ref": "#/$defs/T",
        "$defs": {
            "T": {"anyOf": [{"$ref": "#/$defs/R"}, NULL]},
            "R": record({"next": {"anyOf": [{"$ref": "#/$defs/R"}, NULL]}}),
        },
    }
    source: JsonObject = {
        "$ref": "#/$defs/L",
        "$defs": {"L": record({"next": {"$ref": "#/$defs/L"}})},
    }
    yes(source, target)


ARRAYS: JsonObject = {"type": "array", "items": {"$ref": "#/$defs/D"}}
"""Arrays of arrays of arrays, down to the empty array: no string at any depth."""


def test_an_item_made_for_missing_items_is_not_the_array_it_stands_in() -> None:
    # The ``{}`` of the source's items must not reuse the assumption made for the array itself.
    target: JsonObject = {"$ref": "#/$defs/D", "$defs": {"D": ARRAYS}}
    verdict = decided_no({"type": "array"}, target)
    assert (verdict.source_pointer, verdict.target_pointer) == ("", "/$defs/D")
    inline: JsonObject = {**ARRAYS, "$defs": {"D": ARRAYS}}
    decided_no({"type": "array"}, inline)
    source: JsonObject = {"$ref": "#/$defs/A", "$defs": {"A": {"type": "array"}}}
    verdict = decided_no(source, {"type": "array", "items": {"$ref": "#"}})
    assert (verdict.source_pointer, verdict.target_pointer) == ("/$defs/A", "")


def test_recursive_arrays_are_still_assignable() -> None:
    source: JsonObject = {
        "$ref": "#/$defs/S",
        "$defs": {"S": {**ARRAYS, "items": {"$ref": "#/$defs/S"}}},
    }
    yes(source, {"$ref": "#/$defs/D", "$defs": {"D": ARRAYS}})
    yes(source, {"type": "array", "items": {"$ref": "#"}})
    yes({"type": "array", "items": {"$ref": "#"}}, {"$ref": "#/$defs/D", "$defs": {"D": ARRAYS}})


def test_a_narrowed_property_is_not_the_property_it_narrows() -> None:
    # ``u`` compares ``kind`` narrowed to "a" with the tag of TA; ``w`` must still compare the
    # whole ``kind``, "a" or "b", with it, and fail on "b".
    kinds = record({"kind": {"type": "string", "enum": ["a", "b"]}}, "kind")

    def by_tag(tag: str) -> JsonObject:
        return record({"kind": {"$ref": f"#/$defs/K{tag}"}}, "kind")

    source: JsonObject = {
        **record({"u": {"$ref": "#/$defs/R"}, "w": {"$ref": "#/$defs/R"}}, "u", "w"),
        "$defs": {"R": kinds},
    }
    either: JsonObject = {"anyOf": [{"$ref": "#/$defs/TA"}, {"$ref": "#/$defs/TB"}]}

    def target(w: JsonObject) -> JsonObject:
        return {
            **record({"u": either, "w": w}, "u", "w"),
            "$defs": {
                "TA": by_tag("a"),
                "TB": by_tag("b"),
                "Ka": {"type": "string", "const": "a"},
                "Kb": {"type": "string", "const": "b"},
            },
        }

    verdict = decided_no(source, target({"$ref": "#/$defs/TA"}))
    assert verdict.counterexample == "b"
    pointers = (verdict.source_pointer, verdict.target_pointer)
    assert pointers == ("/$defs/R/properties/kind", "/$defs/Ka")
    yes(source, target(either))


def test_a_position_that_is_not_a_schema_is_named_on_its_side() -> None:
    document: JsonObject = {"x": [STRING], "y": STRING}
    assert assignable(Type(document, "/x"), Type(document, "/y")) == NotAssignable(
        "/x", "/y", "not decided: the position names no schema of the profile"
    )
    assert assignable(Type(document, "/y"), Type(document, "/x")) == NotAssignable(
        "/y", "/x", "not decided: the position names no schema of the profile"
    )


def test_a_pointer_inside_the_document_names_the_source() -> None:
    document: JsonObject = {"$defs": {"A": {"type": "boolean"}}}
    verdict = assignable(Type(document, "/$defs/A"), Type(STRING))
    assert isinstance(verdict, NotAssignable)
    assert verdict.source_pointer == "/$defs/A"


# Step 2: the target accepts everything.


def test_a_branch_of_the_kind_anything_selected_by_type() -> None:
    target: JsonObject = {"anyOf": [{"$ref": "#/$defs/A"}, NULL], "$defs": {"A": {}}}
    yes(STRING, target)
    yes(record({}), target)


@pytest.mark.parametrize("source", [{}, STRING, {"anyOf": [STRING, NULL]}, {"const": 1}])
@pytest.mark.parametrize("target", [{}, {"title": "anything", "description": "", "default": 1}])
def test_a_target_of_the_kind_anything_accepts_everything(
    source: JsonObject, target: JsonObject
) -> None:
    yes(source, target)


# Step 3: a source union.


def test_every_branch_of_a_source_union_must_be_assignable() -> None:
    yes({"anyOf": [INTEGER, NULL]}, {"type": ["number", "null"]})
    yes({"oneOf": [INTEGER, NULL]}, {"type": ["number", "null"]})
    verdict = decided_no({"anyOf": [INTEGER, STRING, NULL]}, {"type": ["number", "null"]})
    assert verdict.source_pointer == "/anyOf/1"


# Step 4: a source that lists its values.


def test_the_values_of_a_source_are_validated_against_the_target() -> None:
    yes({"enum": ["a", "b"]}, {"type": "string", "maxLength": 1})
    verdict = decided_no({"enum": ["a", "bc"]}, {"type": "string", "maxLength": 1})
    assert verdict.counterexample == "bc"
    assert "'bc'" in verdict.reason


def test_only_the_values_valid_against_the_source_count() -> None:
    yes({"type": "string", "enum": ["a", "bc"], "maxLength": 1}, {"const": "a"})
    yes({"const": "c", "enum": ["a", "b"]}, NULL)
    yes({"const": "a", "enum": ["a", "b"]}, {"const": "a"})


def test_values_are_compared_as_json_data() -> None:
    yes({"const": Decimal("1.0")}, {"const": 1})
    assert decided_no({"const": True}, {"const": 1}).counterexample is True
    decided_no({"const": 1}, {"const": "1"})


# Step 5: a source that accepts everything.


def test_a_source_of_the_kind_anything_is_not_assignable_to_a_narrower_target() -> None:
    verdict = decided_no({"title": "x"}, STRING)
    assert "accepts every value" in verdict.reason


# Step 6 and typed: one type of the source at a time.


def test_each_type_of_a_nullable_source_is_compared() -> None:
    yes({"type": ["string", "null"], "maxLength": 2}, {"type": ["null", "string"]})
    verdict = decided_no({"type": ["string", "null"]}, STRING)
    assert verdict.counterexample is None
    decided_no({"type": ["null", "string"]}, NULL)


def test_a_union_target_with_no_branch_of_the_type() -> None:
    verdict = decided_no({"type": "boolean"}, {"anyOf": [STRING, NULL]})
    assert "no branch" in verdict.reason


def test_a_union_target_with_one_branch_of_the_type() -> None:
    target: JsonObject = {"anyOf": [record({"x": STRING}, "x"), NULL]}
    yes(record({"x": STRING}, "x"), target)
    verdict = decided_no(record({"x": INTEGER}, "x"), target)
    assert (verdict.source_pointer, verdict.target_pointer) == (
        "/properties/x",
        "/anyOf/0/properties/x",
    )


def test_an_integer_into_a_union_of_an_integer_and_a_number_branch() -> None:
    target: JsonObject = {"anyOf": [{"const": Decimal("0.5")}, {"type": "integer", "minimum": 0}]}
    yes({"type": "integer", "minimum": 0}, target)
    yes({"type": "number", "multipleOf": 2, "minimum": 0}, target)
    decided_no({"type": "integer", "minimum": -1}, target)


def test_numbers_split_between_branches_are_not_decided() -> None:
    target: JsonObject = {"anyOf": [INTEGER, {"enum": [Decimal("0.5"), Decimal("1.5")]}]}
    verdict = undecided({"type": "number", "multipleOf": Decimal("0.5")}, target)
    assert "splits" in verdict.reason
    undecided({"type": "number", "minimum": 0, "maximum": 1}, target)


def test_a_number_into_a_union_with_one_number_branch() -> None:
    yes(INTEGER, {"anyOf": [NUMBER, STRING]})
    yes({"type": "number", "maximum": 1}, {"anyOf": [NUMBER, STRING]})
    yes({"type": "number", "multipleOf": 3}, {"anyOf": [INTEGER, STRING]})


def tagged(tag: JsonValue, **members: JsonObject) -> JsonObject:
    return record({"kind": {"const": tag}, **members}, "kind", *members)


def test_a_discriminated_union_target() -> None:
    target: JsonObject = {"anyOf": [tagged("a", x=STRING), tagged("b", y=INTEGER)]}
    yes(tagged("a", x=STRING), target)
    either: JsonObject = {"anyOf": [tagged("a", x=STRING), tagged("b", x=STRING)]}
    yes(record({"kind": {"enum": ["a", "b"]}, "x": STRING}, "kind", "x"), either)
    verdict = decided_no(tagged("c", x=STRING), target)
    assert verdict.counterexample == "c"
    assert verdict.source_pointer == "/properties/kind"
    verdict = decided_no(tagged("b", y=STRING), target)
    assert verdict.target_pointer == "/anyOf/1/properties/y"


def test_the_source_must_require_and_list_the_discriminator() -> None:
    target: JsonObject = {"anyOf": [tagged("a"), tagged("b")]}
    verdict = decided_no(record({"kind": {"const": "a"}}), target)
    assert "require the discriminator 'kind'" in verdict.reason
    verdict = decided_no(record({"kind": STRING}, "kind"), target)
    assert "does not list the values of 'kind'" in verdict.reason
    assert verdict.source_pointer == "/properties/kind"
    decided_no(a_map(STRING), target)


def test_the_discriminator_of_the_target_is_followed_through_references() -> None:
    target: JsonObject = {
        "anyOf": [{"$ref": "#/$defs/A"}, {"$ref": "#/$defs/B"}],
        "$defs": {
            "A": record({"kind": {"$ref": "#/$defs/TagA"}}, "kind"),
            "B": tagged("b"),
            "TagA": {"const": "a"},
        },
    }
    source: JsonObject = {
        "$ref": "#/$defs/S",
        "$defs": {"S": record({"kind": {"$ref": "#/$defs/T"}}, "kind"), "T": {"const": "a"}},
    }
    yes(source, target)


def test_without_a_discriminator_objects_are_not_assignable() -> None:
    untagged: JsonObject = {"anyOf": [record({"a": STRING}, "a"), record({"b": STRING}, "b")]}
    verdict = decided_no(record({"a": STRING}, "a"), untagged)
    assert "no discriminator" in verdict.reason
    same_tags: JsonObject = {"anyOf": [tagged("a"), tagged("a")]}
    decided_no(tagged("a"), same_tags)
    optional: JsonObject = {"anyOf": [tagged("a"), record({"kind": {"const": "b"}})]}
    decided_no(tagged("a"), optional)
    not_fixed: JsonObject = {"anyOf": [tagged("a"), record({"kind": STRING}, "kind")]}
    decided_no(tagged("a"), not_fixed)
    undeclared: JsonObject = {"anyOf": [tagged("a"), {**record({}), "required": ["kind"]}]}
    decided_no(tagged("a"), undeclared)


def test_the_discriminator_is_the_first_name_in_the_order_of_code_points() -> None:
    def two(a: str, b: str) -> JsonObject:
        return record({"a": {"const": a}, "b": {"const": b}}, "a", "b")

    target: JsonObject = {"anyOf": [two("x", "same"), two("y", "same2"), NULL]}
    source = record({"a": {"const": "x"}, "b": STRING}, "a", "b")
    verdict = decided_no(source, target)
    assert verdict.target_pointer == "/anyOf/0/properties/b"
    by_b = record({"a": STRING, "b": {"const": "same"}}, "a", "b")
    assert "does not list the values of 'a'" in decided_no(by_b, target).reason
    shared: JsonObject = {"anyOf": [two("x", "p"), two("x", "q")]}
    yes(record({"a": {"const": "x"}, "b": {"const": "q"}}, "a", "b"), shared)


def test_tags_true_and_one_are_different() -> None:
    target: JsonObject = {"anyOf": [tagged(True), tagged(1)]}
    yes(tagged(True), target)
    yes(tagged(Decimal("1.0")), target)
    decided_no(tagged(False), target)


def test_a_narrowed_source_is_narrowed_again_by_a_nested_union() -> None:
    inner: JsonObject = {"anyOf": [tagged("a", x=STRING), tagged("b", x=STRING)]}
    target: JsonObject = {"anyOf": [{"$ref": "#/$defs/U"}, NULL], "$defs": {"U": inner}}
    source = record({"kind": {"enum": ["a", "b"]}, "x": STRING}, "kind", "x")
    yes(source, target)
    yes(source, inner)


def test_a_finite_part_of_the_source_is_enumerated() -> None:
    assert decided_no(NULL, {"type": "string"}).counterexample is None
    yes({"type": "boolean"}, {"enum": [True, False]})
    assert decided_no({"type": "boolean"}, {"const": True}).counterexample is False
    assert decided_no({"type": "boolean"}, {"const": False}).counterexample is True
    yes({"type": "string", "maxLength": 0}, {"const": ""})
    decided_no({"type": "string", "maxLength": 1}, {"const": ""})
    yes({"type": "integer", "minimum": 1, "maximum": 3}, {"enum": [1, 2, 3]})
    assert decided_no({"type": "integer", "minimum": 1, "maximum": 3}, {"enum": [1, 3]}) == (
        NotAssignable("", "", "the target rejects the value 2", 2)
    )
    yes({"type": "number", "multipleOf": 2, "minimum": 1, "maximum": 5}, {"enum": [2, 4]})
    yes({"type": "integer", "minimum": 2, "maximum": 1}, {"const": "x"})


def test_a_finite_part_of_the_source_holds_only_the_values_the_source_admits() -> None:
    empty_date: JsonObject = {"type": "string", "maxLength": 0, "format": "date"}
    # The empty string is not a date: the source admits no value, and is assignable to itself.
    yes(empty_date, empty_date)
    yes(empty_date, {"type": "string", "format": "date"})
    yes(empty_date, {"type": "string", "maxLength": 0})
    yes(empty_date, {"const": "x"})
    yes({"type": "string", "maxLength": 0, "pattern": "^a"}, {"type": "string", "minLength": 1})
    # Without the format, the empty string is an instance, and the date rejects it.
    assert decided_no({"type": "string", "maxLength": 0}, {"type": "string", "format": "date"}) == (
        NotAssignable("", "", "the target rejects the value ''", "")
    )
    # Null and booleans are always instances of a source of their type.
    assert decided_no({"type": "boolean"}, {"const": True}).counterexample is False


def test_a_finite_target_for_other_types() -> None:
    verdict = decided_no(STRING, {"enum": ["a", "b"]})
    assert "lists its values" in verdict.reason
    decided_no({"type": "array"}, {"const": "a"})


def test_a_finite_target_for_numbers() -> None:
    yes(
        {"type": "number", "multipleOf": Decimal("0.5"), "minimum": 0, "maximum": 1},
        {"enum": [0, Decimal("0.5"), 1]},
    )
    decided_no({"type": "number", "minimum": 0, "maximum": 1}, {"enum": [0, 1]})
    yes({"type": "number", "minimum": 1, "maximum": 1}, {"const": 1})
    verdict = decided_no({"type": "integer", "minimum": 0}, {"enum": [0, 1]})
    assert "lists its values" in verdict.reason


def test_types_against_types() -> None:
    yes(INTEGER, NUMBER)
    yes({"type": "number", "multipleOf": 1}, INTEGER)
    verdict = decided_no(NUMBER, INTEGER)
    assert "not integers" in verdict.reason
    verdict = decided_no(STRING, INTEGER)
    assert "string values" in verdict.reason
    decided_no(INTEGER, STRING)
    yes({"type": "boolean"}, {"type": "boolean"})
    yes(NULL, NULL)


# The facet of strings.


def test_formats_are_opaque() -> None:
    yes({"type": "string", "format": "date"}, {"type": "string", "format": "date"})
    yes({"type": "string", "format": "date"}, STRING)
    verdict = decided_no(STRING, {"type": "string", "format": "date"})
    assert "format 'date'" in verdict.reason
    decided_no({"type": "string", "format": "date"}, {"type": "string", "format": "date-time"})
    decided_no({"type": "string", "format": "uuid"}, {"type": "string", "maxLength": 36})


@pytest.mark.parametrize(
    ("text", "valid"),
    [
        ("2016-12-31T23:59:60Z", True),
        ("2017-01-01T08:59:60+09:00", True),
        ("2026-03-02T12:34:60Z", False),
        ("2026-03-15T23:59:60Z", False),
    ],
)
def test_a_listed_leap_second_is_checked_against_the_format(text: str, valid: bool) -> None:
    target: JsonObject = {"type": "string", "format": "date-time"}
    if valid:
        yes({"const": text}, target)
    else:
        assert decided_no({"const": text}, target).counterexample == text


def test_lengths_alone() -> None:
    yes({"type": "string", "minLength": 2, "maxLength": 3}, {"type": "string", "maxLength": 3})
    yes({"type": "string", "minLength": 2}, {"type": "string", "minLength": 2})
    assert (
        "shorter than 3"
        in decided_no({"type": "string", "minLength": 2}, {"type": "string", "minLength": 3}).reason
    )
    assert "longer than 3" in decided_no(STRING, {"type": "string", "maxLength": 3}).reason
    decided_no({"type": "string", "maxLength": 4}, {"type": "string", "maxLength": 3})
    yes({"type": "string", "maxLength": 3}, {"type": "string", "maxLength": 3})


def test_patterns_are_compared_by_their_languages() -> None:
    patterned: JsonObject = {"type": "string", "pattern": "^a$"}
    yes(patterned, STRING)
    yes(patterned, {"type": "string", "maxLength": 1})
    assert decided_no(STRING, patterned).counterexample == ""
    verdict = decided_no(patterned, {"type": "string", "minLength": 2})
    assert verdict.counterexample == "a"
    decided_no(patterned, {"type": "string", "format": "date"})
    yes({"type": "string", "format": "date", "pattern": "^a"}, {"type": "string", "format": "date"})


# The facet of numbers.


@pytest.mark.parametrize(
    ("source", "target"),
    [
        ({"type": "integer", "exclusiveMinimum": 0}, {"type": "number", "minimum": 1}),
        ({"type": "number", "multipleOf": Decimal("0.1")}, {"multipleOf": Decimal("0.05")}),
        ({"type": "number", "exclusiveMinimum": 1}, {"type": "number", "minimum": 1}),
        ({"type": "number", "exclusiveMinimum": 1}, {"type": "number", "exclusiveMinimum": 1}),
        ({"type": "number", "minimum": 1}, {"type": "number", "minimum": 1}),
        ({"type": "number", "minimum": 2}, {"type": "number", "exclusiveMinimum": 1}),
        ({"type": "number", "exclusiveMaximum": 1}, {"type": "number", "maximum": 1}),
        ({"type": "number", "exclusiveMaximum": 1}, {"type": "number", "exclusiveMaximum": 1}),
        ({"type": "number", "maximum": 1}, {"type": "number", "maximum": 1}),
        ({"type": "number", "maximum": 0}, {"type": "number", "exclusiveMaximum": 1}),
        ({"type": "integer", "minimum": 0}, {"type": "integer", "minimum": 0}),
        ({"type": "number", "multipleOf": 6}, {"type": "integer", "multipleOf": 3}),
        ({"type": "integer", "minimum": 0, "maximum": 5000}, {"type": "number", "maximum": 5000}),
        ({"type": "number", "minimum": 1, "maximum": 0}, {"const": "x"}),
        ({"type": "integer", "minimum": Decimal("0.5"), "maximum": Decimal("0.9")}, NULL),
    ],
)
def test_assignable_numbers(source: JsonObject, target: JsonObject) -> None:
    target = (
        {"type": "number", **target} if "type" not in target and "const" not in target else target
    )
    yes(source, target)


@pytest.mark.parametrize(
    ("source", "target", "reason"),
    [
        ({"type": "number", "maximum": 1}, {"type": "number", "exclusiveMaximum": 1}, "above"),
        ({"type": "number", "minimum": 1}, {"type": "number", "exclusiveMinimum": 1}, "below"),
        ({"type": "number", "minimum": 0}, {"type": "number", "minimum": 1}, "below"),
        ({"type": "number", "maximum": 2}, {"type": "number", "maximum": 1}, "above"),
        (NUMBER, {"type": "number", "minimum": 1}, "below"),
        (NUMBER, {"type": "number", "maximum": 1}, "above"),
        ({"type": "number", "multipleOf": Decimal("0.05")}, {"multipleOf": Decimal("0.1")}, "step"),
        (NUMBER, {"type": "number", "multipleOf": 2}, "step"),
        ({"type": "integer", "minimum": 0}, {"type": "number", "multipleOf": 2}, "step"),
        ({"type": "integer", "minimum": 0}, {"type": ["integer", "null"], "multipleOf": 2}, "step"),
    ],
)
def test_numbers_that_are_not_assignable(
    source: JsonObject, target: JsonObject, reason: str
) -> None:
    target = {"type": "number", **target} if "type" not in target else target
    assert reason in decided_no(source, target).reason


def n(**facets: JsonValue) -> JsonObject:
    return {"type": "number", **facets}


def i(**facets: JsonValue) -> JsonObject:
    return {"type": "integer", **facets}


D = Decimal


@pytest.mark.parametrize(
    ("source", "target", "expected"),
    [
        # Below the target's lower bound: the source's closed lower end, ...
        (n(minimum=0), n(minimum=1), 0),
        (n(minimum=1), n(exclusiveMinimum=1), 1),
        # ... a point above its open lower end, below the target's and its own upper bound, ...
        (n(exclusiveMinimum=0), n(minimum=2), 1),
        (n(exclusiveMinimum=0, maximum=4), n(minimum=2), 1),
        (n(exclusiveMinimum=0, exclusiveMaximum=1), n(minimum=4), D("0.5")),
        # ... a point of its step below both, ...
        (n(multipleOf=3, maximum=100), n(minimum=1), 0),
        (n(multipleOf=3, maximum=-4), n(minimum=1), -9),
        (n(multipleOf=3), n(exclusiveMinimum=3), 0),
        (i(), n(minimum=1), 0),
        # ... or a number below both.
        (n(maximum=5), n(minimum=1), 0),
        (n(exclusiveMaximum=0), n(minimum=1), -1),
        # Above the target's upper bound, likewise.
        (n(maximum=1), n(exclusiveMaximum=1), 1),
        (n(maximum=2), n(maximum=1), 2),
        (n(exclusiveMinimum=0, exclusiveMaximum=1), n(maximum=D("0.5")), D("0.75")),
        (n(minimum=5), n(maximum=2), 6),
        (n(multipleOf=3, minimum=0), n(maximum=1), 3),
        (NUMBER, n(maximum=1), 2),
        # Off the target's step: the source's first point, or the next, ...
        (n(multipleOf=D("0.05")), n(multipleOf=D("0.1")), D("0.05")),
        (n(multipleOf=D("0.05"), minimum=D("0.1")), n(multipleOf=D("0.1")), D("0.15")),
        (n(multipleOf=D("0.05"), minimum=D("0.05")), n(multipleOf=D("0.1")), D("0.05")),
        (n(multipleOf=D("0.05"), maximum=D("0.1")), n(multipleOf=D("0.1")), D("0.05")),
        (i(minimum=0), n(multipleOf=2), 1),
        (i(maximum=0), {"type": ["integer", "null"], "multipleOf": 2}, -1),
        # ... or, without a step, a number less than the target's step above the lower end.
        (NUMBER, n(multipleOf=D("0.1")), D("0.025")),
        (n(minimum=0, maximum=D("0.02")), n(multipleOf=D("0.1")), D("0.005")),
        (n(minimum=D("-0.025")), n(multipleOf=D("0.1")), D("0.025")),
        (n(minimum=1, maximum=D("1.02")), n(multipleOf=D("0.1")), D("1.005")),
        (n(maximum=1), n(multipleOf=1), D("0.75")),
        # A number that is not an integer, into integers.
        (NUMBER, INTEGER, D("0.25")),
        (n(multipleOf=D("0.5"), minimum=1, maximum=2), INTEGER, D("1.5")),
        (n(multipleOf=D("0.5"), minimum=0), INTEGER, D("0.5")),
        # A number the target does not list.
        (INTEGER, {"enum": [0, 1, 2]}, 3),
        (i(maximum=1), {"enum": [1, 0, -1]}, -2),
        (i(minimum=0, maximum=1000), {"enum": list(range(1000))}, 1000),
        (INTEGER, {"enum": [True]}, 0),
        (n(minimum=0), {"enum": [1, 2]}, 3),
        (n(minimum=0), {"enum": [2]}, 1),
        (n(minimum=0, maximum=1), {"enum": [2]}, D("0.5")),
        (n(maximum=0), {"enum": [5]}, -1),
        (i(minimum=5), {"enum": [5]}, 6),
        (n(maximum=0), {"enum": [-1]}, -2),
        (n(minimum=1, maximum=2), {"enum": [D("1.5")]}, D("1.25")),
        (n(multipleOf=2, maximum=10), {"enum": [10]}, 8),
        (NUMBER, {"const": 0}, 1),
        (n(minimum=0, maximum=1), {"enum": [D("0.5"), D("0.25")]}, D("0.125")),
        (n(multipleOf=D("0.5")), {"enum": [0, "x"]}, D("0.5")),
    ],
)
def test_a_failure_of_numbers_has_a_counterexample(
    source: JsonObject, target: JsonObject, expected: JsonValue
) -> None:
    found = decided_no(source, target).counterexample
    assert not isinstance(found, Absent)
    assert json_equal(found, expected), found
    assert type(found) is type(expected)
    assert valid(found, Node(source, "", source, in_source=True))
    assert not valid(found, Node(target, "", target, in_source=False))


@pytest.mark.parametrize(
    ("source", "target"),
    [
        (n(multipleOf=D("0.5"), minimum=1, maximum=1), INTEGER),
        (i(minimum=0, maximum=1000), {"enum": list(range(1001))}),
        (i(minimum=-1000, maximum=0), {"enum": list(range(-1000, 1))}),
    ],
)
def test_a_failure_of_numbers_without_a_counterexample(
    source: JsonObject, target: JsonObject
) -> None:
    assert decided_no(source, target).counterexample is ABSENT


def test_a_small_lattice_is_validated_point_by_point() -> None:
    source: JsonObject = {
        "type": "number",
        "multipleOf": Decimal("0.5"),
        "minimum": 0,
        "maximum": 2,
    }
    yes(source, {"type": "number", "minimum": 0, "maximum": 2})
    verdict = decided_no(source, {"type": "number", "minimum": 0, "maximum": Decimal("1.5")})
    assert verdict.counterexample == 2
    verdict = decided_no(source, {"type": "number", "multipleOf": 1})
    assert verdict.counterexample == Decimal("0.5")
    yes({"type": "number", "minimum": 1, "maximum": 1}, NUMBER)
    verdict = decided_no(
        {"type": "number", "minimum": Decimal("1.5"), "maximum": Decimal("1.5")},
        {"type": "number", "multipleOf": 1},
    )
    assert verdict.counterexample == Decimal("1.5")


def test_a_number_source_into_integers_must_be_integral_by_its_keywords() -> None:
    decided_no({"type": "number", "minimum": 1, "maximum": 1}, INTEGER)
    decided_no({"type": "number", "minimum": 1, "exclusiveMaximum": 1}, INTEGER)
    yes({"type": "number", "multipleOf": 2, "minimum": 1, "maximum": 2}, INTEGER)


def test_a_large_lattice_is_compared_by_its_bounds() -> None:
    source: JsonObject = {"type": "integer", "minimum": 0, "maximum": 1000}
    yes(source, {"type": "integer", "minimum": 0, "maximum": 1000})
    decided_no(source, {"type": "integer", "minimum": 0, "maximum": 999})
    decided_no(source, {"type": "integer", "minimum": 1, "maximum": 1000})


# The facet of arrays.


def array(**keywords: JsonValue) -> JsonObject:
    return {"type": "array", **keywords}


def test_a_number_beyond_the_exponent_limit_is_over_the_limit() -> None:
    def pair(exponent: int) -> tuple[JsonObject, JsonObject]:
        low, high = Decimal(f"-1e{exponent}"), Decimal(f"1e{exponent}")
        source: JsonObject = {
            "type": "number",
            "multipleOf": Decimal("0.1"),
            "minimum": low,
            "maximum": high,
        }
        return source, {"type": "number", "multipleOf": Decimal("0.05"), "minimum": low}

    started = time.process_time()
    verdict = answer(*pair(50_000_000))
    assert time.process_time() - started < 2
    assert verdict == OverLimit(
        "a number of the comparison is 10 to the power 1001 or more, or has more than 1000 "
        "decimal places: it is not compared exactly"
    )
    assert isinstance(answer(*pair(1001)), OverLimit)
    yes(*pair(1000))
    assert isinstance(answer({"const": Decimal("1e-1001")}, NUMBER), OverLimit)
    assert isinstance(answer({"const": 10**1001}, INTEGER), OverLimit)


def test_a_string_the_source_format_excludes_is_no_counterexample() -> None:
    date: JsonObject = {"type": "string", "format": "date"}
    patterned: JsonObject = date | {"pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}$"}
    verdict = decided_no(date, patterned)
    assert verdict == NotAssignable(
        "",
        "",
        "the source's pattern and lengths admit strings that the target's do not; "
        "the source's format is not used to exclude them",
    )
    # Without a format, the string found is a counterexample, and the reason names it.
    plain: JsonObject = {"type": "string", "pattern": patterned["pattern"]}
    assert decided_no(STRING, plain) == NotAssignable(
        "", "", "the source admits ''; the target does not", ""
    )


def test_a_value_that_cannot_be_validated_is_no_counterexample() -> None:
    # The source's pattern is not portable: the empty string that stands for the source cannot be
    # validated against it, and is not given; the comparison itself never reads the pattern.
    unchecked: JsonObject = {"type": "string", "maxLength": 0, "pattern": "(?=x)"}
    verdict = decided_no(unchecked, {"type": "string", "minLength": 1})
    assert verdict.counterexample is ABSENT
    assert verdict.reason == (
        "the target rejects the value '', which stands for the source's values of its type but "
        "cannot be validated against the source"
    )
    # With a portable pattern the source accepts, it is one.
    accepted: JsonObject = {"type": "string", "maxLength": 0, "pattern": "^$"}
    assert decided_no(accepted, {"type": "string", "minLength": 1}).counterexample == ""


def test_a_number_source_with_only_integer_points_has_no_counterexample() -> None:
    # Not integral by its type or step, so not assignable, though its one number is an integer.
    verdict = decided_no({"type": "number", "minimum": 2, "maximum": 2}, INTEGER)
    assert verdict.reason == "the source admits numbers that are not integers"
    assert verdict.counterexample is ABSENT
    halves: JsonObject = {
        "type": "number",
        "minimum": 1,
        "maximum": 2,
        "multipleOf": Decimal("0.5"),
    }
    assert decided_no(halves, INTEGER).counterexample == Decimal("1.5")


def test_a_counterexample_is_validated_through_the_references_of_its_position() -> None:
    target: JsonObject = {
        "anyOf": [{"$ref": "#/$defs/a"}, NULL],
        "$defs": {"a": {"type": "string", "const": "a"}},
    }
    yes({"enum": ["a", None]}, target)
    verdict = decided_no({"enum": ["a", "b"]}, target)
    assert (verdict.counterexample, verdict.reason) == ("b", "the target rejects the value 'b'")


def test_a_key_is_no_instance_of_its_map() -> None:
    # The key schema of a map without propertyNames stands at the pointer of the map.
    verdict = decided_no(a_map(INTEGER), a_map(INTEGER, {"pattern": "^a"}))
    assert verdict.counterexample is ABSENT
    assert verdict.reason == (
        "the source's pattern and lengths admit strings that the target's do not"
    )
    keyed = a_map(INTEGER, {"maxLength": 3})
    verdict = decided_no(keyed, a_map(INTEGER, {"pattern": "^a"}))
    assert (verdict.source_pointer, verdict.counterexample) == ("/propertyNames", "")


def test_insignificant_zeroes_count_for_nothing_against_the_limit() -> None:
    padded = Decimal("1." + "0" * 1001)
    yes({"const": 1}, INTEGER)
    yes({"const": padded}, INTEGER)
    yes({"const": Decimal("2." + "0" * 4300)}, {"type": "integer", "multipleOf": 2})
    yes(INTEGER | {"minimum": padded, "maximum": Decimal("3." + "0" * 2000)}, INTEGER)
    # The limit holds for a value whose own digits pass it, however they are padded.
    beyond = Decimal("1." + "0" * 1000 + "1" + "0" * 2000)
    assert isinstance(answer({"const": beyond}, NUMBER), OverLimit)
    assert isinstance(answer({"const": Decimal("1" + "0" * 1001 + ".000")}, INTEGER), OverLimit)
    yes({"const": Decimal("1." + "0" * 999 + "1" + "0" * 2000)}, NUMBER)


def test_the_lengths_of_arrays() -> None:
    yes(array(minItems=2, maxItems=3), array(minItems=1, maxItems=3))
    yes(array(minItems=2, maxItems=1), array(maxItems=0))
    assert "fewer than 2" in decided_no(array(minItems=1), array(minItems=2)).reason
    assert "more than 3" in decided_no(array(), array(maxItems=3)).reason
    decided_no(array(maxItems=4), array(maxItems=3))
    yes(array(maxItems=3), array(maxItems=3))
    yes(array(prefixItems=[STRING], items=False), array(maxItems=1))
    yes(array(prefixItems=[STRING, STRING], items=False, maxItems=1), array(maxItems=1))
    decided_no(array(prefixItems=[STRING, STRING], items=False, maxItems=3), array(maxItems=1))


def test_the_items_of_arrays() -> None:
    yes(array(items=INTEGER), array(items=NUMBER))
    verdict = decided_no(array(items=NUMBER), array(items=INTEGER))
    assert (verdict.source_pointer, verdict.target_pointer) == ("/items", "/items")
    yes(array(items=INTEGER), array())
    verdict = decided_no(array(), array(items=INTEGER))
    assert (verdict.source_pointer, verdict.target_pointer) == ("", "/items")


def test_the_items_of_tuples() -> None:
    pair = array(prefixItems=[STRING, INTEGER], items=False, minItems=2)
    yes(pair, array(prefixItems=[STRING, NUMBER], items=False, minItems=2))
    yes(pair, array(prefixItems=[STRING], items=NUMBER))
    verdict = decided_no(pair, array(prefixItems=[STRING], items=STRING))
    assert (verdict.source_pointer, verdict.target_pointer) == ("/prefixItems/1", "/items")
    rest = array(prefixItems=[STRING], items=INTEGER)
    yes(rest, array(prefixItems=[STRING, INTEGER], items=INTEGER))
    decided_no(rest, array(prefixItems=[STRING, INTEGER, STRING], items=INTEGER))
    verdict = decided_no(rest, array(prefixItems=[STRING, INTEGER], items=False))
    assert "more than 2" in verdict.reason
    yes(array(prefixItems=[STRING], items=False, maxItems=0), array(items=INTEGER))
    yes(array(prefixItems=[INTEGER, STRING], maxItems=1), array(items=INTEGER))


def test_an_item_the_target_excludes_is_left_to_the_lengths() -> None:
    target = array(prefixItems=[STRING], items=False)
    yes(array(prefixItems=[STRING, INTEGER], maxItems=1), target)
    yes(array(prefixItems=[STRING], items=INTEGER, maxItems=1), target)


def test_the_uniqueness_of_items() -> None:
    yes(array(uniqueItems=True), array(uniqueItems=True))
    yes(array(uniqueItems=True), array())
    assert "unique" in decided_no(array(), array(uniqueItems=True)).reason
    decided_no(array(uniqueItems=False, maxItems=2), array(uniqueItems=True))
    yes(array(maxItems=1), array(uniqueItems=True))
    yes(array(prefixItems=[STRING], items=False), array(uniqueItems=True))


# The facet of objects.


def test_record_into_record() -> None:
    closed = record({"a": STRING, "b": INTEGER}, "a")
    yes(closed, record({"a": STRING, "b": NUMBER, "c": STRING}, "a"))
    yes(closed, record({"a": STRING}, closed=False))
    yes(record({"a": STRING}, "a"), record({"a": STRING}))
    verdict = decided_no(closed, record({"a": STRING, "b": INTEGER}, "a", "b"))
    assert "requires 'b'" in verdict.reason
    verdict = decided_no(closed, record({"a": STRING}, "a"))
    assert (verdict.source_pointer, verdict.target_pointer) == ("/properties/b", "")
    assert "closed" in verdict.reason
    verdict = decided_no(closed, record({"a": INTEGER, "b": INTEGER}))
    assert verdict.target_pointer == "/properties/a"


def test_an_open_record() -> None:
    open_record = record({"a": STRING}, closed=False)
    yes(open_record, record({"a": STRING, "b": {}}, closed=False))
    yes(open_record, record({"a": STRING, "b": {"description": "any"}}, closed=False))
    assert "open" in decided_no(open_record, record({"a": STRING})).reason
    verdict = decided_no(open_record, record({"a": STRING, "b": STRING}, closed=False))
    assert verdict.target_pointer == "/properties/b"
    decided_no(open_record, record({"a": STRING, "b": {"$ref": "#/$defs/A"}}, closed=False))


def test_record_into_map() -> None:
    yes(record({"a": INTEGER}), a_map(NUMBER))
    yes(record({"ab": INTEGER}), a_map(NUMBER, {"maxLength": 2}))
    verdict = decided_no(record({"abc": INTEGER}), a_map(NUMBER, {"maxLength": 2}))
    # A name is no instance of the record, so it is named in the reason, not given as one.
    assert verdict.reason == "the target's keys exclude 'abc'"
    assert verdict.counterexample is ABSENT
    assert verdict.target_pointer == "/propertyNames"
    verdict = decided_no(record({"a": STRING}), a_map(NUMBER))
    assert verdict.target_pointer == "/additionalProperties"
    yes(record({"a": STRING}, closed=False), a_map({}))
    yes(record({"a": STRING}, closed=False), a_map({}, {"title": "keys"}))
    decided_no(record({"a": STRING}, closed=False), a_map(STRING))
    decided_no(record({"a": STRING}, closed=False), a_map({}, {"minLength": 1}))
    decided_no(record({"a": STRING}, closed=False), a_map({}, {"maxLength": 9}))
    decided_no(record({"a": STRING}, closed=False), a_map({}, {"pattern": "^a$"}))
    yes(record({"a": STRING}), a_map(STRING, {"pattern": "^a$"}))
    verdict = decided_no(record({"b": STRING}), a_map(STRING, {"pattern": "^a$"}))
    assert verdict.reason == "the target's keys exclude 'b'"
    assert verdict.counterexample is ABSENT


def test_map_into_map() -> None:
    yes(a_map(INTEGER), a_map(NUMBER))
    yes(a_map(INTEGER, {"maxLength": 2}), a_map(NUMBER, {"maxLength": 3}))
    verdict = decided_no(a_map(INTEGER), a_map(INTEGER, {"maxLength": 3}))
    assert (verdict.source_pointer, verdict.target_pointer) == ("", "/propertyNames")
    verdict = decided_no(a_map(NUMBER), a_map(INTEGER))
    assert verdict.source_pointer == "/additionalProperties"


def test_map_into_record() -> None:
    target = record({"a": NUMBER, "bb": STRING}, closed=False)
    yes(a_map(INTEGER, {"maxLength": 1}), target)
    verdict = decided_no(a_map(INTEGER), target)
    assert verdict.target_pointer == "/properties/bb"
    assert "requires" in decided_no(a_map(INTEGER), record({"a": NUMBER}, "a", closed=False)).reason
    assert "closed" in decided_no(a_map(INTEGER), record({"a": NUMBER})).reason


# The conservative cases of the specification: each answers "not assignable".


def test_anything_into_a_union_of_every_type() -> None:
    every: JsonObject = {
        "anyOf": [
            NULL,
            {"type": "boolean"},
            STRING,
            NUMBER,
            {"type": "array"},
            record({}, closed=False),
        ]
    }
    no({}, every)


def test_a_format_proves_no_length() -> None:
    no({"type": "string", "format": "uuid"}, {"type": "string", "minLength": 36, "maxLength": 36})


def test_a_finite_pattern_is_not_enumerated() -> None:
    no({"type": "string", "pattern": "^(a|b)$"}, {"enum": ["a", "b"]})


def test_uniqueness_is_not_taken_from_a_tuple() -> None:
    no(
        array(prefixItems=[{"const": "a"}, {"const": "b"}], items=False, minItems=2),
        array(uniqueItems=True),
    )


def test_a_map_is_never_compared_with_a_closed_record() -> None:
    no(a_map(STRING, {"maxLength": 0}), record({"": STRING}))


def test_enumeration_stops_at_1000_values() -> None:
    no({"type": "integer", "minimum": 0, "maximum": 1000}, {"enum": list(range(1001))})
    yes({"type": "integer", "minimum": 1, "maximum": 1000}, {"enum": list(range(1001))})


def test_an_empty_item_type_is_treated_as_inhabited() -> None:
    no(array(items={"type": "string", "pattern": "a^"}), array(maxItems=0))


def test_numbers_split_by_a_union_are_not_decided() -> None:
    undecided(
        {"type": "number", "multipleOf": Decimal("0.5"), "minimum": 0},
        {"anyOf": [INTEGER, {"enum": [Decimal("0.5")]}]},
    )


def nested(depth: int, leaf: JsonObject) -> JsonObject:
    schema = leaf
    for _ in range(depth):
        schema = record({"a": schema}, "a")
    return schema


def test_a_comparison_of_the_deepest_decided_depth() -> None:
    yes(nested(MAX_DEPTH - 1, INTEGER), nested(MAX_DEPTH - 1, NUMBER))
    decided_no(nested(MAX_DEPTH - 1, NUMBER), nested(MAX_DEPTH - 1, INTEGER))


def test_a_comparison_nested_too_deep_is_not_decided() -> None:
    verdict = undecided(nested(MAX_DEPTH, INTEGER), nested(MAX_DEPTH, NUMBER))
    assert verdict.source_pointer == "/properties/a" * MAX_DEPTH
    assert verdict.target_pointer == ""
    assert "256" in verdict.reason
    undecided(nested(300, INTEGER), nested(300, INTEGER))


def test_the_depth_is_restored_after_each_comparison() -> None:
    wide = record({f"p{i}": nested(MAX_DEPTH - 2, INTEGER) for i in range(3)})
    yes(wide, wide)


def test_a_comparison_deeper_than_the_stack_of_the_interpreter_is_over_the_limit() -> None:
    target: JsonObject = NULL
    for _ in range(sys.getrecursionlimit() * 2):
        target = {"anyOf": [target, STRING]}
    verdict = answer({"const": None}, target)
    assert isinstance(verdict, OverLimit)
    assert "stack" in verdict.reason


# The type set of a schema.


@pytest.mark.parametrize(
    ("schema", "expected"),
    [
        ({}, {"null", "boolean", "string", "integer", "number", "array", "object"}),
        (NUMBER, {"integer", "number"}),
        (INTEGER, {"integer"}),
        ({"type": ["string", "null"]}, {"string", "null"}),
        ({"const": 1}, {"integer"}),
        ({"enum": [Decimal("0.5"), "a"]}, {"number", "string"}),
        (
            {"anyOf": [STRING, {"anyOf": [NULL, {"$ref": "#/$defs/A"}]}]},
            {"string", "null", "boolean"},
        ),
    ],
)
def test_the_type_set(schema: JsonObject, expected: set[str]) -> None:
    document: JsonObject = {**schema, "$defs": {"A": {"type": "boolean"}}}
    assert type_set(Node(document, "", document, in_source=False)) == expected


# Each reason of the verdict, with the places it names.

TAGGED_UNION: JsonObject = {"anyOf": [tagged("a"), tagged("b")]}


@pytest.mark.parametrize(
    ("source", "target", "expected"),
    [
        ({}, STRING, NotAssignable("", "", "the source accepts every value; the target does not")),
        ({"const": "a"}, NULL, NotAssignable("", "", "the target rejects the value 'a'", "a")),
        (
            STRING,
            {"const": "a"},
            NotAssignable("", "", "the target lists its values; the source has more string"),
        ),
        (
            INTEGER,
            {"enum": [1, 2]},
            NotAssignable("", "", "the target lists its values; the source has more integer", 0),
        ),
        (
            NUMBER,
            INTEGER,
            NotAssignable(
                "", "", "the source admits numbers that are not integers", Decimal("0.25")
            ),
        ),
        (
            STRING,
            NULL,
            NotAssignable("", "", "the source admits string values; the target does not"),
        ),
        (
            STRING,
            {"anyOf": [NULL, INTEGER]},
            NotAssignable("", "", "no branch of the target admits string values"),
        ),
        (
            {"type": "number", "multipleOf": Decimal("0.5")},
            {"anyOf": [INTEGER, {"const": Decimal("0.5")}]},
            NotAssignable(
                "",
                "",
                "not decided: the target splits the source's numbers between a branch of "
                "integers and a branch of other numbers",
            ),
        ),
        (
            record({"a": STRING}, "a"),
            {"anyOf": [record({"a": STRING}, "a"), record({"b": STRING}, "b")]},
            NotAssignable("", "", "the target's object branches have no discriminator"),
        ),
        (
            record({"kind": {"const": "a"}}),
            TAGGED_UNION,
            NotAssignable("", "", "the source does not require the discriminator 'kind'"),
        ),
        (
            record({"kind": STRING}, "kind"),
            TAGGED_UNION,
            NotAssignable("/properties/kind", "", "the source does not list the values of 'kind'"),
        ),
        (
            tagged("c"),
            TAGGED_UNION,
            NotAssignable("/properties/kind", "", "no branch of the target has kind = 'c'", "c"),
        ),
        (
            STRING,
            {"type": "string", "format": "date"},
            NotAssignable("", "", "the target requires the format 'date'"),
        ),
        (
            STRING,
            {"type": "string", "pattern": "a"},
            NotAssignable("", "", "the source admits ''; the target does not", ""),
        ),
        (
            {"type": "string", "pattern": "^a{500}$"},
            {"type": "string", "pattern": "^a+$"},
            NotAssignable(
                "", "", "not decided: a repetition of the pattern counts 500, more than 200"
            ),
        ),
        (
            {"type": "string", "pattern": "^a+$"},
            {"type": "string", "pattern": "^a{1,201}$"},
            NotAssignable(
                "", "", "not decided: a repetition of the pattern counts 201, more than 200"
            ),
        ),
        (
            {"type": "string", "pattern": "(?<=a)"},
            STRING,
            NotAssignable(
                "",
                "",
                "not decided: the pattern is not portable: '(?' begins a lookaround, a named group "
                "or flags, none of them portable (at offset 0)",
            ),
        ),
        (
            STRING,
            {"type": "string", "pattern": 1},
            NotAssignable("", "", "not decided: the pattern is not a string"),
        ),
        (
            STRING,
            {"type": "string", "minLength": 1},
            NotAssignable("", "", "the source admits strings shorter than 1"),
        ),
        (
            STRING,
            {"type": "string", "maxLength": 1},
            NotAssignable("", "", "the source admits strings longer than 1"),
        ),
        (
            NUMBER,
            {"enum": [1, Decimal("1.5")]},
            NotAssignable("", "", "the target lists its values; the source has more numbers", 0),
        ),
        (
            NUMBER,
            {"type": "number", "minimum": 0},
            NotAssignable("", "", "the source admits numbers below the target's lower bound", -1),
        ),
        (
            NUMBER,
            {"type": "number", "maximum": 0},
            NotAssignable("", "", "the source admits numbers above the target's upper bound", 1),
        ),
        (
            NUMBER,
            {"type": "number", "multipleOf": 2},
            NotAssignable(
                "", "", "the source admits numbers off the target's step", Decimal("0.5")
            ),
        ),
        (
            {"type": "array"},
            {"type": "array", "minItems": 1},
            NotAssignable("", "", "the source admits arrays of fewer than 1 items"),
        ),
        (
            {"type": "array"},
            {"type": "array", "maxItems": 1},
            NotAssignable("", "", "the source admits arrays of more than 1 items"),
        ),
        (
            {"type": "array"},
            {"type": "array", "uniqueItems": True},
            NotAssignable("", "", "the target requires unique items; the source does not"),
        ),
        (
            record({}),
            record({"a": STRING}, "a"),
            NotAssignable("", "", "the target requires 'a'; the source does not"),
        ),
        (
            record({"a": STRING}),
            record({}),
            NotAssignable("/properties/a", "", "the target is closed and has no 'a'"),
        ),
        (
            record({}, closed=False),
            record({}),
            NotAssignable("", "", "the source is open; the target is closed"),
        ),
        (
            record({}, closed=False),
            record({"a": STRING}, closed=False),
            NotAssignable("", "/properties/a", "the open source admits any value of 'a'"),
        ),
        (
            record({"abc": STRING}),
            a_map({}, {"maxLength": 2}),
            NotAssignable("", "/propertyNames", "the target's keys exclude 'abc'"),
        ),
        (
            record({}, closed=False),
            a_map(STRING),
            NotAssignable("", "", "the source is open; the target constrains every member"),
        ),
        (
            a_map(STRING),
            record({"a": STRING}, "a", closed=False),
            NotAssignable("", "", "the target requires properties; a map may have none"),
        ),
        (
            a_map(STRING),
            record({}),
            NotAssignable("", "", "the source is a map; the target is a closed record"),
        ),
        (
            STRING,
            {"$ref": "#/$defs/A/type", "$defs": {"A": STRING}},
            NotAssignable(
                "", "/$defs/A/type", "not decided: the position names no schema of the profile"
            ),
        ),
        (
            {"const": "a"},
            {"type": "string", "format": "colour"},
            NotAssignable("", "", "not decided: the format 'colour' is not a recognised format"),
        ),
        (
            {"const": "a"},
            {"type": "string", "pattern": "b"},
            NotAssignable("", "", "the target rejects the value 'a'", "a"),
        ),
        (
            {"const": ["a"]},
            STRING,
            NotAssignable("", "", "not decided: a value that is not a scalar is not validated"),
        ),
        (
            [STRING],
            STRING,
            NotAssignable("", "", "not decided: the position names no schema of the profile"),
        ),
    ],
)
def test_the_verdict_names_where_and_why(
    source: JsonValue, target: JsonValue, expected: NotAssignable
) -> None:
    assert answer(source, target) == expected


def test_the_reason_of_a_comparison_too_deep() -> None:
    verdict = answer(nested(MAX_DEPTH, INTEGER), nested(MAX_DEPTH, NUMBER))
    assert verdict == NotAssignable(
        "/properties/a" * MAX_DEPTH,
        "",
        "not decided: the comparison is nested more than 256 levels deep",
    )


def test_the_reason_of_a_reference_that_names_nothing() -> None:
    verdict = answer(STRING, {"$ref": "#/$defs/missing"})
    assert verdict == NotAssignable(
        "", "", "not decided: the reference does not name a schema (no value at '/$defs/missing')"
    )


def test_the_reason_of_a_comparison_over_the_limit() -> None:
    target: JsonObject = NULL
    for _ in range(sys.getrecursionlimit() * 2):
        target = {"anyOf": [target, STRING]}
    verdict = answer({"const": None}, target)
    assert verdict == OverLimit("the comparison needs more stack than the interpreter allows")


def test_recursion_assumed_where_only_one_side_follows_a_reference() -> None:
    source: JsonObject = {
        "$ref": "#/$defs/A",
        "$defs": {"A": record({"n": record({"n": {"$ref": "#/$defs/A"}})})},
    }
    target: JsonObject = {
        **record({"n": {"$ref": "#/$defs/C"}}),
        "$defs": {"C": record({"n": record({"n": {"$ref": "#/$defs/C"}})})},
    }
    yes(source, target)


def test_the_discriminator_is_found_whatever_the_order_of_the_branches() -> None:
    optional_first: JsonObject = {"anyOf": [record({"kind": {"const": "b"}}), tagged("a")]}
    decided_no(tagged("a"), optional_first)


BEYOND_PROGRAM = f"^(?:ab){{{MAX_PROGRAM // 2 + 1}}}$"
"""A portable pattern whose program has more instructions than the engine compiles."""


def test_a_value_to_match_against_a_pattern_beyond_the_bound_is_over_the_limit() -> None:
    target: JsonObject = {"type": "string", "pattern": BEYOND_PROGRAM}
    assert answer({"const": "ab"}, target) == OverLimit(
        f"a value of the comparison is to be matched against a pattern that needs more than"
        f" {MAX_PROGRAM} instructions, the most this engine compiles"
    )
    # Within the bound, the same value is decided.
    within: JsonObject = {"type": "string", "pattern": f"^(?:ab){{{MAX_PROGRAM // 2 - 1}}}$"}
    assert isinstance(answer({"const": "ab"}, within), NotAssignable)


def test_a_value_of_a_source_beyond_the_bound_is_kept_and_not_witnessed() -> None:
    empty: JsonObject = {"type": "string", "maxLength": 0, "pattern": BEYOND_PROGRAM}
    # The empty string cannot be validated against the source: it is kept, and the target has it.
    yes(empty, {"type": "string", "maxLength": 0})
    # The target rejects it, but it is not shown to be an instance of the source.
    verdict = decided_no(empty, {"type": "string", "minLength": 1})
    assert verdict.counterexample == ABSENT
    assert verdict.reason.startswith("the target rejects the value ''")
