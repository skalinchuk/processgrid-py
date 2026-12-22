"""The rules of the type profile that its meta-schema cannot express."""

from decimal import Decimal

import pytest

from processgrid.core._json import JsonObject, JsonValue, json_equal
from processgrid.core.diagnostics import Span
from processgrid.core.schema.profile import (
    _members,  # pyright: ignore[reportPrivateUsage] - a guard no schema of a union reaches
    check_profile,
    union_problem,
)
from processgrid.core.schema.types import Type


def found(schema: JsonValue) -> list[tuple[str, str]]:
    return [(d.code, d.pointer) for d in check_profile(Type(schema))]


def record(**properties: JsonValue) -> JsonObject:
    return {
        "type": "object",
        "properties": dict(properties),
        "required": list(properties),
        "additionalProperties": False,
    }


def tagged(tag: JsonValue, **more: JsonValue) -> JsonObject:
    return record(kind={"const": tag}, **more)


# --- Each rule: an accepted schema and a rejected one -------------------------------------------


PROFILE_SCHEMAS: list[JsonValue] = [
    {},
    {"type": "string", "pattern": "^[a-z]+$"},
    {"type": "string", "minLength": 3, "maxLength": 3},
    {"type": "array", "items": {"type": "string"}, "minItems": 2, "maxItems": 2},
    {"type": "array", "prefixItems": [{}, {}], "items": False, "minItems": 2},
    {"type": "integer", "minimum": 1, "maximum": 1},
    {"type": "number", "exclusiveMinimum": 0, "maximum": Decimal("0.1")},
    {"type": "integer", "minimum": Decimal("1.5"), "maximum": 2},
    {
        "type": "number",
        "minimum": Decimal("0.1"),
        "maximum": Decimal("0.3"),
        "multipleOf": Decimal("0.2"),
    },
    {"type": "integer", "const": Decimal("2.0")},
    {"type": "number", "enum": [1, Decimal("1.5")]},
    {"type": ["string", "null"], "enum": ["a", None]},
    {"type": "string", "const": "a", "enum": ["a", "b"]},
    {"const": 1, "enum": [Decimal("1.0")]},
    {"anyOf": [{"type": "string"}, {"type": "integer"}, {"type": "null"}]},
    {"anyOf": [tagged("a"), tagged("b")]},
    {"oneOf": [tagged(1), tagged(Decimal("1.5")), {"type": "string"}]},
    {"anyOf": [{"type": "number"}, {"type": "string"}]},
    {"anyOf": [{"const": 1}, {"const": Decimal("1.5")}]},
    record(a={"type": "string"}),
    {"type": "object", "additionalProperties": {"type": "string"}, "required": ["x"]},
    {"$defs": {"A": {"type": "string"}}, "$ref": "#/$defs/A"},
    {"$ref": "types/reading.schema.json"},
    {
        "$defs": {"Tree": record(children={"type": "array", "items": {"$ref": "#/$defs/Tree"}})},
        "$ref": "#/$defs/Tree",
    },
    {
        "$defs": {"List": {"anyOf": [{"type": "null"}, record(next={"$ref": "#/$defs/List"})]}},
        "$ref": "#/$defs/List",
    },
]


@pytest.mark.parametrize("schema", PROFILE_SCHEMAS)
def test_a_profile_schema_has_no_violation(schema: JsonValue) -> None:
    assert found(schema) == []


