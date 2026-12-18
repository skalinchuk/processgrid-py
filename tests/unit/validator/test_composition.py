"""Types composed from the types of several documents, and from the schemas of the specification."""

from processgrid import _spec
from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.schema.types import Type
from processgrid.core.validator.composition import Composer, compose, references, rewrite, spec_type


def renamed(reference: str) -> str:
    return reference.upper()


def test_only_the_keywords_that_hold_schemas_are_rewritten() -> None:
    schema: JsonObject = {
        "$id": "https://example.com/vial",
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$defs": {"id": {"type": "string"}},
        "type": "object",
        "properties": {"a": {"$ref": "#/$defs/id"}, "$ref": {"type": "string"}},
        "required": ["a"],
        "additionalProperties": {"$ref": "#/$defs/id"},
        "propertyNames": {"$ref": "#/$defs/id"},
        "anyOf": [{"$ref": "#/$defs/id"}, True],
        "oneOf": [{"$ref": "#/$defs/id"}],
        "prefixItems": [{"$ref": "#/$defs/id"}],
        "items": {"$ref": "#/$defs/id"},
        "enum": [{"$ref": "#/$defs/id"}],
        "const": {"$ref": "#/$defs/id"},
        "description": "A vial.",
    }
    ref: JsonObject = {"$ref": "#/$DEFS/ID"}
    assert rewrite(schema, renamed) == {
        "type": "object",
        "properties": {"a": ref, "$ref": {"type": "string"}},
        "required": ["a"],
        "additionalProperties": ref,
        "propertyNames": ref,
        "anyOf": [ref, True],
        "oneOf": [ref],
        "prefixItems": [ref],
        "items": ref,
        "enum": [{"$ref": "#/$defs/id"}],
        "const": {"$ref": "#/$defs/id"},
        "description": "A vial.",
    }
    data: JsonObject = {"anyOf": "not a list", "properties": [], "$defs": True}
    assert rewrite(data, renamed) == data
    assert rewrite(True, renamed) is True


def test_the_references_of_a_schema_skip_what_is_no_schema() -> None:
    odd: JsonValue = {"properties": 1, "anyOf": 1, "items": 1, "$ref": 2, "const": {"$ref": "x"}}
    assert list(references(odd)) == []
    assert list(references([])) == []
    names: JsonValue = {"propertyNames": {"$ref": "n.schema.json"}, "oneOf": [{"$ref": "#/x"}]}
    assert list(references(names, "/t")) == [
        ("/t/propertyNames/$ref", "n.schema.json"),
        ("/t/oneOf/0/$ref", "#/x"),
    ]
    # From the root of the document unless another place is given.
    assert list(references({"$ref": "#/x"})) == [("/$ref", "#/x")]


def test_each_document_brings_its_definitions_under_a_prefix_of_its_own() -> None:
    first: JsonObject = {"$defs": {"id": {"type": "string"}}, "$ref": "#/$defs/id"}
    second: JsonObject = {"$defs": {"id": {"type": "integer"}}, "items": {"$ref": "#/$defs/id"}}

    def build(composer: Composer) -> JsonValue:
        return {
            "anyOf": [
                composer.embed(Type(first)),
                composer.embed(Type(second, "/items")),
                composer.embed(Type(first)),
                composer.embed(Type(True)),
            ]
        }

    assert compose(build).document == {
        "anyOf": [
            {"$ref": "#/$defs/t0.id"},
            {"$ref": "#/$defs/t1.id"},
            {"$ref": "#/$defs/t0.id"},
            True,
        ],
        "$defs": {"t0.id": {"type": "string"}, "t1.id": {"type": "integer"}},
    }
    assert compose(lambda composer: composer.embed(Type({"type": "string"}))).document == {
        "type": "string"
    }
    assert compose(lambda composer: True).document is True


def test_a_schema_of_the_specification_carries_every_schema_it_reaches() -> None:
    schemas = _spec.schema_set()
    run_id = spec_type(schemas, "schemas/common/run.schema.json", "/$defs/runId")
    assert (
        run_id.document
        == Type(schemas.schemas["schemas/common/run.schema.json"], "/$defs/runId").schema
    )
    error = spec_type(schemas, "schemas/common/run.schema.json", "/$defs/error")
    document = error.document
    assert isinstance(document, dict)
    definitions = document["$defs"]
    assert isinstance(definitions, dict)
    assert sorted(definitions) == [f"s{n}" for n in range(len(definitions))]
    assert document["required"] == ["type"]
