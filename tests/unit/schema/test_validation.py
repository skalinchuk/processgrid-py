"""Schema validation and the reduction of its failures to one diagnostic per mistake."""

from collections.abc import Callable
from decimal import Decimal
from typing import cast

import pytest

from processgrid import _spec
from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.diagnostics import ABSENT, Diagnostic, Fix, Replacement
from processgrid.core.schema.reduction import (
    SHOWN,
    DiagnosticTable,
    _fixed_values,  # pyright: ignore[reportPrivateUsage] - narrowing no union of the spec needs
    _included,  # pyright: ignore[reportPrivateUsage] - a cycle the validator never lets through
    as_array,
    as_object,
    shown,
)
from processgrid.core.schema.regex import MAX_PROGRAM
from processgrid.core.schema.validation import (
    ENVELOPE,
    INDEX,
    TABLE,
    TOO_DEEP,
    TYPE_REFERENCE,
    UNRESOLVED,
    SchemaSet,
    check_types,
    is_integral,
    is_multiple,
    validate_manifest,
)

FILES: dict[str, JsonValue] = {path: _spec.read(path) for path in _spec.files()}
SPEC = SchemaSet(FILES)
TEST_ID = "https://example.test/t/test.schema.json"
TEST_PATH = "t/test.schema.json"


def with_schema(schema: JsonObject, **more: JsonValue) -> SchemaSet:
    """Return the specification's schemas with ``schema`` beside them at ``TEST_PATH``."""
    extra = {f"t/{name}.schema.json": value for name, value in more.items()}
    return SchemaSet({**FILES, TEST_PATH: {"$id": TEST_ID, **schema}, **extra})


def pairs(diagnostics: tuple[Diagnostic, ...]) -> list[tuple[str, str]]:
    return [(d.code, d.pointer) for d in diagnostics]


Check = Callable[[JsonValue], list[tuple[str, str]]]


def checker(schema: JsonObject, **more: JsonValue) -> Check:
    schemas = with_schema(schema, **more)
    return lambda value: pairs(schemas.validate(value, TEST_PATH))


# --- Exact numbers ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("number", "integral"),
    [
        (0, True),
        (-3, True),
        (Decimal("1.0"), True),
        (Decimal("1E+2"), True),
        (Decimal("100E-2"), True),
        (Decimal("1.5"), False),
        (Decimal("0.1"), False),
        (Decimal("1E-400"), False),
        (Decimal("1E+400000"), True),
        (Decimal("10.00"), True),
        (Decimal("10.01"), False),
        (Decimal("0E-5"), True),
    ],
)
def test_a_number_is_integral_however_it_is_written(number: int | Decimal, integral: bool) -> None:
    assert is_integral(number) is integral


@pytest.mark.parametrize(
    ("number", "step", "multiple"),
    [
        (Decimal("0.3"), Decimal("0.1"), True),
        (Decimal("0.35"), Decimal("0.1"), False),
        (10, 5, True),
        (10, 3, False),
        (0, 7, True),
        (Decimal("0"), Decimal("0.3"), True),
        (Decimal("1E+400"), 3, False),
        (Decimal("1E+400"), 5, True),
        (Decimal("1E+400"), Decimal("0.001"), True),
        (Decimal("1E-400"), Decimal("1E-401"), True),
        (Decimal("1E-400"), 1, False),
        (Decimal("12.5"), Decimal("2.5"), True),
        (Decimal("12.5"), 5, False),
        (25, Decimal("0.5"), True),
        (Decimal("7.5"), Decimal("0.75"), True),
        (Decimal("0.05"), Decimal("0.1"), False),
        (-6, 3, True),
        (Decimal("1E+1"), 4, False),
        (Decimal("1.00"), 1, True),
        (Decimal("1.20"), 1, False),
        (Decimal("1.01"), 1, False),
        # Insignificant zeroes, however many, change nothing.
        (Decimal("2." + "0" * 4300), 2, True),
        (Decimal("3." + "0" * 4300), 2, False),
        (Decimal("2" + "0" * 5000), Decimal("4." + "0" * 4400), True),
        (Decimal("1" + "0" * 5000 + "1"), 10, False),
        (6, Decimal("1.50" + "0" * 4300), True),
        (Decimal("0.1"), Decimal("0.0100"), True),
        (Decimal("0.0100"), Decimal("0.1"), False),
        (Decimal("0." + "0" * 5000), 7, True),
    ],
)
def test_multiples_are_decided_exactly(
    number: int | Decimal, step: int | Decimal, multiple: bool
) -> None:
    assert is_multiple(number, step) is multiple


def test_insignificant_zeroes_change_no_validation() -> None:
    check = checker({"type": "integer", "multipleOf": 2})
    assert check(Decimal("2." + "0" * 4300)) == []
    assert check(Decimal("3." + "0" * 4300)) == [("PGS017", "")]
    assert check(Decimal("2." + "0" * 4300 + "1")) == [("PGS002", ""), ("PGS017", "")]


def test_numbers_are_validated_exactly() -> None:
    check = checker({"type": "integer", "minimum": 0, "multipleOf": Decimal("0.1")})
    assert check(Decimal("1.0")) == []
    assert check(Decimal("1E+2")) == []
    assert check(Decimal("1.5")) == [("PGS002", "")]
    assert check(True) == [("PGS002", "")]
    assert check(-1) == [("PGS016", "")]
    decimal = checker({"type": "number", "multipleOf": Decimal("0.1")})
    assert decimal(Decimal("0.3")) == []
    assert decimal(Decimal("0.35")) == [("PGS017", "")]
    assert decimal(Decimal("1E+400")) == []
    loose = checker({"multipleOf": Decimal("0.1")})
    assert loose("text") == []
    assert checker({"multipleOf": 0})(1) == []
    big = checker({"type": "number", "maximum": 9007199254740992})
    assert big(Decimal("9007199254740993.0")) == [("PGS016", "")]
    assert big(Decimal("9007199254740992.0")) == []