VIOLATIONS: list[tuple[JsonValue, list[tuple[str, str]]]] = [
    ({"type": "string", "pattern": "^(a$"}, [("PGV004", "/pattern")]),
    (
        {"type": "object", "additionalProperties": {}, "propertyNames": {"pattern": "\\p{L}"}},
        [("PGV004", "/propertyNames/pattern")],
    ),
    ({"anyOf": [{"type": "number"}, {"type": "integer"}]}, [("PGV005", "/anyOf")]),
    ({"oneOf": [{"const": 1}, {"type": "integer"}]}, [("PGV005", "/oneOf")]),
    ({"anyOf": [{}, {"type": "string"}]}, [("PGV005", "/anyOf")]),
    ({"anyOf": [record(a={}), record(b={})]}, [("PGV005", "/anyOf")]),
    ({"anyOf": [tagged("a"), tagged("a")]}, [("PGV005", "/anyOf")]),
    ({"anyOf": [tagged(1), tagged(Decimal("1.0"))]}, [("PGV005", "/anyOf")]),
    ({"anyOf": [tagged("a"), {"type": ["object", "null"]}]}, [("PGV005", "/anyOf")]),
    ({"$ref": "#/$defs/Missing"}, [("PGV006", "/$ref")]),
    ({"$ref": "#nowhere"}, [("PGV006", "/$ref")]),
    ({"$defs": {"A": {"title": "x"}}, "$ref": "#/$defs/A/title"}, [("PGV006", "/$ref")]),
    ({"$defs": {"Loop": {"$ref": "#/$defs/Loop"}}}, [("PGV007", "/$defs/Loop/$ref")]),
    ({**record(a={"type": "string"}), "required": ["a", "b"]}, [("PGV008", "/required/1")]),
    ({"type": "integer", "const": Decimal("2.5")}, [("PGV009", "/const")]),
    ({"type": "string", "enum": ["a", None]}, [("PGV009", "/enum/1")]),
    ({"type": "boolean", "const": 1}, [("PGV009", "/const")]),
    ({"type": "integer", "const": True}, [("PGV009", "/const")]),
    ({"type": "string", "const": "c", "enum": ["a", "b"]}, [("PGV009", "/const")]),
    ({"const": True, "enum": [1]}, [("PGV009", "/const")]),
    ({"type": "integer", "minimum": 10, "maximum": 5}, [("PGV010", "")]),
    ({"type": "string", "minLength": 8, "maxLength": 6}, [("PGV010", "")]),
    ({"type": "array", "minItems": 3, "maxItems": 2}, [("PGV010", "")]),
    ({"type": "array", "items": False}, [("PGV011", "/items")]),
    (
        {"anyOf": [{"type": "object", "additionalProperties": True}, tagged("a")]},
        [("PGV005", "/anyOf")],
    ),
    ({"$defs": {"A": {"$ref": "#/$defs/Missing"}}}, [("PGV006", "/$defs/A/$ref")]),
    (
        {
            "$defs": {
                "A": {"anyOf": [{"$ref": "#/$defs/B"}, {"type": "null"}]},
                "B": {"type": "string"},
                "C": {"$ref": "#/$defs/B"},
            }
        },
        [],
    ),
]


@pytest.mark.parametrize(("schema", "expected"), VIOLATIONS)
def test_a_violation_is_reported_where_the_rule_says(
    schema: JsonValue, expected: list[tuple[str, str]]
) -> None:
    assert found(schema) == expected


# --- Bounds -------------------------------------------------------------------------------------


NUMBER_BOUNDS: list[tuple[JsonObject, bool]] = [
    ({"minimum": 1, "maximum": 1}, False),
    ({"exclusiveMinimum": 1, "maximum": 1}, True),
    ({"minimum": 1, "exclusiveMaximum": 1}, True),
    ({"minimum": 1, "exclusiveMinimum": 0, "maximum": 1}, False),
    ({"minimum": 0, "exclusiveMinimum": 1, "maximum": 1}, True),
    ({"maximum": 1, "exclusiveMaximum": 2, "minimum": 1}, False),
    ({"maximum": 2, "exclusiveMaximum": 1, "minimum": 1}, True),
    ({"minimum": 2, "maximum": 1}, True),
    ({"minimum": 5}, False),
    ({"maximum": 5}, False),
    (
        {"minimum": Decimal("0.5"), "maximum": Decimal("0.7"), "multipleOf": Decimal("0.2")},
        False,
    ),
    (
        {"minimum": Decimal("0.7"), "maximum": Decimal("0.79"), "multipleOf": Decimal("0.2")},
        False,
    ),
    (
        {
            "exclusiveMinimum": Decimal("0.6"),
            "maximum": Decimal("0.79"),
            "multipleOf": Decimal("0.2"),
        },
        False,
    ),
    (
        {
            "exclusiveMinimum": Decimal("0.5"),
            "maximum": Decimal("0.6"),
            "multipleOf": Decimal("0.2"),
        },
        False,
    ),
    (
        {
            "minimum": Decimal("0.5"),
            "exclusiveMaximum": Decimal("0.6"),
            "multipleOf": Decimal("0.2"),
        },
        False,
    ),
    (
        {
            "minimum": Decimal("0.5"),
            "exclusiveMaximum": Decimal("0.61"),
            "multipleOf": Decimal("0.2"),
        },
        False,
    ),
    ({"minimum": 1, "maximum": 2, "multipleOf": 0}, False),
    ({"minimum": 1, "maximum": 2, "multipleOf": Decimal("1E+2000")}, False),
    ({"minimum": Decimal("1E-2000"), "maximum": Decimal("2E-2000"), "multipleOf": 5}, False),
    ({"minimum": 1, "maximum": 2, "multipleOf": True}, False),
    ({"minimum": "1", "maximum": 0}, False),
]


