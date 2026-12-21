"""The functions for tools that judge manifests: the formats of the conformance cases."""

from copy import deepcopy

import pytest

from processgrid import checking
from processgrid.core._json import JsonObject, JsonValue

INPUT: JsonObject = {
    "type": "object",
    "properties": {"n": {"type": "integer"}, "note": {"type": "string"}},
    "required": ["n"],
    "additionalProperties": False,
}


def process(output: JsonValue) -> JsonObject:
    """Return a process whose one step ends it with ``output``."""
    return {
        "apiVersion": "processgrid/v1alpha1",
        "kind": "Process",
        "metadata": {"name": "count", "version": "1.0.0"},
        "spec": {
            "input": deepcopy(INPUT),
            "output": {"type": "integer"},
            "start": "done",
            "steps": {"done": {"kind": "end", "output": output}},
        },
    }


def diagnostics(found: JsonObject) -> list[JsonObject]:
    """Return the diagnostics of an output, each an object."""
    listed = found["diagnostics"]
    assert isinstance(listed, list)
    return [each for each in listed if isinstance(each, dict)]


def variable(schema: JsonValue, value: JsonValue) -> JsonObject:
    return {"type": schema, "value": value}


def test_a_valid_package_has_no_diagnostics() -> None:
    given: JsonObject = {"manifests": {"count.yaml": process("${ input.n + 1 }")}}
    assert checking.validate(given) == {"outcome": "valid", "diagnostics": []}


def test_a_diagnostic_is_in_the_format_of_the_specification() -> None:
    given: JsonObject = {"manifests": {"count.yaml": process("${ input.m }")}}
    found = checking.validate(given)
    assert found["outcome"] == "invalid"
    [diagnostic] = diagnostics(found)
    assert (diagnostic["code"], diagnostic["source"]) == ("PGX202", "count.yaml")
    assert diagnostic["pointer"] == "/spec/steps/done/output"


def test_a_warning_alone_leaves_a_package_valid() -> None:
    """The ends of a map's body give records of no common shape: its result has no type."""
    body: JsonObject = {
        "start": "route",
        "steps": {
            "route": {
                "kind": "branch",
                "cases": [{"when": "${ n > 1 }", "next": "many"}],
                "default": "one",
            },
            "many": {"kind": "end", "output": {"grams": 1}},
            "one": {"kind": "end", "output": {"label": "one"}},
        },
    }
    each: JsonObject = {"kind": "map", "items": "${ [input.n] }", "as": "n", "concurrency": 1}
    each["body"] = body
    manifest = process(1)
    assert isinstance(manifest["spec"], dict)
    manifest["spec"]["start"] = "each"
    manifest["spec"]["steps"] = {
        "each": {**each, "next": "done"},
        "done": {"kind": "end", "output": 1},
    }
    found = checking.validate({"manifests": {"count.yaml": manifest}})
    codes = [(each["code"], each["severity"]) for each in diagnostics(found)]
    assert (found["outcome"], codes) == ("valid", [("PGV024", "warning")])


@pytest.mark.parametrize(
    ("expression", "variables", "expected"),
    [
        ("n + 1", {"n": variable({"type": "integer"}, 2)}, {"outcome": "value", "value": 3}),
        ("n / 0", {"n": variable({"type": "integer"}, 2)}, {"outcome": "evaluation-error"}),
        ("n +", {}, {"outcome": "type-error"}),
        ("m", {}, {"outcome": "type-error"}),
    ],
)
def test_an_expression_is_checked_and_evaluated(
    expression: str, variables: JsonObject, expected: JsonObject
) -> None:
    found = checking.evaluate({"language": "cel", "expression": expression, "variables": variables})
    assert {name: found[name] for name in expected} == expected
    if found["outcome"] == "value":
        assert found["type"] == {"type": "integer"}
    else:
        assert found["diagnostics"]


def test_an_absent_value_has_a_type() -> None:
    note: JsonObject = {"type": "object", "properties": {"text": {"type": "string"}}}
    given: JsonObject = {
        "language": "cel",
        "expression": "${ x.text }",
        "form": "member",
        "variables": {"x": variable(note, {})},
    }
    assert checking.evaluate(given) == {"outcome": "absent", "type": {"type": "string"}}


@pytest.mark.parametrize(
    ("given", "message"),
    [
        ([], "the given of an expression case is not an object"),
        ({"language": "jsonata", "expression": "1"}, "'jsonata' is not known"),
        ({"language": "cel", "expression": "1", "form": "template"}, "'template' is not one of"),
        ({"language": "cel", "expression": 1}, "the expression is not a string"),
        ({"language": "cel", "expression": "1", "variables": []}, "the variables is not an"),
        ({"language": "cel", "expression": "x", "variables": {"x": 1}}, "the variable x is not"),
        ({"language": "cel", "expression": "x", "variables": {"x": {"value": 1}}}, "lacks its"),
        ({"language": "cel", "expression": "x", "variables": {"x": {"type": {}}}}, "lacks its"),
    ],
)
def test_an_expression_case_that_its_format_rejects(given: JsonValue, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        checking.evaluate(given)


def test_a_validation_case_that_its_format_rejects() -> None:
    with pytest.raises(ValueError, match="the given of a validation case is not an object"):
        checking.validate([])
    with pytest.raises(ValueError, match="not an object"):
        checking.scopes({"manifests": []})


def test_the_scope_of_each_place_is_that_of_validation() -> None:
    steps: JsonObject = {
        "check": {
            "kind": "branch",
            "cases": [{"when": "${ input.n > 1 }", "next": "done"}],
            "default": "done",
        },
        "done": {"kind": "end", "output": "${ input.n }"},
    }
    manifest = process(None)
    assert isinstance(manifest["spec"], dict)
    manifest["spec"] |= {"start": "check", "steps": steps}
    found = checking.scopes(
        {"manifests": {"count.yaml": manifest, "bad.yaml": {"kind": "Process"}}}
    )
    assert [(each["pointer"], each["requires"], each["form"]) for each in found] == [
        ("/spec/steps/check/cases/0/when", "bool", "manifest-string"),
        ("/spec/steps/done/output", None, "manifest-string"),
    ]
    assert [each["manifest"] for each in found] == ["count.yaml", "count.yaml"]
    variables = found[1]["variables"]
    assert isinstance(variables, dict)
    assert variables["input"] == INPUT
    assert set(variables) == {"input", "steps"}


def test_a_variable_of_unknown_type_accepts_every_value() -> None:
    """The input type refers to a definition that is not there (``PGV006``)."""
    manifest = process("${ input.n }")
    assert isinstance(manifest["spec"], dict)
    manifest["spec"]["input"] = {"$ref": "#/$defs/none"}
    [place] = checking.scopes({"manifests": {"count.yaml": manifest}})
    variables = place["variables"]
    assert isinstance(variables, dict)
    assert variables["input"] == {}