def test_a_format_is_asserted() -> None:
    check = checker({"type": "string", "format": "date"})
    assert check("2026-02-28") == []
    assert check("2026-02-30") == [("PGS015", "")]
    assert check(7) == [("PGS002", "")]
    uuid = checker({"type": "string", "format": "uuid"})
    assert uuid("x") == [("PGS015", "")]
    assert uuid("123e4567-e89b-12d3-a456-426614174000") == []
    assert checker({"format": "date"})(7) == []
    assert checker({"type": "string", "format": "colour"})("x") == []
    assert checker({"type": "string", "format": 7})("x") == []
    assert checker({"type": "string", "format": ["date"]})("x") == []
    (diagnostic,) = with_schema({"format": "date"}).validate("2026-02-30", TEST_PATH)
    assert '"2026-02-30" is not of the format "date"' in diagnostic.message


LEAP_SECONDS = {
    "2016-12-31T23:59:60Z": True,
    "2017-01-01T08:59:60+09:00": True,
    "2026-03-02T12:34:60Z": False,
    "2026-03-15T23:59:60Z": False,
}
"""A leap second at an insertion, the same with an offset, and two that are none."""


@pytest.mark.parametrize(("text", "valid"), LEAP_SECONDS.items())
def test_a_leap_second_is_a_date_time_only_at_the_end_of_a_month_in_utc(
    text: str, valid: bool
) -> None:
    check = checker({"type": "string", "format": "date-time"})
    assert check(text) == ([] if valid else [("PGS015", "")])


def test_a_pattern_has_the_profile_meaning() -> None:
    check = checker({"type": "string", "pattern": "^\\d+$"})
    assert check("123") == []
    assert check("123\n") == [("PGS014", "")]
    assert check("١٢٣") == [("PGS014", "")]
    assert check(7) == [("PGS002", "")]
    search = checker({"pattern": "[0-9]"})
    assert search("a1b") == []
    assert search(5) == []


# --- The reduction ------------------------------------------------------------------------------


def test_each_member_that_is_not_allowed_is_reported_where_it_is() -> None:
    check = checker(
        {
            "type": "object",
            "properties": {"a": {"type": "string"}},
            "patternProperties": {"^x-": {}},
            "additionalProperties": False,
        }
    )
    assert check({"a": "", "x-note": 1, "b": 1, "c/d": 2}) == [
        ("PGS005", "/b"),
        ("PGS005", "/c~1d"),
    ]


def test_two_missing_properties_of_one_object_are_one_diagnostic() -> None:
    check = checker({"type": "object", "required": ["a", "b"]})
    diagnostics = with_schema({"type": "object", "required": ["a", "b"]}).validate({}, TEST_PATH)
    assert check({}) == [("PGS001", "")]
    assert diagnostics[0].message.startswith("Required property is missing: ")
    assert diagnostics[0].severity == "error"
    assert diagnostics[0].expected is ABSENT


def test_a_false_schema_is_reported_at_the_value_it_forbids() -> None:
    check = checker(
        {
            "type": "object",
            "properties": {"a": False, "list": {"type": "array", "prefixItems": [{}, False]}},
            "dependentSchemas": {"b": False},
        }
    )
    assert check({"a": 1}) == [("PGS099", "/a")]
    assert check({"b": 1}) == [("PGS099", "")]
    assert check({"list": [1, 2]}) == [("PGS099", "/list/1")]
    assert check({"list": [1]}) == []


def test_the_closing_keywords_report_the_container() -> None:
    check = checker(
        {
            "type": "object",
            "properties": {"t": {"type": "array", "prefixItems": [{}], "items": False}},
            "unevaluatedProperties": False,
        }
    )
    assert check({"t": [1, 2]}) == [("PGS009", "/t")]
    assert check({"t": [], "z": 1}) == [("PGS005", "")]


def test_a_failure_under_property_names_is_reported_at_the_object() -> None:
    check = checker(
        {
            "type": "object",
            "propertyNames": {"pattern": "^[a-z]+$", "maxLength": 5},
            "properties": {
                "propertyNames": {"type": "string"},
                "inner": {"propertyNames": False},
            },
        }
    )
    assert check({"Ab": 1}) == [("PGS006", "")]
    assert check({"abcdef": 1}) == [("PGS006", "")]
    assert check({"inner": {"x": 1}}) == [("PGS006", "/inner")]
    # A property called propertyNames is a name, not the keyword.
    assert check({"propertyNames": 1}) == [("PGS006", ""), ("PGS002", "/propertyNames")]


def test_every_other_keyword_has_its_own_code() -> None:
    check = checker(
        {
            "type": "object",
            "properties": {
                "e": {"enum": ["a"]},
                "c": {"const": 1},
                "n": {"type": "array", "minItems": 1, "uniqueItems": True},
                "s": {"type": "string", "minLength": 2},
                "x": {"not": {"type": "string"}},
                "d": {"$dynamicRef": "#nowhere"},
                "m": {"minProperties": 1},
            },
            "dependentRequired": {"e": ["c"]},
        }
    )
    assert check({"e": "b"}) == [("PGS008", ""), ("PGS003", "/e")]
    assert check({"c": Decimal("1.0")}) == []
    assert check({"c": True}) == [("PGS004", "/c")]
    assert check({"n": []}) == [("PGS010", "/n")]
    assert check({"n": [1, Decimal("1.0")]}) == [("PGS011", "/n")]
    assert check({"s": "a"}) == [("PGS013", "/s")]
    assert check({"x": "a"}) == [("PGS020", "/x")]
    assert check({"m": {}}) == [("PGS007", "/m")]


def test_a_reference_into_another_schema_is_followed() -> None:
    check = checker(
        {"type": "object", "properties": {"v": {"$ref": "other.schema.json#/$defs/V"}}},
        other={
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "$id": "https://example.test/t/other.schema.json",
            "$defs": {"V": {"type": "integer"}},
        },
    )
    assert check({"v": 1}) == []
    assert check({"v": Decimal("1.0")}) == []
    # A root that names its dialect is read with exact numbers too.
    root = checker(
        {"$ref": "whole.schema.json"},
        whole={
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "$id": "https://example.test/t/whole.schema.json",
            "type": "integer",
        },
    )
    assert root(Decimal("1.0")) == []
    assert root(Decimal("1.5")) == [("PGS002", "")]
    assert check({"v": "1"}) == [("PGS002", "/v")]


# --- Unions -------------------------------------------------------------------------------------


def shape(kind: str, **properties: JsonValue) -> JsonObject:
    return {
        "type": "object",
        "properties": {"kind": {"const": kind}, **properties},
        "required": ["kind"],
        "additionalProperties": False,
    }