@pytest.mark.parametrize(("bounds", "empty"), NUMBER_BOUNDS)
def test_the_bounds_of_a_number(bounds: JsonObject, empty: bool) -> None:
    schema: JsonValue = {"type": "number", **bounds}
    assert found(schema) == ([("PGV010", "")] if empty else [])


OTHER_BOUNDS: list[tuple[JsonValue, bool]] = [
    ({"type": "integer", "minimum": Decimal("1.2"), "maximum": Decimal("1.8")}, False),
    ({"type": "integer", "minimum": Decimal("1.2"), "maximum": 2}, False),
    ({"type": ["integer", "null"], "minimum": Decimal("1.2"), "maximum": Decimal("1.8")}, False),
    ({"type": "integer", "minimum": 1, "maximum": 5, "multipleOf": Decimal("1.5")}, False),
    ({"type": "integer", "minimum": 1, "maximum": 2, "multipleOf": Decimal("1.5")}, False),
    ({"type": "integer", "minimum": 4, "maximum": 5, "multipleOf": 3}, False),
    ({"type": "string", "minimum": 2, "maximum": 1}, False),
    ({"type": "string", "minLength": 2, "maxLength": 2}, False),
    ({"type": "string", "minLength": Decimal("3.0"), "maxLength": 2}, True),
    ({"type": "string", "minLength": Decimal("3.5"), "maxLength": 2}, False),
    ({"type": "string", "minLength": -1, "maxLength": -2}, False),
    ({"type": "array", "prefixItems": [{}], "items": False, "minItems": 2}, True),
    ({"type": "array", "prefixItems": [{}], "items": False, "minItems": 1}, False),
    ({"type": "array", "prefixItems": [{}], "minItems": 2}, False),
    ({"type": "array", "prefixItems": [{}], "items": False}, False),
]


@pytest.mark.parametrize(("schema", "empty"), OTHER_BOUNDS)
def test_the_bounds_of_other_schemas(schema: JsonValue, empty: bool) -> None:
    assert (("PGV010", "") in found(schema)) is empty


# --- Unions -------------------------------------------------------------------------------------


def test_a_discriminator_may_be_reached_through_references() -> None:
    schema: JsonValue = {
        "$defs": {
            "A": tagged("a"),
            "B": record(kind={"$ref": "#/$defs/BTag"}),
            "BTag": {"const": "b"},
        },
        "anyOf": [{"$ref": "#/$defs/A"}, {"$ref": "#/$defs/B"}],
    }
    assert found(schema) == []


def test_a_discriminator_is_required_and_declared_by_every_branch() -> None:
    not_required: JsonValue = {**record(kind={"const": "b"}), "required": []}
    assert union_problem(Type({"anyOf": [tagged("a"), not_required]}).child("anyOf"))
    undeclared: JsonValue = {
        "type": "object",
        "properties": {},
        "required": ["kind"],
        "additionalProperties": True,
    }
    assert union_problem(Type({"anyOf": [tagged("a"), undeclared]}).child("anyOf"))
    unfixed = record(kind={"type": "string"})
    assert union_problem(Type({"anyOf": [tagged("a"), unfixed]}).child("anyOf"))
    dangling = record(kind={"$ref": "#/$defs/Nowhere"})
    assert union_problem(Type({"anyOf": [tagged("a"), dangling]}).child("anyOf"))


def test_any_one_property_may_discriminate() -> None:
    first = record(kind={"type": "string"}, form={"const": "x"})
    second = record(kind={"type": "string"}, form={"const": "y"})
    assert found({"anyOf": [first, second]}) == []


def test_a_union_with_an_unresolved_branch_is_left_to_the_reference_rule() -> None:
    schema: JsonValue = {"anyOf": [{"$ref": "#/$defs/Missing"}, {"type": "string"}]}
    assert found(schema) == [("PGV006", "/anyOf/0/$ref")]


