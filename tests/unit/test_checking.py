"""The functions for tools that judge manifests: the formats of the conformance cases."""

from copy import deepcopy
from pathlib import Path

import pytest

from processgrid import checking
from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.documents import Parsed, read_yaml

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


LABEL_DESK = Path(__file__).resolve().parents[2] / "docs" / "authoring" / "label-desk"
"""The package of the authoring guide: a package with every kind of manifest, valid."""

LISTING = (
    "apiVersion: processgrid/v1alpha1\nkind: Package\n"
    "metadata:\n  name: p\n  version: 1.0.0\nspec:\n  manifests:\n    - {}\n"
)


def label_desk(top: str = "") -> dict[str, JsonValue]:
    """Return the files of the guide's package, its export naming a process that is not there."""
    files: dict[str, JsonValue] = {
        top + path.relative_to(LABEL_DESK).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(LABEL_DESK.rglob("*"))
        if path.is_file()
    }
    named = f"{top}processgrid.yaml"
    files[named] = str(files[named]).replace("      - print-label", "      - no-such-process")
    return files


def embedded(files: dict[str, JsonValue], name: str = "processgrid.yaml") -> JsonObject:
    """Return the ``given`` of ``files`` with the descriptor ``name`` embedded as data."""
    rest = dict(files)
    reading = read_yaml(str(rest.pop(name)).encode())
    assert isinstance(reading, Parsed)
    return {"manifests": {name: reading.value}, "files": rest}


def found(given: JsonObject) -> tuple[JsonValue, list[tuple[JsonValue, ...]]]:
    result = checking.validate(given)
    return result["outcome"], [
        (each["code"], each["source"], each["pointer"]) for each in diagnostics(result)
    ]


def test_a_descriptor_given_as_a_file_is_validated_as_embedded() -> None:
    files = label_desk()
    expected = ("invalid", [("PGV069", "processgrid.yaml", "/spec/exports/processes/0")])
    assert found(embedded(files)) == expected
    assert found({"manifests": {}, "files": files}) == expected


def test_the_package_of_the_guide_is_valid_with_its_descriptor_as_a_file() -> None:
    files = label_desk()
    files["processgrid.yaml"] = (LABEL_DESK / "processgrid.yaml").read_text(encoding="utf-8")
    assert found({"manifests": {}, "files": files}) == ("valid", [])
    assert found(embedded(files)) == ("valid", [])


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("skills", ("invalid", [("PGV066", "processgrid.yaml", "/spec/manifests/0")])),
        ("../etc", ("invalid", [("PGS014", "processgrid.yaml", "/spec/manifests/0")])),
        ("/etc", ("invalid", [("PGS014", "processgrid.yaml", "/spec/manifests/0")])),
        (".hidden", ("invalid", [("PGS014", "processgrid.yaml", "/spec/manifests/0")])),
        ("a//b", ("invalid", [("PGS014", "processgrid.yaml", "/spec/manifests/0")])),
    ],
)
def test_the_paths_a_descriptor_lists_are_checked_as_a_file_and_embedded(
    path: str, expected: tuple[JsonValue, list[tuple[JsonValue, ...]]]
) -> None:
    files: dict[str, JsonValue] = {"processgrid.yaml": LISTING.format(path)}
    assert found({"manifests": {}, "files": files}) == expected
    assert found(embedded(files)) == expected


def test_a_listed_path_that_exists_is_valid_as_a_file_and_embedded() -> None:
    files: dict[str, JsonValue] = {"processgrid.yaml": LISTING.format("docs"), "docs/a.md": "a"}
    assert found({"manifests": {}, "files": files}) == ("valid", [])
    assert found(embedded(files)) == ("valid", [])


@pytest.mark.parametrize("top", ["", "sub/"])
def test_a_descriptor_file_that_its_schema_rejects_is_reported(top: str) -> None:
    files: dict[str, JsonValue] = {f"{top}processgrid.yaml": "kind: Package\n"}
    outcome, listed = found({"manifests": {}, "files": files})
    assert (outcome, [code for code, _, _ in listed]) == ("invalid", ["PGS001"])
    assert found(embedded(files, f"{top}processgrid.yaml")) == (outcome, listed)


def test_a_descriptor_file_that_cannot_be_read_is_reported() -> None:
    outcome, listed = found({"manifests": {}, "files": {"processgrid.yaml": "a: [not yaml"}})
    assert (outcome, [(code, source) for code, source, _ in listed]) == (
        "invalid",
        [("PGV001", "processgrid.yaml")],
    )


def test_a_file_and_a_manifest_of_one_name_are_refused() -> None:
    given: JsonObject = {
        "manifests": {"a.yaml": {"kind": "Skill"}},
        "files": {"a.yaml": "kind: Skill\n"},
    }
    with pytest.raises(ValueError, match=r"the file a\.yaml is also the name of an embedded"):
        checking.validate(given)