UNION: JsonObject = {
    "anyOf": [shape("circle", radius={"type": "number"}), {"$ref": "#/$defs/Square"}],
    "$defs": {"Square": shape("square", side={"type": "number"})},
}
TYPED: JsonObject = {"anyOf": [{"type": "string", "minLength": 2}, shape("circle")]}


def test_a_branch_selected_by_its_discriminator_reports_its_own_failures() -> None:
    check = checker(UNION)
    assert check({"kind": "circle", "radius": "big"}) == [("PGS002", "/radius")]
    assert check({"kind": "square", "side": 1, "extra": 1}) == [("PGS005", "/extra")]
    assert check({"kind": "circle", "radius": 1}) == []


def test_a_branch_selected_by_type_reports_its_own_failures() -> None:
    check = checker(TYPED)
    assert check("a") == [("PGS013", "")]
    assert check({"kind": "circle", "x": 1}) == [("PGS005", "/x")]


def test_a_value_no_branch_admits_by_type_is_the_union() -> None:
    assert checker(TYPED)(7) == [("PGS019", "")]
    assert checker(UNION)(7) == [("PGS019", "")]


def test_a_discriminator_is_one_of_every_branch() -> None:
    # The string branch fixes no kind, so kind selects no branch: two object branches remain.
    schema: JsonObject = {"anyOf": [shape("a"), shape("b"), {"type": "string"}]}
    (diagnostic,) = with_schema(schema).validate({"kind": "a", "x": 1}, TEST_PATH)
    assert (diagnostic.code, diagnostic.pointer) == ("PGS019", "")
    assert diagnostic.expected == "kind: one of a, b"


def test_an_unmatched_discriminator_names_it_in_expected() -> None:
    (diagnostic,) = with_schema(UNION).validate({"kind": "triangle"}, TEST_PATH)
    assert (diagnostic.code, diagnostic.pointer) == ("PGS019", "")
    assert diagnostic.expected == "kind: one of circle, square"
    assert "'kind' is 'triangle', but must be one of circle, square" in diagnostic.message
    assert diagnostic.fix is None


def test_a_missing_discriminator_written_under_another_name_is_named_with_a_fix() -> None:
    (diagnostic,) = with_schema(UNION).validate(
        {"type": "square", "form": "circle", "side": 1}, TEST_PATH
    )
    assert diagnostic.expected == "kind: one of circle, square"
    assert "the discriminator 'kind' is missing" in diagnostic.message
    assert "'form' is not the discriminator, 'kind' is" in diagnostic.message
    assert diagnostic.fix == Fix(
        "Write 'form' as 'kind': the union is told apart by 'kind'.",
        Replacement("", {"type": "square", "kind": "circle", "side": 1}),
    )


def test_a_member_with_the_value_beside_a_wrong_discriminator_gets_no_replacement() -> None:
    (diagnostic,) = with_schema(UNION).validate({"kind": "cone", "shape": "square"}, TEST_PATH)
    assert diagnostic.fix is not None
    assert diagnostic.fix.replacement is None
    assert diagnostic.expected == "kind: one of circle, square"


def test_a_member_that_is_a_container_is_never_the_discriminator() -> None:
    (diagnostic,) = with_schema(UNION).validate({"form": ["square"]}, TEST_PATH)
    assert diagnostic.fix is None


def test_values_of_a_discriminator_that_are_not_strings_are_written_as_json() -> None:
    schema: JsonObject = {
        "anyOf": [
            {**shape("x"), "properties": {"kind": {"enum": [2, Decimal("1.5")]}}},
            {**shape("y"), "properties": {"kind": {"const": None}}},
            {**shape("z"), "properties": {"kind": {"const": True}}},
            {**shape("w"), "properties": {"kind": {"const": "10"}}},
            {**shape("v"), "properties": {"kind": {"const": Decimal("1E+400")}}},
            {**shape("u"), "properties": {"kind": {"const": [1]}}},
            {**shape("t"), "properties": {"kind": {"const": False}}},
        ]
    }
    (diagnostic,) = with_schema(schema).validate({"kind": "a"}, TEST_PATH)
    assert diagnostic.expected == "kind: one of 1.5, 10, 1E+400, 2, [1], false, null, true"


def test_a_discriminator_is_read_through_references_and_all_of() -> None:
    schema: JsonObject = {
        "anyOf": [
            {"allOf": [{"$ref": "#/$defs/Tagged"}, {"properties": {"kind": {"enum": ["a", "b"]}}}]},
            {"allOf": [{"$ref": "#/$defs/Tagged"}, {"properties": {"kind": {"const": "c"}}}]},
        ],
        "$defs": {
            "Tagged": {
                "type": "object",
                "required": ["kind"],
                "properties": {"kind": {"$ref": "#/$defs/Kind"}, "n": {"type": "integer"}},
            },
            "Kind": {"enum": ["a", "c", "d"]},
        },
    }
    check = checker(schema)
    assert check({"kind": "a", "n": "x"}) == [("PGS002", "/n")]
    (diagnostic,) = with_schema(schema).validate({"kind": "b"}, TEST_PATH)
    assert diagnostic.expected == "kind: one of a, c"


def test_a_property_two_branches_allow_one_value_of_is_no_discriminator() -> None:
    schema: JsonObject = {"anyOf": [shape("a"), shape("a", b={"type": "string"})]}
    (diagnostic,) = with_schema(schema).validate({"kind": "z"}, TEST_PATH)
    assert diagnostic.expected is ABSENT
    assert checker(schema)({"kind": "a", "b": 1}) == [("PGS019", "")]


def test_a_union_without_a_discriminator_is_reported_at_the_value() -> None:
    schema: JsonObject = {
        "anyOf": [
            {"type": "object", "required": ["a"]},
            {"type": "object", "required": ["b"]},
        ]
    }
    (diagnostic,) = with_schema(schema).validate({}, TEST_PATH)
    assert (diagnostic.code, diagnostic.pointer) == ("PGS019", "")
    assert diagnostic.expected is ABSENT


def test_a_discriminator_is_named_only_among_the_branches_that_admit_objects() -> None:
    schema: JsonObject = {"anyOf": [shape("a"), {"type": "string"}]}
    (diagnostic,) = with_schema(schema).validate({"kind": "b"}, TEST_PATH)
    assert diagnostic.code == "PGS004"
    assert diagnostic.pointer == "/kind"