def test_the_type_set_of_a_nested_union_and_of_a_reference() -> None:
    schema: JsonValue = {
        "$defs": {"Text": {"anyOf": [{"type": "string"}, {"type": "null"}]}},
        "anyOf": [{"$ref": "#/$defs/Text"}, {"type": "null", "title": "again"}],
    }
    assert found(schema) == [("PGV005", "/anyOf")]
    disjoint: JsonValue = {
        "$defs": {"Text": {"anyOf": [{"type": "string"}, {"type": "null"}]}},
        "anyOf": [{"$ref": "#/$defs/Text"}, {"type": "integer"}],
    }
    assert found(disjoint) == []


def test_a_union_that_refers_to_itself_is_reported_as_recursion_only() -> None:
    schema: JsonValue = {
        "$defs": {"U": {"anyOf": [{"$ref": "#/$defs/U"}, {"type": "string"}]}},
        "$ref": "#/$defs/U",
    }
    assert found(schema) == [("PGV007", "/$defs/U/anyOf/0/$ref")]


def test_a_branch_that_is_not_a_schema_is_left_to_the_meta_schema() -> None:
    assert found({"anyOf": [True, {"type": "string"}]}) == []
    assert found({"anyOf": "nothing"}) == []


def test_a_literal_branch_has_the_type_set_of_its_values() -> None:
    assert found({"anyOf": [{"enum": ["a", 1]}, {"type": "integer"}]}) == [("PGV005", "/anyOf")]
    assert (
        found({"anyOf": [{"type": "number", "const": Decimal("1.5")}, {"type": "integer"}]}) == []
    )
    assert found({"anyOf": [{"type": "number", "const": 2}, {"type": "integer"}]}) == [
        ("PGV005", "/anyOf")
    ]
    assert found({"anyOf": [{"type": 7}, {"type": "integer"}]}) == [("PGV005", "/anyOf")]
    assert found({"anyOf": [{"const": [1]}, {"type": "array"}]}) == [("PGV005", "/anyOf")]
    assert found({"anyOf": [{"const": {}}, {"type": "array"}]}) == []


# --- References and recursion -------------------------------------------------------------------


def test_a_cycle_through_two_definitions_is_reported_once_where_it_closes() -> None:
    schema: JsonValue = {
        "$defs": {
            "A": {"$ref": "#/$defs/B"},
            "B": {"oneOf": [{"type": "null"}, {"$ref": "#/$defs/A"}]},
        },
        "$ref": "#/$defs/A",
    }
    assert found(schema) == [("PGV007", "/$defs/B/oneOf/1/$ref")]


def test_a_cycle_through_a_constructor_is_guarded() -> None:
    schema: JsonValue = {
        "$defs": {
            "A": {"$ref": "#/$defs/B"},
            "B": {"type": "array", "items": {"$ref": "#/$defs/A"}},
            "C": {"type": "object", "additionalProperties": {"$ref": "#/$defs/C"}},
            "D": {"type": "array", "prefixItems": [{"$ref": "#/$defs/D"}]},
        },
    }
    assert found(schema) == []


def test_a_definition_name_with_escapes_resolves() -> None:
    schema: JsonValue = {"$defs": {"a~b": {"$ref": "#/$defs/a~0b"}}}
    assert found(schema) == [("PGV007", "/$defs/a~0b/$ref")]
    assert found({"$defs": {"a/b": {"type": "null"}}, "$ref": "#/$defs/a~1b"}) == []


def test_a_reference_to_something_that_is_not_a_definition_closes_no_cycle() -> None:
    schema: JsonValue = {
        "$defs": {
            "A": {"anyOf": [{"$ref": "#/$defs/B/items"}, {"type": "null"}]},
            "B": {"type": "array", "items": {"$ref": "#/$defs/A"}},
        },
    }
    assert found(schema) == []


def test_a_reference_to_a_missing_definition_names_the_candidates() -> None:
    diagnostics = check_profile(Type({"$defs": {"B": {}, "A": {}}, "$ref": "#/$defs/C"}))
    assert [d.code for d in diagnostics] == ["PGV006"]
    assert diagnostics[0].fix is not None
    assert "A, B" in diagnostics[0].fix.description
    alone = check_profile(Type({"$ref": "#/$defs/C"}))
    assert alone[0].fix is not None
    assert "none" in alone[0].fix.description


# --- The walk -----------------------------------------------------------------------------------


def test_every_schema_position_is_walked() -> None:
    bad: JsonValue = {"type": "array", "items": False}
    schema: JsonValue = {
        "$defs": {"D": bad},
        "type": "object",
        "properties": {"p": bad},
        "additionalProperties": False,
        "anyOf": [bad, {"type": "string"}],
        "oneOf": [bad, {"type": "null"}],
        "prefixItems": [bad],
        "items": bad,
    }
    assert found(schema) == [
        ("PGV011", "/$defs/D/items"),
        ("PGV011", "/properties/p/items"),
        ("PGV011", "/anyOf/0/items"),
        ("PGV011", "/oneOf/0/items"),
        ("PGV011", "/prefixItems/0/items"),
        ("PGV011", "/items/items"),
    ]
    map_of: JsonValue = {"type": "object", "additionalProperties": bad}
    assert found(map_of) == [("PGV011", "/additionalProperties/items")]


def test_values_the_meta_schema_rejects_are_skipped() -> None:
    assert found({"type": "string", "pattern": 7}) == []
    assert found({"properties": [], "required": ["a"]}) == []
    assert found({"required": "a"}) == []
    assert found({"required": [7]}) == []
    assert found({"type": ["string", 7], "const": 1}) == []
    assert found({"enum": "a"}) == []
    assert found({"$defs": [], "$ref": 7}) == []
    assert found({"properties": {"a": {}}, "items": True, "$defs": {"x": 1}}) == []
    assert found(True) == []


def test_a_required_name_of_a_map_is_left_to_the_meta_schema() -> None:
    assert found({"type": "object", "additionalProperties": {}, "required": ["a"]}) == []
    assert found({"type": "object", "required": ["a"], "additionalProperties": True}) == [
        ("PGV008", "/required/0")
    ]


def test_the_location_names_the_manifest_and_the_construct() -> None:
    schema: JsonValue = {"type": "string", "pattern": "ab(?=c)"}
    (diagnostic,) = check_profile(Type(schema), at="/spec/input", source="skills/s.yaml")
    assert diagnostic.pointer == "/spec/input/pattern"
    assert diagnostic.source == "skills/s.yaml"
    assert diagnostic.span == Span(2, 3)
    assert diagnostic.severity == "error"
    assert "lookaround" in diagnostic.message
    assert diagnostic.fix is not None
    assert "'('" in diagnostic.fix.description


def test_a_span_at_the_end_of_a_pattern() -> None:
    (diagnostic,) = check_profile(Type({"type": "string", "pattern": "a\\"}))
    assert diagnostic.span == Span(1, 2)
    (empty,) = check_profile(Type({"type": "string", "pattern": "("}))
    assert empty.span == Span(0, 1)


@pytest.mark.parametrize("depth", [100, 101, 400, 1000])
def test_a_pattern_of_any_nesting_is_checked_without_failing(depth: int) -> None:
    pattern = "(" * depth + "a" + ")" * depth
    assert check_profile(Type({"type": "string", "pattern": pattern})) == ()
    # A deep pattern outside the grammar is reported where it leaves it, as any other.
    (diagnostic,) = check_profile(Type({"type": "string", "pattern": pattern + ")"}))
    assert (diagnostic.code, diagnostic.pointer) == ("PGV004", "/pattern")
    assert diagnostic.span == Span(2 * depth + 1, 2 * depth + 2)


def test_one_diagnostic_per_rule_and_place() -> None:
    schema: JsonValue = {"type": "integer", "const": Decimal("2.5"), "enum": [1]}
    diagnostics = check_profile(Type(schema))
    assert [(d.code, d.pointer) for d in diagnostics] == [("PGV009", "/const")]
    assert "2.5" in diagnostics[0].message


def test_messages_show_values_as_json() -> None:
    def message(value: JsonValue, declared: JsonValue) -> str:
        return check_profile(Type({"type": declared, "const": value}))[0].message

    assert "'a'" in message("a", "integer")
    assert "null" in message(None, "integer")
    assert "true" in message(True, "integer")
    assert "false" in message(False, "integer")
    assert "string or null" in message(1, ["string", "null"])