def test_one_of_is_reduced_like_any_of_but_names_no_discriminator() -> None:
    schema: JsonObject = {"oneOf": [shape("a"), shape("b")]}
    check = checker(schema)
    (diagnostic,) = with_schema(schema).validate({"kind": "c"}, TEST_PATH)
    assert (diagnostic.code, diagnostic.pointer) == ("PGS018", "")
    assert diagnostic.expected is ABSENT
    assert check({"kind": "a", "x": 1}) == [("PGS005", "/x")]
    assert check("text") == [("PGS018", "")]


def test_a_one_of_with_two_matching_branches_is_reported_at_the_value() -> None:
    check = checker({"oneOf": [{"type": "integer"}, {"minimum": 0}]})
    assert check(1) == [("PGS018", "")]
    assert check(-1) == []


def test_a_union_in_a_nested_value_is_reported_there() -> None:
    check = checker({"type": "object", "properties": {"s": UNION}, "$defs": UNION["$defs"]})
    assert check({"s": {"kind": "circle", "radius": True}}) == [("PGS002", "/s/radius")]
    assert check({"s": {}}) == [("PGS019", "/s")]


# --- Manifests ----------------------------------------------------------------------------------


SKILL: JsonObject = {
    "apiVersion": "processgrid/v1alpha1",
    "kind": "Skill",
    "metadata": {"name": "measure-ph", "version": "1.0.0"},
    "spec": {
        "description": "Asks the laboratory model to measure ph.",
        "input": {"type": "object", "additionalProperties": False},
        "output": {"type": "object", "additionalProperties": False},
        "effects": ["model.invoke"],
        "connections": {"analyser": "model-provider"},
        "implementation": {
            "kind": "prompt",
            "model": {"connection": "analyser"},
            "template": "Measure ph.",
        },
    },
}


def with_spec(name: str, value: JsonValue) -> JsonObject:
    """Return the skill with the member ``name`` of its spec set to ``value``."""
    spec = SKILL["spec"]
    assert isinstance(spec, dict)
    return {**SKILL, "spec": {**spec, name: value}}


def test_a_manifest_is_validated_against_the_schema_of_its_kind() -> None:
    assert validate_manifest(SKILL, schemas=SPEC) == ()
    assert SPEC.schema_of(SKILL) == "schemas/skill.schema.json"
    wrong = with_spec("unknown", 1)
    diagnostics = validate_manifest(wrong, schemas=SPEC, source="skills/measure-ph.yaml")
    assert pairs(diagnostics) == [("PGS005", "/spec/unknown")]
    assert diagnostics[0].source == "skills/measure-ph.yaml"


def test_every_kind_of_the_envelope_has_its_schema() -> None:
    # A set made here, not the shared one, so that the kinds are read while the test runs.
    kinds = SchemaSet(FILES).kinds
    assert kinds["EvalSuite"] == "schemas/eval-suite.schema.json"
    assert kinds["Process"] == "schemas/process.schema.json"
    assert len(kinds) == 9


@pytest.mark.parametrize(
    "document",
    [[], "Skill", None, {"kind": "Robot"}, {"kind": 7}, {}],
)
def test_a_document_of_no_kind_is_validated_against_the_envelope(document: JsonValue) -> None:
    assert SPEC.schema_of(document) == ENVELOPE
    assert validate_manifest(document, schemas=SPEC)


def test_a_document_nested_too_deeply_is_reported_not_raised() -> None:
    deep: JsonValue = {"type": "string"}
    for _ in range(400):
        deep = {"type": "array", "items": deep}
    manifest = with_spec("input", deep)
    diagnostics = validate_manifest(manifest, schemas=SPEC)
    assert pairs(diagnostics) == [("PGS099", "")]
    assert TOO_DEEP in diagnostics[0].message


# --- Type positions -----------------------------------------------------------------------------

TYPE: JsonObject = {"$ref": "https://processgrid.ai/spec/schemas/common/type-reference.schema.json"}


def positions(schema: JsonObject, instance: JsonValue, **more: JsonValue) -> tuple[str, ...]:
    return with_schema(schema, **more).type_positions(instance, TEST_PATH)


def test_the_type_positions_of_a_manifest_are_found_where_its_kind_puts_them() -> None:
    assert SPEC.type_positions(SKILL, SPEC.schema_of(SKILL)) == ("/spec/input", "/spec/output")
    environment: JsonObject = {"apiVersion": "processgrid/v1alpha1", "kind": "Environment"}
    environment |= {"metadata": {"name": "bench"}, "spec": {}}
    assert SPEC.type_positions(environment, SPEC.schema_of(environment)) == ()


def test_a_type_position_is_found_under_properties_and_additional_properties() -> None:
    schema: JsonObject = {
        "type": "object",
        "properties": {"plain": {"type": "object"}, "typed": TYPE},
        "additionalProperties": TYPE,
    }
    instance: JsonValue = {"plain": {}, "typed": {}, "a/b": {}, "c~d": {}}
    assert positions(schema, instance) == ("/typed", "/a~1b", "/c~0d")
    assert positions({"properties": {"typed": TYPE}}, {"other": {}}) == ()
    assert positions({"properties": {"typed": TYPE}}, "typed") == ()


def test_a_type_position_is_found_in_items_and_through_references() -> None:
    schema: JsonObject = {"$defs": {"types": {"type": "array", "items": TYPE}}}
    schema |= {"type": "object", "properties": {"list": {"$ref": "#/$defs/types"}}}
    assert positions(schema, {"list": [{}, {}]}) == ("/list/0", "/list/1")
    assert positions({"items": TYPE}, {"0": {}}) == ()
    assert positions({"items": {"properties": {"t": TYPE}}}, [{"t": {}}, {}]) == ("/0/t",)
    beside: JsonObject = {"$ref": "#/$defs/open", "properties": {"t": TYPE}}
    beside |= {"$defs": {"open": {"type": "object", "properties": {"u": TYPE}}}}
    assert positions(beside, {"t": {}, "u": {}}) == ("/u", "/t")


def test_a_branch_of_a_union_counts_only_where_the_value_is_valid_under_it() -> None:
    branch_a: JsonObject = {"type": "object", "properties": {"k": {"const": "a"}, "t": TYPE}}
    branch_b: JsonObject = {"type": "object", "properties": {"k": {"const": "b"}, "t": {}}}
    schema: JsonObject = {"anyOf": [branch_a, branch_b, True]}
    assert positions(schema, {"k": "a", "t": {}}) == ("/t",)
    assert positions(schema, {"k": "b", "t": {}}) == ()