def test_json_equality() -> None:
    assert json_equal(1, Decimal("1.0"))
    assert not json_equal(True, 1)
    assert not json_equal(1, True)
    assert json_equal(True, True)
    assert not json_equal(True, False)
    assert json_equal([1, {"a": 1}], [Decimal("1"), {"a": Decimal("1.0")}])
    assert not json_equal(1, "1")
    assert not json_equal(1, None)
    assert not json_equal([1], [1, 2])
    assert not json_equal([1], [2])
    assert not json_equal({"a": 1}, {"b": 1})
    assert not json_equal({"a": 1}, {"a": 2})
    assert not json_equal("1", 1)
    assert not json_equal([], {})
    assert json_equal(None, None)
    assert not json_equal(None, "null")


def messages(schema: JsonValue) -> list[tuple[str, str, str, str]]:
    return [
        (d.code, d.pointer, d.message, d.fix.description if d.fix else "")
        for d in check_profile(Type(schema))
    ]


UNION_FIX = (
    "Give every object branch a required property such as 'kind' fixed to a distinct constant."
)
BOUNDS_FIX = "Widen the bounds so that at least one value satisfies them."
MESSAGES: list[tuple[JsonValue, list[tuple[str, str, str, str]]]] = [
    (
        {"anyOf": [{"type": ["null", "string"]}, {"type": ["string", "null"]}]},
        [
            (
                "PGV005",
                "/anyOf",
                "The union is not discriminated: two branches admit the same type (null, string).",
                UNION_FIX,
            )
        ],
    ),
    (
        {"anyOf": [{"type": ["object", "null"]}, {"type": "object"}]},
        [
            (
                "PGV005",
                "/anyOf",
                "The union is not discriminated: a branch that admits objects admits other "
                "values too.",
                UNION_FIX,
            )
        ],
    ),
    (
        {"anyOf": [{"type": "object"}, {"type": "object"}]},
        [
            (
                "PGV005",
                "/anyOf",
                "The union is not discriminated: no property is required by every object branch "
                "and fixed by const to distinct values.",
                UNION_FIX,
            )
        ],
    ),
    (
        {"type": "number", "minimum": 2, "maximum": 1},
        [
            (
                "PGV010",
                "",
                "The bounds admit no value: no number lies between the bounds.",
                BOUNDS_FIX,
            )
        ],
    ),
    (
        {"type": "array", "minItems": 1, "maxItems": 0},
        [
            (
                "PGV010",
                "",
                "The bounds admit no value: minItems is greater than maxItems.",
                BOUNDS_FIX,
            )
        ],
    ),
    (
        {"type": "array", "items": False},
        [
            (
                "PGV011",
                "/items",
                "'items: false' without 'prefixItems' admits only the empty array.",
                "Write 'maxItems: 0', or add 'prefixItems'.",
            )
        ],
    ),
    (
        {"type": "string", "pattern": "a(?=b)"},
        [
            (
                "PGV004",
                "/pattern",
                "The pattern is not in the portable subset of regular expressions: "
                "'(?' begins a lookaround, a named group or flags, none of them portable.",
                "Rewrite '(' with the constructs of the portable subset.",
            )
        ],
    ),
    (
        {"$ref": "#/$defs/A"},
        [
            (
                "PGV006",
                "/$ref",
                "The reference '#/$defs/A' does not resolve: no schema is there.",
                "Name a definition that exists: none.",
            )
        ],
    ),
    (
        {"$defs": {"B": {}, "A": {}}, "$ref": "#/$defs/C"},
        [
            (
                "PGV006",
                "/$ref",
                "The reference '#/$defs/C' does not resolve: no schema is there.",
                "Name a definition that exists: A, B.",
            )
        ],
    ),
    (
        {"type": "string", "enum": [None, True, False, 1, "a"]},
        [
            (
                "PGV009",
                f"/enum/{index}",
                f"The value {shown} is not of the declared type string.",
                "Write a value of type string, or change the type.",
            )
            for index, shown in enumerate(["null", "true", "false", "1"])
        ],
    ),
    (
        {"type": ["string", "null"], "const": 1},
        [
            (
                "PGV009",
                "/const",
                "The value 1 is not of the declared type string or null.",
                "Write a value of type string or null, or change the type.",
            )
        ],
    ),
    (
        {"const": "a", "enum": ["b"]},
        [
            (
                "PGV009",
                "/const",
                "The value of const is not one of the values of enum, so no value is admitted.",
                "Write a const that is one of the values of enum, or leave one of them out.",
            )
        ],
    ),
    (
        {"$defs": {"A": {"$ref": "#/$defs/A"}}},
        [
            (
                "PGV007",
                "/$defs/A/$ref",
                "The reference '#/$defs/A' makes a recursion that is not guarded.",
                "Make the recursive definition an object or an array that holds the reference.",
            )
        ],
    ),
]


@pytest.mark.parametrize(("schema", "expected"), MESSAGES)
def test_each_violation_says_what_is_wrong_and_how_to_fix_it(
    schema: JsonValue, expected: list[tuple[str, str, str, str]]
) -> None:
    assert messages(schema) == expected


SHAPES: list[tuple[JsonValue, list[tuple[str, str]]]] = [
    # A value of each kind is of its own type.
    ({"type": "boolean", "const": True}, []),
    ({"type": "object", "enum": [{}]}, []),
    # An enum narrows the type set of a branch.
    ({"anyOf": [{"enum": ["a"]}, {"type": "string"}]}, [("PGV005", "/anyOf")]),
    ({"anyOf": [{"enum": [1]}, {"type": "string"}]}, []),
    # An enum that is not a list narrows nothing.
    (
        {"anyOf": [{"type": ["integer", "string"], "enum": "x"}, {"type": "integer"}]},
        [("PGV005", "/anyOf")],
    ),
    # A count of 0 is a count.
    ({"type": "string", "minLength": 1, "maxLength": 0}, [("PGV010", "")]),
    # Only the interval of the bounds is checked: no step, however large, and no integer type.
    (
        {
            "type": "number",
            "multipleOf": Decimal("3E+1000"),
            "minimum": Decimal("1E+1000"),
            "maximum": Decimal("2E+1000"),
        },
        [],
    ),
    ({"type": "integer", "minimum": Decimal("0.5"), "maximum": Decimal("0.7")}, []),
    ({"type": ["integer"], "minimum": Decimal("0.5"), "maximum": Decimal("0.7")}, []),
    ({"type": "integer", "minimum": Decimal("0.7"), "maximum": Decimal("0.5")}, [("PGV010", "")]),
    ({"type": "number", "minimum": Decimal("0.5"), "maximum": Decimal("0.7")}, []),
    # Only the keywords of the profile are walked into.
    ({"not": {"type": "string", "const": 1}}, []),
    # A reference to a missing definition does not end the search for a cycle.
    (
        {"$defs": {"A": {"anyOf": [{"$ref": "#/$defs/Missing"}, {"$ref": "#/$defs/A"}]}}},
        [("PGV006", "/$defs/A/anyOf/0/$ref"), ("PGV007", "/$defs/A/anyOf/1/$ref")],
    ),
]


@pytest.mark.parametrize(("schema", "expected"), SHAPES)
def test_the_shapes_the_rules_look_at(schema: JsonValue, expected: list[tuple[str, str]]) -> None:
    assert sorted(found(schema)) == expected


def test_the_members_of_a_value_that_is_not_an_object_are_none() -> None:
    assert _members({"a": 1}) == {"a": 1}
    assert _members(True) == {}
    assert _members([1]) == {}


def grouped(depth: int) -> str:
    return "(" * depth + "a" + ")" * depth


def chosen(depth: int) -> str:
    """``(a|(b|(c|…)))``, ``depth`` choices deep, the letters taken in turn."""
    letters = [chr(0x61 + index % 26) for index in range(depth + 1)]
    return "(" + "|(".join(letters[:-1]) + "|" + letters[-1] + ")" * depth


@pytest.mark.parametrize("pattern", [grouped(101), grouped(1000), grouped(10_000), chosen(1000)])
def test_a_pattern_nested_to_any_depth_is_in_the_profile(pattern: str) -> None:
    assert check_profile(Type({"type": "string", "pattern": pattern})) == ()


@pytest.mark.parametrize(
    "pattern",
    [
        "(?:ab){100001}",
        "(?:){200001}",
        "^(?:(?:ab){400}){251}$",
        "(?:ab){99999}a|",
        "(?:" * 100 + "(?:a|b){1,3}" + "){1,3}" * 100,
        "(a{4294967295}){4294967295}",
    ],
)
def test_a_pattern_of_the_grammar_is_portable_whatever_its_size(pattern: str) -> None:
    # The size of the program that matches a pattern is a limit of the engine, never PGV004.
    assert check_profile(Type({"type": "string", "pattern": pattern})) == ()
    schema: JsonValue = {"type": "object", "propertyNames": {"pattern": pattern}}
    assert check_profile(Type(schema)) == ()