def test_a_branch_of_a_union_is_validated_with_its_own_references() -> None:
    schema: JsonObject = {
        "$defs": {"a": {"const": "a"}},
        "anyOf": [{"properties": {"k": {"$ref": "#/$defs/a"}, "t": TYPE}}],
    }
    assert positions(schema, {"k": "a", "t": {}}) == ("/t",)
    assert positions(schema, {"k": "b", "t": {}}) == ()


def test_the_types_of_a_manifest_are_checked_at_their_positions() -> None:
    assert check_types(SKILL, schemas=SPEC) == ()
    wrong = with_spec("output", {"type": "string", "minLength": 3, "maxLength": 2})
    found = check_types(wrong, schemas=SPEC, source="skills/measure-ph.yaml")
    assert pairs(found) == [("PGV010", "/spec/output")]
    assert found[0].source == "skills/measure-ph.yaml"
    nested = with_spec(
        "input",
        {
            "type": "object",
            "properties": {"n": {"type": "integer", "const": "x"}},
            "additionalProperties": False,
        },
    )
    assert pairs(check_types(nested, schemas=SPEC)) == [
        ("PGV009", "/spec/input/properties/n/const")
    ]


# --- The data the schemas come from -------------------------------------------------------------


@pytest.mark.parametrize("missing", [TABLE, INDEX, ENVELOPE, TYPE_REFERENCE])
def test_a_missing_file_is_refused(missing: str) -> None:
    with pytest.raises(ValueError, match=missing):
        SchemaSet({path: value for path, value in FILES.items() if path != missing})


@pytest.mark.parametrize(
    ("path", "value", "message"),
    [
        ("t/x.schema.json", [], "not an object with an \\$id"),
        ("t/x.schema.json", {"type": "string"}, "not an object with an \\$id"),
        (INDEX, [], "malformed"),
        (INDEX, {"skill": "nowhere.json"}, "no schema of the kind Skill"),
        (ENVELOPE, {"$id": "https://example.test/e"}, "malformed"),
    ],
)
def test_malformed_schemas_are_refused(path: str, value: JsonValue, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        SchemaSet({**FILES, path: value})


def test_the_message_of_a_malformed_index_is_whole() -> None:
    with pytest.raises(ValueError, match=r"^the index or the kinds of the envelope are malformed$"):
        SchemaSet({**FILES, INDEX: []})


@pytest.mark.parametrize(
    ("table", "message"),
    [
        ([], "not an object"),
        ({"keywords": {}}, "no keywords or no codes"),
        ({"keywords": [], "codes": {}}, "no keywords or no codes"),
        ({"keywords": {}, "codes": {"PGS001": {}}}, "PGS001 of the table has no title"),
        ({"keywords": {}, "codes": {"PGS001": 1}}, "PGS001 of the table has no title"),
        ({"keywords": {"type": 1}, "codes": {}}, "names a code"),
        ({"keywords": {"type": "PGS002"}, "codes": {}}, "names a code"),
        ({"keywords": {}, "codes": {"PGS001": {"title": "t"}}}, "fallback"),
        ({"keywords": {}, "codes": {}, "fallback": "PGS099"}, "fallback"),
    ],
)
def test_a_malformed_table_is_refused(table: JsonValue, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        DiagnosticTable.of(table)


@pytest.mark.parametrize(
    ("table", "message"),
    [
        ([], "the table of schema diagnostics is not an object"),
        ({"keywords": {}}, "the table of schema diagnostics has no keywords or no codes"),
        (
            {"keywords": {"type": 1}, "codes": {}},
            "a keyword of the table names a code that it does not define",
        ),
        (
            {"keywords": {}, "codes": {}, "fallback": "PGS099"},
            "the fallback of the table is not a code that it defines",
        ),
    ],
)
def test_the_message_of_a_malformed_table_is_whole(table: JsonValue, message: str) -> None:
    with pytest.raises(ValueError, match=f"^{message}$"):
        DiagnosticTable.of(table)


def test_the_table_gives_the_code_of_a_keyword_and_the_fallback() -> None:
    table = DiagnosticTable.of(FILES[TABLE])
    assert table.code_for("required") == "PGS001"
    assert table.code_for("unknownKeyword") == "PGS099"
    assert table.fallback == "PGS099"
    assert table.titles["PGS019"] == "Value does not match any of the alternatives"


def test_an_object_the_validator_reports_is_an_object() -> None:
    assert as_object({"a": 1}) == {"a": 1}
    with pytest.raises(TypeError, match=r"^the validator reported an object where it had none$"):
        as_object([])
    assert as_array([1]) == [1]
    with pytest.raises(TypeError, match=r"^the validator reported an array where it had none$"):
        as_array({})


def test_data_inside_a_schema_is_not_read_as_schemas() -> None:
    check = checker(
        {
            "type": "object",
            "properties": {
                "e": {"enum": [False, {"a": False}]},
                "c": {"const": {"properties": False, "items": [False]}},
            },
        }
    )
    assert check({"e": False, "c": {"properties": False, "items": [False]}}) == []
    assert check({"e": {"a": False}}) == []
    assert check({"e": True}) == [("PGS003", "/e")]


def test_a_manifest_whose_kind_is_not_a_name_has_the_envelope_as_its_schema() -> None:
    assert SPEC.schema_of({"kind": ["Skill"]}) == ENVELOPE
    assert SPEC.schema_of({"kind": 1}) == ENVELOPE
    assert SPEC.schema_of([]) == ENVELOPE


def detail(schema: JsonObject, value: JsonValue) -> list[str]:
    """Return the messages of the diagnostics of ``value``, each without the title of its code."""
    return [d.message.split(": ", 1)[1] for d in with_schema(schema).validate(value, TEST_PATH)]


@pytest.mark.parametrize(
    ("schema", "value", "message"),
    [
        ({"multipleOf": Decimal("0.5")}, Decimal("0.7"), "0.7 is not a multiple of 0.5"),
        ({"pattern": "^a"}, "b", '"b" does not match the pattern "^a"'),
        ({"format": "date"}, "x", '"x" is not of the format "date"'),
        ({"properties": {"a": False}}, {"a": 1}, "no value is allowed here"),
        ({"type": "string"}, 1, '1 is not of type "string"'),
        ({"type": ["string", "null"]}, Decimal("1.5"), '1.5 is not of type ["string", "null"]'),
        ({"enum": ["a", None, True]}, False, 'false is not one of ["a", null, true]'),
        ({"const": {"a": [1]}}, {"a": [2]}, '{"a": [2]} is not {"a": [1]}'),
        ({"minimum": 2}, 1, "1 is less than the minimum 2"),
        ({"maximum": 2}, 3, "3 is greater than the maximum 2"),
        ({"exclusiveMinimum": 2}, 2, "2 is not greater than 2"),
        ({"exclusiveMaximum": 2}, 2, "2 is not less than 2"),
        ({"minLength": 2}, "a", '"a" has fewer than 2 characters'),
        ({"maxLength": 1}, "ab", '"ab" has more than 1 characters'),
        ({"minItems": 1}, [], "[] has fewer than 1 items"),
        ({"maxItems": 0}, [1], "[1] has more than 0 items"),
        ({"minProperties": 1}, {}, "{} has fewer than 1 members"),
        ({"maxProperties": 0}, {"a": 1}, '{"a": 1} has more than 0 members'),
        ({"uniqueItems": True}, [1, 1], "[1, 1] has items that are equal"),
        ({"not": {"type": "string"}}, "a", '"a" is valid under a schema that it must not be'),
        (
            {"anyOf": [{"minimum": 2}, {"maximum": 0}]},
            1,
            "1 is valid under none of the alternatives",
        ),
        (
            {"oneOf": [{"minimum": 2}, {"maximum": 0}]},
            1,
            "1 is valid under none of the alternatives",
        ),
        (
            {"oneOf": [{"minimum": 0}, {"maximum": 2}]},
            1,
            "1 is valid under more than one of the alternatives",
        ),
        ({"contains": {"type": "string"}}, [1], "[1] has too few or too many items that match"),
        (
            {"dependentRequired": {"a": ["b"]}},
            {"a": 1},
            '{"a": 1} lacks a member that another of its members requires',
        ),
        (
            {"required": ["a", "b", "c"]},
            {"b": 1},
            'the required members ["a", "c"] are missing',
        ),
        ({"additionalProperties": False}, {"b": 1, "a": 2}, '"a"'),
        (
            {"unevaluatedProperties": False},
            {"a": 1},
            '{"a": 1} does not satisfy unevaluatedProperties',
        ),
    ],
)
def test_each_message_tells_what_is_wrong_with_values_as_json(
    schema: JsonObject, value: JsonValue, message: str
) -> None:
    assert detail(schema, value)[0] == message


def test_a_member_that_is_not_allowed_is_named_in_each_message() -> None:
    assert detail({"additionalProperties": False}, {"b": 1, "a": 2}) == ['"a"', '"b"']


def test_a_number_of_any_size_is_validated_and_written() -> None:
    huge = 10**5000
    assert detail({"type": "string"}, huge) == [f'{shown(huge)} is not of type "string"']
    assert detail({"maximum": 1}, huge)[0].startswith("1" + "0" * 98 + "\u2026 is greater")
    assert detail({"type": "integer"}, huge) == []


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (None, "null"),
        (list[JsonValue]([[[[[]]]]]) * 30, "[" + "[[[[]]]], " * 9 + "[[[[]]]]\u2026"),
        (True, "true"),
        (False, "false"),
        (0, "0"),
        (-12, "-12"),
        (Decimal("1.50"), "1.50"),
        (Decimal("1E+2"), "1E+2"),
        ('a"\n\u00e9', '"a\\"\\n\u00e9"'),
        ("\ud800", '"\\ud800"'),
        ([], "[]"),
        ({}, "{}"),
        ([1, [2, {"a": None}]], '[1, [2, {"a": null}]]'),
        ({"b": 1, "a": [True]}, '{"b": 1, "a": [true]}'),
        ("x" * 98, '"' + "x" * 98 + '"'),
        ("x" * 99, '"' + "x" * 98 + "\u2026"),
    ],
)
def test_a_value_is_shown_as_json_cut_to_a_length(value: JsonValue, text: str) -> None:
    assert shown(value) == text
    assert len(shown(value)) <= SHOWN


def test_what_lies_past_the_cut_is_never_read() -> None:
    # A value that is not JSON data cannot be written: it is reached only if the rest is read.
    unwritable = cast("JsonValue", object())  # a stand-in that writing would refuse
    assert shown(["x" * SHOWN, unwritable]) == '["' + "x" * (SHOWN - 3) + "\u2026"
    # Cut where the pieces together pass the length, though no piece does alone.
    half = "x" * (SHOWN // 2)
    assert shown([half, half, unwritable]) == f'["{half}", "{half[: SHOWN // 2 - 7]}\u2026'

    with pytest.raises(TypeError):
        shown(["x", unwritable])


def test_a_deep_value_is_shown_without_reading_it_all() -> None:
    deep: JsonValue = []
    for _ in range(100_000):
        deep = [deep]
    assert shown(deep) == "[" * 99 + "\u2026"


def test_a_false_schema_in_a_list_or_a_map_of_schemas_is_marked() -> None:
    check = checker({"allOf": [{"properties": {"a": False}}], "$defs": {"F": False}})
    assert check({"a": 1}) == [("PGS099", "/a")]
    assert checker({"allOf": [False]})(1) == [("PGS099", "")]


def test_a_failure_under_property_names_inside_items_is_reported_at_the_object() -> None:
    check = checker(
        {"type": "array", "items": {"type": "object", "propertyNames": {"maxLength": 1}}}
    )
    assert check([{"ab": 1}]) == [("PGS006", "/0")]
    assert checker({"propertyNames": {"maxLength": 1}})({"ab": 1}) == [("PGS006", "")]


def test_a_union_whose_admitting_branches_are_ruled_out_names_no_discriminator() -> None:
    schema: JsonObject = {
        "anyOf": [
            shape("a"),
            {"type": "array", "properties": {"kind": {"const": "b"}}, "required": ["kind"]},
        ]
    }
    (diagnostic,) = with_schema(schema).validate({"kind": "c"}, TEST_PATH)
    assert diagnostic.expected is ABSENT
    none_admit = with_schema({"anyOf": [{"type": "string"}, {"type": "number"}]})
    (diagnostic,) = none_admit.validate({}, TEST_PATH)
    assert diagnostic.expected is ABSENT


def test_an_array_or_object_is_never_taken_for_a_misnamed_discriminator() -> None:
    schema: JsonObject = {
        "anyOf": [
            {**shape("x"), "properties": {"kind": {"const": [1]}}},
            {**shape("y"), "properties": {"kind": {"const": [2]}}},
        ]
    }
    (diagnostic,) = with_schema(schema).validate({"tag": [1]}, TEST_PATH)
    assert diagnostic.fix is None


def test_additional_properties_without_declared_properties() -> None:
    check = checker({"additionalProperties": False})
    assert check({"a": 1}) == [("PGS005", "/a")]


def test_the_values_left_to_a_property_are_narrowed_by_each_part() -> None:
    def nowhere(_schema: JsonObject) -> JsonValue | None:
        return None

    assert _fixed_values({"enum": ["a", "b"], "const": "a"}, nowhere) == ["a"]
    assert _fixed_values({"const": "a", "enum": ["a", "b"]}, nowhere) == ["a"]
    assert _fixed_values({"enum": ["a"], "allOf": [{"const": "x"}]}, nowhere) == []
    assert _fixed_values({"type": "string"}, nowhere) is None


def test_a_cycle_of_inclusions_ends() -> None:
    cycle: JsonObject = {"$ref": "#"}
    member: JsonObject = {"allOf": [cycle]}
    assert list(_included(cycle, lambda _schema: cycle)) == [cycle]
    assert list(_included(member, lambda _schema: None)) == [member, cycle]
    assert list(_included(member, lambda _schema: member)) == [member, cycle]


# --- Schemas that do not decide or forbid everything --------------------------------------------


def test_a_not_of_the_empty_schema_object_is_a_false_schema() -> None:
    check = checker(
        {
            "type": "object",
            "properties": {"a": {"not": {}}, "b": {"not": True}, "c": {"not": {"type": "string"}}},
        }
    )
    assert check({"a": 1}) == [("PGS099", "/a")]
    # Only the empty object takes the fallback code: a not of true keeps the code of not, as
    # the table of locations of the diagnostics gives it.
    assert check({"b": [1]}) == [("PGS020", "/b")]
    assert checker({"not": True})(1) == [("PGS020", "")]
    assert checker({"not": {}})(1) == [("PGS099", "")]
    # A not of any other schema keeps its own code.
    assert check({"c": "x"}) == [("PGS020", "/c")]
    assert check({}) == []
    # Under propertyNames it is a failure of the name, like any other.
    assert checker({"propertyNames": {"not": {}}})({"a": 1}) == [("PGS006", "")]


def undecided(schema: JsonObject, value: JsonValue, **more: JsonValue) -> None:
    diagnostics = with_schema(schema, **more).validate(value, TEST_PATH)
    assert pairs(diagnostics) == [("PGS021", "")]
    assert diagnostics[0].message == f"Schema reference could not be resolved: {UNRESOLVED}"


@pytest.mark.parametrize(
    "schema",
    [
        {"$ref": "#/$defs/missing"},
        {"$ref": "elsewhere.schema.json"},
        {"$ref": "#nowhere"},
        {"$dynamicRef": "#nowhere"},
        # One diagnostic at the root, whatever else the document gets wrong.
        {"type": "object", "required": ["z"], "properties": {"a": {"$ref": "#/$defs/missing"}}},
        {"type": "array", "items": {"$ref": "#/$defs/missing"}},
    ],
)
def test_a_reference_that_cannot_be_resolved_leaves_the_document_undecided(
    schema: JsonObject,
) -> None:
    undecided(schema, {"a": 1} if schema.get("type") == "object" else [1])


@pytest.mark.parametrize(
    "schema",
    [
        {"$ref": "#"},
        {"$ref": "#/$defs/a", "$defs": {"a": {"$ref": "#/$defs/b"}, "b": {"$ref": "#/$defs/a"}}},
        # The chain may hold other keywords and reach the cycle from outside it.
        {
            "properties": {"a": {"$ref": "#/$defs/a"}},
            "$defs": {"a": {"$ref": "#/$defs/b", "type": "string"}, "b": {"$ref": "#/$defs/b"}},
        },
        # A cycle under a keyword of one schema, and in a list of schemas.
        {"properties": {"a": {"not": {"$ref": "#/properties/a/not"}}}},
        {"allOf": [{"$ref": "#/allOf/0"}]},
    ],
)
def test_references_that_lead_on_for_ever_leave_the_document_undecided(
    schema: JsonObject,
) -> None:
    undecided(schema, {"a": 1})


def test_a_cycle_across_schemas_leaves_the_document_undecided() -> None:
    other: JsonObject = {"$id": "https://example.test/t/other.schema.json", "$ref": TEST_ID}
    undecided({"$ref": "other.schema.json"}, 1, other=other)


def test_a_reference_that_is_not_reached_decides_nothing() -> None:
    check = checker(
        {
            "type": "object",
            "properties": {
                "a": {"$ref": "#/$defs/missing"},
                "b": {"$ref": "#/$defs/loop"},
                "n": {"type": "integer"},
            },
            "$defs": {"loop": {"$ref": "#/$defs/loop"}},
        }
    )
    assert check({"n": "x"}) == [("PGS002", "/n")]
    assert check({}) == []


def test_a_reference_that_cannot_be_resolved_is_no_evidence_of_a_discriminator() -> None:
    kind: JsonObject = {"$ref": "#/$defs/missing"}
    tagged: JsonObject = {"type": "object", "required": ["kind"], "properties": {"kind": kind}}
    check = checker({"anyOf": [tagged, {"type": "array"}]})
    # The member is missing: the validation never follows the reference, and the failure it found
    # is reduced as it is, without the reference read for a discriminator.
    assert check({}) == [("PGS001", "")]
    # The member is there: the validation follows the reference and leaves the document undecided.
    assert check({"kind": "a"}) == [("PGS021", "")]
    assert check([]) == []
    # Beside a branch that fixes the member, and one whose reference leads on for ever: no branch
    # is ruled out, and no discriminator is found, so the union is reported at the value.
    fixed: JsonObject = {
        "type": "object",
        "required": ["kind"],
        "properties": {"kind": {"const": "b"}},
    }
    loop: JsonObject = {"$ref": "#/$defs/loop"}
    looped: JsonObject = {"type": "object", "required": ["kind"], "properties": {"kind": loop}}
    schema: JsonObject = {"anyOf": [tagged, fixed, looped], "$defs": {"loop": loop}}
    assert checker(schema)({}) == [("PGS019", "")]


def test_a_branch_of_a_union_left_undecided_holds_no_type_position() -> None:
    missing: JsonObject = {"properties": {"k": {"$ref": "#/$defs/missing"}, "t": TYPE}}
    loop: JsonObject = {"properties": {"k": {"$ref": "#/$defs/loop"}, "t": TYPE}}
    schema: JsonObject = {"anyOf": [{"properties": {"t": {}}}, missing, loop]}
    schema["$defs"] = {"loop": {"$ref": "#/$defs/loop"}}
    assert checker(schema)({"k": 1, "t": {}}) == []
    assert positions(schema, {"k": 1, "t": {}}) == ()
    # The schema of a member that patternProperties admits is not the additional one.
    beside: JsonObject = {"patternProperties": {"^t": TYPE}}
    beside["additionalProperties"] = {"$ref": "#/$defs/missing"}
    assert checker(beside)({"t": {}}) == []
    assert positions(beside, {"t": {}}) == ()


def test_recursion_through_a_schema_is_not_an_endless_reference() -> None:
    check = checker(
        {
            "$ref": "#/$defs/tree",
            "$defs": {
                "tree": {"type": "array", "items": {"$ref": "#/$defs/tree"}},
            },
        }
    )
    assert check([[], [[]]]) == []
    assert check([[1]]) == [("PGS002", "/0/0")]
    # A chain that ends at a boolean schema ends.
    chain = checker({"$ref": "#/$defs/t", "$defs": {"t": {"$ref": "#/$defs/yes"}, "yes": True}})
    assert chain(1) == []


def test_data_that_looks_like_a_reference_is_never_followed_or_changed() -> None:
    loop: JsonObject = {"$ref": "#/properties/c/const"}
    inner: JsonObject = {"$ref": "#/properties/d/const/x"}
    listed: JsonObject = {"$ref": "#/properties/e/enum/0"}
    check = checker(
        {
            "type": "object",
            "properties": {
                "c": {"const": loop},
                "d": {"const": {"x": inner}},
                "e": {"enum": [listed]},
            },
        }
    )
    assert check({"c": {"$ref": "#/properties/c/const"}}) == []
    assert check({"d": {"x": {"$ref": "#/properties/d/const/x"}}}) == []
    assert check({"e": {"$ref": "#/properties/e/enum/0"}}) == []
    assert check({"c": 1}) == [("PGS004", "/c")]


# --- Values against the types of manifests ------------------------------------------------------

TYPE_URI = "https://package.invalid/lab/connections/a.yaml"


def test_a_value_is_validated_against_a_type_and_the_files_it_refers_to() -> None:
    schema: JsonValue = {
        "type": "object",
        "properties": {
            "unit": {"type": "string"},
            "port": {"$ref": "#/$defs/Port"},
            "kind": {"$ref": "../types/k.schema.json#/$defs/Kind"},
        },
        "required": ["unit"],
        "additionalProperties": False,
        "$defs": {"Port": {"type": "integer", "maximum": 9}},
    }
    documents: dict[str, JsonValue] = {
        TYPE_URI: schema,
        "https://package.invalid/lab/types/k.schema.json": {"$defs": {"Kind": {"enum": ["a"]}}},
    }
    assert SPEC.validate_value({"unit": "u", "port": 9, "kind": "a"}, documents, TYPE_URI) == ()
    found = SPEC.validate_value({"port": 10, "kind": "b", "x": 1}, documents, TYPE_URI)
    assert found is not None
    assert pairs(found) == [
        ("PGS001", ""),
        ("PGS003", "/kind"),
        ("PGS016", "/port"),
        ("PGS005", "/x"),
    ]
    assert all(d.source is None for d in found)


def test_a_boolean_type_admits_everything_or_nothing() -> None:
    assert SPEC.validate_value({"a": 1}, {TYPE_URI: True}, TYPE_URI) == ()
    assert pairs(SPEC.validate_value(1, {TYPE_URI: False}, TYPE_URI) or ()) == [("PGS099", "")]


def test_a_validation_that_cannot_be_decided_has_no_diagnostics() -> None:
    missing: JsonValue = {"$ref": "other.schema.json"}
    assert SPEC.validate_value(1, {TYPE_URI: missing}, TYPE_URI) is None
    assert SPEC.validate_value(1, {TYPE_URI: 3}, TYPE_URI) is None
    looping: JsonValue = {"$defs": {"A": {"$ref": "#/$defs/A"}}, "$ref": "#/$defs/A"}
    assert SPEC.validate_value(1, {TYPE_URI: looping}, TYPE_URI) is None
    # A pattern whose program is beyond the bound of the engine: portable, but not matched here.
    beyond: JsonValue = {"type": "string", "pattern": f"(?:ab){{{MAX_PROGRAM // 2 + 1}}}"}
    assert SPEC.validate_value("ab", {TYPE_URI: beyond}, TYPE_URI) is None
    within: JsonValue = {"type": "string", "pattern": f"(?:ab){{{MAX_PROGRAM // 2}}}"}
    assert pairs(SPEC.validate_value("ab", {TYPE_URI: within}, TYPE_URI) or ()) != []


def test_a_union_of_a_type_is_reduced_by_its_discriminator() -> None:
    union: JsonValue = {
        "anyOf": [{"$ref": "#/$defs/A"}, {"$ref": "#/$defs/B"}],
        "$defs": {
            "A": {
                "type": "object",
                "properties": {"kind": {"const": "a"}, "n": {"type": "integer"}},
                "required": ["kind"],
                "additionalProperties": False,
            },
            "B": {
                "type": "object",
                "properties": {"kind": {"const": "b"}, "s": {"$ref": "#/$defs/missing"}},
                "required": ["kind", "s"],
                "additionalProperties": False,
            },
        },
    }
    found = SPEC.validate_value({"kind": "a", "n": "x"}, {TYPE_URI: union}, TYPE_URI)
    assert pairs(found or ()) == [("PGS002", "/n")]
